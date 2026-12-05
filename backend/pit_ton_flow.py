"""peatbriq-03 · 湿吨入塘和塘口台账（方案甲：落库分岔唯一）。

方案甲：对中校验票与湿吨主账同一次提交。对中未通过时在提交前中止并回滚，
所以主账吨栏绝不生效，也不留半条账。本模块不提供缓冲簿（方案乙），
避免两案混用造成账册分叉。

争用段独立成锁，键名固定为「料斗湿吨锁」；双写只允许一方成交，
落败方只留痕迹，不得覆盖正式湿吨行。
"""
from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException

from backend import store
from backend import chute_align_flow
from backend.mutex import acquire, release, require_holder
from backend.policy import PolicyError

# 争用段固定键名。
HOPPER_WET_LOCK = "料斗湿吨锁"

# 进程内写口串行化，保证同一连接上的双写不会被 SQLite 语句交错。
_WRITE_GUARD = threading.RLock()


def get_ticket(conn, ticket_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM pit_scale_tickets WHERE id=?", (ticket_id,))


def list_tickets(conn, *, pit_id: int | None = None) -> list[dict]:
    if pit_id is None:
        return store.fetchall(
            conn,
            """
            SELECT t.*, p.pit_code
            FROM pit_scale_tickets t
            JOIN cut_pits p ON p.id=t.pit_id
            ORDER BY t.id DESC
            """,
        )
    return store.fetchall(
        conn,
        """
        SELECT t.*, p.pit_code
        FROM pit_scale_tickets t
        JOIN cut_pits p ON p.id=t.pit_id
        WHERE t.pit_id=?
        ORDER BY t.id DESC
        """,
        (pit_id,),
    )


def create_ticket(
    conn,
    *,
    ticket_code: str,
    pit_id: int,
    gross_t: float,
    tare_t: float,
    note: str,
    actor: str,
) -> dict:
    pit = store.fetchone(conn, "SELECT * FROM cut_pits WHERE id=?", (pit_id,))
    if not pit:
        raise LookupError("采掘塘不存在")
    gross = float(gross_t)
    tare = float(tare_t)
    if gross <= 0:
        raise PolicyError("毛重须为正")
    if tare < 0:
        raise PolicyError("皮重不得为负")
    wet = round(gross - tare, 3)
    if wet <= 0:
        raise PolicyError("司磅净湿吨须为正")
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO pit_scale_tickets(
             ticket_code, pit_id, gross_t, tare_t, wet_tons, status,
             operator, note, created_at
           ) VALUES (?,?,?,?,?, '待入塘', ?,?,?)""",
        (ticket_code, pit_id, gross, tare, wet, actor, note, now),
    )
    tid = cur.lastrowid
    store.write_journal(
        conn,
        actor,
        "pit_scale.create",
        f"pit_scale:{tid}",
        {"pit_id": pit_id, "wet_tons": wet},
    )
    conn.commit()
    return get_ticket(conn, tid)


def list_ledger(conn, *, pit_id: int | None = None) -> list[dict]:
    sql = """
        SELECT l.*, t.ticket_code, c.check_code, p.pit_code
        FROM pit_ton_ledger l
        JOIN pit_scale_tickets t ON t.id=l.ticket_id
        JOIN chute_checks c ON c.id=l.check_id
        JOIN cut_pits p ON p.id=l.pit_id
    """
    args: tuple = ()
    if pit_id is not None:
        sql += " WHERE l.pit_id=?"
        args = (pit_id,)
    sql += " ORDER BY l.id DESC"
    return store.fetchall(conn, sql, args)


def _record_trace(conn, lock_name: str, actor: str, outcome: str) -> None:
    conn.execute(
        "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
        (lock_name, actor, outcome, datetime.now(timezone.utc).isoformat()),
    )


def _lose(conn, actor: str, detail: str) -> None:
    """落败方只记痕迹，禁止覆盖正式湿吨行。"""
    conn.rollback()
    _record_trace(conn, HOPPER_WET_LOCK, actor, "lost")
    conn.commit()
    raise HTTPException(status_code=409, detail=detail)


def record_pit_tons(conn, *, ticket_id: int, check_id: int, actor: str) -> dict:
    """湿吨入塘写口。对中票与主账同一次提交；任何校验失败回滚到提交前。"""
    holder = f"{actor}#{uuid.uuid4().hex}"
    with _WRITE_GUARD:
        ticket = get_ticket(conn, ticket_id)
        if not ticket:
            raise LookupError("司磅单不存在")
        check = chute_align_flow.get_check(conn, check_id)
        if not check:
            raise LookupError("对中校验票不存在")
        if int(ticket["pit_id"]) != int(check["pit_id"]):
            raise PolicyError("对中校验票与司磅单塘号不符")
        # 方案甲：未对中就在提交前中止，主账吨栏不生效。
        if not int(check.get("aligned") or 0):
            conn.rollback()
            raise PolicyError("料斗未对中，禁止记湿吨入塘")

        acquire(conn, HOPPER_WET_LOCK, holder)
        try:
            require_holder(conn, HOPPER_WET_LOCK, holder)

            # 取锁后复读，杜绝双写窗口内的旧读。
            ticket2 = get_ticket(conn, ticket_id)
            check2 = chute_align_flow.get_check(conn, check_id)
            if ticket2 is None or ticket2.get("status") == "已入塘":
                _lose(conn, actor, "司磅单已入塘，双写抢入塘落败")
            if check2 is None or int(check2.get("consumed") or 0) != 0:
                _lose(conn, actor, "对中校验票已被消耗，双写抢入塘落败")
            if not int(check2.get("aligned") or 0):
                conn.rollback()
                raise PolicyError("料斗未对中，禁止记湿吨入塘")

            now = datetime.now(timezone.utc).isoformat()
            wet = float(ticket2["wet_tons"])

            # 原子抢占：仅当仍为待入塘时改为已入塘，rowcount 决定唯一胜者。
            claimed = conn.execute(
                "UPDATE pit_scale_tickets SET status='已入塘' WHERE id=? AND status='待入塘'",
                (ticket_id,),
            ).rowcount
            if claimed != 1:
                _lose(conn, actor, "司磅单已被抢入塘，双写落败")

            try:
                cur = conn.execute(
                    """INSERT INTO pit_ton_ledger(
                         ticket_id, check_id, pit_id, wet_tons, effective, status,
                         operator, created_at
                       ) VALUES (?,?,?,?,1,'生效',?,?)""",
                    (ticket_id, check_id, ticket2["pit_id"], wet, actor, now),
                )
            except sqlite3.IntegrityError:
                _lose(conn, actor, "台账已存在该司磅单，双写落败")
            lid = cur.lastrowid
            conn.execute("UPDATE chute_checks SET consumed=1 WHERE id=?", (check_id,))
            conn.execute(
                "UPDATE cut_pits SET wet_reserve_t = wet_reserve_t - ? WHERE id=?",
                (wet, ticket2["pit_id"]),
            )
            store.write_journal(
                conn,
                actor,
                "pit_tons.record",
                f"pit_ton:{lid}",
                {
                    "ticket_id": ticket_id,
                    "check_id": check_id,
                    "wet_tons": wet,
                    "scheme": "甲",
                },
            )
            conn.commit()
            return store.fetchone(
                conn,
                """
                SELECT l.*, t.ticket_code, c.check_code, p.pit_code
                FROM pit_ton_ledger l
                JOIN pit_scale_tickets t ON t.id=l.ticket_id
                JOIN chute_checks c ON c.id=l.check_id
                JOIN cut_pits p ON p.id=l.pit_id
                WHERE l.id=?
                """,
                (lid,),
            )
        finally:
            release(conn, HOPPER_WET_LOCK, holder)


def pit_ton_board(conn) -> dict:
    effective_rows = store.fetchall(
        conn, "SELECT wet_tons, effective FROM pit_ton_ledger WHERE effective=1"
    )
    total = round(sum(float(r["wet_tons"]) for r in effective_rows), 2)
    pending = sum(
        1
        for r in store.fetchall(conn, "SELECT status FROM pit_scale_tickets")
        if r.get("status") == "待入塘"
    )
    return {
        "effective_tons_total": total,
        "effective_row_count": len(effective_rows),
        "pending_ticket_count": pending,
        "recent": list_ledger(conn)[:12],
    }
