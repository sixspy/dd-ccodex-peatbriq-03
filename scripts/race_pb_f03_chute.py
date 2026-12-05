"""peatbriq-03 · 并发脚本 race_pb_f03_chute。

直连临时库，双工班同时抢「料斗湿吨锁」入塘同一司磅单，演练：
- 仅一方成交，另一方落败只留痕迹；
- 台账不出现重复行，生效吨与司磅净湿吨一致。

可直接运行：python scripts/race_pb_f03_chute.py
亦被 tests/pb_f03_race_chute.py 作为夹具导入 run_race()。
"""
from __future__ import annotations

import sys
import tempfile
import threading
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import chute_align_flow, pit_ton_flow, store  # noqa: E402


def _seed(conn) -> dict:
    now = "2026-12-05T00:00:00+00:00"
    conn.execute(
        """INSERT INTO cut_pits(pit_code, zone_name, wet_reserve_t, cleared, cleared_at, operator, note, created_at)
           VALUES ('PT-RACE-F03','南缘退化带',500,0,'','','race',?)""",
        (now,),
    )
    pit_id = conn.execute("SELECT id FROM cut_pits WHERE pit_code='PT-RACE-F03'").fetchone()["id"]
    ticket = pit_ton_flow.create_ticket(
        conn,
        ticket_code="WB-RACE-F03",
        pit_id=pit_id,
        gross_t=50.0,
        tare_t=6.0,
        note="race",
        actor="briquer",
    )
    check = chute_align_flow.create_check(
        conn,
        check_code="AL-RACE-F03",
        pit_id=pit_id,
        hopper_code="HOP-F03",
        offset_mm=3.0,
        note="race",
        actor="briquer",
    )
    conn.commit()
    return {"pit_id": pit_id, "ticket": ticket, "check": check}


def run_race(seed: str = "fixture", workers: int = 2) -> dict:
    """在临时库上跑一次双写争用，返回结构化结果。"""
    tmpdir = Path(tempfile.mkdtemp(prefix=f"race_f03_{seed}_"))
    db_path = tmpdir / "race.db"
    conn = store.bootstrap(db_path)
    try:
        ctx = _seed(conn)
        ticket_id = ctx["ticket"]["id"]
        check_id = ctx["check"]["id"]
        wet = float(ctx["ticket"]["wet_tons"])

        results: list[dict] = []
        lock = threading.Lock()
        barrier = threading.Barrier(workers)

        def worker(idx: int):
            actor = f"工班{idx}"
            barrier.wait()
            try:
                row = pit_ton_flow.record_pit_tons(
                    conn, ticket_id=ticket_id, check_id=check_id, actor=actor
                )
                out = {"actor": actor, "status": 200, "row": row}
            except Exception as e:  # noqa: BLE001
                status = getattr(e, "status_code", 400)
                out = {"actor": actor, "status": status, "detail": str(e)}
                if status != 409:
                    out["trace"] = traceback.format_exc()
            with lock:
                results.append(out)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            if t.is_alive():
                raise RuntimeError("争用线程超时未收敛")

        ledger_rows = store.fetchall(
            conn, "SELECT * FROM pit_ton_ledger WHERE ticket_id=?", (ticket_id,)
        )
        effective = [r for r in ledger_rows if int(r["effective"]) == 1]
        traces = store.fetchall(
            conn, "SELECT outcome FROM mutex_traces WHERE lock_name=?", (pit_ton_flow.HOPPER_WET_LOCK,)
        )
        return {
            "ticket_wet_tons": wet,
            "results": results,
            "winner_count": sum(1 for r in results if r["status"] == 200),
            "loser_count": sum(1 for r in results if r["status"] == 409),
            "duplicate_rows": len(ledger_rows) - len({r["ticket_id"] for r in ledger_rows}),
            "effective_rows": len(effective),
            "effective_tons": round(sum(float(r["wet_tons"]) for r in effective), 3),
            "won_traces": sum(1 for t in traces if t["outcome"] == "won"),
            "lost_traces": sum(1 for t in traces if t["outcome"] == "lost"),
        }
    finally:
        conn.close()


def main() -> int:
    out = run_race(seed="cli", workers=2)
    ok = (
        out["winner_count"] == 1
        and out["loser_count"] == 1
        and out["duplicate_rows"] == 0
        and out["effective_rows"] == 1
        and out["effective_tons"] == out["ticket_wet_tons"]
    )
    for k, v in out.items():
        if k != "results":
            print(f"{k:>20}: {v}")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
