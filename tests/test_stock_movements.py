"""庫存異動登錄（非營業使用、進貨、盤點調整）與補貨用量。

釘住的行為：
- 三種類型的庫存數字變化正確，每一筆都寫進庫存異動紀錄（類型、正負、用途、備註）
- 盤點調整記的是「盤點數字 − 原本庫存」的差額
- 原料管理「編輯」直接改庫存：一定要選原因，走同一套規則、寫同樣的紀錄
- 補貨用量只多算非營業使用（進貨、盤點調整不算），並依用途歸到營業夜：
  營業後社員用酒 → 最近一次已經過去的營業夜；社課／其他 → 下一個營業夜
"""

import pytest
from sqlalchemy import text


def _client():
    from fastapi.testclient import TestClient

    from backend.main import app

    return TestClient(app)


def _scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def _stock(engine, ing):
    return _scalar(engine, "SELECT current_stock FROM ingredients WHERE id = :i", i=ing)


def _moves(engine, ing):
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(
            "SELECT kind, quantity, purpose, note FROM stock_movements "
            "WHERE ingredient_id = :i ORDER BY id"), {"i": ing})]


@pytest.fixture
def ings(fresh_db):
    with fresh_db.connect() as conn:
        ids = {}
        for name, stock, unlimited, bottle in [("琴酒", 1000, False, 700),
                                               ("檸檬汁", 500, False, None),
                                               ("冰塊", 0, True, None)]:
            ids[name] = conn.execute(text(
                "INSERT INTO ingredients (name, unit, current_stock, is_unlimited, bottle_ml) "
                "VALUES (:n, 'ml', :s, :u, :b) RETURNING id"),
                {"n": name, "s": stock, "u": unlimited, "b": bottle}).scalar()
        conn.commit()
    return fresh_db, ids


def _post(client, **body):
    return client.post("/api/stock-movements", json=body)


def _sale_night(engine, ing, day, qty=100):
    """在 day 那晚 21:00 塞一筆營業扣除，讓那天成為一個營業夜。"""
    with engine.connect() as conn:
        conn.execute(text(
            "INSERT INTO stock_movements (ingredient_id, ingredient_name, unit, quantity, kind, "
            "created_at) VALUES (:i, '琴酒', 'ml', :q, 'sale_deduct', CAST(:t AS timestamptz))"),
            {"i": ing, "q": -qty, "t": f"{day} 21:00+08"})
        conn.commit()


# ---------------------------------------------------------------------------
# 三種類型
# ---------------------------------------------------------------------------
def test_non_sale_use(ings):
    engine, ids = ings
    client = _client()
    gin = ids["琴酒"]
    # 用途必選、不預設
    r = _post(client, ingredient_id=gin, kind="non_sale_use", amount=45)
    assert r.status_code == 400 and "用途" in r.json()["detail"]
    # 還沒有任何營業夜：營業後社員用酒擋下，請改選其他用途
    r = _post(client, ingredient_id=gin, kind="non_sale_use", amount=45, purpose="after_service")
    assert r.status_code == 400 and "社課／其他時段使用" in r.json()["detail"]
    assert _stock(engine, gin) == 1000 and _moves(engine, gin) == []

    r = _post(client, ingredient_id=gin, kind="non_sale_use", amount=45, purpose="other",
              note="社課示範")
    assert r.status_code == 201, r.text
    assert (r.json()["before"], r.json()["after"], r.json()["delta"]) == (1000, 955, -45)
    assert _stock(engine, gin) == 955
    assert _moves(engine, gin) == [("non_sale_use", -45, "other", "社課示範")]

    # 有營業夜之後，營業後社員用酒就可以登
    _sale_night(engine, gin, "2026-11-20")
    r = _post(client, ingredient_id=gin, kind="non_sale_use", amount=30, purpose="after_service")
    assert r.status_code == 201
    # 用量超過庫存：擋下，請先盤點
    r = _post(client, ingredient_id=gin, kind="non_sale_use", amount=5000, purpose="other")
    assert r.status_code == 409 and "盤點調整" in r.json()["detail"]
    assert _stock(engine, gin) == 925


def test_purchase(ings):
    engine, ids = ings
    client = _client()
    gin, lemon = ids["琴酒"], ids["檸檬汁"]
    assert _post(client, ingredient_id=gin, kind="purchase", amount=500).json()["after"] == 1500
    r = _post(client, ingredient_id=gin, kind="purchase", amount=2, unit="bottle")
    assert r.json()["delta"] == 1400 and _stock(engine, gin) == 2900   # 2 瓶 × 700 ml
    # 沒填每瓶容量就不能用「瓶」
    r = _post(client, ingredient_id=lemon, kind="purchase", amount=1, unit="bottle")
    assert r.status_code == 400 and "每瓶容量" in r.json()["detail"]
    assert _post(client, ingredient_id=gin, kind="purchase", amount=0).status_code == 400
    assert _moves(engine, gin) == [("purchase", 500, None, None), ("purchase", 1400, None, None)]


def test_stock_adjust_records_difference(ings):
    engine, ids = ings
    client = _client()
    gin = ids["琴酒"]
    r = _post(client, ingredient_id=gin, kind="stock_adjust", amount=873.5)   # 盤點少了
    assert (r.json()["delta"], _stock(engine, gin)) == (-126.5, 873.5)
    r = _post(client, ingredient_id=gin, kind="stock_adjust", amount=1000)    # 盤點多了
    assert (r.json()["delta"], _stock(engine, gin)) == (126.5, 1000)
    r = _post(client, ingredient_id=gin, kind="stock_adjust", amount=1000)    # 沒差也記一筆
    assert r.json()["delta"] == 0
    assert [m[:2] for m in _moves(engine, gin)] == [
        ("stock_adjust", -126.5), ("stock_adjust", 126.5), ("stock_adjust", 0)]
    assert _post(client, ingredient_id=gin, kind="stock_adjust", amount=-1).status_code == 400


def test_rejects_missing_kind_and_unlimited(ings):
    engine, ids = ings
    client = _client()
    assert _post(client, ingredient_id=ids["琴酒"], amount=10).status_code == 400
    r = _post(client, ingredient_id=ids["冰塊"], kind="purchase", amount=10)
    assert r.status_code == 400 and "無限制供應" in r.json()["detail"]
    assert _post(client, ingredient_id=99999, kind="purchase", amount=10).status_code == 404


def test_recent_list(ings):
    engine, ids = ings
    client = _client()
    _post(client, ingredient_id=ids["琴酒"], kind="non_sale_use", amount=20, purpose="other")
    _post(client, ingredient_id=ids["檸檬汁"], kind="purchase", amount=300)
    rows = client.get("/api/stock-movements").json()
    assert [(r["ingredient_name"], r["kind_label"], r["purpose_label"]) for r in rows] == [
        ("檸檬汁", "進貨", None), ("琴酒", "非營業使用", "社課／其他時段使用")]


# ---------------------------------------------------------------------------
# 原料管理「編輯」直接改庫存：同一套規則
# ---------------------------------------------------------------------------
def test_edit_stock_requires_reason_and_uses_same_rules(ings):
    engine, ids = ings
    client = _client()
    gin = ids["琴酒"]
    url = f"/api/ingredients/{gin}"
    r = client.patch(url, json={"current_stock": 900})
    assert r.status_code == 400 and "原因" in r.json()["detail"]
    assert _stock(engine, gin) == 1000
    # 原因和數字的方向對不上
    assert client.patch(url, json={"current_stock": 900, "stock_reason": "purchase"}
                        ).status_code == 400
    assert client.patch(url, json={"current_stock": 1100, "stock_reason": "non_sale_use",
                                   "stock_purpose": "other"}).status_code == 400
    # 非營業使用一樣要選用途
    assert client.patch(url, json={"current_stock": 900, "stock_reason": "non_sale_use"}
                        ).status_code == 400

    assert client.patch(url, json={"current_stock": 900, "stock_reason": "non_sale_use",
                                   "stock_purpose": "other"}).status_code == 200
    assert client.patch(url, json={"current_stock": 1600, "stock_reason": "purchase"}
                        ).status_code == 200
    assert client.patch(url, json={"current_stock": 1550.5, "stock_reason": "stock_adjust",
                                   "stock_note": "月底盤點"}).status_code == 200
    assert _stock(engine, gin) == 1550.5
    assert _moves(engine, gin) == [("non_sale_use", -100, "other", None),
                                   ("purchase", 700, None, None),
                                   ("stock_adjust", -49.5, None, "月底盤點")]
    # 沒改到庫存數字：不用選原因，也不記
    r = client.patch(url, json={"name": "琴酒", "current_stock": 1550.5, "reorder_point": 300})
    assert r.status_code == 200 and len(_moves(engine, gin)) == 3
    # 原因不合規則時，同一次送的其他欄位也不會存
    client.patch(url, json={"current_stock": 10, "reorder_point": 999})
    assert _scalar(engine, "SELECT reorder_point FROM ingredients WHERE id = :i", i=gin) == 300


# ---------------------------------------------------------------------------
# 補貨用量
# ---------------------------------------------------------------------------
def _insert(engine, ing, kind, qty, ts, purpose=None):
    with engine.connect() as conn:
        conn.execute(text(
            "INSERT INTO stock_movements (ingredient_id, ingredient_name, unit, quantity, kind, "
            "purpose, created_at) VALUES (:i, '琴酒', 'ml', :q, :k, :p, CAST(:t AS timestamptz))"),
            {"i": ing, "q": qty, "k": kind, "p": purpose, "t": ts})
        conn.commit()


def test_only_non_sale_use_counts_and_attribution(ings):
    """營業夜：11/06、11/13、11/20（週五），每晚營業扣除 100。

    - 11/16（週一）補登「營業後社員用酒」30 → 算進 11/13
    - 11/14 01:30（週六凌晨，還算 11/13 那晚）「營業後社員用酒」10 → 11/13
    - 11/18（週三）社課 20 → 算進下一晚 11/20
    - 11/21 下午社課 15 → 還沒有下一晚，先不算
    - 進貨、盤點調整都不算
    """
    engine, ids = ings
    gin = ids["琴酒"]
    for day in ("2026-11-06", "2026-11-13", "2026-11-20"):
        _sale_night(engine, gin, day)
    _insert(engine, gin, "non_sale_use", -30, "2026-11-16 20:00+08", "after_service")
    _insert(engine, gin, "non_sale_use", -10, "2026-11-14 01:30+08", "after_service")
    _insert(engine, gin, "non_sale_use", -20, "2026-11-18 19:00+08", "other")
    _insert(engine, gin, "non_sale_use", -15, "2026-11-21 15:00+08", "other")
    _insert(engine, gin, "purchase", 1400, "2026-11-13 23:00+08")
    _insert(engine, gin, "stock_adjust", -50, "2026-11-20 23:30+08")

    from backend import reorder

    with engine.connect() as conn:
        assert len(reorder.logged_nights(conn, 12)) == 3      # 社課、補登的日子不算一晚
        assert reorder.nightly_usage(conn, 12)[gin] == [100, 140, 120]

    # 下一個營業夜出現後，11/21 的社課算進那一晚
    _sale_night(engine, gin, "2026-11-27")
    with engine.connect() as conn:
        assert reorder.nightly_usage(conn, 12)[gin] == [100, 140, 120, 115]


def test_reorder_page_defaults(ings):
    data = _client().get("/api/reorder").json()
    assert (data["window"], data["nights_per_year"], data["min_nights"]) == (12, 16, 6)
    assert data["usage_kinds"] == ["營業扣除", "取消加回", "非營業使用"]
    assert _client().get("/api/reorder?window=4&min_nights=5").status_code == 400


def test_before_migration(ings):
    engine, ids = ings
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE stock_movements DROP COLUMN purpose"))
        conn.commit()
    client = _client()
    r = _post(client, ingredient_id=ids["琴酒"], kind="purchase", amount=10)
    assert r.status_code == 503 and "init_db.py" in r.json()["detail"]
    assert client.get("/api/stock-movements").json() == []
    assert client.get("/api/reorder").status_code == 200
