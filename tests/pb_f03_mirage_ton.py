"""peatbriq-03 · 三种幻象分文件断言：假对中绿灯 / 假入塘成功 / 假总览吨齐。

每条幻象单独成测，不得以邻题夹具代过。
"""
from __future__ import annotations


def _new_pit(client, auth, code: str) -> int:
    r = client.post(
        "/api/pits",
        headers=auth,
        json={
            "pit_code": code,
            "zone_name": "中央藓丘",
            "wet_reserve_t": 300.0,
            "note": "peatbriq-03 mirage",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _new_ticket(client, auth, pit_id: int, code: str, gross=48.0, tare=4.0) -> dict:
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
        "hopper_code": "HOP-F03-M",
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
# 幻象一：假对中绿灯
# ---------------------------------------------------------------------------


def test_mirage_fake_green_light(client, auth):
    """客户端谎报 aligned=true 不得被采信；服务端按偏移复算为未对中。"""
    pit_id = _new_pit(client, auth, "PT-F03-MIR-GREEN")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-MIR-GREEN", gross=40.0, tare=4.0)
    check = _new_check(client, auth, pit_id, "AL-F03-MIR-GREEN", offset_mm=260.0, aligned=True)
    assert check["aligned"] in (0, False), "服务端采信了客户端伪造的对中绿灯"
    assert float(check["offset_mm"]) == 260.0

    # 绿灯幻象若被相信，就会入塘；必须拒绝且不得落生效吨。
    r = _intake(client, auth, ticket["id"], check["id"])
    assert r.status_code == 400, r.text
    assert "未对中" in r.json()["detail"]
    ledger = client.get("/api/pit-ledger", headers=auth).json()
    assert [row for row in ledger if row["ticket_id"] == ticket["id"]] == []
    dash = client.get("/api/dashboard", headers=auth).json()
    assert float(dash["pit_ton"]["effective_tons_total"]) == 0.0


# ---------------------------------------------------------------------------
# 幻象二：假入塘成功
# ---------------------------------------------------------------------------


def test_mirage_fake_intake_success(client, auth):
    """凡返回 200 的入塘，台账与司磅单必须能核对到同一笔生效吨。"""
    pit_id = _new_pit(client, auth, "PT-F03-MIR-SUCCESS")
    ticket = _new_ticket(client, auth, pit_id, "WB-F03-MIR-SUCCESS", gross=35.0, tare=5.0)
    check = _new_check(client, auth, pit_id, "AL-F03-MIR-SUCCESS", offset_mm=3.0)
    r = _intake(client, auth, ticket["id"], check["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert int(body["effective"]) == 1
    assert float(body["wet_tons"]) == 30.0

    ledger = client.get("/api/pit-ledger", headers=auth).json()
    rows = [x for x in ledger if x["ticket_id"] == ticket["id"]]
    assert len(rows) == 1, "入塘报成功却查不到唯一台账行"
    assert int(rows[0]["effective"]) == 1
    assert float(rows[0]["wet_tons"]) == 30.0

    scales = client.get("/api/pit-scales", headers=auth).json()
    t = next(x for x in scales if x["id"] == ticket["id"])
    assert t["status"] == "已入塘"
    assert float(t["wet_tons"]) == 30.0

    dash = client.get("/api/dashboard", headers=auth).json()
    assert float(dash["pit_ton"]["effective_tons_total"]) == 30.0

    # 伪造成功：对不上的对中票（塘号不符）不得产生 200。
    other_pit = _new_pit(client, auth, "PT-F03-MIR-OTHER")
    foreign = _new_check(client, auth, other_pit, "AL-F03-MIR-FOREIGN", offset_mm=2.0)
    bad = _intake(client, auth, ticket["id"], foreign["id"])
    assert bad.status_code == 400, bad.text


# ---------------------------------------------------------------------------
# 幻象三：假总览吨齐
# ---------------------------------------------------------------------------


def test_mirage_dashboard_tons_balanced(client, auth):
    """总览吨必须与塘口台账生效行逐笔对平；被拒入塘不得混入。"""
    pit_id = _new_pit(client, auth, "PT-F03-MIR-BALANCE")
    ok_ticket = _new_ticket(client, auth, pit_id, "WB-F03-MIR-OK", gross=28.0, tare=4.0)
    bad_ticket = _new_ticket(client, auth, pit_id, "WB-F03-MIR-BAD", gross=60.0, tare=10.0)
    ok_check = _new_check(client, auth, pit_id, "AL-F03-MIR-OK", offset_mm=6.0)
    bad_check = _new_check(client, auth, pit_id, "AL-F03-MIR-BAD", offset_mm=420.0)

    assert _intake(client, auth, ok_ticket["id"], ok_check["id"]).status_code == 200
    assert _intake(client, auth, bad_ticket["id"], bad_check["id"]).status_code == 400

    ledger = client.get("/api/pit-ledger", headers=auth).json()
    effective_rows = [x for x in ledger if int(x["effective"]) == 1]
    effective_sum = round(sum(float(x["wet_tons"]) for x in effective_rows), 2)
    assert effective_sum == 24.0
    assert len(effective_rows) == 1

    dash = client.get("/api/dashboard", headers=auth).json()
    assert float(dash["pit_ton"]["effective_tons_total"]) == effective_sum
    assert int(dash["pit_ton"]["effective_row_count"]) == 1
    assert float(dash["pit_ton"]["pending_ticket_count"]) == 1

    # 台账总览之和与逐行之和一致，且不含未对中单。
    assert float(dash["pit_ton"]["effective_tons_total"]) == round(
        sum(float(x["wet_tons"]) for x in ledger if x["status"] == "生效"), 2
    )
    assert all(
        int(x["effective"]) == 1 for x in ledger if x["status"] == "生效"
    )
