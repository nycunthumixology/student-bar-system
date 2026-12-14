"""補貨建議 API（後台「補貨建議」區塊用）。唯讀，只做 SELECT。"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.engine import Connection

from backend import reorder
from backend.database import get_db, reorder_ready, stock_ledger_ready

router = APIRouter(prefix="/api/reorder", tags=["reorder"])

# 畫面上說明用：用量包含哪些紀錄
_KIND_LABELS = {
    "sale_deduct": "營業扣除",
    "cancel_return": "取消加回",
    "non_sale_use": "非營業使用",
}


@router.get("")
def get_reorder(
    window: int = Query(reorder.DEFAULT_WINDOW, ge=1, le=90,
                        description="看最近幾個營業夜"),
    nights_per_year: float = Query(reorder.DEFAULT_NIGHTS_PER_YEAR, gt=0, le=366,
                                   description="一年營業幾晚"),
    min_nights: int = Query(reorder.MIN_NIGHTS, ge=1, le=90,
                            description="少於幾個營業夜顯示「資料不足」"),
    db: Connection = Depends(get_db),
):
    """每個原料的補貨建議。ready=false 代表資料庫還沒跑 init_db.py，畫面顯示提示即可。"""
    if min_nights > window:
        raise HTTPException(
            status_code=400, detail="「至少幾晚才計算」不能大於「最近幾個營業夜」"
        )
    base = {
        "window": window,
        "nights_per_year": nights_per_year,
        "min_nights": min_nights,
        "usage_kinds": [_KIND_LABELS.get(k, k) for k in reorder.USAGE_KINDS],
    }
    if not (stock_ledger_ready(db) and reorder_ready(db)):
        return {**base, "ready": False, "logged_nights": 0, "rows": []}
    return {
        **base,
        "ready": True,
        "logged_nights": len(reorder.logged_nights(db, window)),
        "rows": reorder.suggestions(db, window, nights_per_year, min_nights),
    }
