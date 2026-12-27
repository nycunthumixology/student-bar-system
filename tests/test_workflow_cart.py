from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text
from test_substitutions import bar, _client, _gin_fizz, _stock, _scalar, _swap
from test_live_update import browser, server, Screen, PUSH_MS


def test_preflight_rechecks_whole_cart_and_rolls_back(bar):
    engine, ids = bar
    client = _client()
    body = {"table_number": "3", "items": [_gin_fizz(ids), _gin_fizz(ids)]}
    assert client.post("/api/orders/preflight", json=body).status_code == 200
    assert _stock(engine, ids["琴酒"]) == 1000
    assert _scalar(engine, "SELECT count(*) FROM order_groups") == 0
    with engine.begin() as db:
        db.execute(text("UPDATE ingredients SET current_stock=80 WHERE name='琴酒'"))
    for endpoint in ("preflight", "batch"):
        result = client.post("/api/orders/" + endpoint, json=body)
        assert result.status_code == 409
        assert "90 ml" in result.json()["detail"]
    assert _stock(engine, ids["琴酒"]) == 80
    assert _scalar(engine, "SELECT count(*) FROM stock_movements") == 0
    assert _scalar(engine, "SELECT count(*) FROM order_groups") == 0


def test_batch_swaps_notes_and_cancel(bar):
    engine, ids = bar
    client = _client()
    items = [_gin_fizz(ids, [("琴酒", "Bombay")], note="少冰"),
             _gin_fizz(ids, [("琴酒", "Hendricks")])]
    body = {"table_number": "3", "items": items}
    items[0]["expected_price"] = 179
    assert client.post("/api/orders/batch", json=body).status_code == 409
    items[0]["expected_price"] = 180
    response = client.post("/api/orders/batch", json=body)
    assert response.status_code == 201
    first, second = response.json()["group_ids"]
    orders = client.get("/api/orders").json()
    assert [o["id"] for o in orders] == [first, second]
    assert all(o["payment_status"] == "paid" and o["item_count"] == 1 for o in orders)
    assert orders[0]["items"][0]["special_request"] == "少冰"
    assert orders[0]["items"][0]["unit_price"] == 180
    assert orders[1]["items"][0]["substitutions"][0]["to_name"] == "Hendricks"
    assert _stock(engine, ids["Bombay"]) == 955
    assert _stock(engine, ids["Hendricks"]) == 0
    assert client.patch(f"/api/orders/{first}/status", json={"status":"cancelled"}).is_success
    assert _stock(engine, ids["Bombay"]) == 1000
    assert _stock(engine, ids["檸檬汁"]) == 980


def test_shared_substitute_and_competing_carts(bar):
    engine, ids = bar
    item = {"drink_id": ids["Double Gin"],
            "substitutions": [_swap(ids, name, "Tanqueray") for name in ("琴酒", "Bombay")]}
    body = {"table_number":"1", "items":[item]}
    with engine.begin() as db:
        db.execute(text("UPDATE ingredients SET current_stock=40 WHERE name='Tanqueray'"))
    assert _client().post("/api/orders/preflight", json=body).status_code == 409
    with engine.begin() as db:
        db.execute(text("UPDATE ingredients SET current_stock=50 WHERE name='Tanqueray'"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _client().post("/api/orders/batch", json=body), range(2)))
    assert sorted(r.status_code for r in results) == [201,409]
    assert _stock(engine, ids["Tanqueray"]) == 5
    assert _scalar(engine, "SELECT count(*) FROM order_groups") == 1


def test_cart_browser(browser, server):
    page = browser.new_page()
    try:
        screen = Screen(page, "waiter", server.base)
        screen.open()
        page.locator("#drink-select").select_option(str(server.drink_id))
        page.locator("#table-number").select_option("3")
        for _ in range(2):
            page.locator("#add-item-form button[type=submit]").click()
        page.wait_for_function("!document.querySelector('#cart-submit').disabled", timeout=PUSH_MS)
        with page.expect_response(lambda r: r.url.endswith("/orders/batch")) as response:
            page.locator("#cart-submit").click()
        assert response.value.status == 201
        for key in response.value.json()["group_ids"]:
            screen.wait_card(key, PUSH_MS, "批次下單未出現")
        assert page.locator("#cart-list .cart-item").count() == 0
    finally:
        page.close()
