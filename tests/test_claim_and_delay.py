"""顯示認領的調酒師、延後出酒。

釘住的行為：
- 工作人員名單：新增、停用（不出現在選單）、刪除（歷史紀錄的名字還在）
- 開始製作記下認領人；開始、完成、退回、改由他人接手都記進事件紀錄（含誰按的）
- 延後期間不會被判定超時；恢復（自動、按繼續、開始製作）後從 0 重新計時
- 延後的規則：新訂單至少 20 分鐘後、不超過這個營業日、只有新訂單／待送達能延後
- 下單、開始、完成、送達的時間戳不因延後而改動
- 每日結算的超時訂單數扣掉延後
"""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text


def _client():
    from router_client import router_client
    return router_client()


def _scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def _exec(engine, sql, **params):
    with engine.connect() as conn:
        conn.execute(text(sql), params)
        conn.commit()


def _iso(minutes_from_now: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes_from_now)).isoformat()


@pytest.fixture
def shop(fresh_db):
    with fresh_db.connect() as conn:
        drink = conn.execute(text(
            "INSERT INTO drinks (name, category, price) VALUES ('Negroni', 'GIN BASE', 200) "
            "RETURNING id")).scalar()
        conn.commit()
    client = _client()

    def order():
        r = client.post("/api/orders", json={"table_number": "3",
                                              "items": [{"drink_id": drink}]})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    return fresh_db, client, order


def _events(client, gid):
    return [(e["event_type"], e["actor"], e["detail"])
            for e in client.get(f"/api/orders/{gid}/events").json()]


def _overdue_ids(client):
    return {o["id"] for o in client.get("/api/stats").json()["overdue"]}


# ---------------------------------------------------------------------------
# 工作人員名單
# ---------------------------------------------------------------------------
def test_staff_list(shop):
    import secrets
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.auth import provision
    engine, _, _ = shop
    pw = secrets.token_urlsafe(18)
    with engine.begin() as db:
        key = db.scalar(text("INSERT INTO staff(name) VALUES ('店長') RETURNING id"))
        provision(db, key, pw, True)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"name":"店長", "password":pw}).is_success
    a = client.post("/api/staff", json={"name": " 小明 "}).json()
    client.post("/api/staff", json={"name": "小華"})
    assert client.post("/api/staff", json={"name": "小明"}).status_code == 409
    assert client.post("/api/staff", json={"name": "  "}).status_code == 400

    client.patch(f"/api/staff/{a['id']}", json={"active": False})
    active = [s["name"] for s in client.get("/api/staff?active_only=true").json()["staff"]]
    assert sorted(active) == sorted(["小華","店長"])                                   # 停用的不出現在選單
    everyone = client.get("/api/staff").json()["staff"]
    assert {s["name"]: s["active"] for s in everyone} == {"小明": False, "小華": True, "店長": True}
    assert client.delete(f"/api/staff/{a['id']}").status_code == 204
    assert client.delete(f"/api/staff/{a['id']}").status_code == 404


# ---------------------------------------------------------------------------
# 認領與事件紀錄
# ---------------------------------------------------------------------------
def test_claim_and_event_log(shop):
    engine, client, order = shop
    gid = order()
    r = client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert r.json()["claimed_by"] == "小明"
    assert client.get("/api/orders?payment_status=paid").json()[0]["claimed_by"] == "小明"

    client.patch(f"/api/orders/{gid}/status", json={"status": "completed", "actor": "小明"})
    client.patch(f"/api/orders/{gid}/revert", json={"actor": "小華"})     # 誤按，小華退回
    client.patch(f"/api/orders/{gid}/status", json={"status": "completed", "actor": "小華"})
    client.patch(f"/api/orders/{gid}/status", json={"status": "delivered", "actor": "服務生"})
    assert _events(client, gid) == [
        ("start", "小明", None),
        ("complete", "小明", None),
        ("revert", "小華", None),
        ("complete", "小華", None),
        ("deliver", "服務生", None),
    ]
    events = client.get(f"/api/orders/{gid}/events").json()
    assert [e["label"] for e in events][:3] == ["開始製作", "完成", "退回上一步"]
    # 退回次數只算退回，不會被其他事件灌水
    assert client.get(f"/api/orders/{gid}").json()["revert_count"] == 1


def test_revert_to_new_clears_claim_and_unknown_actor(shop):
    engine, client, order = shop
    gid = order()
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    r = client.patch(f"/api/orders/{gid}/revert")                      # 沒帶名字
    assert r.json()["status"] == "new" and r.json()["claimed_by"] is None
    assert _events(client, gid)[-1] == ("revert", "未記錄", None)


def test_take_over(shop):
    engine, client, order = shop
    gid = order()
    assert client.patch(f"/api/orders/{gid}/claim", json={"actor": "小華"}).status_code == 409
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert client.patch(f"/api/orders/{gid}/claim", json={}).status_code == 400
    r = client.patch(f"/api/orders/{gid}/claim", json={"actor": "小華"})
    assert r.status_code == 200 and r.json()["claimed_by"] == "小華"
    assert _events(client, gid)[-1] == ("takeover", "小華", "小明 → 小華")


# ---------------------------------------------------------------------------
# 延後出酒
# ---------------------------------------------------------------------------
def _stamps(engine, gid):
    with engine.connect() as conn:
        return tuple(conn.execute(text(
            "SELECT placed_at, started_at, completed_at, delivered_at FROM order_groups "
            "WHERE id = :g"), {"g": gid}).one())


def test_delayed_new_order_is_not_overdue_and_restarts_from_zero(shop):
    engine, client, order = shop
    gid = order()
    _exec(engine, "UPDATE order_groups SET placed_at = NOW() - interval '30 minutes' "
                  "WHERE id = :g", g=gid)
    assert gid in _overdue_ids(client)                      # 已經等了 30 分，超時
    stamps = _stamps(engine, gid)

    r = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(45), "actor": "服務生"})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["delay"]["serve_at"] and o["delay"]["delayed_by"] == "服務生"
    # 新訂單在預計送酒前 20 分鐘恢復
    resume = datetime.fromisoformat(o["delay"]["resume_at"])
    serve = datetime.fromisoformat(o["delay"]["serve_at"])
    assert serve - resume == timedelta(minutes=20)
    assert gid not in _overdue_ids(client)                  # 延後中，不算超時
    assert _stamps(engine, gid) == stamps                   # 時間戳不動

    # 模擬「已經自動恢復 5 分鐘」：從恢復那一刻重新計時，下單 30 多分鐘前也不算超時
    _exec(engine, "UPDATE order_delays SET resume_at = NOW() - interval '5 minutes', "
                  "serve_at = NOW() + interval '15 minutes', "
                  "delayed_at = NOW() - interval '30 minutes' WHERE group_id = :g", g=gid)
    _exec(engine, "UPDATE order_events SET created_at = NOW() - interval '30 minutes' "
                  "WHERE group_id = :g AND event_type = 'delay'", g=gid)
    after = client.get(f"/api/orders/{gid}").json()
    assert after["delay"] is None                           # 已經不在延後中
    assert gid not in _overdue_ids(client)
    # 恢復滿 20 分鐘還沒開始做 → 超時
    _exec(engine, "UPDATE order_delays SET resume_at = NOW() - interval '21 minutes' "
                  "WHERE group_id = :g", g=gid)
    assert gid in _overdue_ids(client)
    assert _stamps(engine, gid) == stamps

    # 排程補記「自動恢復」，時間是實際恢復的那一刻
    from backend import delays

    with engine.connect() as conn:
        assert delays.close_expired(conn) == [gid]
        conn.commit()
    ev = client.get(f"/api/orders/{gid}/events").json()
    assert [e["event_type"] for e in ev] == ["delay", "resume"]
    assert ev[1]["actor"] == "系統（自動恢復）" and ev[1]["detail"] == "自動恢復"


def test_resume_button_restarts_timer_now(shop):
    engine, client, order = shop
    gid = order()
    _exec(engine, "UPDATE order_groups SET placed_at = NOW() - interval '30 minutes' "
                  "WHERE id = :g", g=gid)
    client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(60), "actor": "服務生"})
    r = client.post(f"/api/orders/{gid}/resume", json={"actor": "服務生"})
    assert r.status_code == 200 and r.json()["delay"] is None
    restart = datetime.fromisoformat(r.json()["andon_restart_at"])
    assert abs((datetime.now(timezone.utc) - restart).total_seconds()) < 60
    assert gid not in _overdue_ids(client)                  # 從現在重新計時
    assert client.post(f"/api/orders/{gid}/resume", json={}).status_code == 409
    assert [e[0] for e in _events(client, gid)] == ["delay", "resume"]
    assert _events(client, gid)[1][2] == "提前結束延後"


def test_starting_a_delayed_order_ends_the_delay(shop):
    engine, client, order = shop
    gid = order()
    client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(40), "actor": "服務生"})
    r = client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert r.json()["delay"] is None and r.json()["claimed_by"] == "小明"
    assert [e[:2] for e in _events(client, gid)] == [
        ("delay", "服務生"), ("resume", "小明"), ("start", "小明")]
    assert _events(client, gid)[1][2] == "開始製作，延後結束"
    # 製作中的逾時從開始製作算，跟延後無關
    assert r.json()["andon_restart_at"] is None


def test_delayed_completed_order(shop):
    engine, client, order = shop
    gid = order()
    for s in ("preparing", "completed"):
        client.patch(f"/api/orders/{gid}/status", json={"status": s, "actor": "小明"})
    _exec(engine, "UPDATE order_groups SET completed_at = NOW() - interval '15 minutes' "
                  "WHERE id = :g", g=gid)
    assert gid in _overdue_ids(client)                      # 待送達 15 分，超時
    stamps = _stamps(engine, gid)
    r = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(5), "actor": "服務生"})
    assert r.status_code == 200, r.text                     # 待送達可以選任何未來時間
    d = r.json()["delay"]
    assert d["serve_at"] == d["resume_at"]                  # 時間到就恢復
    assert gid not in _overdue_ids(client)
    r = client.patch(f"/api/orders/{gid}/status", json={"status": "delivered", "actor": "服務生"})
    assert r.json()["delay"] is None
    assert _events(client, gid)[-2][2] == "已送達，延後結束"
    assert _stamps(engine, gid)[:3] == stamps[:3]           # 前三個時間戳沒被延後改動


@pytest.mark.parametrize("status, minutes, code", [
    ("new", 10, 400),         # 新訂單不到 20 分鐘
    ("new", -5, 400),         # 過去的時間
    ("completed", -1, 400),
    ("preparing", 30, 409),   # 製作中不能延後
    ("new", 60 * 30, 400),    # 超過這個營業日
])
def test_delay_rules(shop, status, minutes, code):
    engine, client, order = shop
    gid = order()
    for s in ("preparing", "completed")[: ("new", "preparing", "completed").index(status)]:
        client.patch(f"/api/orders/{gid}/status", json={"status": s, "actor": "小明"})
    r = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(minutes)})
    assert r.status_code == code
    assert _scalar(engine, "SELECT COUNT(*) FROM order_delays") == 0


def test_delay_twice_replaces_the_first(shop):
    engine, client, order = shop
    gid = order()
    client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(40), "actor": "服務生"})
    r = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(60), "actor": "服務生"})
    assert r.status_code == 200
    assert _scalar(engine, "SELECT COUNT(*) FROM order_delays WHERE ended_at IS NULL") == 1
    assert [e[0] for e in _events(client, gid)] == ["delay", "resume", "delay"]


# ---------------------------------------------------------------------------
# 每日結算的超時訂單數
# ---------------------------------------------------------------------------
def test_settlement_overdue_excludes_delays(fresh_db):
    """21:00 下單、21:05 延後到 22:00 出酒（21:40 恢復）、21:50 開始做：
    扣掉延後後只等了 10 分（不超時）；沒延後的對照組等了 50 分（超時）。"""
    with fresh_db.connect() as conn:
        drink = conn.execute(text("INSERT INTO drinks (name, category) "
                                  "VALUES ('Negroni', 'GIN BASE') RETURNING id")).scalar()
        ids = []
        for _ in range(2):
            gid = conn.execute(text(
                "INSERT INTO order_groups (table_number, status, payment_status, placed_at, "
                "started_at, completed_at, delivered_at) VALUES ('1', 'delivered', 'paid', "
                "'2026-11-20 21:00+08', '2026-11-20 21:50+08', '2026-11-20 21:55+08', "
                "'2026-11-20 21:58+08') RETURNING id")).scalar()
            conn.execute(text("INSERT INTO order_items (group_id, drink_id, status) "
                              "VALUES (:g, :d, 'delivered')"), {"g": gid, "d": drink})
            ids.append(gid)
        conn.execute(text(
            "INSERT INTO order_delays (group_id, stage, delayed_at, serve_at, resume_at) "
            "VALUES (:g, 'new', '2026-11-20 21:05+08', '2026-11-20 22:00+08', "
            "'2026-11-20 21:40+08')"), {"g": ids[0]})
        conn.commit()

    from backend import summary

    with fresh_db.connect() as conn:
        record = summary.settle_day(conn, date(2026, 11, 20))
        conn.commit()
    assert record["overdue_orders"] == 1                    # 只有沒延後的那張
    assert record["max_wait_minutes"] == 58                 # 總等待時間不扣（原始時間戳）


def test_works_before_migration(shop):
    engine, client, order = shop
    gid = order()
    with engine.connect() as conn:
        conn.execute(text("DROP TABLE order_delays"))
        conn.execute(text("DROP TABLE staff_sessions, staff_credentials, staff"))
        conn.execute(text("ALTER TABLE order_groups DROP COLUMN claimed_by"))
        conn.execute(text("ALTER TABLE order_groups DROP COLUMN claimed_at"))
        conn.execute(text("ALTER TABLE order_events DROP COLUMN detail"))
        conn.commit()
    assert client.get("/api/orders").status_code == 200
    r = client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert r.status_code == 200 and r.json()["claimed_by"] is None
    assert client.get("/api/stats").status_code == 200
    assert client.get("/api/staff").json() == {"ready": False, "staff": []}
    r = client.post(f"/api/orders/{order()}/delay", json={"serve_at": _iso(40)})
    assert r.status_code == 503 and "init_db.py" in r.json()["detail"]
    assert client.get(f"/api/orders/{gid}/events").status_code == 200


# ---------------------------------------------------------------------------
# 延後結束時把預計出酒時間寫進備註
# ---------------------------------------------------------------------------
def _hhmm(iso: str) -> str:
    from backend.database import DISPLAY_TZ

    return datetime.fromisoformat(iso).astimezone(DISPLAY_TZ).strftime("%H:%M")


def _note(client, gid):
    return client.get(f"/api/orders/{gid}").json()["items"][0]["special_request"]


@pytest.fixture
def noted(shop):
    """一張有備註「藍衣服外國人」的新訂單。"""
    engine, client, _ = shop
    drink = _scalar(engine, "SELECT id FROM drinks LIMIT 1")
    r = client.post("/api/orders", json={"table_number": "3", "items": [
        {"drink_id": drink, "special_request": "藍衣服外國人"}]})
    return engine, client, r.json()["id"]


def test_start_writes_serve_time_into_note(noted):
    engine, client, gid = noted
    d = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(40)}).json()["delay"]
    assert _note(client, gid) == "藍衣服外國人"              # 延後中：標籤顯示，備註不變
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert _note(client, gid) == f"藍衣服外國人 ({_hhmm(d['serve_at'])}出酒)"
    assert client.get(f"/api/orders/{gid}").json()["edit_count"] == 0   # 系統寫的不算修改


def test_auto_resume_writes_note_once(noted):
    engine, client, gid = noted
    d = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(40)}).json()["delay"]
    tag = f"({_hhmm(d['serve_at'])}出酒)"
    _exec(engine, "UPDATE order_delays SET resume_at = NOW() - interval '1 minute' "
                  "WHERE group_id = :g", g=gid)
    from backend import delays

    with engine.connect() as conn:
        delays.close_expired(conn)
        conn.commit()
    assert _note(client, gid) == f"藍衣服外國人 {tag}"
    # 之後開始製作，不會再寫一次
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert _note(client, gid) == f"藍衣服外國人 {tag}"


def test_resume_button_does_not_write_note(noted):
    engine, client, gid = noted
    client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(40)})
    client.post(f"/api/orders/{gid}/resume", json={"actor": "服務生"})
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert _note(client, gid) == "藍衣服外國人"


def test_delivered_delay_writes_note_without_existing_note(shop):
    engine, client, order = shop
    gid = order()                                           # 沒有備註
    for s in ("preparing", "completed"):
        client.patch(f"/api/orders/{gid}/status", json={"status": s, "actor": "小明"})
    d = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(10)}).json()["delay"]
    client.patch(f"/api/orders/{gid}/status", json={"status": "delivered", "actor": "服務生"})
    assert _note(client, gid) == f"({_hhmm(d['serve_at'])}出酒)"


# ---------------------------------------------------------------------------
# 誤按開始製作／送達後退回：延後接回去
# ---------------------------------------------------------------------------
def test_mistaken_start_then_revert_restores_delay(noted):
    engine, client, gid = noted
    _exec(engine, "UPDATE order_groups SET placed_at = NOW() - interval '30 minutes' "
                  "WHERE id = :g", g=gid)
    d = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(50)}).json()["delay"]
    stamps = _stamps(engine, gid)
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert "出酒)" in _note(client, gid)                    # 誤按：延後結束，寫進備註
    r = client.patch(f"/api/orders/{gid}/revert", json={"actor": "小明"}).json()

    assert r["status"] == "new"
    assert r["delay"]["serve_at"] == d["serve_at"]          # 同一個出酒時間
    assert r["delay"]["resume_at"] == d["resume_at"]        # 一樣在出酒前 20 分鐘恢復
    assert gid not in _overdue_ids(client)                  # 暫停計時，不會超時
    assert _note(client, gid) == "藍衣服外國人"              # 備註裡的出酒時間拿掉（標籤又出現了）
    assert _stamps(engine, gid)[0] == stamps[0]             # 下單時間不變
    assert [e[0] for e in _events(client, gid)] == [
        "delay", "resume", "start", "revert", "delay"]
    assert "退回後接回延後" in _events(client, gid)[-1][2]

    # 之後真的開始製作：備註再寫一次，只寫一次
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    assert _note(client, gid) == f"藍衣服外國人 ({_hhmm(d['serve_at'])}出酒)"


def test_mistaken_delivery_then_revert_restores_delay(shop):
    engine, client, order = shop
    gid = order()
    for s in ("preparing", "completed"):
        client.patch(f"/api/orders/{gid}/status", json={"status": s, "actor": "小明"})
    d = client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(15)}).json()["delay"]
    client.patch(f"/api/orders/{gid}/status", json={"status": "delivered", "actor": "服務生"})
    r = client.patch(f"/api/orders/{gid}/revert", json={"actor": "服務生"}).json()
    assert r["status"] == "completed"
    assert r["delay"]["serve_at"] == d["serve_at"] == r["delay"]["resume_at"]
    assert _note(client, gid) is None                       # 原本沒有備註，拿掉後回到空白


def test_revert_does_not_restore_when_resume_time_passed(noted):
    """出酒時間已經不到 20 分鐘：接回去也不會暫停，照常從退回的那一刻計時。"""
    engine, client, gid = noted
    client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(40)})
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    _exec(engine, "UPDATE order_delays SET serve_at = NOW() + interval '10 minutes' "
                  "WHERE group_id = :g", g=gid)
    r = client.patch(f"/api/orders/{gid}/revert", json={"actor": "小明"}).json()
    assert r["delay"] is None
    assert [e[0] for e in _events(client, gid)][-1] == "revert"
    assert "出酒)" in _note(client, gid)                    # 標籤不會回來，備註保留


def test_revert_after_auto_resume_does_not_restore(noted):
    engine, client, gid = noted
    client.post(f"/api/orders/{gid}/delay", json={"serve_at": _iso(40)})
    _exec(engine, "UPDATE order_delays SET resume_at = NOW() - interval '1 minute' "
                  "WHERE group_id = :g", g=gid)
    client.patch(f"/api/orders/{gid}/status", json={"status": "preparing", "actor": "小明"})
    r = client.patch(f"/api/orders/{gid}/revert", json={"actor": "小明"}).json()
    assert r["delay"] is None                               # 已經自動恢復過，不接回
