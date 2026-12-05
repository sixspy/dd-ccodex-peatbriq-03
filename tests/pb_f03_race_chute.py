"""peatbriq-03 · 争用：料斗湿吨锁。

双写抢入塘不得双成；落败一方只留痕迹，不得覆盖正式湿吨行。
并发脚本 race_pb_f03_chute 同步演练同一锁名。
"""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient


def _new_pit(client, auth, code: str) -> int:
    r = client.post(
        "/api/pits",
        headers=auth,
        json={
            "pit_code": code,
            "zone_name": "南缘退化带",
            "wet_reserve_t": 400.0,
            "note": "peatbriq-03 race",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _new_ticket(client, auth, pit_id: int, code: str, gross=52.0, tare=6.0) -> dict:
    r = client.post(
        "/api/pit-scales",
        headers=auth,
        json={
            "ticket_code": code,
            "pit_id": pit_id,
            "gross_t": gross,
            "tare_t": tare,
            "note": "",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _new_check(client, auth, pit_id: int, code: str, offset_mm: float = 4.0) -> dict:
    r = client.post(
        "/api/chute-checks",
        headers=auth,
        json={
            "check_code": code,
            "pit_id": pit_id,
            "hopper_code": "HOP-F03-R",
            "offset_mm": offset_mm,
            "note": "",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _intake(client, auth, ticket_id: int, check_id: int):
    return client.post(
        "/api/pit-tons",
        headers=auth,
        json={"ticket_id": ticket_id, "check_id": check_id},
    )


def test_lock_name_is_pit_hopper_wet_lock(client, auth, pid=None):
    """争用锁键名固定为「料斗湿吨锁」。"""
    pit_id = _new_pit(client, auth, "PT-F03-LOCKNAME")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-LOCKNAME")
    check = _new_check(client, auth, pit_id, "AL-F03-LOCKNAME")
    r = _intake(client, auth, ticket["id"], check["id"])
    assert r.status_code == 200, r.text

    state = client.get("/api/mutex", headers=auth).json()
    names = {t["lock_name"] for t in state["traces"]}
    assert "料斗湿吨锁" in names, "未使用规定锁名"
    won = [t for t in state["traces"] if t["lock_name"] == "料斗湿吨锁" and t["outcome"] == "won"]
    assert won, "成功入塘未在锁痕迹中留名"


def test_double_write_single_winner(client, auth):
    """双写抢同一司磅单：仅一方成，另一方 409 且不覆盖。"""
    pit_id = _new_pit(client, auth, "PT-F03-DOUBLE")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-DOUBLE", gross=44.0, tare=4.0)
    check = _new_check(client, auth, pit_id, "AL-F03-DOUBLE")

    results: list[int] = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        r = _intake(client, auth, ticket["id"], check["id"])
        results.append(r.status_code)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive()

    assert results.count(200) == 1, results
    assert results.count(409) == 1, results

    ledger = client.get("/api/pit-ledger", headers=auth).json()
    rows = [x for x in ledger if x["ticket_id"] == ticket["id"]]
    assert len(rows) == 1, "双写产生了重复台账行"
    assert int(rows[0]["effective"]) == 1
    assert float(rows[0]["wet_tons"]) == 40.0

    dash = client.get("/api/dashboard", headers=auth).json()
    assert float(dash["pit_ton"]["effective_tons_total"]) == 40.0

    state = client.get("/api/mutex", headers=auth).json()
    lost = [
        t for t in state["traces"] if t["lock_name"] == "料斗湿吨锁" and t["outcome"] == "lost"
    ]
    assert lost, "落败双写未留争用痕迹"


# ---------------------------------------------------------------------------
# 并发脚本 race_pb_f03_chute 演练
# ---------------------------------------------------------------------------


def test_race_script_single_winner():
    """独立进程脚本 race_pb_f03_chute 直连库双写，仅一方成交。"""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "race_pb_f03_chute.py"
    assert path.is_file(), "缺少并发脚本 race_pb_f03_chute"
    spec = importlib.util.spec_from_file_location("race_pb_f03_chute", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    out = mod.run_race(seed="fixture", workers=2)
    assert out["winner_count"] == 1, out
    assert out["loser_count"] == 1, out
    assert out["duplicate_rows"] == 0, out
    assert out["effective_rows"] == 1, out
    assert out["effective_tons"] == out["ticket_wet_tons"], out
