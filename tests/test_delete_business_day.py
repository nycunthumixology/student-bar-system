"""後台「刪除營業日」。

釘住的行為：
- 選「加回庫存」：庫存回到那天下單前的數字，那天的庫存異動紀錄、換酒紀錄、
  訂單、結算紀錄都沒有殘留；其他天完全不受影響
- 選「只刪紀錄」：庫存數字不變，紀錄一樣刪光
- 換過酒的單加回的是換上的牌子
- 還有未完成的訂單、或是目前正在營業的營業日：拒絕，什麼都不刪
- 輸入的日期不對、沒選選項：拒絕，什麼都不刪
- 刪除後補貨計算的用量不再包含那一天
- 每次刪除留下一筆紀錄
"""

from datetime import date

import pytest
from sqlalchemy import text

DAY = "2026-11-20"


def _client():
    from router_client import router_client
    return router_client()


def _scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def _stocks(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT name, current_stock FROM ingredients")).all())


@pytest.fixture
def bar(fresh_db):
    """琴酒類群組（琴酒、Bombay）、檸檬汁；Gin Fizz = 琴酒 45 + 檸檬汁 20，售價 180。"""
    ids = {}
    with fresh_db.connect() as conn:
        gid = conn.execute(
            text("INSERT INTO substitute_groups (name) VALUES ('琴酒類') RETURNING id")
        ).scalar()
        for name, stock, grouped in [("琴酒", 1000, True), ("Bombay", 700, True),
                                     ("檸檬汁", 500, False)]:
            ids[name] = conn.execute(
                text("INSERT INTO ingredients (name, unit, current_stock, substitute_group_id) "
                     "VALUES (:n, 'ml', :s, :g) RETURNING id"),
                {"n": name, "s": stock, "g": gid if grouped else None},
            ).scalar()
        ids["Gin Fizz"] = conn.execute(
            text("INSERT INTO drinks (name, category, price) "
                 "VALUES ('Gin Fizz', 'GIN BASE', 180) RETURNING id")
        ).scalar()
        for ing, qty in [("琴酒", 45), ("檸檬汁", 20)]:
            conn.execute(
                text("INSERT INTO recipes (drink_id, ingredient_id, quantity_needed) "
                     "VALUES (:d, :i, :q)"),
                {"d": ids["Gin Fizz"], "i": ids[ing], "q": qty},
            )
        conn.commit()
    return fresh_db, ids


def _fizz(ids, bombay=False):
    return {"drink_id": ids["Gin Fizz"], "substitutions": [
        {"from_ingredient_id": ids["琴酒"], "to_ingredient_id": ids["Bombay"]}] if bombay else []}


def _night(engine, client, ids, when, items_list, finish=True):
    """透過 API 下單（庫存與紀錄都是真的），再把訂單和它們的庫存異動搬到 when 那一晚。"""
    gids = []
    for items in items_list:
        r = client.post("/api/orders", json={"table_number": "1", "items": items})
        assert r.status_code == 201, r.text
        gids.append(r.json()["id"])
    with engine.connect() as conn:
        conn.execute(text("UPDATE order_groups SET placed_at = CAST(:t AS timestamptz) "
                          "WHERE id = ANY(:g)"), {"t": when, "g": gids})
        conn.execute(text("UPDATE stock_movements SET created_at = CAST(:t AS timestamptz) "
                          "WHERE group_id = ANY(:g)"), {"t": when, "g": gids})
        if finish:
            conn.execute(text("UPDATE order_groups SET status = 'delivered' WHERE id = ANY(:g)"),
                         {"g": gids})
            conn.execute(text("UPDATE order_items SET status = 'delivered' "
                              "WHERE group_id = ANY(:g) AND status <> 'cancelled'"), {"g": gids})
        conn.commit()
    return gids


def _settle(engine, day):
    from backend import summary

    with engine.connect() as conn:
        summary.settle_day(conn, date.fromisoformat(day))
        conn.commit()


def _setup_day(bar):
    """前一晚（11/19）一張、要刪的那晚（11/20）三張（含換酒、單杯取消、凌晨收尾的單）。"""
    engine, ids = bar
    client = _client()
    _night(engine, client, ids, "2026-11-19 21:00+08", [[_fizz(ids)]])
    _settle(engine, "2026-11-19")
    before = _stocks(engine)  # 那天下單前
    gids = _night(engine, client, ids, "2026-11-20 21:00+08",
                  [[_fizz(ids, bombay=True)], [_fizz(ids), _fizz(ids)]])
    # 第二張取消一杯（已退過料，刪除時不能再加一次）
    item = client.get(f"/api/orders/{gids[1]}").json()["items"][0]["id"]
    with engine.connect() as conn:
        conn.execute(text("UPDATE order_groups SET status = 'new' WHERE id = :g"), {"g": gids[1]})
        conn.execute(text("UPDATE order_items SET status = 'new' WHERE group_id = :g"),
                     {"g": gids[1]})
        conn.commit()
    client.patch(f"/api/orders/{gids[1]}/items/{item}/status", json={"status": "cancelled"})
    with engine.connect() as conn:
        conn.execute(text("UPDATE order_groups SET status = 'delivered' WHERE id = :g"),
                     {"g": gids[1]})
        conn.execute(text("UPDATE order_items SET status = 'delivered' "
                          "WHERE group_id = :g AND status <> 'cancelled'"), {"g": gids[1]})
        conn.execute(text("UPDATE stock_movements SET created_at = '2026-11-20 21:10+08' "
                          "WHERE group_id = :g"), {"g": gids[1]})
        conn.commit()
    _night(engine, client, ids, "2026-11-21 01:30+08", [[_fizz(ids)]])   # 收尾，算 11/20
    _settle(engine, DAY)
    return engine, ids, client, before


def _leftovers(engine):
    return {
        "orders": _scalar(engine, "SELECT COUNT(*) FROM order_groups WHERE "
                                  "((placed_at AT TIME ZONE 'Asia/Taipei') - interval '5 hours')"
                                  "::date = :d", d=DAY),
        "movements": _scalar(engine, "SELECT COUNT(*) FROM stock_movements WHERE "
                                     "((created_at AT TIME ZONE 'Asia/Taipei') - interval '5 hours')"
                                     "::date = :d", d=DAY),
        "subs": _scalar(engine, "SELECT COUNT(*) FROM order_item_substitutions"),
        "summary": _scalar(engine, "SELECT COUNT(*) FROM daily_summary WHERE business_date = :d",
                           d=DAY),
        "history": _scalar(engine, "SELECT COUNT(*) FROM historical_orders "
                                   "WHERE business_date = :d", d=DAY),
    }


def test_preview_shows_what_will_be_deleted(bar):
    engine, ids, client, _ = _setup_day(bar)
    p = client.get(f"/api/history/{DAY}/delete-preview").json()
    assert p["orders"] == 3 and p["cups"] == 3          # 取消的那杯不算
    assert p["revenue"] == 3 * 180
    assert p["deletable"] is True and p["blockers"] == []
    back = {r["name"]: r["back"] for r in p["restock"]}
    assert back == {"Bombay": 45, "琴酒": 90, "檸檬汁": 60}


def test_delete_with_restock(bar):
    engine, ids, client, before = _setup_day(bar)
    prev_night = _scalar(engine, "SELECT COUNT(*) FROM stock_movements WHERE created_at < "
                                 "'2026-11-20 05:00+08'")
    r = client.post(f"/api/history/{DAY}/delete", json={"confirm_date": DAY, "restock": True})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["order_groups"] == 3

    assert _stocks(engine) == before                          # 回到那天下單前
    assert _leftovers(engine) == {"orders": 0, "movements": 0, "subs": 0,
                                  "summary": 0, "history": 0}
    # 前一晚完全不受影響
    assert _scalar(engine, "SELECT COUNT(*) FROM daily_summary") == 1
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == prev_night
    log = client.get("/api/history/deletions").json()
    assert len(log) == 1
    assert (log[0]["business_date"], log[0]["restocked"], log[0]["orders_deleted"],
            log[0]["cups_deleted"], log[0]["revenue"]) == (DAY, True, 3, 3, 540)


def test_delete_records_only_keeps_stock(bar):
    engine, ids, client, _ = _setup_day(bar)
    after_orders = _stocks(engine)
    r = client.post(f"/api/history/{DAY}/delete", json={"confirm_date": DAY, "restock": False})
    assert r.status_code == 200, r.text
    assert _stocks(engine) == after_orders                    # 酒真的用掉了，不加回
    assert _leftovers(engine) == {"orders": 0, "movements": 0, "subs": 0,
                                  "summary": 0, "history": 0}
    assert client.get("/api/history/deletions").json()[0]["restocked"] is False


def test_swapped_brand_is_returned(bar):
    """只有一張換 Bombay 的單：加回的是 Bombay，琴酒一滴都不多。"""
    engine, ids = bar
    client = _client()
    _night(engine, client, ids, "2026-11-20 21:00+08", [[_fizz(ids, bombay=True)]])
    _settle(engine, DAY)
    assert _stocks(engine)["Bombay"] == 655 and _stocks(engine)["琴酒"] == 1000
    client.post(f"/api/history/{DAY}/delete", json={"confirm_date": DAY, "restock": True})
    stocks = _stocks(engine)
    assert stocks["Bombay"] == 700 and stocks["琴酒"] == 1000 and stocks["檸檬汁"] == 500


def _nothing_deleted(engine, orders):
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == orders
    assert _scalar(engine, "SELECT COUNT(*) FROM business_day_deletions") == 0


def test_rejects_day_with_unfinished_orders(bar):
    engine, ids = bar
    client = _client()
    _night(engine, client, ids, "2026-11-20 21:00+08", [[_fizz(ids)]])
    _night(engine, client, ids, "2026-11-20 21:30+08", [[_fizz(ids)]], finish=False)  # 新訂單
    _settle(engine, DAY)
    stocks = _stocks(engine)
    p = client.get(f"/api/history/{DAY}/delete-preview").json()
    assert p["deletable"] is False
    assert "未完成的訂單（新訂單 1 張）" in p["blockers"][0]
    r = client.post(f"/api/history/{DAY}/delete", json={"confirm_date": DAY, "restock": True})
    assert r.status_code == 409
    _nothing_deleted(engine, 2)
    assert _stocks(engine) == stocks


def test_rejects_current_business_day(bar):
    engine, ids = bar
    client = _client()
    gid = client.post("/api/orders", json={"table_number": "1", "items": [_fizz(ids)]}).json()["id"]
    with engine.connect() as conn:
        conn.execute(text("UPDATE order_groups SET status = 'delivered' WHERE id = :g"), {"g": gid})
        today = conn.execute(text(
            "SELECT ((NOW() AT TIME ZONE 'Asia/Taipei') - interval '5 hours')::date")).scalar()
        conn.commit()
    p = client.get(f"/api/history/{today}/delete-preview").json()
    assert p["deletable"] is False and "正在營業" in p["blockers"][0]
    r = client.post(f"/api/history/{today}/delete",
                    json={"confirm_date": str(today), "restock": True})
    assert r.status_code == 409
    _nothing_deleted(engine, 1)


@pytest.mark.parametrize("body, status", [
    ({"confirm_date": "2026-11-21", "restock": True}, 400),   # 日期打錯
    ({"confirm_date": "2026/11/20", "restock": True}, 400),   # 格式不同也不算
    ({"confirm_date": "", "restock": False}, 400),
    ({"confirm_date": DAY}, 422),                             # 沒選要不要加回庫存
])
def test_wrong_confirmation_deletes_nothing(bar, body, status):
    engine, ids, client, _ = _setup_day(bar)
    stocks = _stocks(engine)
    r = client.post(f"/api/history/{DAY}/delete", json=body)
    assert r.status_code == status
    _nothing_deleted(engine, 4)
    assert _stocks(engine) == stocks
    assert _leftovers(engine)["summary"] == 1


def test_failure_midway_rolls_back_everything(bar, monkeypatch):
    engine, ids, client, _ = _setup_day(bar)
    stocks = _stocks(engine)
    moves = _scalar(engine, "SELECT COUNT(*) FROM stock_movements")

    from backend import purge

    def boom(*_a, **_k):
        raise RuntimeError("模擬刪除失敗")

    monkeypatch.setattr(purge, "delete_orders", boom)
    with pytest.raises(RuntimeError):
        client.post(f"/api/history/{DAY}/delete", json={"confirm_date": DAY, "restock": True})
    assert _stocks(engine) == stocks                    # 已經加回的也撤回
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == moves
    _nothing_deleted(engine, 4)


def test_reorder_usage_no_longer_includes_deleted_day(bar):
    """連續 9 晚各一杯 Gin Fizz，刪掉其中 11/20 那晚後，補貨用量只剩 8 晚，不含那晚。"""
    engine, ids = bar
    client = _client()
    nights = [f"2026-11-{d:02d}" for d in range(15, 24)]
    for night in nights:
        n = 3 if night == DAY else 1                    # 要刪的那晚用量特別多
        _night(engine, client, ids, f"{night} 21:00+08", [[_fizz(ids)]] * n)
    _settle(engine, DAY)

    from backend import reorder

    with engine.connect() as conn:
        before = reorder.nightly_usage(conn, window=12)[ids["琴酒"]]
    assert len(before) == 9 and max(before) == 135

    client.post(f"/api/history/{DAY}/delete", json={"confirm_date": DAY, "restock": False})
    with engine.connect() as conn:
        assert date.fromisoformat(DAY) not in reorder.logged_nights(conn, 12)
        after = reorder.nightly_usage(conn, window=12)[ids["琴酒"]]
    assert after == [45.0] * 8
    row = next(r for r in client.get("/api/reorder").json()["rows"] if r["name"] == "琴酒")
    assert row["nights"] == 8 and row["avg_per_night"] == pytest.approx(45)
