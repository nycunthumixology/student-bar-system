"""營業以外的庫存異動：非營業使用、進貨、盤點調整。

後台有兩個入口會改庫存：「庫存異動登錄」和原料管理的「編輯」直接改數字。
兩個入口都呼叫這裡的 record()，規則只有一份：

- 非營業使用：輸入用掉多少，或輸入剩下多少（二選一），庫存扣掉用掉的量；一定要選用途
    剩下多少：用送出當下的系統庫存換算，用掉 = 系統庫存 − 剩下，備註記「剩餘 X 換算」
    after_service  營業後社員用酒 → 補貨計算算進最近一次已經過去的營業夜
    other          社課／其他時段使用 → 補貨計算算進下一個營業夜
- 進貨：輸入買了多少（原料的單位，或「瓶」，要先填每瓶容量），庫存加上這個量
- 盤點調整：輸入盤點後的實際數量，系統算出和原本庫存的差額並記錄（沒差也記一筆）

每一筆都寫進 stock_movements（時間、類型、數量正負、用途、備註）。
營業時的扣料與取消加回是下單／取消時自動記的，不走這裡。
"""

import math

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection

from backend.business_day import TODAY_SQL, business_date_sql
from backend.database import manual_moves_ready
from backend.inventory import log_movement

KINDS = {"non_sale_use": "非營業使用", "purchase": "進貨", "stock_adjust": "盤點調整"}
PURPOSES = {"after_service": "營業後社員用酒", "other": "社課／其他時段使用"}

# 營業夜＝有營業扣料紀錄的營業日（凌晨 5 點換日）
SALE_KINDS = ("sale_deduct", "cancel_return")


def _fmt(n: float) -> str:
    return str(float(round(n, 3))).removesuffix(".0")


def has_business_night(conn: Connection) -> bool:
    """到目前這個營業日為止，有沒有任何營業夜（「營業後社員用酒」要有一晚可以歸）。"""
    bd = business_date_sql("created_at")
    return bool(conn.execute(
        text(f"SELECT EXISTS (SELECT 1 FROM stock_movements "
             f"WHERE kind = ANY(:k) AND {bd} <= {TODAY_SQL})"),
        {"k": list(SALE_KINDS)},
    ).scalar())


def record(conn: Connection, ingredient_id: int, *, kind: str | None,
           amount: float | None, bottles: bool = False, purpose: str | None = None,
           note: str | None = None, remaining: float | None = None) -> dict:
    """登錄一筆非營業使用／進貨／盤點調整，改庫存並寫進異動紀錄（未 commit）。

    amount 的意思依類型不同：非營業使用是「用掉多少」、進貨是「買了多少」、
    盤點調整是「盤點後的實際數量」。bottles=True 表示 amount（或 remaining）的單位是瓶。
    remaining 只用於非營業使用，和 amount 二選一：用鎖住後的系統庫存算出用掉多少，
    不採用前端算的結果。不合規則一律 400／409，什麼都不改。
    """
    if not manual_moves_ready(conn):
        raise HTTPException(
            status_code=503, detail="資料庫還沒有庫存異動登錄需要的欄位，請先執行 init_db.py"
        )
    if kind not in KINDS:
        raise HTTPException(status_code=400, detail="請選擇類型（非營業使用／進貨／盤點調整）")
    if kind == "non_sale_use":
        if amount is not None and remaining is not None:
            raise HTTPException(status_code=400, detail="用掉多少和剩下多少只能填一個")
        if amount is None and remaining is None:
            raise HTTPException(status_code=400, detail="請輸入用掉多少或剩下多少")
    elif remaining is not None:
        raise HTTPException(status_code=400, detail="只有非營業使用可以填剩下多少")
    given = remaining if remaining is not None else amount
    if given is None or not math.isfinite(given):
        raise HTTPException(status_code=400, detail="請輸入數量")
    if remaining is not None and remaining < 0:
        raise HTTPException(status_code=400, detail="剩下的量不可為負數")

    ing = conn.execute(
        text("SELECT id, name, unit, current_stock, is_unlimited, bottle_ml "
             "FROM ingredients WHERE id = :id FOR UPDATE"),
        {"id": ingredient_id},
    ).mappings().one_or_none()
    if ing is None:
        raise HTTPException(status_code=404, detail="找不到這項原料")
    if ing["is_unlimited"]:
        raise HTTPException(status_code=400, detail="無限制供應的原料不記庫存")

    if bottles:
        if not ing["bottle_ml"]:
            raise HTTPException(
                status_code=400,
                detail=f"「{ing['name']}」還沒填每瓶容量，請直接輸入 {ing['unit']}，"
                       "或先在原料編輯裡填每瓶容量",
            )
        if amount is not None:
            amount = amount * ing["bottle_ml"]

    before = ing["current_stock"]
    unit = ing["unit"]
    from_remaining = None
    if remaining is not None:
        # 用掉 = 送出當下（已鎖住）的系統庫存 − 剩下
        left = remaining * ing["bottle_ml"] if bottles else remaining
        if round(left, 3) > round(before, 3):
            raise HTTPException(
                status_code=409, detail="剩下的比系統庫存多，請改用盤點調整或進貨"
            )
        if round(left, 3) == round(before, 3):
            raise HTTPException(
                status_code=409,
                detail=f"剩下的和系統庫存（{_fmt(before)} {unit}）一樣，等於沒有用掉，不用登記",
            )
        amount = before - left
        from_remaining = (f"剩餘 {_fmt(remaining)} 瓶（{_fmt(left)} {unit}）換算" if bottles
                          else f"剩餘 {_fmt(left)} {unit} 換算")
    if kind == "non_sale_use":
        if amount <= 0:
            raise HTTPException(status_code=400, detail="用掉的量要大於 0")
        if purpose not in PURPOSES:
            raise HTTPException(
                status_code=400, detail="請選擇用途（營業後社員用酒／社課／其他時段使用）"
            )
        if purpose == "after_service" and not has_business_night(conn):
            raise HTTPException(
                status_code=400,
                detail="系統還沒有任何營業夜紀錄，請改選「社課／其他時段使用」",
            )
        if amount > before + 1e-9:
            raise HTTPException(
                status_code=409,
                detail=f"庫存只剩 {_fmt(before)} {unit}，用量超過庫存。"
                       "請先用「盤點調整」修正成實際數量",
            )
        delta = -amount
    elif kind == "purchase":
        if amount <= 0:
            raise HTTPException(status_code=400, detail="進貨的量要大於 0")
        delta = amount
        purpose = None
    else:  # stock_adjust
        if amount < 0:
            raise HTTPException(status_code=400, detail="盤點後的數量不可為負數")
        delta = amount - before
        purpose = None

    note = (note or "").strip()
    if from_remaining:
        note = f"{from_remaining}；{note}" if note else from_remaining
    note = note[:200] or None
    after = round(before + delta, 3)
    conn.execute(
        text("UPDATE ingredients SET current_stock = :after WHERE id = :id"),
        {"after": after, "id": ingredient_id},
    )
    log_movement(
        conn, ingredient_id=ingredient_id, name=ing["name"], unit=unit,
        quantity=delta, kind=kind, note=note, purpose=purpose,
    )
    return {
        "ingredient_id": ingredient_id, "name": ing["name"], "unit": unit,
        "kind": kind, "purpose": purpose, "before": before, "after": after,
        "delta": round(delta, 3), "note": note,
    }


def from_new_stock(conn: Connection, ingredient_id: int, new_stock: float, *,
                   reason: str | None, purpose: str | None, note: str | None) -> dict | None:
    """原料管理「編輯」直接改庫存數字時用：把「新的數字」換算成 record() 的輸入。

    沒有改到數字就什麼都不做（回 None）。改了就一定要選原因，不預設。
    """
    current = conn.execute(
        text("SELECT current_stock FROM ingredients WHERE id = :id"), {"id": ingredient_id}
    ).scalar()
    if current is None or round(new_stock, 3) == round(current, 3):
        return None
    if reason not in KINDS:
        raise HTTPException(
            status_code=400,
            detail="改了庫存數量，請選擇原因（非營業使用／進貨／盤點調整）",
        )
    if reason == "non_sale_use":
        if new_stock > current:
            raise HTTPException(status_code=400, detail="非營業使用只能讓庫存變少")
        amount = current - new_stock
    elif reason == "purchase":
        if new_stock < current:
            raise HTTPException(status_code=400, detail="進貨只能讓庫存變多")
        amount = new_stock - current
    else:
        amount = new_stock
    return record(conn, ingredient_id, kind=reason, amount=amount,
                  purpose=purpose, note=note)


def recent(conn: Connection, limit: int = 20) -> list[dict]:
    """最近的非營業使用／進貨／盤點調整，新的在前（登錄頁下方的清單）。"""
    from backend.database import rows_to_dicts

    if not manual_moves_ready(conn):
        return []
    rows = rows_to_dicts(conn.execute(
        text("SELECT id, ingredient_id, ingredient_name, unit, quantity, kind, purpose, "
             "note, created_at FROM stock_movements WHERE kind = ANY(:k) "
             "ORDER BY id DESC LIMIT :n"),
        {"k": list(KINDS), "n": limit},
    ))
    for r in rows:
        r["kind_label"] = KINDS[r["kind"]]
        r["purpose_label"] = PURPOSES.get(r["purpose"]) if r["purpose"] else None
    return rows
