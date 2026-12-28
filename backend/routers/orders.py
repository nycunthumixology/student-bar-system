"""訂單 API：一張訂單（order_group）可含多個品項（order_items）。

狀態與時間戳記在訂單層級。各品項也有自己的狀態，吧台可以單獨切換；
訂單狀態一律取「最落後的品項」，所有品項都做完才算完成。
"""

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection

from backend import auth, cart, delays, inventory, order_log, substitutions
from backend.business_day import TODAY_SQL, business_date_sql
from backend.database import (
    claim_ready, engine,
    get_db,
    row_to_dict,
    rows_to_dicts,
    stock_ledger_ready,
    table_exists,
)
from backend.models import (
    ActorIn, Cart,
    DelayIn,
    OrderCreate,
    OrderEdit,
    OrderItemIn,
    OrderPaymentUpdate,
    OrderStatusUpdate,
)
from backend.ws import manager

router = APIRouter(prefix="/api/orders", tags=["orders"])

# 合法的狀態流轉：new → preparing → completed → delivered，途中可取消
ALLOWED_TRANSITIONS = {
    "new": {"preparing", "cancelled"},
    "preparing": {"completed", "cancelled"},
    "completed": {"delivered", "cancelled"},
    "delivered": set(),
    "cancelled": set(),
}

# 訂單狀態取最落後的品項，所以每個階段有先後順序
STAGE_ORDER = ["new", "preparing", "completed", "delivered"]

# 「退回上一個狀態」的對照。刻意另外列一份而不是放寬 ALLOWED_TRANSITIONS，
# 前進的規則完全不受影響，而且退回一次只能退一步，不能任意跳。
# 還能改桌號的狀態：送到客人手上（或取消）之後就不能再改了。
# 品項的限制更嚴，只有 new 能改，見 edit_order。
EDITABLE_TABLE_STATUSES = {"new", "preparing", "completed"}

REVERT_TARGET = {
    "preparing": "new",
    "completed": "preparing",
    # 已送達也可以退，但只限當日訂單（見 _ensure_same_day），
    # 以免動到已經結算過的日子
    "delivered": "completed",
}

# 只有從這些狀態退回時才檢查是不是當日訂單
REVERT_TODAY_ONLY = {"delivered"}

# 進入某狀態時要蓋上的時間戳欄位
STATUS_TIMESTAMP = {
    "preparing": "started_at",
    "completed": "completed_at",
    "delivered": "delivered_at",
}

# 營業日（凌晨 5 點換日）的定義集中在 backend/business_day.py，全系統共用
_BUSINESS_DATE = business_date_sql("placed_at")
_TODAY_BUSINESS_DATE = TODAY_SQL

_SELECT_GROUP = (
    "SELECT *, "
    f"{_BUSINESS_DATE} AS business_date, "
    f"({_BUSINESS_DATE} = {_TODAY_BUSINESS_DATE}) AS is_current_business_day "
    "FROM order_groups"
)


def _items_of(db: Connection, group_ids: list[int]) -> dict[int, list[dict]]:
    """一次撈出多張訂單的品項，避免逐張查詢。"""
    if not group_ids:
        return {}
    rows = rows_to_dicts(
        db.execute(
            text(
                """
                SELECT i.id, i.group_id, i.drink_id, d.name AS drink_name,
                       i.quantity, i.special_request, i.status, i.unit_price
                FROM order_items i JOIN drinks d ON d.id = i.drink_id
                WHERE i.group_id = ANY(:ids)
                ORDER BY i.id
                """
            ),
            {"ids": group_ids},
        )
    )
    # 每杯的換酒紀錄（沒換就是空陣列；還沒有換酒表的資料庫也是空陣列）
    swaps = substitutions.load(db, [row["id"] for row in rows])
    grouped: dict[int, list[dict]] = {gid: [] for gid in group_ids}
    for row in rows:
        row["substitutions"] = swaps.get(row["id"], [])
        grouped[row.pop("group_id")].append(row)
    return grouped


def _reverts_of(db: Connection, group_ids: list[int]) -> dict[int, int]:
    """一次撈出多張訂單被退回過幾次（唯讀，只讀 order_events）。

    外場的待送達卡片用它顯示「已退回」標記。

    這是訂單查詢的必經之路，而 order_events 是後來才加的表。還沒跑過
    init_db.py 的資料庫沒有這張表，所以先用 to_regclass 探一次路：表不在
    就當成沒人退回過，訂單照常列出，只是少了「已退回」標記。
    不用 try/except 接——PostgreSQL 一旦報錯，整個交易就變成 aborted，
    後面的查詢全部跟著失敗，吞掉例外救不回來。
    """
    if not group_ids or not table_exists(db, "order_events"):
        return {}
    rows = db.execute(
        text(
            "SELECT group_id, COUNT(*) AS n FROM order_events "
            "WHERE event_type = 'revert' AND group_id = ANY(:ids) "
            "GROUP BY group_id"
        ),
        {"ids": group_ids},
    ).fetchall()
    return {r.group_id: r.n for r in rows}


def _with_items(db: Connection, groups: list[dict]) -> list[dict]:
    items = _items_of(db, [g["id"] for g in groups])
    reverts = _reverts_of(db, [g["id"] for g in groups])
    # 延後出酒：andon_restart_at 是這一站逾時重新計時的起點（在未來＝延後中），
    # delay 是正在延後的那一筆。前端算逾時一律用 common.js 的 orderAndonState
    pauses = delays.delay_info(db, [g["id"] for g in groups])
    for group in groups:
        group["revert_count"] = reverts.get(group["id"], 0)
        group.setdefault("claimed_by", None)  # 還沒跑 migration 的資料庫沒有這個欄位
        pause = pauses.get(group["id"], {})
        group["andon_restart_at"] = pause.get("andon_restart_at")
        group["delay"] = pause.get("delay")
        group["items"] = items.get(group["id"], [])
        group["item_count"] = len(group["items"])
        group["total_quantity"] = sum(i["quantity"] for i in group["items"])
        # 一眼看得出內容，吧台與經理的清單都用得到
        group["summary"] = " | ".join(
            f"{i['drink_name']} x{i['quantity']}" for i in group["items"]
        )
    return groups


def _get_or_404(db: Connection, group_id: int, *, lock=False) -> dict:
    row = db.execute(
        text(_SELECT_GROUP + " WHERE id = :id" + (" FOR UPDATE" if lock else "")), {"id": group_id}
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="找不到這筆訂單")
    return _with_items(db, [row_to_dict(row)])[0]


@router.get("")
def list_orders(
    status: Optional[str] = None,
    table_number: Optional[str] = None,  # 文字桌號：「3」「吧台」「站位」
    payment_status: Optional[str] = None,  # 'paid' / 'unpaid'
    today: bool = False,
    business_day: bool = False,
    bar_queue: bool = False,
    db: Connection = Depends(get_db),
):
    """訂單列表，可用 ?status=new&table_number=3&payment_status=paid&today=true 過濾。

    today=true 只回傳本營業日（凌晨 5 點換日）的訂單，後台儀表板用它做到
    「換日後顯示歸零」；
    吧台與服務生不加這個條件，跨過午夜還沒做完的訂單才不會從佇列消失。

    payment_status 是吧台頁在用的：客人在櫃檯付完錢才點單，所以吧台只做
    已付款的單。前端也會自己再濾一次，兩邊都擋住。
    """
    conditions, params = [], {}
    if status is not None:
        conditions.append("status = :status")
        params["status"] = status
    if table_number is not None:
        conditions.append("table_number = :table_number")
        params["table_number"] = table_number
    if payment_status is not None:
        if payment_status not in ("paid", "unpaid"):
            raise HTTPException(
                status_code=400, detail=f"未知付款狀態: {payment_status}"
            )
        conditions.append("payment_status = :payment_status")
        params["payment_status"] = payment_status
    if bar_queue:
        conditions.append("status IN ('new', 'preparing') AND payment_status = 'paid'")
    if today:
        conditions.append(f"{_BUSINESS_DATE} = {_TODAY_BUSINESS_DATE}")
    if business_day:
        # 本營業日的單，外加任何還沒結清的（未送達或未付款）——
        # 前一晚沒處理完的單不能因為換日就從畫面上消失，不然永遠掛著。
        conditions.append(
            f"({_BUSINESS_DATE} = {_TODAY_BUSINESS_DATE}"
            " OR status NOT IN ('delivered', 'cancelled')"
            " OR payment_status = 'unpaid')"
        )
    sql = _SELECT_GROUP
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY placed_at ASC, id ASC"
    return _with_items(db, rows_to_dicts(db.execute(text(sql), params)))


@router.get("/{group_id}")
def get_order(group_id: int, db: Connection = Depends(get_db)):
    return _get_or_404(db, group_id)


# ---------- 建立與修改 ----------
def _validate_items(db: Connection, items: list[OrderItemIn]) -> None:
    if not items:
        raise HTTPException(status_code=400, detail="訂單至少要有一個品項")
    drinks = {r.id: r for r in db.execute(
        text("SELECT id, name, is_available FROM drinks WHERE id = ANY(:ids)"),
        {"ids": sorted({item.drink_id for item in items})}
    )}
    for item in items:
        if item.quantity < 1:
            raise HTTPException(status_code=400, detail="每個品項數量至少為 1")
        drink = drinks.get(item.drink_id)
        if drink is None:
            raise HTTPException(status_code=404, detail="找不到這杯飲料")
        if not drink.is_available:
            raise HTTPException(status_code=409, detail=f"「{drink.name}」目前停售")


def _resolve_swaps(db: Connection, items: list[OrderItemIn]) -> list[list[dict]]:
    """逐杯驗證換酒要求（不合規則就 400），回傳每杯要存的換酒紀錄。"""
    return [substitutions.resolve(db, item.drink_id, item.substitutions) for item in items]


def _insert_and_deduct(
    db: Connection, group_id: int, items: list[OrderItemIn],
    swaps: list[list[dict]], note: str,
) -> list[int]:
    """逐杯寫入品項、存換酒紀錄、扣庫存並記進庫存異動紀錄（未 commit）。

    任何一杯缺料就整張訂單拒收：rollback 會把這次寫入的訂單、品項、
    換酒紀錄和已經扣掉的料一起撤回。
    """
    ledger = stock_ledger_ready(db)
    affected: list[int] = []
    for item, resolved in zip(items, swaps):
        # unit_price 直接從 drinks 取當下的售價存成快照，
        # 之後改售價不會影響已經成立的訂單；沒定價就是 NULL
        item_id = db.execute(
            text(
                "INSERT INTO order_items "
                "(group_id, drink_id, quantity, special_request, unit_price"
                + (", stock_logged" if ledger else "") + ") "
                "SELECT :group_id, :drink_id, :quantity, :special_request, d.price"
                + (", TRUE" if ledger else "") + " "
                "FROM drinks d WHERE d.id = :drink_id RETURNING id"
            ),
            {
                "group_id": group_id,
                "drink_id": item.drink_id,
                "quantity": item.quantity,
                "special_request": item.special_request,
            },
        ).scalar_one()
        substitutions.save(db, item_id, resolved)
        ids, shortages = inventory.deduct_item(
            db, drink_id=item.drink_id, quantity=item.quantity,
            swaps={s["from_ingredient_id"]: s["to_ingredient_id"] for s in resolved},
            group_id=group_id, order_item_id=item_id, log=ledger, note=note,
        )
        if shortages:
            db.rollback()
            raise HTTPException(
                status_code=409, detail="庫存不足：" + "；".join(shortages)
            )
        affected.extend(ids)
    return list(dict.fromkeys(affected))


def _restore_items(
    db: Connection, group_id: int, items: list[dict], note: str
) -> list[int]:
    """把這幾杯扣掉的料加回庫存（未 commit）。

    照庫存異動紀錄加回實際扣掉的量，換過酒的就加回換上的那一支；
    已經取消過的杯子不會再加回第二次。細節見 inventory.restore_item。
    """
    ledger = stock_ledger_ready(db)
    restored: list[int] = []
    for item in items:
        restored.extend(
            inventory.restore_item(db, item, group_id=group_id, ledger=ledger, note=note)
        )
    return list(dict.fromkeys(restored))


@router.post("/preflight")
def check_cart(payload: Cart, db: Connection = Depends(get_db)):
    cups, _, _ = cart.plan(db, payload)
    return {"cups": len(cups)}


def _submit_cart(payload):
    with engine.begin() as db:
        return cart.submit(db, payload)


@router.post("/batch", status_code=201)
async def submit_cart(payload: Cart):
    ids, affected = await asyncio.to_thread(_submit_cart, payload)
    await manager.broadcast({"event": "order_batch_created", "group_ids": ids})
    await inventory.notify_stock(manager, affected)
    return {"group_ids": ids}


@router.post("", status_code=201)
async def create_order(payload: OrderCreate):
    order, affected = await asyncio.to_thread(_create_order, payload)
    await manager.broadcast({"event": "order_created", "order": order})
    await inventory.notify_stock(manager, affected)
    return order


def _create_order(payload):
    with engine.begin() as db:
        return _insert_order(db, payload)


def _insert_order(db, payload):
    """建立訂單。客人是在櫃檯付完錢才點單，所以建立即已付款。

    付款狀態和訂單在同一個 INSERT 裡決定，和扣庫存、寫品項同屬一個
    transaction——不會出現「單建好了但沒標記付款」的半成品，吧台也就不會
    看到還沒收到錢的單。payment_status / payment_completed_at 兩個欄位沿用
    原本的，沒有新增欄位，舊訂單的值原封不動。
    """
    _validate_items(db, payload.items)
    swaps = _resolve_swaps(db, payload.items)

    group_id = db.execute(
        text(
            "INSERT INTO order_groups "
            "(table_number, payment_status, payment_completed_at) "
            "VALUES (:table_number, 'paid', NOW()) "
            "RETURNING id"
        ),
        {"table_number": payload.table_number},
    ).scalar_one()
    affected = _insert_and_deduct(db, group_id, payload.items, swaps, note="下單")
    order_log.record_action(db, [group_id], "create", "new")
    return _get_or_404(db, group_id), affected


def _items_differ(current: list[dict], incoming: list[OrderItemIn]) -> bool:
    """送出的品項和訂單現有的內容是不是真的不一樣。

    看飲品、數量、備註、換酒四件事，順序不算差異（同樣兩杯調換位置不是修改）。
    備註的空字串和 None 視為相同，免得前端送 "" 就被當成改過。
    下單後透過「修改訂單」改了換酒也算修改；下單時就選好的換酒不經過這裡。
    """

    def key(drink_id, quantity, note, swaps):
        # 備註統一成字串，None 和 "" 一樣，排序時也才不會拿 None 去比字串
        return (drink_id, quantity, (note or "").strip(), tuple(sorted(swaps)))

    now = sorted(
        key(i["drink_id"], i["quantity"], i["special_request"],
            [(s["from_ingredient_id"], s["to_ingredient_id"]) for s in i["substitutions"]])
        for i in current
    )
    new = sorted(
        key(i.drink_id, i.quantity, i.special_request,
            [(s.from_ingredient_id, s.to_ingredient_id) for s in i.substitutions])
        for i in incoming
    )
    return now != new


@router.patch("/{group_id}")
async def edit_order(
    group_id: int, payload: OrderEdit, db: Connection = Depends(get_db)
):
    """服務生修改訂單（桌號／品項）。

    品項只有還沒進入製作的訂單可以改（庫存已經扣了，吧台也可能開始調了）；
    桌號到送達前都還能改——客人換位子跟服務生按錯一樣常見，而且改桌號不影響
    庫存與製作內容。

    edit_count 是輸入錯誤率的量測依據，所以只有品項或備註真的變了才 +1：
    單純把客人換個位子不算服務生填錯。同一次連品項一起改就照常 +1。
    帶了 items 就整組取代，庫存先全部退回再依新內容重扣。
    """
    order = _get_or_404(db, group_id, lock=True)
    if payload.items is not None and order["status"] != "new":
        raise HTTPException(
            status_code=409,
            detail=f"訂單已是「{order['status']}」狀態，品項無法再修改",
        )
    if order["status"] not in EDITABLE_TABLE_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"訂單已是「{order['status']}」狀態，無法修改",
        )

    fields = payload.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="沒有要修改的欄位")

    items_changed = payload.items is not None and _items_differ(
        order["items"], payload.items
    )

    affected: list[int] = []
    if payload.items is not None:
        _validate_items(db, payload.items)
        swaps = _resolve_swaps(db, payload.items)
        # 先照紀錄把舊品項扣掉的料加回，再換成新品項重扣；同一個 transaction，
        # 新內容缺料時 rollback 會連加回的部分一起撤銷，庫存回到修改前
        restored = _restore_items(db, group_id, order["items"], note="修改訂單")
        db.execute(
            text("DELETE FROM order_items WHERE group_id = :id"), {"id": group_id}
        )
        deducted = _insert_and_deduct(db, group_id, payload.items, swaps, note="修改訂單")
        affected = list(dict.fromkeys(restored + deducted))

    sets = []
    params = {"id": group_id}
    if items_changed:
        sets.append("edit_count = edit_count + 1")
    if payload.table_number is not None:
        sets.append("table_number = :table_number")
        params["table_number"] = payload.table_number
    if sets:  # 只改桌號又送出同一組品項時，這裡可能完全沒有要更新的欄位
        db.execute(
            text(f"UPDATE order_groups SET {', '.join(sets)} WHERE id = :id"), params
        )
    order_log.record_action(db, [group_id], "edit", order["status"])
    db.commit()

    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    if affected:
        await inventory.broadcast_stock_events(db, manager, affected)
    return updated


# ---------- 狀態流轉 ----------
def _sync_group_status(db: Connection, group_id: int, current: str) -> str:
    """依品項狀態重算訂單狀態，需要時補上時間戳。

    取最落後的品項：三杯裡有一杯還沒開始做，整張訂單就還是新單。
    全部取消才算整張取消。
    """
    rows = db.execute(
        text("SELECT status FROM order_items WHERE group_id = :id"), {"id": group_id}
    ).fetchall()
    active = [r.status for r in rows if r.status != "cancelled"]
    target = "cancelled" if not active else min(active, key=STAGE_ORDER.index)
    if target == current:
        return current

    sets = ["status = :status"]
    # 只在第一次進入該階段時蓋時間戳，之後品項狀態再變動也不覆寫
    if target in STATUS_TIMESTAMP:
        column = STATUS_TIMESTAMP[target]
        sets.append(f"{column} = COALESCE({column}, NOW())")
    # 往回退時，把「比新狀態更後面」的階段時間戳清掉。
    # 重新推進時上面的 COALESCE 會蓋上新的時間，誤觸不會污染製作時間的計算。
    # 前進時這段不會執行，原本的行為完全不變。
    if (
        current in STAGE_ORDER
        and target in STAGE_ORDER
        and STAGE_ORDER.index(target) < STAGE_ORDER.index(current)
    ):
        for stage in STAGE_ORDER[STAGE_ORDER.index(target) + 1 :]:
            if stage in STATUS_TIMESTAMP:
                sets.append(f"{STATUS_TIMESTAMP[stage]} = NULL")
    db.execute(
        text(f"UPDATE order_groups SET {', '.join(sets)} WHERE id = :id"),
        {"status": target, "id": group_id},
    )
    return target


def _after_transition(db: Connection, group_id: int, before: str, after: str,
                      actor: Optional[str]) -> None:
    """訂單狀態變了之後：結束延後、記下認領人（未 commit）。

    - 新訂單開始製作（含直接跳到後面）：延後自動結束；進入製作中就記下認領人
    - 待送達送出：延後自動結束
    - 取消：延後自動結束
    """
    if before == after:
        return
    if after == "cancelled":
        delays.end_active(db, group_id, before, "cancelled", actor)
    elif before == "new":
        delays.end_active(db, group_id, before, "started", actor)
    elif before == "completed" and after == "delivered":
        delays.end_active(db, group_id, before, "delivered", actor)
    if before == "new" and after == "preparing" and claim_ready(db):
        name = order_log.clean_actor(actor)
        db.execute(
            text("UPDATE order_groups SET claimed_by = :name, claimed_at = NOW() "
                 "WHERE id = :id"),
            {"name": None if name == order_log.UNKNOWN_ACTOR else name, "id": group_id},
        )


def _clear_claim_if_new(db: Connection, group_id: int, status: str) -> None:
    """退回到新訂單時清掉認領人：卡片回到新訂單欄，不能還寫著某某製作中。
    是誰按的、誰認領過，事件紀錄裡都還查得到。"""
    if status == "new" and claim_ready(db):
        db.execute(
            text("UPDATE order_groups SET claimed_by = NULL, claimed_at = NULL "
                 "WHERE id = :id"),
            {"id": group_id},
        )


def _revert_target(status: str) -> str:
    """回傳可以退回的上一個狀態；不能退就直接回 409。"""
    target = REVERT_TARGET.get(status)
    if target is None:
        raise HTTPException(
            status_code=409, detail=f"「{status}」沒有可以退回的上一個狀態"
        )
    return target


def _ensure_same_day(db: Connection, group_id: int, status: str) -> None:
    """已送達的訂單只允許本營業日內退回，避免改到已經結算過的資料。"""
    if status not in REVERT_TODAY_ONLY:
        return
    today = db.execute(
        text(
            f"SELECT {_BUSINESS_DATE} = {_TODAY_BUSINESS_DATE} "
            "FROM order_groups WHERE id = :id"
        ),
        {"id": group_id},
    ).scalar()
    if not today:
        raise HTTPException(
            status_code=409, detail="只有當日的訂單可以從「已送達」退回"
        )


def _log_revert(
    db: Connection,
    group_id: int,
    item_id: Optional[int],
    from_status: str,
    to_status: str,
    before: dict,
    actor: str,
) -> None:
    """把退回動作寫進 order_events，連同即將被清掉的時間戳。

    這是獨立的誤觸追蹤，不會動到 order_groups.edit_count
    （那個算的是服務生的輸入錯誤率，兩個指標不要混在一起）。

    這張表是後來才加的，沒跑過 init_db.py 的資料庫沒有它。退回一定要留紀錄，
    所以這裡不像 _reverts_of 那樣默默略過，而是明說要跑 migration。
    """
    if not table_exists(db, "order_events"):
        raise HTTPException(
            status_code=503,
            detail="資料庫還沒有 order_events 表，請先執行 init_db.py 再使用退回功能",
        )
    db.execute(
        text(
            """
            INSERT INTO order_events
                (group_id, item_id, event_type, from_status, to_status,
                 prev_started_at, prev_completed_at, prev_delivered_at, actor)
            VALUES (:group_id, :item_id, 'revert', :from_status, :to_status,
                    :prev_started_at, :prev_completed_at, :prev_delivered_at, :actor)
            """
        ),
        {
            "group_id": group_id,
            "item_id": item_id,
            "from_status": from_status,
            "to_status": to_status,
            "prev_started_at": before.get("started_at"),
            "prev_completed_at": before.get("completed_at"),
            "prev_delivered_at": before.get("delivered_at"),
            "actor": actor,
        },
    )


@router.patch("/{group_id}/revert")
async def revert_status(
    group_id: int,
    payload: Optional[ActorIn] = None,
    db: Connection = Depends(get_db),
):
    """把整張訂單退回上一個狀態（製作中→新訂單、待送達→製作中）。

    已送達不能退。庫存不受影響：扣料只在建立訂單時發生，
    退料只在「還沒開工就取消」時發生，狀態前後移動都不碰庫存。
    """
    order = _get_or_404(db, group_id, lock=True)
    current = order["status"]
    target = _revert_target(current)
    _ensure_same_day(db, group_id, current)

    # 走在前面的品項一起退回來，落後的維持原狀
    db.execute(
        text(
            "UPDATE order_items SET status = :target "
            "WHERE group_id = :id AND status <> 'cancelled' "
            "AND array_position(:order, status) > array_position(:order, :target)"
        ),
        {"target": target, "id": group_id, "order": STAGE_ORDER},
    )
    actor = order_log.clean_actor(auth.actor(getattr(payload, "actor", None)))
    _log_revert(db, group_id, None, current, target, order, actor)
    after = _sync_group_status(db, group_id, current)
    _clear_claim_if_new(db, group_id, after)
    # 誤按開始製作／送達又退回：延後是被那一步結束的，就接回去，不要開始計時
    if after != current:
        delays.restore_after_revert(db, group_id, after, actor)
    db.commit()

    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    return updated


@router.patch("/{group_id}/items/{item_id}/revert")
async def revert_item_status(
    group_id: int,
    item_id: int,
    payload: Optional[ActorIn] = None,
    db: Connection = Depends(get_db),
):
    """把單一品項退回上一個狀態；同一張訂單的其他品項不受影響。"""
    order = _get_or_404(db, group_id, lock=True)
    item = next((i for i in order["items"] if i["id"] == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="這張訂單沒有這個品項")

    current = item["status"]
    target = _revert_target(current)
    _ensure_same_day(db, group_id, current)
    db.execute(
        text("UPDATE order_items SET status = :status WHERE id = :id"),
        {"status": target, "id": item_id},
    )
    actor = order_log.clean_actor(auth.actor(getattr(payload, "actor", None)))
    _log_revert(db, group_id, item_id, current, target, order, actor)
    after = _sync_group_status(db, group_id, order["status"])
    _clear_claim_if_new(db, group_id, after)
    if after != order["status"]:
        delays.restore_after_revert(db, group_id, after, actor)
    db.commit()

    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    return updated


@router.patch("/{group_id}/status")
async def update_status(group_id: int, payload: OrderStatusUpdate):
    updated, restored = await asyncio.to_thread(_change_status, group_id, payload)
    await manager.broadcast({"event": "order_updated", "order": updated})
    if restored:
        await inventory.notify_stock(manager, restored)
    return updated


def _change_status(group_id, payload):
    with engine.begin() as db:
        return _transition(db, group_id, payload)


def _transition(db, group_id, payload):
    """推進整張訂單的狀態，所有還沒到該階段的品項一起帶過去。"""
    # 一般推進只需狀態，取消才需要舊品項以退料。
    current = db.execute(text("SELECT status FROM order_groups WHERE id=:id FOR UPDATE"),
                         {"id": group_id}).scalar()
    if current is None:
        raise HTTPException(404, "找不到這筆訂單")
    target = payload.status
    if target not in ALLOWED_TRANSITIONS:
        raise HTTPException(status_code=400, detail=f"未知狀態: {target}")
    if target not in ALLOWED_TRANSITIONS[current]:
        raise HTTPException(
            status_code=409, detail=f"不能從 {current} 切換到 {target}"
        )

    if target == "cancelled":
        if current == "new":
            old_items = _items_of(db, [group_id])[group_id]
        db.execute(
            text(
                "UPDATE order_items SET status = 'cancelled' "
                "WHERE group_id = :id AND status <> 'cancelled'"
            ),
            {"id": group_id},
        )
    else:
        # 已經走在前面的品項不倒退
        db.execute(
            text(
                "UPDATE order_items SET status = :status "
                "WHERE group_id = :id AND status <> 'cancelled' "
                "AND array_position(:order, status) < array_position(:order, :status)"
            ),
            {"status": target, "id": group_id, "order": STAGE_ORDER},
        )
    after = _sync_group_status(db, group_id, current)
    # 先結束延後（紀錄上「延後結束」排在前面），再記這次的動作
    _after_transition(db, group_id, current, after, auth.actor(payload.actor))
    order_log.log_event(
        db, group_id=group_id, event_type=order_log.STATUS_EVENT[target],
        from_status=current, to_status=after, actor=auth.actor(payload.actor),
    )

    # 還沒開始製作就取消 → 把配方用量退回庫存
    restored: list[int] = []
    if target == "cancelled" and current == "new":
        restored = _restore_items(db, group_id, old_items, note="取消訂單")

    return _get_or_404(db, group_id), restored


@router.patch("/{group_id}/items/{item_id}/status")
async def update_item_status(
    group_id: int,
    item_id: int,
    payload: OrderStatusUpdate,
    db: Connection = Depends(get_db),
):
    """單獨推進某個品項的狀態；訂單狀態隨之重算。"""
    order = _get_or_404(db, group_id, lock=True)
    item = next((i for i in order["items"] if i["id"] == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="這張訂單沒有這個品項")

    current, target = item["status"], payload.status
    if target not in ALLOWED_TRANSITIONS:
        raise HTTPException(status_code=400, detail=f"未知狀態: {target}")
    if target not in ALLOWED_TRANSITIONS[current]:
        raise HTTPException(
            status_code=409, detail=f"不能從 {current} 切換到 {target}"
        )

    db.execute(
        text("UPDATE order_items SET status = :status WHERE id = :id"),
        {"status": target, "id": item_id},
    )
    after = _sync_group_status(db, group_id, order["status"])
    _after_transition(db, group_id, order["status"], after, auth.actor(payload.actor))
    order_log.log_event(
        db, group_id=group_id, item_id=item_id, event_type=order_log.STATUS_EVENT[target],
        from_status=current, to_status=target, actor=auth.actor(payload.actor),
    )

    # 整張訂單都還沒開工時取消某個品項 → 退回該品項的料
    restored: list[int] = []
    if target == "cancelled" and current == "new":
        restored = _restore_items(db, group_id, [item], note="單杯取消")

    db.commit()
    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    if restored:
        await inventory.broadcast_stock_events(db, manager, restored)
    return updated


# ---------------------------------------------------------------------------
# 認領、延後出酒、事件紀錄
# ---------------------------------------------------------------------------
@router.patch("/{group_id}/claim")
async def take_over(group_id: int, payload: ActorIn, db: Connection = Depends(get_db)):
    """改由我做：把製作中訂單的認領人換成這台裝置選的人，並記進事件紀錄。"""
    if not claim_ready(db):
        raise HTTPException(
            status_code=503, detail="資料庫還沒有認領欄位，請先執行 init_db.py"
        )
    order = _get_or_404(db, group_id, lock=True)
    if order["status"] != "preparing":
        raise HTTPException(status_code=409, detail="只有製作中的訂單可以改由別人做")
    name = order_log.clean_actor(auth.actor(payload.actor))
    if name == order_log.UNKNOWN_ACTOR:
        raise HTTPException(status_code=400, detail="請先選擇你的名字")
    db.execute(
        text("UPDATE order_groups SET claimed_by = :name, claimed_at = NOW() WHERE id = :id"),
        {"name": name, "id": group_id},
    )
    order_log.log_event(
        db, group_id=group_id, event_type="takeover", from_status="preparing",
        to_status="preparing", actor=name,
        detail=f"{order['claimed_by'] or '（沒有人）'} → {name}",
    )
    db.commit()
    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    return updated


@router.post("/{group_id}/delay")
async def delay_order(group_id: int, payload: DelayIn, db: Connection = Depends(get_db)):
    """延後出酒（服務生頁）：選預計送酒給客人的時間，期間暫停逾時。規則見 backend/delays.py。"""
    order = _get_or_404(db, group_id, lock=True)
    delays.start_delay(db, order, payload.serve_at, auth.actor(payload.actor))
    db.commit()
    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    return updated


@router.post("/{group_id}/resume")
async def resume_order(
    group_id: int, payload: Optional[ActorIn] = None, db: Connection = Depends(get_db)
):
    """⏩ 繼續：提前結束延後，逾時從現在重新計時。"""
    order = _get_or_404(db, group_id, lock=True)
    actor = auth.actor(getattr(payload, "actor", None))
    if not delays.end_active(db, group_id, order["status"], "resume", actor):
        db.commit()  # 可能剛好自動恢復，補上的紀錄要存
        raise HTTPException(status_code=409, detail="這張訂單目前沒有延後")
    db.commit()
    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    return updated


@router.get("/{group_id}/events")
def order_events(group_id: int, db: Connection = Depends(get_db)):
    """一張訂單的操作紀錄（時間、動作、誰按的），後台訂單總覽用。"""
    _get_or_404(db, group_id)
    if delays.close_expired(db, group_id):  # 已經自動恢復的先補上紀錄
        db.commit()
    return order_log.list_events(db, group_id)


@router.patch("/{group_id}/payment")
async def update_payment(
    group_id: int,
    payload: OrderPaymentUpdate,
    db: Connection = Depends(get_db),
):
    """標記付款狀態（服務生用），以整張訂單為單位。"""
    order = _get_or_404(db, group_id)
    order_log.record_action(db, [group_id], "payment", order["status"])
    if payload.payment_status not in ("unpaid", "paid"):
        raise HTTPException(
            status_code=400, detail=f"未知付款狀態: {payload.payment_status}"
        )
    # 標記為已付款時蓋上時間戳；改回未付款則清掉
    stamp = "NOW()" if payload.payment_status == "paid" else "NULL"
    db.execute(
        text(
            f"UPDATE order_groups SET payment_status = :ps, "
            f"payment_completed_at = {stamp} WHERE id = :id"
        ),
        {"ps": payload.payment_status, "id": group_id},
    )
    db.commit()
    updated = _get_or_404(db, group_id)
    await manager.broadcast({"event": "order_updated", "order": updated})
    return updated
