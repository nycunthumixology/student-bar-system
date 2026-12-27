"""原料庫存 CRUD API。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from backend import inventory, stock_moves
from backend.database import (
    get_db,
    reorder_ready,
    row_to_dict,
    rows_to_dicts,
    substitutions_ready,
)
from backend.models import IngredientCreate, IngredientUpdate
from backend.ws import manager

router = APIRouter(prefix="/api/ingredients", tags=["ingredients"])


def _get_or_404(db: Connection, ingredient_id: int) -> dict:
    row = db.execute(
        text("SELECT * FROM ingredients WHERE id = :id"), {"id": ingredient_id}
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="找不到這項原料")
    return row_to_dict(row)


def _check_group(db: Connection, group_id: int | None) -> None:
    """要放進可替換群組前先確認：資料庫有換酒的表（否則 503）、群組存在（否則 400）。"""
    if not substitutions_ready(db):
        raise HTTPException(
            status_code=503, detail="資料庫還沒有換酒的資料表，請先執行 init_db.py"
        )
    if group_id is None:
        return
    found = db.execute(
        text("SELECT 1 FROM substitute_groups WHERE id = :id"), {"id": group_id}
    ).scalar()
    if not found:
        raise HTTPException(status_code=400, detail="找不到這個可替換群組")


_REORDER_FIELDS = (
    "bottle_ml", "bottle_price", "order_cost",
    "holding_rate", "lead_time_nights", "service_level",
)


def _check_reorder_params(db: Connection, fields: dict) -> None:
    """補貨參數的檢查。null 一律允許（清空）。資料庫還沒有這些欄位時回 503。"""
    given = {k: v for k, v in fields.items() if k in _REORDER_FIELDS}
    if not given:
        return
    if not reorder_ready(db):
        raise HTTPException(
            status_code=503, detail="資料庫還沒有補貨參數欄位，請先執行 init_db.py"
        )
    rules = {
        "bottle_ml": (lambda v: v > 0, "每瓶容量要大於 0"),
        "bottle_price": (lambda v: v >= 0, "每瓶單價不可為負數"),
        "order_cost": (lambda v: v >= 0, "每次訂購成本不可為負數"),
        "holding_rate": (lambda v: 0 < v <= 100, "年持有成本率要在 0～100% 之間"),
        "lead_time_nights": (lambda v: v >= 1, "前置時間至少 1 個營業夜"),
        "service_level": (lambda v: v in (90, 95, 99), "服務水準只能是 90、95 或 99"),
    }
    for name, value in given.items():
        ok, message = rules[name]
        if value is not None and not ok(value):
            raise HTTPException(status_code=400, detail=message)


@router.get("")
def list_ingredients(db: Connection = Depends(get_db)):
    return rows_to_dicts(db.execute(text("SELECT * FROM ingredients ORDER BY name")))


@router.get("/alerts")
def list_alerts(db: Connection = Depends(get_db)):
    """庫存警示：目前庫存 ≤ 補貨建議自動算出的補貨點的原料，
    以及因資料不足而不會警示的原料數。"""
    return inventory.stock_alerts(db)


@router.get("/{ingredient_id}")
def get_ingredient(ingredient_id: int, db: Connection = Depends(get_db)):
    return _get_or_404(db, ingredient_id)


@router.post("", status_code=201)
async def create_ingredient(
    payload: IngredientCreate, db: Connection = Depends(get_db)
):
    if not payload.name.strip() or not payload.unit.strip():
        raise HTTPException(status_code=400, detail="名稱與單位不可空白")
    if payload.current_stock < 0:
        raise HTTPException(status_code=400, detail="庫存不可為負數")
    values = {
        "name": payload.name.strip(),
        "unit": payload.unit.strip(),
        "current_stock": payload.current_stock,
        "is_unlimited": payload.is_unlimited,
    }
    # 有選群組才寫這個欄位，還沒跑 migration 的資料庫照常可以新增原料
    if payload.substitute_group_id is not None:
        _check_group(db, payload.substitute_group_id)
        values["substitute_group_id"] = payload.substitute_group_id
    columns = ", ".join(values)
    placeholders = ", ".join(f":{name}" for name in values)
    try:
        new_id = db.execute(
            text(
                f"INSERT INTO ingredients ({columns}) "
                f"VALUES ({placeholders}) RETURNING id"
            ),
            values,
        ).scalar_one()
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="原料名稱已存在")
    ingredient = _get_or_404(db, new_id)
    await inventory.broadcast_stock_events(db, manager, [new_id])
    return ingredient


@router.patch("/{ingredient_id}")
async def update_ingredient(
    ingredient_id: int,
    payload: IngredientUpdate,
    db: Connection = Depends(get_db),
):
    _get_or_404(db, ingredient_id)
    fields = payload.model_dump(exclude_unset=True)
    reason = fields.pop("stock_reason", None)
    purpose = fields.pop("stock_purpose", None)
    note = fields.pop("stock_note", None)
    if not fields:
        raise HTTPException(status_code=400, detail="沒有要更新的欄位")
    if fields.get("current_stock") is not None and fields["current_stock"] < 0:
        raise HTTPException(status_code=400, detail="庫存不可為負數")
    for name in ("name", "unit"):
        if name in fields:
            if not fields[name].strip():
                raise HTTPException(status_code=400, detail="名稱與單位不可空白")
            fields[name] = fields[name].strip()
    if "substitute_group_id" in fields:
        _check_group(db, fields["substitute_group_id"])
    _check_reorder_params(db, fields)

    # 庫存數字不直接寫：有改到就要選原因，和「庫存異動登錄」走同一個函式寫進異動紀錄
    new_stock = fields.pop("current_stock", None)
    try:
        if new_stock is not None:
            stock_moves.from_new_stock(
                db, ingredient_id, new_stock, reason=reason, purpose=purpose, note=note
            )
        if fields:
            sets = ", ".join(f"{name} = :{name}" for name in fields)
            db.execute(
                text(f"UPDATE ingredients SET {sets} WHERE id = :id"),
                {**fields, "id": ingredient_id},
            )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="原料名稱已存在")
    if "name" in fields or "unit" in fields:
        await manager.broadcast({"event": "ingredient_metadata", "ingredient_id": ingredient_id})
    await inventory.broadcast_stock_events(db, manager, [ingredient_id])
    return _get_or_404(db, ingredient_id)


@router.delete("/{ingredient_id}", status_code=204)
async def delete_ingredient(ingredient_id: int, db: Connection = Depends(get_db)):
    _get_or_404(db, ingredient_id)
    # recipes 設了 ON DELETE CASCADE，刪原料會一併移除相關配方項目
    db.execute(text("DELETE FROM ingredients WHERE id = :id"), {"id": ingredient_id})
    db.commit()
    await manager.broadcast(
        {"event": "ingredient_deleted", "ingredient_id": ingredient_id}
    )
