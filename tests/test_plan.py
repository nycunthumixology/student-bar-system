import secrets
from sqlalchemy import text
from test_live_update import browser, server


def test_login_plan_and_logout(browser, server, test_database_url):
    import os
    os.environ["DATABASE_URL"] = test_database_url
    from backend.auth import engine, provision
    password = secrets.token_urlsafe(16)
    with engine.begin() as db:
        key = db.scalar(text("INSERT INTO staff(name) VALUES ('測試一') RETURNING id"))
        provision(db, key, password, True)
        ingredient = db.scalar(text("INSERT INTO ingredients(name, unit, current_stock, bottle_price) "
                                    "VALUES ('青檸汁','ml',1000,123) RETURNING id"))
        db.execute(text("INSERT INTO recipes(drink_id,ingredient_id,quantity_needed) VALUES (:d,:i,10)"),
                   {"d":server.drink_id,"i":ingredient})
        db.execute(text("""
            INSERT INTO daily_summary(business_date,total_orders,drinks_sold,overdue_orders,edit_rate,
                                      unpaid_orders,top_drinks,revenue)
            VALUES ('2026-01-01',1,1,0,0,0,'[]',100);
            INSERT INTO historical_orders(business_date,order_id,table_number,items,item_count,quantity,
                                          status,placed_at,payment_status,is_modified,modify_count)
            VALUES ('2026-01-01',1,'1','歷史測試飲品',1,1,'delivered',now(),'paid',false,0)
        """))
    page = browser.new_page(viewport={"width":390,"height":844})
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        first, second = server.new_order("3"), server.new_order("8")
        page.goto(server.base + "/")
        page.fill('[name=username]', "測試一")
        page.fill('[name=password]', password)
        page.click("#login button")
        page.click('a[href="/manager.html"]')
        page.locator("[data-password]").first.wait_for(state="attached")
        page.fill("#new-staff-name", "測試二")
        page.click("#staff-add-form button")
        page.locator("#staff-list li").filter(has_text="測試二").locator("[data-password]").click()
        individual = secrets.token_hex(2)
        for field in page.locator("#set-password input").all():
            field.fill(individual)
        page.click("#set-password button:not([type=button])")
        page.wait_for_selector("#set-password", state="hidden")
        page.goto(server.base + "/bar.html")
        page.click("#mix-next")
        page.wait_for_selector("#mix-list li")
        assert page.inner_text("#staff-name")=="測試一"
        details=page.inner_text("#mix-list")
        assert "桌 3" in details and "桌 8" in details and "× 2" in details
        page.click("#mix-list button")
        assert page.locator("#queue-new :checked").count()==2
        assert server.http.get(f"/api/orders/{first}").json()["status"]=="new"
        page.click("#start-batch")
        page.wait_for_selector(f'#queue-preparing li[data-id="{second}"]')
        page.wait_for_function("document.querySelectorAll('#mix-list li').length===0")
        page.click("#active-title")
        active = page.inner_text("#active-list")
        assert "測試一" in active and "桌 3" in active and "桌 8" in active and "× 2" in active
        assert not errors
        page.click("#staff-change")
        page.wait_for_url("**/login.html")
        assert page.request.get(server.base+"/api/orders").status==401
        page.fill("[name=username]", "測試二")
        page.fill("[name=password]", individual)
        page.click("#login button")
        page.wait_for_url(server.base + "/")
        page.click('a[href="/manager.html"]')
        page.wait_for_selector("#kpi-row > *")
        page.wait_for_selector("#drink-table-body tr td")
        assert "測試用飲料" in page.inner_text("#drink-table-body")
        page.wait_for_selector("#recipe-table-body [data-recipe-row] select")
        assert not page.locator("#staff-panel").is_visible()
        for selector in ("#movement-form", "#ingredient-add-form",
                         "#drink-add-form", "#group-add-form", "#recipe-save",
                         "[data-edit-drink]", "[data-delete-drink]"):
            page.locator(selector).first.wait_for()
        page.click('a[href="/history.html"]')
        page.click(".history-row")
        page.get_by_text("歷史測試飲品", exact=True).wait_for()
        page.locator("[data-delete-day]").first.wait_for()
        page.locator("a[download]").first.wait_for()
        page.goto(server.base + "/")
        page.wait_for_selector(".landing button")
        assert page.request.get(server.base+"/api/staff").status == 403
        page.locator(".landing button").click()
        page.wait_for_url("**/login.html")
        page.fill("[name=username]", "測試一")
        page.fill("[name=password]", password)
        page.click("#login button")
        page.click('a[href="/manager.html"]')
        target = page.locator("#staff-list li").filter(has_text="測試二")
        for action in ("promote", "demote"):
            target.locator(f"[data-{action}]").click()
            page.fill("#transfer-admin input[type=password]", password)
            page.check("#transfer-admin input[type=checkbox]")
            page.click("#transfer-admin button[type=submit]")
            target.locator(f"[data-{action}]").wait_for(state="detached")
        assert page.request.get(server.base+"/api/staff").status == 200
        page.locator("#staff-list li").filter(has_text="測試二").locator("[data-transfer]").click()
        page.fill("#transfer-admin input[type=password]",password)
        page.check("#transfer-admin input[type=checkbox]")
        page.click("#transfer-admin button[type=submit]")
        page.wait_for_url("**/login.html")
        page.fill("[name=username]", "測試二")
        page.fill("[name=password]", individual)
        page.click("#login button")
        page.click('a[href="/manager.html"]')
        page.locator("#staff-panel summary").click()
        page.locator("#transfer-history li").wait_for()
        assert "測試一 → 測試二" in page.inner_text("#transfer-history")
        page.wait_for_selector("[data-edit-stock]")
        page.click('a[href="/history.html"]')
        page.click(".history-row")
        page.wait_for_selector("[data-delete-day]")
        page.wait_for_selector("a[download]")
        assert not errors
    finally:
        page.close()
