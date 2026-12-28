"""今日營業額：定義、和每日結算一致、沒跑 migration 時照常結算。"""

from datetime import date

from sqlalchemy import text


def _client():
    from router_client import router_client
    return router_client()


def _menu(engine):
    with engine.connect() as conn:
        ids = {
            name: conn.execute(
                text("INSERT INTO drinks (name, category, price) "
                     "VALUES (:n, 'GIN BASE', :p) RETURNING id"),
                {"n": name, "p": price},
            ).scalar()
            for name, price in [("Gin Tonic", 150), ("Negroni", 200), ("試做", None)]
        }
        conn.commit()
    return ids


def _order(client, *drink_ids):
    r = client.post("/api/orders", json={
        "table_number": "1", "items": [{"drink_id": d} for d in drink_ids]})
    assert r.status_code == 201, r.text
    return r.json()


def test_today_revenue_definition_and_matches_settlement(fresh_db):
    ids = _menu(fresh_db)
    client = _client()

    _order(client, ids["Gin Tonic"], ids["Negroni"])                  # +350
    cancelled = _order(client, ids["Negroni"])                        # 整張取消：不算
    client.patch(f"/api/orders/{cancelled['id']}/status", json={"status": "cancelled"})
    partly = _order(client, ids["Gin Tonic"], ids["Negroni"])         # 取消其中一杯：+150
    client.patch(f"/api/orders/{partly['id']}/items/{partly['items'][1]['id']}/status",
                 json={"status": "cancelled"})
    edited = _order(client, ids["Gin Tonic"])                         # 150 改成 200：補收 50
    r = client.patch(f"/api/orders/{edited['id']}",
                     json={"items": [{"drink_id": ids["Negroni"]}]})
    assert r.status_code == 200
    _order(client, ids["試做"])                                       # 沒定價：另外回報
    unpaid = _order(client, ids["Negroni"])                           # 未付款：不算
    yesterday = _order(client, ids["Negroni"])                        # 前一個營業日：不算
    with fresh_db.connect() as conn:
        conn.execute(text("UPDATE order_groups SET payment_status = 'unpaid' WHERE id = :i"),
                     {"i": unpaid["id"]})
        conn.execute(text("UPDATE order_groups SET placed_at = placed_at - interval '1 day' "
                          "WHERE id = :i"), {"i": yesterday["id"]})
        conn.commit()

    stats = client.get("/api/stats").json()
    assert stats["revenue"] == 350 + 150 + 200
    assert stats["unpriced_cups"] == 1

    from backend import summary

    result = summary.settle_today()
    assert result["revenue"] == stats["revenue"]
    with fresh_db.connect() as conn:
        stored = conn.execute(text("SELECT revenue FROM daily_summary")).scalar()
    assert stored == stats["revenue"]
    day = client.get("/api/history").json()["days"][0]
    assert day["revenue"] == stats["revenue"]


def test_after_midnight_paid_order_counts_for_the_night(fresh_db):
    ids = _menu(fresh_db)
    with fresh_db.connect() as conn:
        for ts, drink in [("2026-11-20 21:00+08", "Gin Tonic"),
                          ("2026-11-21 01:30+08", "Negroni"),   # 收尾的單，同一晚
                          ("2026-11-21 06:00+08", "Negroni")]:  # 下一個營業日
            gid = conn.execute(
                text("INSERT INTO order_groups (table_number, status, payment_status, placed_at) "
                     "VALUES ('1', 'delivered', 'paid', CAST(:ts AS timestamptz)) RETURNING id"),
                {"ts": ts}).scalar()
            conn.execute(
                text("INSERT INTO order_items (group_id, drink_id, quantity, status, unit_price) "
                     "SELECT :g, id, 1, 'delivered', price FROM drinks WHERE name = :n"),
                {"g": gid, "n": drink})
        conn.commit()

    from backend import summary
    from backend.revenue import day_revenue

    with fresh_db.connect() as conn:
        assert day_revenue(conn, date(2026, 11, 20)) == {"revenue": 350, "unpriced_cups": 0}
        record = summary.settle_day(conn, date(2026, 11, 20))
        conn.commit()
    assert record["revenue"] == 350


def test_settlement_works_before_revenue_migration(fresh_db):
    ids = _menu(fresh_db)
    client = _client()
    _order(client, ids["Gin Tonic"])
    with fresh_db.connect() as conn:
        conn.execute(text("ALTER TABLE daily_summary DROP COLUMN revenue"))
        conn.commit()

    from backend import summary

    result = summary.settle_today()
    assert result["total_orders"] == 1 and result["revenue"] is None
    days = client.get("/api/history").json()["days"]
    assert days[0]["revenue"] is None
    assert client.get("/api/stats").json()["revenue"] == 150  # KPI 不依賴這個欄位
