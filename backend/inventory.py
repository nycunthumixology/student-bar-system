"""配方庫存連動：下單扣料、取消退料、補貨點警示。

補貨點只有一種：補貨建議自動算出來的（backend/reorder.py）。原料表上手動填的
reorder_point 欄位保留在資料庫裡，但已經不再使用。
低於補貨點只會警示，不會擋訂單；只有庫存不夠做這杯酒譜時才拒收（deduct_item）。
"""

import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection

from backend.database import rows_to_dicts

# 無限制供應的原料（當天現買、不會缺貨）直接排除在外：
# 扣料、退料、缺料檢查三件事都走這條 SQL，排在這裡一次解決——
# 它們不會被扣庫存，也就不可能因為庫存不足而擋下訂單。
# 配方本身不受影響，recipes 的資料完全保留。
_RECIPE_SQL = text(
    """
    SELECT r.ingredient_id, r.quantity_needed,
           i.name, i.unit, i.current_stock
    FROM recipes r
    JOIN ingredients i ON i.id = r.ingredient_id
    WHERE r.drink_id = :drink_id AND NOT i.is_unlimited
    """
)

# ROUND 避免浮點誤差累積（例如 5 - 3.2 = 1.7999999…）；
# Postgres 的 round(x, n) 只吃 numeric，所以要來回轉型
_ADJUST_SQL = text(
    """
    UPDATE ingredients
    SET current_stock = ROUND((current_stock + :delta)::numeric, 3)::double precision
    WHERE id = :ingredient_id
    """
)


# ---------------------------------------------------------------------------
# 以「一杯」為單位扣料與加回，並寫進 stock_movements（庫存異動紀錄）。
#
# 為什麼要記：取消、修改訂單時，加回的量要等於「當初實際扣掉的量」，
# 而不是拿現在的配方重算——中間經理改過配方，或這杯換過酒，重算都會算錯。
# 有了紀錄，加回時只看這一杯在紀錄上的淨扣除量（扣除 + 已加回），
# 所以已經加回過的杯子淨額是 0，同一杯不可能被加回兩次。
# ---------------------------------------------------------------------------
_RECIPE_ALL_SQL = text(
    """
    SELECT r.ingredient_id, r.quantity_needed,
           i.name, i.unit, i.current_stock, i.is_unlimited
    FROM recipes r
    JOIN ingredients i ON i.id = r.ingredient_id
    WHERE r.drink_id = :drink_id
    ORDER BY r.ingredient_id
    """
)

_INGREDIENT_SQL = text(
    "SELECT id AS ingredient_id, name, unit, current_stock, is_unlimited "
    "FROM ingredients WHERE id = :id"
)

_LOG_SQL = text(
    """
    INSERT INTO stock_movements
        (ingredient_id, ingredient_name, unit, quantity, kind,
         group_id, order_item_id, note)
    VALUES (:ingredient_id, :name, :unit, :quantity, :kind,
            :group_id, :order_item_id, :note)
    """
)

# 帶用途的版本（非營業使用）。還沒跑 migration 的資料庫沒有 purpose 欄位，
# 營業扣料走上面那條，不受影響
_LOG_SQL_PURPOSE = text(
    """
    INSERT INTO stock_movements
        (ingredient_id, ingredient_name, unit, quantity, kind,
         group_id, order_item_id, note, purpose)
    VALUES (:ingredient_id, :name, :unit, :quantity, :kind,
            :group_id, :order_item_id, :note, :purpose)
    """
)

# 這一杯在紀錄上的淨扣除量（負數），依原料加總
_NET_SQL = text(
    """
    SELECT ingredient_id, MIN(ingredient_name) AS name, MIN(unit) AS unit,
           SUM(quantity) AS net
    FROM stock_movements
    WHERE order_item_id = :item_id AND kind IN ('sale_deduct', 'cancel_return')
    GROUP BY ingredient_id
    ORDER BY ingredient_id
    """
)


def log_movement(db: Connection, *, ingredient_id, name, unit, quantity, kind,
                 group_id=None, order_item_id=None, note=None, purpose=None) -> None:
    """記一筆庫存異動（未 commit）。quantity 正數是增加、負數是減少。"""
    params = {
        "ingredient_id": ingredient_id, "name": name, "unit": unit,
        "quantity": round(quantity, 3), "kind": kind,
        "group_id": group_id, "order_item_id": order_item_id, "note": note,
    }
    if purpose is None:
        db.execute(_LOG_SQL, params)
    else:
        db.execute(_LOG_SQL_PURPOSE, {**params, "purpose": purpose})


def usage_for(db: Connection, drink_id: int, quantity: int,
              swaps: dict[int, int]) -> list[dict]:
    """這幾杯實際要扣的原料：配方套用換酒之後的結果，用量照原酒譜。

    swaps 是 {被換掉的原料 id: 換上的原料 id}，呼叫前已經驗證過。
    無限制供應的原料不扣、不列（不論是原本的還是換上的）。
    """
    usage = []
    for row in db.execute(_RECIPE_ALL_SQL, {"drink_id": drink_id}).mappings().all():
        ing = dict(row)
        to_id = swaps.get(row["ingredient_id"])
        if to_id is not None:
            ing = dict(db.execute(_INGREDIENT_SQL, {"id": to_id}).mappings().one())
        if ing["is_unlimited"]:
            continue
        usage.append({
            "ingredient_id": ing["ingredient_id"], "name": ing["name"],
            "unit": ing["unit"], "current_stock": ing["current_stock"],
            "need": row["quantity_needed"] * quantity,
        })
    return usage


def deduct_item(db: Connection, *, drink_id: int, quantity: int,
                swaps: dict[int, int], group_id: int, order_item_id: int,
                log: bool, note: str) -> tuple[list[int], list[str]]:
    """扣一杯（或舊格式的多杯）的料，並記進庫存異動紀錄（未 commit）。

    回傳 (受影響的原料 id, 缺料訊息)。有任何一項不足就完全不扣。
    log=False 是給還沒跑 migration、沒有 stock_movements 表的資料庫用的。
    """
    usage = usage_for(db, drink_id, quantity, swaps)
    # 一杯的兩種基酒可能都換成相同原料。先合計，再依 ID 鎖定最新庫存。
    combined = {}
    for entry in usage:
        key = entry["ingredient_id"]
        if key in combined:
            combined[key]["need"] += entry["need"]
        else:
            combined[key] = entry
    if combined:
        for r in db.execute(text("SELECT id, current_stock FROM ingredients "
                                 "WHERE id = ANY(:ids) ORDER BY id FOR UPDATE"),
                            {"ids": list(combined)}):
            combined[r.id]["current_stock"] = r.current_stock
    usage = list(combined.values())
    shortages = [
        f"{u['name']} 需要 {round(u['need'], 3)} {u['unit']}"
        f"（僅剩 {round(u['current_stock'], 3)} {u['unit']}）"
        for u in usage if u["current_stock"] < u["need"]
    ]
    if shortages:
        return [], shortages
    for u in usage:
        db.execute(_ADJUST_SQL, {"delta": -u["need"], "ingredient_id": u["ingredient_id"]})
        if log:
            log_movement(db, ingredient_id=u["ingredient_id"], name=u["name"],
                         unit=u["unit"], quantity=-u["need"], kind="sale_deduct",
                         group_id=group_id, order_item_id=order_item_id, note=note)
    return [u["ingredient_id"] for u in usage], []


def restore_item(db: Connection, item: dict, *, group_id: int, ledger: bool,
                 note: str) -> list[int]:
    """把一杯扣掉的料加回庫存（未 commit），回傳受影響的原料 id。

    - 有扣料紀錄的杯子：照紀錄加回「實際扣掉、還沒加回過」的量。
      已經取消過的杯子淨額是 0，什麼都不會加。
    - 紀錄上線之前的舊訂單：沒有紀錄可查，只能依目前配方加回；
      已經取消過的杯子跳過，不再加回第二次。
    """
    logged = ledger and db.execute(
        text("SELECT stock_logged FROM order_items WHERE id = :id"), {"id": item["id"]}
    ).scalar()
    if logged:
        affected = []
        for r in db.execute(_NET_SQL, {"item_id": item["id"]}).fetchall():
            back = round(-r.net, 3)
            if back <= 0:
                continue
            db.execute(_ADJUST_SQL, {"delta": back, "ingredient_id": r.ingredient_id})
            log_movement(db, ingredient_id=r.ingredient_id, name=r.name, unit=r.unit,
                         quantity=back, kind="cancel_return", group_id=group_id,
                         order_item_id=item["id"], note=note)
            affected.append(r.ingredient_id)
        return affected

    if item["status"] == "cancelled":
        return []
    rows = db.execute(_RECIPE_SQL, {"drink_id": item["drink_id"]}).fetchall()
    for row in rows:
        back = row.quantity_needed * item["quantity"]
        db.execute(_ADJUST_SQL, {"delta": back, "ingredient_id": row.ingredient_id})
        if ledger:
            log_movement(db, ingredient_id=row.ingredient_id, name=row.name,
                         unit=row.unit, quantity=back, kind="cancel_return",
                         group_id=group_id, order_item_id=item["id"],
                         note=f"{note}（舊訂單，依目前配方加回）")
    return [row.ingredient_id for row in rows]


def stock_alerts(db: Connection) -> dict:
    """庫存警示：目前庫存 ≤ 補貨建議自動算出的補貨點的原料。

    用補貨建議的預設設定（最近 12 晚、資料不足門檻 6 晚、一年 16 晚）。
    不警示的：無限制供應（補貨建議本來就不列）、資料不足或沒有補貨點的原料。
    回傳 {"alerts": [{ingredient_id, name, unit, current_stock, reorder_point}],
          "no_data": 因資料不足不會警示的原料數, "ready": 資料庫有沒有補貨計算需要的欄位}
    """
    from backend import reorder
    from backend.database import reorder_ready, stock_ledger_ready

    if not (stock_ledger_ready(db) and reorder_ready(db)):
        return {"alerts": [], "no_data": 0, "ready": False}
    rows = reorder.suggestions(db)
    return {
        "alerts": [
            {k: r[k] for k in ("ingredient_id", "name", "unit", "current_stock",
                               "reorder_point")}
            for r in rows if r["should_reorder"]
        ],
        "no_data": sum(1 for r in rows if r["reorder_point"] is None),
        "ready": True,
    }


def low_stock(db: Connection) -> list[dict]:
    """低於（含等於）自動補貨點的原料列表。"""
    return stock_alerts(db)["alerts"]


async def broadcast_stock_events(db: Connection, manager, affected: list[int]):
    """庫存變動後的推播：先通知刷新，再檢查是否需要補貨警示。"""
    if affected:
        await manager.broadcast(
            {"event": "ingredient_updated", "ingredient_ids": affected}
        )
    alerts = low_stock(db)
    if alerts:
        await manager.broadcast({"event": "stock_alert", "alerts": alerts})

def _read_alerts():
    from backend.database import engine
    with engine.connect() as db:
        return low_stock(db)


async def notify_stock(manager, affected):
    """已經提交後才發通知，警示查詢失敗不能讓前端誤判整車未成立。"""
    if affected:
        await manager.broadcast({"event": "ingredient_updated", "ingredient_ids": affected})
    try:
        alerts = await asyncio.to_thread(_read_alerts)
    except Exception:
        logging.getLogger("uvicorn.error").exception("庫存警示查詢失敗")
        return
    if alerts:
        await manager.broadcast({"event": "stock_alert", "alerts": alerts})
