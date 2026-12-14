"""庫存警示只看補貨建議自動算出的補貨點。

釘住的行為：
- 目前庫存 ≤ 自動補貨點才警示；只警示，訂單照常成立
- 庫存不夠做這杯酒譜時訂單被拒收（維持原本規則）
- 資料不足（算不出補貨點）的原料不警示，另外回報有幾個
- 無限制供應的原料不警示、不擋單
- 資料庫裡留著的手動補貨點（reorder_point）完全不影響
"""

import pytest
from sqlalchemy import text

MANUAL_HUGE = 99999  # 故意把手動補貨點設得很大，證明它已經不被使用


def _client():
    from fastapi.testclient import TestClient

    from backend.main import app

    return TestClient(app)


def _scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


@pytest.fixture
def bar(fresh_db):
    """琴酒：6 個營業夜、每晚用 100 ml → 自動補貨點 = 100（σ = 0、前置 1 晚）。
    檸檬汁：只有 3 晚 → 資料不足。冰塊：無限制供應。
    Gin Fizz = 琴酒 45 + 檸檬汁 20 + 冰塊 50。所有原料的手動補貨點都是 99999。"""
    ids = {}
    with fresh_db.connect() as conn:
        for name, stock, unlimited in [("琴酒", 120, False), ("檸檬汁", 100, False),
                                       ("冰塊", 0, True)]:
            ids[name] = conn.execute(text(
                "INSERT INTO ingredients (name, unit, current_stock, reorder_point, is_unlimited) "
                "VALUES (:n, 'ml', :s, :r, :u) RETURNING id"),
                {"n": name, "s": stock, "r": MANUAL_HUGE, "u": unlimited}).scalar()
        for day in range(1, 7):
            conn.execute(text(
                "INSERT INTO stock_movements (ingredient_id, ingredient_name, unit, quantity, "
                "kind, created_at) VALUES (:i, '琴酒', 'ml', -100, 'sale_deduct', "
                "CAST(:t AS timestamptz))"), {"i": ids["琴酒"], "t": f"2026-11-0{day} 21:00+08"})
            if day >= 4:
                conn.execute(text(
                    "INSERT INTO stock_movements (ingredient_id, ingredient_name, unit, "
                    "quantity, kind, created_at) VALUES (:i, '檸檬汁', 'ml', -20, 'sale_deduct', "
                    "CAST(:t AS timestamptz))"),
                    {"i": ids["檸檬汁"], "t": f"2026-11-0{day} 21:00+08"})
        ids["Gin Fizz"] = conn.execute(text(
            "INSERT INTO drinks (name, category, price) VALUES ('Gin Fizz', 'GIN BASE', 180) "
            "RETURNING id")).scalar()
        for ing, qty in [("琴酒", 45), ("檸檬汁", 20), ("冰塊", 50)]:
            conn.execute(text("INSERT INTO recipes (drink_id, ingredient_id, quantity_needed) "
                              "VALUES (:d, :i, :q)"),
                         {"d": ids["Gin Fizz"], "i": ids[ing], "q": qty})
        conn.commit()
    return fresh_db, ids


def _alerts(client):
    return client.get("/api/ingredients/alerts").json()


def _order(client, ids):
    return client.post("/api/orders", json={"table_number": "1",
                                            "items": [{"drink_id": ids["Gin Fizz"]}]})


def test_below_auto_reorder_point_warns_but_order_goes_through(bar):
    engine, ids = bar
    client = _client()
    data = _alerts(client)
    assert data["alerts"] == []          # 琴酒 120 > 自動補貨點 100；手動的 99999 不算數

    r = _order(client, ids)              # 琴酒 120 → 75，低於補貨點
    assert r.status_code == 201, r.text
    data = _alerts(client)
    assert [(a["name"], a["current_stock"], a["reorder_point"]) for a in data["alerts"]] == [
        ("琴酒", 75, pytest.approx(100))]

    r = _order(client, ids)              # 已經在警示中，照樣可以下單
    assert r.status_code == 201
    assert _scalar(engine, "SELECT current_stock FROM ingredients WHERE id = :i",
                   i=ids["琴酒"]) == 30


def test_not_enough_for_recipe_is_rejected(bar):
    engine, ids = bar
    client = _client()
    with engine.connect() as conn:
        conn.execute(text("UPDATE ingredients SET current_stock = 40 WHERE id = :i"),
                     {"i": ids["琴酒"]})
        conn.commit()
    r = _order(client, ids)              # 要 45，只剩 40
    assert r.status_code == 409 and "琴酒" in r.json()["detail"]
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 0
    assert _scalar(engine, "SELECT current_stock FROM ingredients WHERE id = :i",
                   i=ids["琴酒"]) == 40


def test_not_enough_data_does_not_warn(bar):
    engine, ids = bar
    data = _alerts(_client())
    names = [a["name"] for a in data["alerts"]]
    assert "檸檬汁" not in names          # 只有 3 晚，算不出補貨點；手動 99999 也不算
    assert data["no_data"] == 1           # 下方那一行字要說的「幾個原料資料不足」

    from backend import inventory

    with engine.connect() as conn:
        assert inventory.low_stock(conn) == []


def test_unlimited_is_not_affected(bar):
    engine, ids = bar
    client = _client()
    r = _order(client, ids)              # 冰塊庫存 0、手動補貨點 99999，照樣成立
    assert r.status_code == 201
    names = [a["name"] for a in _alerts(client)["alerts"]]
    assert "冰塊" not in names
    assert _scalar(engine, "SELECT current_stock FROM ingredients WHERE id = :i",
                   i=ids["冰塊"]) == 0   # 不扣庫存


def test_manual_reorder_point_no_longer_accepted(bar):
    engine, ids = bar
    client = _client()
    r = client.post("/api/ingredients", json={"name": "Bombay", "unit": "ml",
                                              "current_stock": 700, "reorder_point": 500})
    assert r.status_code == 201
    assert r.json()["reorder_point"] == 0     # 欄位還在（不刪），但不再寫入
    # 只帶手動補貨點：沒有可以更新的欄位
    r = client.patch(f"/api/ingredients/{ids['琴酒']}", json={"reorder_point": 10})
    assert r.status_code == 400
    assert _scalar(engine, "SELECT reorder_point FROM ingredients WHERE id = :i",
                   i=ids["琴酒"]) == MANUAL_HUGE   # 既有資料不動
