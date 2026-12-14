"""庫存異動登錄 API（後台：非營業使用、進貨、盤點調整）。規則在 backend/stock_moves.py。"""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.engine import Connection

from backend import inventory, stock_moves
from backend.database import get_db
from backend.ws import manager

router = APIRouter(prefix="/api/stock-movements", tags=["stock-movements"])


class ManualMovementIn(BaseModel):
    ingredient_id: int
    kind: Optional[str] = None      # non_sale_use／purchase／stock_adjust，不預設
    amount: Optional[float] = None  # 用掉多少／買了多少／盤點後的實際數量
    remaining: Optional[float] = None  # 非營業使用才可填：剩下多少（和 amount 二選一）
    unit: Optional[str] = None      # "bottle"：amount 以瓶計；其他或不帶：原料自己的單位
    purpose: Optional[str] = None   # 非營業使用才要：after_service／other，不預設
    note: Optional[str] = None


@router.get("")
def recent_movements(limit: int = Query(20, ge=1, le=100), db: Connection = Depends(get_db)):
    """最近的非營業使用／進貨／盤點調整，新的在前。"""
    return stock_moves.recent(db, limit)


@router.post("", status_code=201)
async def add_movement(payload: ManualMovementIn, db: Connection = Depends(get_db)):
    result = stock_moves.record(
        db, payload.ingredient_id, kind=payload.kind, amount=payload.amount,
        bottles=payload.unit == "bottle", purpose=payload.purpose, note=payload.note,
        remaining=payload.remaining,
    )
    db.commit()
    await inventory.broadcast_stock_events(db, manager, [payload.ingredient_id])
    return result
