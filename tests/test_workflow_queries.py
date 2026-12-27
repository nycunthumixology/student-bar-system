from concurrent.futures import ThreadPoolExecutor

from test_substitutions import bar, _client, _gin_fizz, _order, _scalar


def test_claim_race_and_queue_filter(bar):
    engine, ids = bar
    client = _client()
    order = _order(client, ids, [_gin_fizz(ids)]).json()
    url = f"/api/orders/{order['id']}/status"

    def claim(actor):
        return _client().patch(url, json={"status": "preparing", "actor": actor})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("甲", "乙")))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert _scalar(engine, "SELECT count(*) FROM order_events") == 1
    assert [o["id"] for o in client.get("/api/orders?bar_queue=true").json()] == [order["id"]]
    assert client.patch(url, json={"status": "completed"}).status_code == 200
    assert client.get("/api/orders?bar_queue=true").json() == []
    assert len(client.get("/api/orders").json()) == 1
