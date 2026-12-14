"""補貨計算：公式驗算（不需要資料庫）＋ 從庫存異動紀錄撈每晚用量。"""

import math

import pytest
from sqlalchemy import text

from backend.reorder import Params, compute  # 純計算，不需要資料庫


# ---------------------------------------------------------------------------
# 純計算
# ---------------------------------------------------------------------------
NIGHTS = [100, 120, 80, 100, 110, 90, 100, 100]  # 平均 100；偏差平方和 1000
SIGMA = math.sqrt(1000 / 7)                       # 樣本標準差（n−1）

FULL = Params(bottle_ml=700, bottle_price=700, order_cost=50,
              holding_rate=20, lead_time=1, service_level=95)


def test_safety_stock_reorder_point_and_eoq():
    r = compute(NIGHTS, current_stock=500, params=FULL, nights_per_year=30)
    assert r["status"] == "正常"
    assert r["avg_per_night"] == pytest.approx(100)
    assert r["std_per_night"] == pytest.approx(SIGMA)
    assert r["safety_stock"] == pytest.approx(1.65 * SIGMA * 1)          # ≈ 19.72
    assert r["reorder_point"] == pytest.approx(100 * 1 + 1.65 * SIGMA)   # ≈ 119.72
    assert r["annual_demand"] == pytest.approx(3000)
    # D_瓶 = 3000/700，H = 700 × 20% = 140，EOQ = √(2 × D_瓶 × 50 ÷ 140) ≈ 1.75 → 2 瓶
    eoq = math.sqrt(2 * (3000 / 700) * 50 / 140)
    assert r["eoq_bottles"] == pytest.approx(eoq)
    assert r["suggested_bottles"] == 2
    assert r["should_reorder"] is False


def test_lead_time_and_service_level_change_safety_stock():
    p = Params(**{**FULL.__dict__, "lead_time": 4, "service_level": 99})
    r = compute(NIGHTS, current_stock=0, params=p)
    assert r["safety_stock"] == pytest.approx(2.33 * SIGMA * 2)          # √4 = 2
    assert r["reorder_point"] == pytest.approx(100 * 4 + 2.33 * SIGMA * 2)
    p90 = Params(**{**FULL.__dict__, "service_level": 90})
    assert compute(NIGHTS, 0, p90)["safety_stock"] == pytest.approx(1.28 * SIGMA)


def test_defaults_when_optional_params_blank():
    """持有成本率、前置時間、服務水準空白時用 20%、1 晚、95%；一年營業夜數預設 16。"""
    p = Params(bottle_ml=700, bottle_price=700, order_cost=50)
    r = compute(NIGHTS, 0, p)
    assert r["safety_stock"] == pytest.approx(1.65 * SIGMA)
    assert r["annual_demand"] == pytest.approx(100 * 16)
    assert r["eoq_bottles"] == pytest.approx(math.sqrt(2 * (1600 / 700) * 50 / 140))


def test_exact_integer_eoq_is_not_rounded_up_again():
    """EOQ 剛好是 3 時建議 3 瓶，不能因浮點誤差進位成 4。"""
    # 每晚 105 ml、一年 30 晚 → 3150 ml = 4.5 瓶；S = 100，H = 500 × 20% = 100
    # EOQ = √(2 × 4.5 × 100 ÷ 100) = 3
    p = Params(bottle_ml=700, bottle_price=500, order_cost=100, holding_rate=20)
    r = compute([105] * 8, current_stock=105, params=p, nights_per_year=30)
    assert r["std_per_night"] == 0 and r["safety_stock"] == 0
    assert r["reorder_point"] == pytest.approx(105)
    assert r["should_reorder"] is True          # 庫存剛好等於補貨點也要補
    assert r["eoq_bottles"] == pytest.approx(3)
    assert r["suggested_bottles"] == 3


def test_small_eoq_rounds_up_and_at_least_one_bottle():
    p = Params(bottle_ml=700, bottle_price=1000, order_cost=10, holding_rate=20)
    r = compute([5] * 8, 1000, p)               # EOQ ≈ 0.29
    assert 0 < r["eoq_bottles"] < 1
    assert r["suggested_bottles"] == 1
    r0 = compute([0] * 8, 1000, p)              # 完全沒用到：EOQ = 0，仍至少 1 瓶
    assert r0["eoq_bottles"] == 0 and r0["suggested_bottles"] == 1


def test_not_enough_nights():
    r = compute(NIGHTS[:5], 500, FULL)                     # 預設門檻 6 晚
    assert r["status"] == "資料不足"
    assert r["nights"] == 5
    for key in ("safety_stock", "reorder_point", "suggested_bottles", "should_reorder"):
        assert r[key] is None
    assert compute(NIGHTS[:6], 500, FULL)["status"] == "正常"
    # 門檻可以調：調成 8 晚，7 晚就不夠
    assert compute(NIGHTS[:7], 500, FULL, min_nights=8)["status"] == "資料不足"


@pytest.mark.parametrize("missing, label", [
    ("bottle_price", "每瓶單價"), ("order_cost", "每次訂購成本"), ("bottle_ml", "每瓶容量"),
])
def test_missing_params_still_gives_safety_stock_and_reorder_point(missing, label):
    p = Params(**{**FULL.__dict__, missing: None})
    r = compute(NIGHTS, 100, p)
    assert r["status"] == "缺少參數"
    assert label in r["missing"]
    assert r["safety_stock"] == pytest.approx(1.65 * SIGMA)
    assert r["reorder_point"] == pytest.approx(100 + 1.65 * SIGMA)
    assert r["should_reorder"] is True
    assert r["eoq_bottles"] is None and r["suggested_bottles"] is None


# ---------------------------------------------------------------------------
# 從庫存異動紀錄撈每晚用量
# ---------------------------------------------------------------------------
def _client():
    from fastapi.testclient import TestClient

    from backend.main import app

    return TestClient(app)


def _ingredient(conn, name, stock=1000, **params):
    cols = ["name", "unit", "current_stock", *params]
    return conn.execute(
        text(f"INSERT INTO ingredients ({', '.join(cols)}) "
             f"VALUES ({', '.join(':' + c for c in cols)}) RETURNING id"),
        {"name": name, "unit": "ml", "current_stock": stock, **params},
    ).scalar()


def _move(conn, ing_id, name, qty, kind, ts):
    conn.execute(
        text("INSERT INTO stock_movements (ingredient_id, ingredient_name, unit, quantity, "
             "kind, created_at) VALUES (:i, :n, 'ml', :q, :k, CAST(:ts AS timestamptz))"),
        {"i": ing_id, "n": name, "q": qty, "k": kind, "ts": ts},
    )


@pytest.fixture
def ledger(fresh_db):
    """9 個營業夜（11/01～11/09）的紀錄：

    琴酒：每晚扣 100，其中 11/03 另有一筆取消加回 +20（淨 80）；11/06 那晚沒用到（0）；
          11/09 凌晨 01:30 的扣除算 11/08 那晚
    Bombay：11/05 才第一次用，只累積 5 晚
    另有一筆進貨（purchase）不算用量、一筆今晚的扣除不算（這晚還沒結束）
    """
    with fresh_db.connect() as conn:
        gin = _ingredient(conn, "琴酒", stock=150, bottle_ml=700, bottle_price=700,
                          order_cost=50)
        bombay = _ingredient(conn, "Bombay", stock=700)
        for day in range(1, 10):
            if day == 6:
                _move(conn, bombay, "Bombay", -30, "sale_deduct", f"2026-11-0{day} 21:00+08")
                continue
            _move(conn, gin, "琴酒", -100, "sale_deduct", f"2026-11-0{day} 21:00+08")
            if day >= 5:
                _move(conn, bombay, "Bombay", -30, "sale_deduct", f"2026-11-0{day} 21:00+08")
        _move(conn, gin, "琴酒", 20, "cancel_return", "2026-11-03 21:30+08")
        _move(conn, gin, "琴酒", -50, "sale_deduct", "2026-11-09 01:30+08")   # 算 11/08
        _move(conn, gin, "琴酒", 5000, "purchase", "2026-11-04 15:00+08")     # 不是用量
        conn.execute(text("INSERT INTO stock_movements (ingredient_id, ingredient_name, unit, "
                          "quantity, kind) VALUES (:i, '琴酒', 'ml', -999, 'sale_deduct')"),
                     {"i": gin})                                              # 今晚：不算
        conn.commit()
    return fresh_db, gin, bombay


def test_nightly_usage_from_ledger(ledger):
    engine, gin, bombay = ledger
    from backend import reorder

    with engine.connect() as conn:
        usage = reorder.nightly_usage(conn, window=12)
        assert len(reorder.logged_nights(conn, 12)) == 9
        assert reorder.nightly_usage(conn, window=8)[gin] == usage[gin][-8:]
    assert usage[gin] == [100, 100, 80, 100, 100, 0, 100, 150, 100]
    assert usage[bombay] == [30, 30, 30, 30, 30]   # 從第一次用到的那晚才開始算


def test_reorder_api(ledger):
    engine, gin, bombay = ledger
    data = _client().get("/api/reorder?window=12&nights_per_year=30").json()
    assert data["ready"] is True and data["logged_nights"] == 9
    assert data["usage_kinds"] == ["營業扣除", "取消加回", "非營業使用"]
    rows = {r["name"]: r for r in data["rows"]}

    g = rows["琴酒"]
    nights = [100, 100, 80, 100, 100, 0, 100, 150, 100]
    mean = sum(nights) / 9
    sigma = math.sqrt(sum((n - mean) ** 2 for n in nights) / 8)
    assert g["status"] == "正常" and g["nights"] == 9
    assert g["avg_per_night"] == pytest.approx(mean)
    assert g["reorder_point"] == pytest.approx(mean + 1.65 * sigma)
    assert g["should_reorder"] is True             # 庫存 150 ≤ 補貨點 ≈ 207
    assert g["current_bottles"] == pytest.approx(150 / 700)
    assert g["suggested_bottles"] == max(1, math.ceil(
        math.sqrt(2 * (mean * 30 / 700) * 50 / 140)))

    b = rows["Bombay"]
    assert b["status"] == "資料不足" and b["nights"] == 5 and b["min_nights"] == 6

    # 門檻不能大於看的晚數；調成 5 晚，Bombay 的 5 晚就夠了
    assert _client().get("/api/reorder?window=5").status_code == 400
    rows5 = {r["name"]: r for r in _client().get(
        "/api/reorder?window=12&min_nights=5").json()["rows"]}
    assert rows5["Bombay"]["status"] == "缺少參數"          # 資料夠了，只是沒填單價


def test_reorder_params_edit_and_validation(ledger):
    engine, gin, _ = ledger
    client = _client()
    r = client.patch(f"/api/ingredients/{gin}", json={
        "holding_rate": 25, "lead_time_nights": 2, "service_level": 99})
    assert r.status_code == 200
    assert (r.json()["holding_rate"], r.json()["lead_time_nights"],
            r.json()["service_level"]) == (25, 2, 99)
    for bad in ({"service_level": 97}, {"bottle_ml": 0}, {"holding_rate": 0},
                {"lead_time_nights": 0}, {"order_cost": -1}):
        assert client.patch(f"/api/ingredients/{gin}", json=bad).status_code == 400
    r = client.patch(f"/api/ingredients/{gin}", json={"service_level": None})
    assert r.status_code == 200 and r.json()["service_level"] is None


def test_reorder_before_migration(ledger):
    engine, gin, _ = ledger
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE ingredients DROP COLUMN service_level"))
        conn.commit()
    client = _client()
    assert client.get("/api/reorder").json()["ready"] is False
    assert client.patch(f"/api/ingredients/{gin}",
                        json={"bottle_ml": 700}).status_code == 503
    assert client.patch(f"/api/ingredients/{gin}",
                        json={"reorder_point": 10}).status_code == 200   # 其他欄位照常
