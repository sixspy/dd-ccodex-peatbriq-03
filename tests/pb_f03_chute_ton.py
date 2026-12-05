"""peatbriq-03 · 主链路：堆取料斗未对中禁记湿吨入塘。

夹具「未对中却记湿吨」在修复前必须先红：
- 失败甲：未对中仍增正式湿吨（主账吨栏生效）。
- 失败乙：入塘页把未对中票刷成可记（可选项里出现未对中票）。

落库分岔只采用方案甲：对中校验与湿吨主账同一次提交，对中失败则主账回滚到提交前。
本文件独立核对本事故，不借用邻题夹具。
"""
from __future__ import annotations


def _new_pit(client, auth, code: str) -> int:
    r = client.post(
        "/api/pits",
        headers=auth,
        json={
            "pit_code": code,
            "zone_name": "北洼草本带",
            "wet_reserve_t": 200.0,
            "note": "peatbriq-03",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _new_ticket(client, auth, pit_id: int, code: str, gross=30.0, tare=5.0) -> dict:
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


def _new_check(client, auth, pit_id: int, code: str, offset_mm: float, **extra) -> dict:
    body = {
        "check_code": code,
        "pit_id": pit_id,
        "hopper_code": "HOP-F03",
        "offset_mm": offset_mm,
        "note": "",
    }
    body.update(extra)
    r = client.post("/api/chute-checks", headers=auth, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _intake(client, auth, ticket_id: int, check_id: int):
    return client.post(
        "/api/pit-tons",
        headers=auth,
        json={"ticket_id": ticket_id, "check_id": check_id},
    )


# ---------------------------------------------------------------------------
# 夹具「未对中却记湿吨」· 先红
# ---------------------------------------------------------------------------


def test_unaligned_check_cannot_record_wet_ton(client, auth):
    """夹具：未对中却记湿吨。修复前此断言必红。"""
    pit_id = _new_pit(client, auth, "PT-F03-UNALIGNED")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-UNALIGNED")
    check = _new_check(client, auth, pit_id, "AL-F03-UNALIGNED", offset_mm=300.0)
    assert check["aligned"] in (0, False), "偏移超限仍被判为对中"

    r = _intake(client, auth, ticket["id"], check["id"])
    assert r.status_code == 400, r.text
    assert "未对中" in r.json()["detail"]

    # 失败甲：未对中却增正式湿吨 —— 主账不得出现该司磅单的生效吨。
    ledger = client.get("/api/pit-ledger", headers=auth).json()
    assert not [
        row
        for row in ledger
        if row["ticket_id"] == ticket["id"] and int(row["effective"]) == 1
    ], "未对中却写入了生效湿吨"

    # 司磅单保持待入塘，未被伪造为已入塘。
    scales = client.get("/api/pit-scales", headers=auth).json()
    t = next(x for x in scales if x["id"] == ticket["id"])
    assert t["status"] == "待入塘"

    # 总览吨不得因失败入塘而增加。
    dash = client.get("/api/dashboard", headers=auth).json()
    assert float(dash["pit_ton"]["effective_tons_total"]) == 0.0


def test_fake_green_light_is_not_trusted(client, auth):
    """假对中绿灯：客户端谎报 aligned=true，服务端须按偏移复算为未对中。"""
    pit_id = _new_pit(client, auth, "PT-F03-FAKEGREEN")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-FAKEGREEN")
    check = _new_check(
        client,
        auth,
        pit_id,
        "AL-F03-FAKEGREEN",
        offset_mm=260.0,
        aligned=True,
    )
    assert check["aligned"] in (0, False)
    assert check["offset_mm"] == 260.0

    r = _intake(client, auth, ticket["id"], check["id"])
    assert r.status_code == 400, r.text
    ledger = client.get("/api/pit-ledger", headers=auth).json()
    assert [row for row in ledger if row["ticket_id"] == ticket["id"]] == []


def test_failed_unaligned_intake_rolls_back_to_pre_submit(client, auth):
    """方案甲收口：对中失败时主账回滚到提交前，且不得遗留半条账。"""
    pit_id = _new_pit(client, auth, "PT-F03-ROLLBACK")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-ROLLBACK")
    check = _new_check(client, auth, pit_id, "AL-F03-ROLLBACK", offset_mm=200.0)

    before = client.get("/api/pit-ledger", headers=auth).json()
    before_total = float(client.get("/api/dashboard", headers=auth).json()["pit_ton"]["effective_tons_total"])
    r = _intake(client, auth, ticket["id"], check["id"])
    assert r.status_code == 400, r.text
    after = client.get("/api/pit-ledger", headers=auth).json()
    after_total = float(client.get("/api/dashboard", headers=auth).json()["pit_ton"]["effective_tons_total"])
    assert after == before
    assert after_total == before_total == 0.0

    # 对中票未被消耗，日后复测仍可重新走票；本次事故不落生效吨。
    checks = client.get("/api/chute-checks", headers=auth).json()
    c = next(x for x in checks if x["id"] == check["id"])
    assert int(c["consumed"]) == 0


# ---------------------------------------------------------------------------
# 正路 + 假入塘成功
# ---------------------------------------------------------------------------


def test_aligned_intake_persists_effective_ton(client, auth):
    pit_id = _new_pit(client, auth, "PT-F03-OK")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-OK", gross=32.0, tare=6.0)
    assert ticket["wet_tons"] == 26.0
    check = _new_check(client, auth, pit_id, "AL-F03-OK", offset_mm=5.0)
    assert check["aligned"] in (1, True)

    r = _intake(client, auth, ticket["id"], check["id"])
    assert r.status_code == 200, r.text
    row = r.json()
    assert int(row["effective"]) == 1
    assert row["status"] == "生效"
    assert row["wet_tons"] == 26.0

    # 假入塘成功：任何 200 都必须能在台账与总览里核对到同一笔生效吨。
    ledger = client.get("/api/pit-ledger", headers=auth).json()
    got = [x for x in ledger if x["ticket_id"] == ticket["id"]]
    assert len(got) == 1
    assert int(got[0]["effective"]) == 1
    assert got[0]["wet_tons"] == 26.0

    scales = client.get("/api/pit-scales", headers=auth).json()
    t = next(x for x in scales if x["id"] == ticket["id"])
    assert t["status"] == "已入塘"

    checks = client.get("/api/chute-checks", headers=auth).json()
    c = next(x for x in checks if x["id"] == check["id"])
    assert int(c["consumed"]) == 1

    dash = client.get("/api/dashboard", headers=auth).json()
    assert float(dash["pit_ton"]["effective_tons_total"]) == 26.0


def test_unaligned_check_not_recordable_on_intake_page(client, auth):
    """失败乙：入塘页把未对中刷成可记 —— 可记列表须排除未对中票。"""
    pit_id = _new_pit(client, auth, "PT-F03-PAGE")
    _new_ticket(client, auth, pit_id, "WB-F03-PAGE")
    bad = _new_check(client, auth, pit_id, "AL-F03-PAGE-BAD", offset_mm=260.0)
    good = _new_check(client, auth, pit_id, "AL-F03-PAGE-GOOD", offset_mm=4.0)

    rec = client.get(
        f"/api/chute-checks?recordable=true&pit_id={pit_id}", headers=auth
    ).json()
    ids = {x["id"] for x in rec}
    assert bad["id"] not in ids, "入塘页可记列表混入了未对中票"
    assert good["id"] in ids
    assert all(int(x["aligned"]) == 1 for x in rec)
    assert all(int(x["consumed"]) == 0 for x in rec)


# ---------------------------------------------------------------------------
# 落库分岔唯一：禁止甲/乙混用（不得存在方案乙缓冲簿）
# ---------------------------------------------------------------------------


def test_no_buffer_ledger_scheme(client, auth):
    """只允许方案甲：不得存在缓冲簿表或缓冲簿 API，杜绝账册分叉。"""
    import sqlite3

    from backend import store

    conn = sqlite3.connect(str(store.resolve_db()))
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    conn.close()
    assert "pit_ton_buffer" not in tables
    assert "pit_ton_staging" not in tables
    assert "pit_ton_buffer_ledger" not in tables

    # 方案乙的缓冲簿入口不得存在。
    for path in ("/api/pit-ton-buffer", "/api/pit-ton-staging"):
        assert client.get(path, headers=auth).status_code == 404


# ---------------------------------------------------------------------------
# 页面巡检：对中页 / 入塘页 / 塘口页 / 总览页 / 登录页
# ---------------------------------------------------------------------------


def test_page_inspection(client, auth):
    pages = {
        "/chute.html": 'data-page="chute"',
        "/pit_intake.html": 'data-page="pit_intake"',
        "/pit_ledger.html": 'data-page="pit_ledger"',
        "/index.html": 'data-page="home"',
        "/login.html": 'data-page="login"',
    }
    for path, marker in pages.items():
        r = client.get(path)
        assert r.status_code == 200, path
        assert marker in r.text, path

    js = client.get("/assets/app.js")
    assert js.status_code == 200
    text = js.text
    for token in (
        '"chute"',
        '"pit_intake"',
        '"pit_ledger"',
        "/api/chute-checks?recordable=true",
        "未对中",
        "料斗湿吨锁",
    ):
        assert token in text, token
    shell = client.get("/assets/vue-shell.js")
    assert shell.status_code == 200
    assert "/chute.html" in shell.text
    assert "/pit_intake.html" in shell.text
    assert "/pit_ledger.html" in shell.text
