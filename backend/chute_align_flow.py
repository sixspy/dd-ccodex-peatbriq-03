"""peatbriq-03 · 堆取料斗对中服务。

对中判定只认服务端按偏移复算的结果；客户端谎报的 aligned 一律丢弃，
防止「假对中绿灯」把未对中票刷成可记。
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store

# 料斗出料口允许的横向偏移上限（毫米）。超出即判未对中。
HOPPER_OFFSET_LIMIT_MM = 50.0


def recompute_aligned(offset_mm: float) -> int:
    """按偏移复算对中结果：1 对中 / 0 未对中。"""
    return 1 if abs(float(offset_mm)) <= HOPPER_OFFSET_LIMIT_MM else 0


def get_check(conn, check_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM chute_checks WHERE id=?", (check_id,))


def list_checks(
    conn, *, pit_id: int | None = None, recordable: bool = False
) -> list[dict]:
    """对中票列表。

    recordable=True 用于入塘页可记列表：只暴露「已对中且未被消耗」的票，
    未对中票不得出现在可记候选中。
    """
    sql = (
        "SELECT c.*, p.pit_code FROM chute_checks c "
        "JOIN cut_pits p ON p.id=c.pit_id"
    )
    conds: list[str] = []
    args: list = []
    if pit_id is not None:
        conds.append("c.pit_id=?")
        args.append(pit_id)
    if recordable:
        conds.append("c.aligned=1 AND c.consumed=0")
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY c.id DESC"
    return store.fetchall(conn, sql, tuple(args))


def create_check(
    conn,
    *,
    check_code: str,
    pit_id: int,
    hopper_code: str,
    offset_mm: float,
    note: str,
    actor: str,
    claimed_aligned: object = None,
) -> dict:
    """登记对中校验票。

    claimed_aligned 仅为兼容前端的自称字段，服务端复算后覆盖，绝不采信。
    """
    pit = store.fetchone(conn, "SELECT * FROM cut_pits WHERE id=?", (pit_id,))
    if not pit:
        raise LookupError("采掘塘不存在")
    offset = float(offset_mm)
    aligned = recompute_aligned(offset)
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO chute_checks(
             check_code, pit_id, hopper_code, offset_mm, aligned, consumed,
             operator, note, created_at
           ) VALUES (?,?,?,?,?,0,?,?,?)""",
        (check_code, pit_id, hopper_code, offset, aligned, actor, note, now),
    )
    cid = cur.lastrowid
    store.write_journal(
        conn,
        actor,
        "chute.check",
        f"chute_check:{cid}",
        {
            "pit_id": pit_id,
            "hopper_code": hopper_code,
            "offset_mm": offset,
            "aligned": bool(aligned),
            "claimed_aligned": claimed_aligned,
        },
    )
    conn.commit()
    return get_check(conn, cid)


def chute_board(conn) -> dict:
    rows = store.fetchall(
        conn,
        """
        SELECT c.*, p.pit_code
        FROM chute_checks c
        JOIN cut_pits p ON p.id=c.pit_id
        ORDER BY c.id DESC LIMIT 12
        """,
    )
    unaligned = sum(
        1
        for c in store.fetchall(conn, "SELECT aligned FROM chute_checks")
        if not c.get("aligned")
    )
    return {
        "check_count": len(store.fetchall(conn, "SELECT id FROM chute_checks")),
        "unaligned_count": unaligned,
        "offset_limit_mm": HOPPER_OFFSET_LIMIT_MM,
        "recent": rows,
    }
