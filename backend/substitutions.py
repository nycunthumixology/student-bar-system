"""換酒：可替換群組的規則、點單時的驗證，以及每杯換酒紀錄的存取。

規則只有一條，前端與後端共用同一個查詢（OPTIONS_SQL），不會兩邊各說各話：
  配方用到的原料 X 若屬於某個可替換群組，就能換成同群組裡、同單位、
  而且沒有出現在這杯配方裡的其他原料 Y。用量照原酒譜，不處理價差。
"""

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection

from backend.database import substitutions_ready

# 每一列是「某杯飲料的原料 X 可以換成 Y」。in_stock 只是給畫面標示缺貨用的，
# 真正擋不擋得下來，由下單扣料時的庫存檢查決定（缺料一律 409）。
_OPTIONS_SQL = """
    SELECT r.drink_id,
           f.id   AS from_id, f.name AS from_name, f.unit,
           r.quantity_needed,
           y.id   AS to_id,   y.name AS to_name,
           (y.is_unlimited OR y.current_stock >= r.quantity_needed) AS in_stock
    FROM recipes r
    JOIN ingredients f ON f.id = r.ingredient_id
    JOIN ingredients y ON y.substitute_group_id = f.substitute_group_id
                      AND y.id <> f.id
                      AND y.unit = f.unit
    WHERE f.substitute_group_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM recipes r2
                      WHERE r2.drink_id = r.drink_id AND r2.ingredient_id = y.id)
      {where}
    ORDER BY r.drink_id, f.name, y.name
"""


def options(db: Connection, drink_id: int | None = None) -> dict[int, list[dict]]:
    """每杯飲料可以換的原料與選項：{drink_id: [{from_ingredient_id, name, unit,
    quantity, options: [{id, name, in_stock}]}]}。沒有可換原料的飲料不會出現。"""
    if not substitutions_ready(db):
        return {}
    where, params = "", {}
    if drink_id is not None:
        where, params = "AND r.drink_id = :drink_id", {"drink_id": drink_id}
    rows = db.execute(text(_OPTIONS_SQL.format(where=where)), params).fetchall()
    result: dict[int, list[dict]] = {}
    for r in rows:
        slots = result.setdefault(r.drink_id, [])
        if not slots or slots[-1]["from_ingredient_id"] != r.from_id:
            slots.append({
                "from_ingredient_id": r.from_id,
                "name": r.from_name,
                "unit": r.unit,
                "quantity": r.quantity_needed,
                "options": [],
            })
        slots[-1]["options"].append(
            {"id": r.to_id, "name": r.to_name, "in_stock": bool(r.in_stock)}
        )
    return result


def resolve(db: Connection, drink_id: int, requested, *, choices=None) -> list[dict]:
    """驗證這杯的換酒要求，回傳要存的紀錄（含名稱與用量快照）。

    requested 是 SubstitutionIn 的列表。不合規則的一律 400，不相信前端：
    原料不在這杯配方裡、不同群組、不同單位、換成配方裡已經有的、
    同一個原料換兩次、換成自己，全部擋下。
    """
    if not requested:
        return []
    if choices is None and not substitutions_ready(db):
        raise HTTPException(
            status_code=503,
            detail="資料庫還沒有換酒的資料表，請先執行 init_db.py",
        )
    if choices is None:
        choices = options(db, drink_id)
    seen: set[int] = set()
    allowed = {
        (slot["from_ingredient_id"], opt["id"]): (slot, opt)
        for slot in choices.get(drink_id, [])
        for opt in slot["options"]
    }
    resolved = []
    for sub in requested:
        if sub.from_ingredient_id in seen:
            raise HTTPException(status_code=400, detail="同一個原料只能換一次")
        seen.add(sub.from_ingredient_id)
        hit = allowed.get((sub.from_ingredient_id, sub.to_ingredient_id))
        if hit is None:
            raise HTTPException(
                status_code=400,
                detail="這杯不能這樣換酒（原料不在配方裡、不同群組或不同單位）",
            )
        slot, opt = hit
        resolved.append({
            "from_ingredient_id": slot["from_ingredient_id"],
            "to_ingredient_id": opt["id"],
            "from_name": slot["name"],
            "to_name": opt["name"],
            "quantity": slot["quantity"],
            "unit": slot["unit"],
        })
    return resolved


def save(db: Connection, order_item_id: int, resolved: list[dict]) -> None:
    """存這一杯的換酒紀錄（未 commit）。"""
    for sub in resolved:
        db.execute(
            text(
                "INSERT INTO order_item_substitutions "
                "(order_item_id, from_ingredient_id, to_ingredient_id, "
                " from_name, to_name, quantity, unit) "
                "VALUES (:item, :from_ingredient_id, :to_ingredient_id, "
                "        :from_name, :to_name, :quantity, :unit)"
            ),
            {"item": order_item_id, **sub},
        )


def load(db: Connection, order_item_ids: list[int]) -> dict[int, list[dict]]:
    """一次撈出多杯的換酒紀錄：{order_item_id: [...]}。沒有換酒表時回空字典。"""
    if not order_item_ids or not substitutions_ready(db):
        return {}
    rows = db.execute(
        text(
            "SELECT order_item_id, from_ingredient_id, to_ingredient_id, "
            "       from_name, to_name, quantity, unit "
            "FROM order_item_substitutions "
            "WHERE order_item_id = ANY(:ids) ORDER BY id"
        ),
        {"ids": order_item_ids},
    ).mappings().all()
    grouped: dict[int, list[dict]] = {}
    for r in rows:
        row = dict(r)
        grouped.setdefault(row.pop("order_item_id"), []).append(row)
    return grouped
