"""換酒與庫存異動紀錄。

釘住的行為：
- 換酒選項的規則（同群組、同單位、不在這杯配方裡），缺貨的列出但標示 in_stock=false
- 下單換酒扣的是換上的牌子，並寫進 stock_movements（營業扣除）
- 不合規則的換酒一律 400、缺貨 409，而且什麼都不留下
- 取消 / 修改時照紀錄上的實際扣除量加回，不拿現在的配方重算
- 單杯取消後再整張取消，料只加回一次（新舊訂單都是）
- 下單時換酒不算修改；透過修改訂單改換酒才算
- 群組、原料刪掉後，訂單上的換酒名稱仍在
- 結算寫進歷史訂單的備註會帶換酒
- 還沒跑 init_db.py 的資料庫：頁面照常，換酒回 503；跑完 migration 舊資料不變
"""

import pytest
from sqlalchemy import text


def _client():
    """等 fresh_db 設好 DATABASE_URL 才 import（理由同 test_orders_without_order_events）。"""
    from router_client import router_client
    return router_client()


def _scalar(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def _stock(engine, ing_id):
    return _scalar(engine, "SELECT current_stock FROM ingredients WHERE id = :i", i=ing_id)


def _movements(engine, item_id=None):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT ingredient_name, quantity, kind, order_item_id "
                "FROM stock_movements "
                + ("WHERE order_item_id = :item " if item_id else "")
                + "ORDER BY id"
            ),
            {"item": item_id},
        ).mappings().all()
    return [dict(r) for r in rows]


@pytest.fixture
def bar(fresh_db):
    """一套小菜單：

    琴酒類群組：琴酒(ml, 1000)、Bombay(ml, 1000)、Tanqueray(ml, 10，不夠一杯)、
               Hendricks(ml, 無限制供應)、Gin Mini(瓶，單位不同不能換)
    不在群組：檸檬汁(ml, 1000)、蘇打水(ml, 無限制供應)
    Gin Fizz = 琴酒 45 + 檸檬汁 20 + 蘇打水 100
    Double Gin = 琴酒 30 + Bombay 15（Bombay 已在配方裡，琴酒不能換成 Bombay）
    """
    ids = {}
    with fresh_db.connect() as conn:
        gid = conn.execute(
            text("INSERT INTO substitute_groups (name) VALUES ('琴酒類') RETURNING id")
        ).scalar()
        ids["group"] = gid
        for name, unit, stock, unlimited, grouped in [
            ("琴酒", "ml", 1000, False, True),
            ("Bombay", "ml", 1000, False, True),
            ("Tanqueray", "ml", 10, False, True),
            ("Hendricks", "ml", 0, True, True),
            ("Gin Mini", "瓶", 10, False, True),
            ("檸檬汁", "ml", 1000, False, False),
            ("蘇打水", "ml", 0, True, False),
        ]:
            ids[name] = conn.execute(
                text(
                    "INSERT INTO ingredients "
                    "(name, unit, current_stock, reorder_point, is_unlimited, "
                    " substitute_group_id) "
                    "VALUES (:n, :u, :s, 0, :unl, :g) RETURNING id"
                ),
                {"n": name, "u": unit, "s": stock, "unl": unlimited,
                 "g": gid if grouped else None},
            ).scalar()
        for drink, price, recipe in [
            ("Gin Fizz", 180, [("琴酒", 45), ("檸檬汁", 20), ("蘇打水", 100)]),
            ("Double Gin", 200, [("琴酒", 30), ("Bombay", 15)]),
        ]:
            ids[drink] = conn.execute(
                text(
                    "INSERT INTO drinks (name, category, price) "
                    "VALUES (:n, '琴酒', :p) RETURNING id"
                ),
                {"n": drink, "p": price},
            ).scalar()
            for ing, qty in recipe:
                conn.execute(
                    text(
                        "INSERT INTO recipes (drink_id, ingredient_id, quantity_needed) "
                        "VALUES (:d, :i, :q)"
                    ),
                    {"d": ids[drink], "i": ids[ing], "q": qty},
                )
        conn.commit()
    return fresh_db, ids


def _swap(ids, frm, to):
    return {"from_ingredient_id": ids[frm], "to_ingredient_id": ids[to]}


def _order(client, ids, items, table="1"):
    return client.post("/api/orders", json={"table_number": table, "items": items})


def _gin_fizz(ids, swaps=(), note=None):
    return {
        "drink_id": ids["Gin Fizz"],
        "quantity": 1,
        "special_request": note,
        "substitutions": [_swap(ids, f, t) for f, t in swaps],
    }


# ---------------------------------------------------------------------------
# 選項規則
# ---------------------------------------------------------------------------
def test_options_follow_group_unit_and_recipe_rules(bar):
    engine, ids = bar
    data = _client().get("/api/substitutes/options").json()
    assert data["ready"] is True

    fizz = data["drinks"][str(ids["Gin Fizz"])]
    assert len(fizz) == 1  # 只有琴酒能換；檸檬汁、蘇打水不在群組
    slot = fizz[0]
    assert slot["from_ingredient_id"] == ids["琴酒"]
    assert slot["quantity"] == 45
    opts = {o["name"]: o["in_stock"] for o in slot["options"]}
    # Gin Mini 單位不同不列；Tanqueray 不夠一杯 → 列出但缺貨；Hendricks 無限制供應
    assert opts == {"Bombay": True, "Hendricks": True, "Tanqueray": False}

    double = {s["name"]: [o["name"] for o in s["options"]]
              for s in data["drinks"][str(ids["Double Gin"])]}
    # 兩個原料都已在配方裡，不能互換
    assert "Bombay" not in double["琴酒"]
    assert "琴酒" not in double["Bombay"]


# ---------------------------------------------------------------------------
# 下單
# ---------------------------------------------------------------------------
def test_order_with_swap_deducts_brand_and_logs(bar):
    engine, ids = bar
    r = _order(_client(), ids, [_gin_fizz(ids, [("琴酒", "Bombay")])])
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["edit_count"] == 0  # 下單時換酒不算修改
    item = order["items"][0]
    assert [(s["from_name"], s["to_name"]) for s in item["substitutions"]] == [
        ("琴酒", "Bombay")
    ]

    assert _stock(engine, ids["琴酒"]) == 1000  # 通稱沒被扣
    assert _stock(engine, ids["Bombay"]) == 955
    assert _stock(engine, ids["檸檬汁"]) == 980
    moves = _movements(engine, item["id"])
    assert {(m["ingredient_name"], m["quantity"], m["kind"]) for m in moves} == {
        ("Bombay", -45, "sale_deduct"),
        ("檸檬汁", -20, "sale_deduct"),
    }  # 蘇打水無限制供應，不扣也不記
    assert _scalar(engine, "SELECT stock_logged FROM order_items WHERE id = :i",
                   i=item["id"]) is True


def test_unlimited_substitute_is_not_deducted(bar):
    engine, ids = bar
    r = _order(_client(), ids, [_gin_fizz(ids, [("琴酒", "Hendricks")])])
    assert r.status_code == 201
    assert _stock(engine, ids["琴酒"]) == 1000
    assert _stock(engine, ids["Hendricks"]) == 0
    names = {m["ingredient_name"] for m in _movements(engine)}
    assert names == {"檸檬汁"}


@pytest.mark.parametrize(
    "drink, swaps",
    [
        ("Gin Fizz", [("檸檬汁", "Bombay")]),        # 原料不在群組
        ("Gin Fizz", [("琴酒", "Gin Mini")]),         # 單位不同
        ("Gin Fizz", [("琴酒", "檸檬汁")]),           # 不同群組
        ("Gin Fizz", [("Bombay", "Tanqueray")]),      # 原料不在這杯配方
        ("Gin Fizz", [("琴酒", "琴酒")]),             # 換成自己
        ("Double Gin", [("琴酒", "Bombay")]),         # 換成配方裡已經有的
        ("Gin Fizz", [("琴酒", "Bombay"), ("琴酒", "Hendricks")]),  # 同一原料換兩次
    ],
)
def test_invalid_swaps_rejected_without_side_effects(bar, drink, swaps):
    engine, ids = bar
    item = {"drink_id": ids[drink], "quantity": 1,
            "substitutions": [_swap(ids, f, t) for f, t in swaps]}
    r = _order(_client(), ids, [item])
    assert r.status_code == 400
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == 0
    assert _stock(engine, ids["琴酒"]) == 1000


def test_out_of_stock_brand_is_409_and_rolls_back(bar):
    engine, ids = bar
    # 第一杯正常，第二杯換缺貨的 Tanqueray → 整張拒收，第一杯扣的也要撤回
    r = _order(_client(), ids, [_gin_fizz(ids), _gin_fizz(ids, [("琴酒", "Tanqueray")])])
    assert r.status_code == 409
    assert "Tanqueray" in r.json()["detail"]
    assert _scalar(engine, "SELECT COUNT(*) FROM order_groups") == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM order_items") == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM order_item_substitutions") == 0
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == 0
    assert _stock(engine, ids["琴酒"]) == 1000
    assert _stock(engine, ids["Tanqueray"]) == 10


# ---------------------------------------------------------------------------
# 取消
# ---------------------------------------------------------------------------
def test_cancel_returns_what_was_actually_deducted(bar):
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids, [("琴酒", "Bombay")])]).json()
    r = client.patch(f"/api/orders/{order['id']}/status", json={"status": "cancelled"})
    assert r.status_code == 200
    assert _stock(engine, ids["Bombay"]) == 1000
    assert _stock(engine, ids["琴酒"]) == 1000
    assert _stock(engine, ids["檸檬汁"]) == 1000
    returns = [m for m in _movements(engine) if m["kind"] == "cancel_return"]
    assert {(m["ingredient_name"], m["quantity"]) for m in returns} == {
        ("Bombay", 45), ("檸檬汁", 20)
    }


def test_restore_uses_ledger_not_current_recipe(bar):
    """下單後改了配方，取消時仍加回當初扣的 45，不是新配方的 60。"""
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids)]).json()
    assert _stock(engine, ids["琴酒"]) == 955
    with engine.connect() as conn:
        conn.execute(
            text("UPDATE recipes SET quantity_needed = 60 "
                 "WHERE drink_id = :d AND ingredient_id = :i"),
            {"d": ids["Gin Fizz"], "i": ids["琴酒"]},
        )
        conn.commit()
    client.patch(f"/api/orders/{order['id']}/status", json={"status": "cancelled"})
    assert _stock(engine, ids["琴酒"]) == 1000


def test_item_cancel_then_group_cancel_restores_once(bar):
    """問題 4：單杯取消後再整張取消，料只能加回一次。"""
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids, [("琴酒", "Bombay")]), _gin_fizz(ids)]).json()
    first = order["items"][0]["id"]
    assert _stock(engine, ids["Bombay"]) == 955
    assert _stock(engine, ids["琴酒"]) == 955
    assert _stock(engine, ids["檸檬汁"]) == 960

    r = client.patch(f"/api/orders/{order['id']}/items/{first}/status",
                     json={"status": "cancelled"})
    assert r.status_code == 200
    assert _stock(engine, ids["Bombay"]) == 1000
    assert _stock(engine, ids["檸檬汁"]) == 980

    r = client.patch(f"/api/orders/{order['id']}/status", json={"status": "cancelled"})
    assert r.status_code == 200
    assert _stock(engine, ids["Bombay"]) == 1000   # 沒有再加一次變 1045
    assert _stock(engine, ids["琴酒"]) == 1000
    assert _stock(engine, ids["檸檬汁"]) == 1000   # 沒有變 1020


def test_legacy_item_cancel_then_group_cancel_restores_once(bar):
    """紀錄上線前的舊訂單（stock_logged 是 NULL、沒有扣料紀錄）也只加回一次。"""
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids), _gin_fizz(ids)]).json()
    with engine.connect() as conn:  # 偽裝成舊訂單
        conn.execute(text("DELETE FROM stock_movements"))
        conn.execute(text("UPDATE order_items SET stock_logged = NULL"))
        conn.commit()
    assert _stock(engine, ids["琴酒"]) == 910

    first = order["items"][0]["id"]
    client.patch(f"/api/orders/{order['id']}/items/{first}/status",
                 json={"status": "cancelled"})
    assert _stock(engine, ids["琴酒"]) == 955
    client.patch(f"/api/orders/{order['id']}/status", json={"status": "cancelled"})
    assert _stock(engine, ids["琴酒"]) == 1000  # 不是 1045
    notes = {m["kind"] for m in _movements(engine)}
    assert notes == {"cancel_return"}  # 舊訂單加回的部分也記下來


# ---------------------------------------------------------------------------
# 修改訂單
# ---------------------------------------------------------------------------
def test_edit_counts_swap_changes_only(bar):
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids, [("琴酒", "Bombay")])]).json()
    gid = order["id"]
    assert order["edit_count"] == 0

    # 內容完全一樣 → 不算修改，庫存不變
    r = client.patch(f"/api/orders/{gid}",
                     json={"items": [_gin_fizz(ids, [("琴酒", "Bombay")])]})
    assert r.status_code == 200, r.text
    assert r.json()["edit_count"] == 0
    assert _stock(engine, ids["Bombay"]) == 955

    # 換成 Hendricks（無限制供應）→ 算一次修改；Bombay 加回，Hendricks 不扣
    r = client.patch(f"/api/orders/{gid}",
                     json={"items": [_gin_fizz(ids, [("琴酒", "Hendricks")])]})
    assert r.json()["edit_count"] == 1
    assert _stock(engine, ids["Bombay"]) == 1000
    assert _stock(engine, ids["琴酒"]) == 1000
    assert _stock(engine, ids["檸檬汁"]) == 980
    assert [s["to_name"] for s in r.json()["items"][0]["substitutions"]] == ["Hendricks"]

    # 改回原酒譜 → 再算一次
    r = client.patch(f"/api/orders/{gid}", json={"items": [_gin_fizz(ids)]})
    assert r.json()["edit_count"] == 2
    assert r.json()["items"][0]["substitutions"] == []
    assert _stock(engine, ids["琴酒"]) == 955
    assert _stock(engine, ids["檸檬汁"]) == 980

    # 取消後全部回到原點
    client.patch(f"/api/orders/{gid}/status", json={"status": "cancelled"})
    for name in ("琴酒", "Bombay", "檸檬汁"):
        assert _stock(engine, ids[name]) == 1000


def test_edit_to_out_of_stock_brand_keeps_old_order(bar):
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids, [("琴酒", "Bombay")])]).json()
    r = client.patch(f"/api/orders/{order['id']}",
                     json={"items": [_gin_fizz(ids, [("琴酒", "Tanqueray")])]})
    assert r.status_code == 409
    after = client.get(f"/api/orders/{order['id']}").json()
    assert after["edit_count"] == 0
    assert [s["to_name"] for s in after["items"][0]["substitutions"]] == ["Bombay"]
    assert _stock(engine, ids["Bombay"]) == 955
    assert _stock(engine, ids["Tanqueray"]) == 10


# ---------------------------------------------------------------------------
# 群組管理、名稱快照
# ---------------------------------------------------------------------------
def test_group_admin_and_ingredient_assignment(bar):
    engine, ids = bar
    client = _client()
    r = client.post("/api/substitutes/groups", json={"name": "  伏特加類 "})
    assert r.status_code == 201
    vodka = r.json()["id"]
    assert client.post("/api/substitutes/groups", json={"name": "伏特加類"}).status_code == 409
    assert client.post("/api/substitutes/groups", json={"name": " "}).status_code == 400

    r = client.post("/api/ingredients", json={
        "name": "Absolut", "unit": "ml", "current_stock": 700, "substitute_group_id": vodka})
    assert r.status_code == 201
    assert r.json()["substitute_group_id"] == vodka
    absolut = r.json()["id"]

    assert client.patch(f"/api/ingredients/{absolut}",
                        json={"substitute_group_id": 99999}).status_code == 400
    r = client.patch(f"/api/ingredients/{absolut}", json={"substitute_group_id": None})
    assert r.status_code == 200 and r.json()["substitute_group_id"] is None

    groups = {g["name"]: [m["name"] for m in g["members"]]
              for g in client.get("/api/substitutes/groups").json()["groups"]}
    assert groups["伏特加類"] == []
    assert "Bombay" in groups["琴酒類"]

    # 刪群組：成員原料留著，只是不屬於任何群組
    assert client.delete(f"/api/substitutes/groups/{ids['group']}").status_code == 204
    assert _scalar(engine, "SELECT COUNT(*) FROM ingredients WHERE name = 'Bombay' "
                           "AND substitute_group_id IS NULL") == 1
    assert client.get("/api/substitutes/options").json()["drinks"] == {}


def test_swap_names_survive_group_and_ingredient_deletion(bar):
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids, [("琴酒", "Bombay")])]).json()
    client.delete(f"/api/substitutes/groups/{ids['group']}")
    client.delete(f"/api/ingredients/{ids['Bombay']}")
    item = client.get(f"/api/orders/{order['id']}").json()["items"][0]
    assert [(s["from_name"], s["to_name"]) for s in item["substitutions"]] == [
        ("琴酒", "Bombay")
    ]
    # 原料刪了也還能取消，不會出錯
    r = client.patch(f"/api/orders/{order['id']}/status", json={"status": "cancelled"})
    assert r.status_code == 200
    assert _stock(engine, ids["檸檬汁"]) == 1000


# ---------------------------------------------------------------------------
# 結算
# ---------------------------------------------------------------------------
def test_settlement_notes_include_swaps(bar):
    engine, ids = bar
    client = _client()
    client.post("/api/orders", json={"table_number": "1", "items": [
        _gin_fizz(ids, [("琴酒", "Bombay")], note="少冰"),
        _gin_fizz(ids, [("琴酒", "Hendricks")]),
        _gin_fizz(ids, note="多檸檬"),
        _gin_fizz(ids),
    ]})

    from backend import summary

    with engine.connect() as conn:
        today = conn.execute(text("SELECT CURRENT_DATE")).scalar()
        summary.settle_day(conn, today)
        conn.commit()
        notes = conn.execute(text("SELECT notes FROM historical_orders")).scalar()
    assert notes == (
        "Gin Fizz：少冰；換 琴酒→Bombay | Gin Fizz：換 琴酒→Hendricks | Gin Fizz：多檸檬"
    )
    # 結算不會刪掉訂單、換酒紀錄或庫存異動紀錄
    assert _scalar(engine, "SELECT COUNT(*) FROM order_items") == 4
    assert _scalar(engine, "SELECT COUNT(*) FROM order_item_substitutions") == 2
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") > 0


# ---------------------------------------------------------------------------
# 還沒跑 migration 的資料庫、migration 本身
# ---------------------------------------------------------------------------
def _drop_new_schema(engine):
    """把這次新增的表和欄位拿掉，模擬程式先上線、還沒跑 init_db.py 的正式資料庫。"""
    with engine.connect() as conn:
        conn.execute(text("DROP TABLE order_item_substitutions"))
        conn.execute(text("DROP TABLE stock_movements"))
        conn.execute(text("ALTER TABLE ingredients DROP COLUMN substitute_group_id"))
        conn.execute(text("DROP TABLE substitute_groups"))
        conn.execute(text("ALTER TABLE order_items DROP COLUMN stock_logged"))
        conn.commit()


def test_works_before_migration(bar):
    engine, ids = bar
    _drop_new_schema(engine)
    client = _client()

    assert client.get("/api/substitutes/options").json() == {"ready": False, "drinks": {}}
    assert client.get("/api/substitutes/groups").json()["ready"] is False

    r = _order(client, ids, [_gin_fizz(ids)])
    assert r.status_code == 201, r.text
    assert r.json()["items"][0]["substitutions"] == []
    assert _stock(engine, ids["琴酒"]) == 955
    assert client.get("/api/orders").status_code == 200

    r = _order(client, ids, [_gin_fizz(ids, [("琴酒", "Bombay")])])
    assert r.status_code == 503
    assert "init_db.py" in r.json()["detail"]

    assert client.post("/api/ingredients", json={
        "name": "Absolut", "unit": "ml"}).status_code == 201
    assert client.post("/api/ingredients", json={
        "name": "Smirnoff", "unit": "ml", "substitute_group_id": 1}).status_code == 503

    gid = client.get("/api/orders").json()[0]["id"]
    client.patch(f"/api/orders/{gid}/status", json={"status": "cancelled"})
    assert _stock(engine, ids["琴酒"]) == 1000


def test_init_db_migrates_old_database_without_touching_data(bar):
    engine, ids = bar
    client = _client()
    _drop_new_schema(engine)
    order = _order(client, ids, [_gin_fizz(ids)]).json()  # 舊版資料庫上成立的訂單

    def snapshot():
        with engine.connect() as conn:
            return (
                conn.execute(text("SELECT id, name, current_stock FROM ingredients "
                                  "ORDER BY id")).fetchall(),
                conn.execute(text("SELECT id, status, quantity FROM order_items "
                                  "ORDER BY id")).fetchall(),
            )

    before = snapshot()
    from backend.database import init_db, pending_migrations

    init_db()
    init_db()  # 可以重複執行
    assert snapshot() == before
    assert pending_migrations() == []
    assert _scalar(engine, "SELECT stock_logged FROM order_items") is None
    assert _scalar(engine, "SELECT COUNT(*) FROM stock_movements") == 0

    # 舊訂單取消：沒有紀錄，依配方加回一次
    client.patch(f"/api/orders/{order['id']}/status", json={"status": "cancelled"})
    assert _stock(engine, ids["琴酒"]) == 1000
