from test_live_update import browser, server, Screen, PUSH_MS


def test_rapid_delivery(browser, server):
    ids = [server.new_order(str(n)) for n in (1,2,3)]
    for key in ids:
        for state in ("preparing", "completed"):
            assert server.http.patch(f"/api/orders/{key}/status",json={"status":state}).is_success
    page = browser.new_page(viewport={"width":1360,"height":1040})
    try:
        screen = Screen(page, "waiter", server.base)
        screen.open()
        page.locator("#queue-completed button[data-group-next]").first.wait_for()
        page.wait_for_timeout(350)
        page.evaluate("""id=>{
            const send=window.fetch;
            window.sent=[];
            const gate=new Promise(resolve=>window.resumeFirst=resolve);
            window.fetch=async (url,opts)=>{
                if (opts?.method==='PATCH') {
                    sent.push(url);
                    if(url.endsWith('/'+id+'/status')) await gate;
                }
                return send(url,opts);
            };
        }""",ids[0])
        def button(i):
            return page.locator(f'#queue-completed button[data-group-next="{ids[i]}"]')
        button(0).click()
        for i in (1,2):
            with page.expect_response(lambda r:r.url.endswith(f"/{ids[i]}/status"),timeout=PUSH_MS):
                button(i).click(timeout=PUSH_MS)
        assert button(0).is_disabled()
        button(0).evaluate("b => b.dispatchEvent(new MouseEvent('click',{bubbles:true}))")
        with page.expect_response(lambda r:r.url.endswith(f"/{ids[0]}/status"),timeout=PUSH_MS):
            page.evaluate("resumeFirst()")
        assert len(page.evaluate("sent")) == 3
        for key in ids:
            assert server.http.get(f"/api/orders/{key}").json()["status"] == "delivered"
        page.wait_for_function("document.getElementById('deliver-count').hidden",timeout=PUSH_MS)
    finally:
        page.close()
