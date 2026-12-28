"""訂單事件紀錄（order_events）：誰在什麼時候對哪張單做了什麼。

開始製作、完成、送達、取消、退回、改由別人做、延後、延後結束都記在這裡。
後台訂單總覽的「紀錄」就是讀這張表。
"""

from sqlalchemy import text
from sqlalchemy.engine import Connection

from backend.database import _column_exists, rows_to_dicts, table_exists

# 沒帶名字時記這個（例如舊版頁面、或直接打 API）
UNKNOWN_ACTOR = "未記錄"
# 舊請求使用的預設稱呼，已登入時以帳號姓名為準
WAITER = "服務生"

EVENT_LABELS = {
    "create": "建立訂單", "edit": "修改訂單", "payment": "變更付款",
    "start": "開始製作",
    "complete": "完成",
    "deliver": "送達",
    "cancel": "取消",
    "revert": "退回上一步",
    "takeover": "改由別人做",
    "delay": "延後出酒",
    "resume": "延後結束",
}

# 狀態推進時對應的事件
STATUS_EVENT = {
    "preparing": "start",
    "completed": "complete",
    "delivered": "deliver",
    "cancelled": "cancel",
}


def clean_actor(actor: str | None) -> str:
    """名字去頭尾空白、截到 40 字；沒帶就記「未記錄」。"""
    name = (actor or "").strip()[:40]
    return name or UNKNOWN_ACTOR


def ready(conn: Connection) -> bool:
    """可以寫有 detail 的事件嗎（還沒跑 init_db.py 的資料庫沒有這張表或欄位）。"""
    return table_exists(conn, "order_events") and _column_exists(
        conn, "order_events", "detail"
    )


def log_event(conn: Connection, *, group_id: int, event_type: str, from_status: str,
              to_status: str, actor: str | None, detail: str | None = None,
              item_id: int | None = None, created_at=None) -> None:
    """記一筆事件（未 commit）。資料庫還沒升級時默默略過，不擋住營業動作。

    退回例外：退回一定要留紀錄，那條路徑自己會先檢查（見 orders._log_revert）。
    """
    if not ready(conn):
        return
    conn.execute(
        text(
            """
            INSERT INTO order_events
                (group_id, item_id, event_type, from_status, to_status, actor, detail,
                 created_at)
            VALUES (:group_id, :item_id, :event_type, :from_status, :to_status, :actor,
                    :detail, COALESCE(CAST(:created_at AS timestamptz), NOW()))
            """
        ),
        {
            "group_id": group_id, "item_id": item_id, "event_type": event_type,
            "from_status": from_status, "to_status": to_status,
            "actor": clean_actor(actor), "detail": detail, "created_at": created_at,
        },
    )


def list_events(conn: Connection, group_id: int) -> list[dict]:
    """一張訂單的事件紀錄，舊到新。"""
    if not table_exists(conn, "order_events"):
        return []
    detail = "detail" if _column_exists(conn, "order_events", "detail") else "NULL AS detail"
    rows = rows_to_dicts(
        conn.execute(
            text(
                f"SELECT id, item_id, event_type, from_status, to_status, actor, {detail}, "
                "created_at FROM order_events WHERE group_id = :g ORDER BY created_at, id"
            ),
            {"g": group_id},
        )
    )
    for row in rows:
        row["label"] = EVENT_LABELS.get(row["event_type"], row["event_type"])
        # 認領功能之前的退回紀錄只知道是吧台頁送出的
        if row["actor"] == "bar":
            row["actor"] = "吧台（未記錄名字）"
    return rows


def record_action(db, ids, event, status):
    from backend.auth import identity
    user = identity.get()
    if user and ready(db):
        db.execute(text("""
            INSERT INTO order_events(group_id,event_type,from_status,to_status,actor)
            SELECT unnest(CAST(:ids AS integer[])), :event, :status, :status, :name
        """), {"ids": ids, "event": event, "status": status, "name": user["name"]})
