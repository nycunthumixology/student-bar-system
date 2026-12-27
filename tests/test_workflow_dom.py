from test_live_update import browser, server, Screen, PUSH_MS


def test_keep_unchanged_card(browser, server):
    first = server.new_order("1")
    page = browser.new_page()
    try:
        screen = Screen(page, "bar", server.base)
        screen.open()
        screen.wait_card(first, PUSH_MS, "初始卡片沒有出現")
        page.locator(f'#queue-new li[data-id="{first}"]').evaluate("el => window.firstCard = el")
        other = server.new_order("2")
        screen.wait_card(other, PUSH_MS, "推播漏單")
        assert page.evaluate("window.firstCard.isConnected")
    finally:
        page.close()
