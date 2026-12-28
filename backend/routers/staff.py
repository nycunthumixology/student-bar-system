"""後台工作人員名單與帳號狀態。

停用後不能登入；刪除也不影響歷史紀錄（訂單與事件紀錄存的是名字快照）。
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from backend.auth import lock_accounts
from backend.database import claim_ready, get_db, rows_to_dicts
from backend.models import StaffCreate, StaffUpdate
from backend.ws import manager

router = APIRouter(prefix="/api/staff", tags=["staff"])

_NOT_READY = "資料庫還沒有工作人員名單，請先執行 init_db.py"


def _require(db: Connection) -> None:
    if not claim_ready(db):
        raise HTTPException(status_code=503, detail=_NOT_READY)


@router.get("")
def list_staff(active_only: bool = False, db: Connection = Depends(get_db)):
    """名單。active_only=true 只列啟用中的。"""
    if not claim_ready(db):
        return {"ready": False, "staff": []}
    where = "WHERE active" if active_only else ""
    return {
        "ready": True,
        "staff": rows_to_dicts(
            db.execute(text(f"""
                SELECT s.id, s.name, s.active, c.staff_id IS NOT NULL AS configured,
                       COALESCE(c.is_admin,false) AS is_admin,
                       c.verified_at IS NOT NULL AS verified
                FROM staff s LEFT JOIN staff_credentials c ON c.staff_id=s.id
                {where} ORDER BY s.active DESC, s.name
            """))
        ),
    }


@router.post("", status_code=201)
async def add_staff(payload: StaffCreate, db: Connection = Depends(get_db)):
    _require(db)
    name = payload.name.strip()
    if not name or len(name) > 40:
        raise HTTPException(status_code=400, detail="名字不可空白，最多 40 字")
    try:
        row = db.execute(
            text("INSERT INTO staff (name) VALUES (:n) RETURNING id, name, active"),
            {"n": name},
        ).mappings().one()
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="名單裡已經有這個名字")
    await manager.broadcast({"event": "staff_updated"})
    return dict(row)


@router.patch("/{staff_id}")
async def set_active(staff_id: int, payload: StaffUpdate, db: Connection = Depends(get_db)):
    """停用／重新啟用。"""
    _require(db)
    lock_accounts(db, staff_id)
    if not payload.active:
        db.execute(text("DELETE FROM staff_sessions WHERE staff_id=:id"), {"id": staff_id})
    row = db.execute(
        text("UPDATE staff SET active = :a WHERE id = :id RETURNING id, name, active"),
        {"a": payload.active, "id": staff_id},
    ).mappings().one_or_none()
    if row is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="找不到這個人")
    db.commit()
    await manager.broadcast({"event": "staff_updated"})
    return dict(row)


@router.delete("/{staff_id}", status_code=204)
async def delete_staff(staff_id: int, db: Connection = Depends(get_db)):
    _require(db)
    lock_accounts(db, staff_id)
    if not db.execute(text("DELETE FROM staff WHERE id = :id"), {"id": staff_id}).rowcount:
        db.rollback()
        raise HTTPException(status_code=404, detail="找不到這個人")
    db.commit()
    await manager.broadcast({"event": "staff_updated"})
