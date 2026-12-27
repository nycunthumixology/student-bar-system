from test_live_update import browser, server, Screen, PUSH_MS


def test_batch_filter_recipe_and_rapid_completion(browser, server):
    page = browser.new_page(viewport={"width": 1400, "height": 1050})
    try:
        ids = [server.new_order(t) for t in ("1", "2", "吧台左邊", "4")]
        def status(i, state, actor="乙"):
            assert server.http.patch(f"/api/orders/{ids[i]}/status",
                                     json={"status":state, "actor":actor}).is_success
        status(3, "preparing")
        page.add_init_script("localStorage.setItem('bar_staff_name', '甲')")
        screen = Screen(page, "bar", server.base)
        screen.open()
        screen.wait_card(ids[0], PUSH_MS, "未出現新單")
        assert "× 3" in page.locator("#drink-totals").inner_text()
        calls = []
        page.on("request", lambda r: calls.append(r.url) if r.url.endswith("/api/recipes") else None)
        for _ in range(2):
            page.locator("#queue-new .recipe-link").first.click()
            page.locator("#quick-recipe .recipe-name").wait_for(timeout=PUSH_MS)
            page.locator("#quick-recipe button").click()
        assert len(calls) == 1
        page.locator("#only-mine").click()
        assert page.locator("#queue-preparing li[data-id]").count() == 0
        page.locator("#select-orders").click()
        assert page.locator("#queue-new :checked").count() == 3
        page.locator("#start-batch").click()
        page.wait_for_function("document.querySelectorAll('#queue-preparing li[data-id]').length===3",
                               timeout=3000)
        assert all(server.http.get(f"/api/orders/{key}").json()["claimed_by"] == "甲" for key in ids[:3])
        page.wait_for_timeout(400)
        page.evaluate("""id => {
            const send=window.fetch;
            const gate=new Promise(resolve=>window.resumeFirst=resolve);
            window.fetch=async (url, opts)=>{
              if (opts?.method==='PATCH' && url.endsWith('/'+id+'/status')) await gate;
              return send(url,opts);
            };
        }""", ids[0])
        def finish(i):
            page.locator(f'#queue-preparing [data-group-next="{ids[i]}"]').click(timeout=PUSH_MS)
        finish(0)
        with page.expect_response(lambda r: r.url.endswith(f"/{ids[1]}/status"),timeout=PUSH_MS):
            finish(1)
        assert server.http.get(f"/api/orders/{ids[0]}").json()["status"] == "preparing"
        with page.expect_response(lambda r: r.url.endswith(f"/{ids[0]}/status"),timeout=PUSH_MS):
            page.evaluate("resumeFirst()")
        page.wait_for_timeout(1500)
        finish(2)
        page.wait_for_function("""async id => (await (await fetch('/api/orders/'+id)).json()).status==='delivered'""",
                               arg=ids[2],timeout=3000)
        assert server.http.get(f"/api/orders/{ids[1]}").json()["status"] == "completed"
    finally:
        page.close()
