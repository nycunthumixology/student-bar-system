"""cleanup_test_orders.py：刪測試訂單時依庫存異動紀錄加回庫存。

釘住的行為：
- 刪除後庫存回到下測試單之前的數字（含換酒、單杯取消、修改訂單的情況）
- 被刪訂單的庫存異動紀錄、換酒紀錄沒有殘留；範圍外的訂單完全不受影響
- 盤點模式（不加 --execute）什麼都不改
- 中途失敗整個回復：庫存沒有加回、紀錄也還在
- 沒有扣料紀錄的舊訂單不加回，並在輸出中講明
- 時間界線模式也照同樣規則加回
"""

import sys

import pytest
from sqlalchemy import text


def _client():
    from router_client import router_client
    return router_client()


def _scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def _stocks(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT name, current_stock FROM ingredients")).all())


def _run(monkeypatch, *args) -> int:
    """照命令列的方式跑 main()；DATABASE_URL 已由 fresh_db 指向測試資料庫。"""
    import cleanup_test_orders

    monkeypatch.setattr(sys, "argv", ["cleanup_test_orders.py", *args])
    return cleanup_test_orders.main()


@pytest.fixture
def bar(fresh_db):
    """琴酒類群組（琴酒、Bombay）、檸檬汁、蘇打水（無限制供應）；
    Gin Fizz = 琴酒 45 + 檸檬汁 20 + 蘇打水 100。"""
    ids = {}
    with fresh_db.connect() as conn:
        gid = conn.execute(
            text("INSERT INTO substitute_groups (name) VALUES ('琴酒類') RETURNING id")
        ).scalar()
        for name, stock, unlimited, grouped in [
            ("琴酒", 1000, False, True),
            ("Bombay", 700, False, True),
            ("檸檬汁", 500, False, False),
            ("蘇打水", 0, True, False),
        ]:
            ids[name] = conn.execute(
                text(
                    "INSERT INTO ingredients (name, unit, current_stock, reorder_point, "
                    "is_unlimited, substitute_group_id) "
                    "VALUES (:n, 'ml', :s, 0, :u, :g) RETURNING id"
                ),
                {"n": name, "s": stock, "u": unlimited, "g": gid if grouped else None},
            ).scalar()
        ids["Gin Fizz"] = conn.execute(
            text("INSERT INTO drinks (name, category, price) "
                 "VALUES ('Gin Fizz', 'GIN BASE', 180) RETURNING id")
        ).scalar()
        for ing, qty in [("琴酒", 45), ("檸檬汁", 20), ("蘇打水", 100)]:
            conn.execute(
                text("INSERT INTO recipes (drink_id, ingredient_id, quantity_needed) "
                     "VALUES (:d, :i, :q)"),
                {"d": ids["Gin Fizz"], "i": ids[ing], "q": qty},
            )
        conn.commit()
    return fresh_db, ids


def _fizz(ids, bombay=False):
    return {
        "drink_id": ids["Gin Fizz"],
        "quantity": 1,
        "substitutions": [{"from_ingredient_id": ids["琴酒"],
                           "to_ingredient_id": ids["Bombay"]}] if bombay else [],
    }


def _place_test_orders(client, ids):
    """各種會留下庫存異動紀錄的操作都來一次。"""
    a = client.post("/api/orders", json={"table_number": "1",
                                          "items": [_fizz(ids, bombay=True)]}).json()
    b = client.post("/api/orders", json={"table_number": "2",
                                          "items": [_fizz(ids), _fizz(ids, bombay=True)]}).json()
    # 單杯取消（已退過料，刪除時不能再加一次）
    client.patch(f"/api/orders/{b['id']}/items/{b['items'][0]['id']}/status",
                 json={"status": "cancelled"})
    # 修改訂單：退回舊的、扣新的
    client.patch(f"/api/orders/{a['id']}", json={"items": [_fizz(ids), _fizz(ids)]})
    return a, b


def _today(engine):
    return _scalar(engine, "SELECT CURRENT_DATE")


def test_date_mode_restores_stock_and_leaves_no_records(bar, monkeypatch, capsys):
    engine, ids = bar
    client = _client()

    # 範圍外的訂單：前一天的單，紀錄與扣掉的料都要原樣留著
    keep = client.post("/api/orders", json={"table_number": "3",
                                             "items": [_fizz(ids, bombay=True)]}).json()
    with engine.connect() as conn:
        conn.execute(text("UPDATE order_groups SET placed_at = placed_at - interval '1 day' "
                          "WHERE id = :id"), {"id": keep["id"]})
        conn.commit()
    before = _stocks(engine)          # 下測試單之前（已扣掉範圍外那一張）
    keep_rows = _scalar(engine, "SELECT COUNT(*) FROM stock_movements WHERE group_id = :g",
                        g=keep["id"])

    _place_test_orders(client, ids)
    assert _stocks(engine) != before  # 測試單確實扣了料

    assert _run(monkeypatch, "--date", str(_today(engine)), "--execute") == 0

    assert _stocks(engine) == before
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 1
    # 被刪的訂單沒有殘留紀錄；範圍外那張的紀錄一筆不少
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == keep_rows
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements "
                           "WHERE group_id <> :g", g=keep["id"]) == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM order_item_substitutions") == 1
    out = capsys.readouterr().out
    assert "加回庫存" in out
    assert "postgresql://" not in out  # 不印連線字串


def test_dry_run_changes_nothing(bar, monkeypatch):
    engine, ids = bar
    _place_test_orders(_client(), ids)
    stocks = _stocks(engine)
    moves = _scalar(engine, "SELECT COUNT(*) FROM stock_movements")

    assert _run(monkeypatch, "--date", str(_today(engine))) == 0

    assert _stocks(engine) == stocks
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == moves
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 2


def test_failure_rolls_back_restock(bar, monkeypatch):
    """加回庫存之後、刪訂單時出錯：整個回復，庫存不能只加回一半。"""
    engine, ids = bar
    _place_test_orders(_client(), ids)
    stocks = _stocks(engine)
    moves = _scalar(engine, "SELECT COUNT(*) FROM stock_movements")
    subs = _scalar(engine, "SELECT COUNT(*) FROM order_item_substitutions")

    import cleanup_test_orders

    def boom(*_args, **_kwargs):
        raise RuntimeError("模擬刪除失敗")

    monkeypatch.setattr(cleanup_test_orders, "purge_day", boom)
    assert _run(monkeypatch, "--date", str(_today(engine)), "--execute") == 1

    assert _stocks(engine) == stocks
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == moves
    assert _scalar(engine, "SELECT COUNT(*) FROM order_item_substitutions") == subs
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 2


def test_legacy_orders_are_not_restocked_and_are_reported(bar, monkeypatch, capsys):
    """沒有扣料紀錄的舊訂單無從得知扣了多少：不加回，輸出裡講明。"""
    engine, ids = bar
    client = _client()
    client.post("/api/orders", json={"table_number": "1", "items": [_fizz(ids)]})
    with engine.connect() as conn:  # 偽裝成升級前的舊訂單
        conn.execute(text("DELETE FROM stock_movements"))
        conn.execute(text("UPDATE order_items SET stock_logged = NULL"))
        conn.commit()
    stocks = _stocks(engine)

    assert _run(monkeypatch, "--date", str(_today(engine)), "--execute") == 0

    assert _stocks(engine) == stocks
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 0
    assert "1 杯是升級前的舊訂單" in capsys.readouterr().out


def test_cutoff_mode_restores_stock(bar, monkeypatch):
    """時間界線模式（不帶 --date）也照紀錄加回。"""
    engine, ids = bar
    before = _stocks(engine)
    _place_test_orders(_client(), ids)
    with engine.connect() as conn:  # 搬到界線之前
        conn.execute(text("UPDATE order_groups SET placed_at = '2026-10-01 20:00+08'"))
        conn.commit()

    assert _run(monkeypatch, "--execute") == 0

    assert _stocks(engine) == before
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM order_item_substitutions") == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 0
