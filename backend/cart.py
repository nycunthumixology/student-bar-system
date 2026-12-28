"""購物車先預檢，確認收款時再核對一次。整車一筆交易，每杯各自成單。"""
import json
from collections import defaultdict
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text

from backend import inventory, substitutions
from backend.database import stock_ledger_ready


def plan(db, cart, *, lock=False):
    if not cart.items or any(i.quantity != 1 for i in cart.items):
        raise HTTPException(400, "購物車至少一杯，每列限一杯")
    ids = sorted({i.drink_id for i in cart.items})
    # 與 set_recipe 的飲品鎖配對，避免驗證後配方或價格突然改變。
    drinks = {r.id: r for r in db.execute(text(
        "SELECT id, name, price, is_available FROM drinks WHERE id = ANY(:ids) "
        "ORDER BY id" + (" FOR SHARE" if lock else "")
    ), {"ids": ids})}
    for item in cart.items:
        drink = drinks.get(item.drink_id)
        if drink is None or not drink.is_available:
            raise HTTPException(409, f"飲品已停售或移除，請重新選擇（#{item.drink_id}）")
        if "expected_price" in item.model_fields_set and item.expected_price != drink.price:
            raise HTTPException(409, f"{drink.name} 售價已變動，請重新加入並核對金額")

    recipes = defaultdict(list)
    ingredient_ids = {s.to_ingredient_id for i in cart.items for s in i.substitutions}
    for row in db.execute(text(
        "SELECT drink_id, ingredient_id, quantity_needed FROM recipes "
        "WHERE drink_id = ANY(:ids) ORDER BY drink_id, ingredient_id"
    ), {"ids": ids}):
        recipes[row.drink_id].append(row)
        ingredient_ids.add(row.ingredient_id)
    # 固定順序鎖原料。預檢只讀，不預留庫存。
    ingredients = {r.id: r for r in db.execute(text(
        "SELECT id, name, unit, is_unlimited, current_stock FROM ingredients "
        "WHERE id = ANY(:ids) ORDER BY id" + (" FOR UPDATE" if lock else "")
    ), {"ids": sorted(ingredient_ids)})}
    choices = substitutions.options(db) if any(i.substitutions for i in cart.items) else {}
    total = defaultdict(Decimal)
    cups = []
    for item in cart.items:
        swaps = substitutions.resolve(db, item.drink_id, item.substitutions, choices=choices)
        targets = {s["from_ingredient_id"]: s["to_ingredient_id"] for s in swaps}
        usage = defaultdict(Decimal)
        for row in recipes[item.drink_id]:
            key = targets.get(row.ingredient_id, row.ingredient_id)
            if not ingredients[key].is_unlimited:
                usage[key] += Decimal(str(row.quantity_needed))
        for key, amount in usage.items():
            usage[key] = round(amount, 3)
            total[key] += usage[key]
        cups.append((item, drinks[item.drink_id].price, swaps, usage))
    shortages = []
    for key, need in total.items():
        ing = ingredients[key]
        if Decimal(str(ing.current_stock)) < need:
            shortages.append(f"{ing.name} 需要 {float(need):g} {ing.unit}，僅剩 {ing.current_stock:g}")
    if shortages:
        raise HTTPException(409, "庫存不足：" + "；".join(shortages))
    return cups, ingredients, total


def submit(db, cart):
    cups, ingredients, total = plan(db, cart, lock=True)
    ledger = stock_ledger_ready(db)
    # 用 group_id 對應 RETURNING 結果，不依賴連號或資料庫回傳順序。
    groups = sorted(db.execute(text("""
        INSERT INTO order_groups (table_number, payment_status, payment_completed_at)
        SELECT :table, 'paid', NOW() FROM generate_series(1, :n) RETURNING id
    """), {"table": cart.table_number, "n": len(cups)}).scalars())
    rows = [dict(gid=gid, drink=item.drink_id, note=item.special_request, price=price)
            for gid, (item, price, _, _) in zip(groups, cups)]
    logged = ", stock_logged" if ledger else ""
    flag = ", TRUE" if ledger else ""
    item_ids = {r.group_id: r.id for r in db.execute(text(f"""
        INSERT INTO order_items (group_id, drink_id, quantity, special_request, unit_price{logged})
        SELECT gid, drink, 1, note, price{flag}
        FROM jsonb_to_recordset(CAST(:rows AS jsonb))
             AS t(gid int, drink int, note text, price int)
        RETURNING group_id, id
    """), {"rows": json.dumps(rows)})}
    moves = []
    for gid, (_, _, swaps, usage) in zip(groups, cups):
        substitutions.save(db, item_ids[gid], swaps)
        if ledger:
            for key, amount in usage.items():
                ing = ingredients[key]
                moves.append(dict(ingredient_id=key, name=ing.name, unit=ing.unit,
                                  quantity=-amount, kind="sale_deduct", group_id=gid,
                                  order_item_id=item_ids[gid], note="下單"))
    if total:
        db.execute(inventory._ADJUST_SQL, [{"ingredient_id": k, "delta": -v}
                                           for k, v in total.items()])
    if moves:
        db.execute(inventory._LOG_SQL, moves)
    from backend.order_log import record_action
    record_action(db, groups, "create", "new")
    return groups, list(total)
