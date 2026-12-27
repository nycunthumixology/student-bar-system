"""Pydantic 資料模型（API 的請求 / 回應格式）。"""

from typing import Annotated, Optional

from pydantic import BaseModel, StringConstraints


# 桌號是文字不是數字：除了「1」~「13」，還要能存「吧台」「站位」。
# 這裡只擋空白與過長的值，不寫死允許清單——之後加桌次只要改前端的選單，
# 不必跟著改後端（白名單對不上會變成看不懂的 422）。
TableNumber = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)
]


# ---------- drinks ----------
class DrinkBase(BaseModel):
    name: str
    category: str
    is_available: bool = True
    price: Optional[int] = None  # 售價（NT$，整數）。未定價為 None


class DrinkCreate(DrinkBase):
    pass


class Drink(DrinkBase):
    id: int


class DrinkUpdate(BaseModel):
    """部分更新：只帶要改的欄位。"""

    name: Optional[str] = None
    category: Optional[str] = None
    is_available: Optional[bool] = None
    price: Optional[int] = None


# ---------- ingredients ----------
class IngredientBase(BaseModel):
    name: str
    unit: str
    current_stock: float = 0
    # 手動補貨點已經不用了：補貨點一律由補貨建議自動計算。資料庫的 reorder_point 欄位保留不刪
    # 當天現買、不會缺貨的原料：不扣庫存、不擋下單、不進補貨警示。
    # current_stock 的數字仍然保留，取消勾選後可以接回去
    is_unlimited: bool = False


class IngredientCreate(IngredientBase):
    # 換酒用的可替換群組；不屬於任何群組就是 None
    substitute_group_id: Optional[int] = None


class Ingredient(IngredientBase):
    id: int


class IngredientUpdate(BaseModel):
    """部分更新：只帶要改的欄位。"""

    name: Optional[str] = None
    unit: Optional[str] = None
    current_stock: Optional[float] = None
    is_unlimited: Optional[bool] = None
    # 明確送 null 代表「移出群組」；沒送這個欄位就不動
    substitute_group_id: Optional[int] = None
    # 補貨計算的參數；明確送 null 代表清空（改回預設值或視為缺少）
    bottle_ml: Optional[float] = None
    bottle_price: Optional[float] = None
    order_cost: Optional[float] = None
    holding_rate: Optional[float] = None
    lead_time_nights: Optional[int] = None
    service_level: Optional[int] = None
    # 改了 current_stock 時一定要帶原因（non_sale_use／purchase／stock_adjust），不預設；
    # 非營業使用還要帶用途。實際寫入走 backend/stock_moves.py，和庫存異動登錄同一套
    stock_reason: Optional[str] = None
    stock_purpose: Optional[str] = None
    stock_note: Optional[str] = None


class SubstituteGroupCreate(BaseModel):
    name: str


# ---------- recipes ----------
class RecipeItem(BaseModel):
    drink_id: int
    ingredient_id: int
    quantity_needed: float


class RecipeItemIn(BaseModel):
    """設定配方時的單項原料（drink_id 由路徑帶入）。"""

    ingredient_id: int
    quantity_needed: float


# ---------- orders ----------
class SubstitutionIn(BaseModel):
    """換酒：把這杯配方裡的 from 原料換成同群組的 to 原料，用量照原酒譜。"""

    from_ingredient_id: int
    to_ingredient_id: int


class OrderItemIn(BaseModel):
    """訂單裡的一個品項。"""

    drink_id: int
    quantity: int = 1
    special_request: Optional[str] = None
    substitutions: list[SubstitutionIn] = []


class OrderCreate(BaseModel):
    """一張訂單：一個桌號 + 一到多個品項。"""

    table_number: TableNumber
    items: list[OrderItemIn]


class OrderEdit(BaseModel):
    """服務生修改訂單（僅限尚未進入製作的訂單）。

    items 一併帶上時會整組取代舊品項，庫存跟著重新計算。
    """

    table_number: Optional[TableNumber] = None
    items: Optional[list[OrderItemIn]] = None


class OrderItem(BaseModel):
    id: int
    drink_id: int
    drink_name: str
    quantity: int
    special_request: Optional[str] = None
    status: str
    unit_price: Optional[int] = None  # 下單當下的售價快照


class Order(BaseModel):
    id: int
    table_number: str
    items: list[OrderItem]
    item_count: int
    total_quantity: int
    edit_count: int = 0
    revert_count: int = 0  # 被退回過幾次（唯讀，給前端顯示標記用）
    status: str  # new / preparing / completed / delivered / cancelled
    payment_status: str  # unpaid / paid
    payment_completed_at: Optional[str] = None
    placed_at: str
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    delivered_at: Optional[str] = None


class OrderStatusUpdate(BaseModel):
    status: str  # 目標狀態：preparing / completed / delivered / cancelled
    # 誰按的：吧台頁是那台裝置選的名字，服務生頁是「服務生」。沒帶就記「未記錄」
    actor: Optional[str] = None


class ActorIn(BaseModel):
    """只帶「誰按的」的請求（退回、改由我做、提前結束延後）。"""

    actor: Optional[str] = None


class DelayIn(BaseModel):
    """延後出酒：預計送酒給客人的時間（ISO 8601，帶時區）。"""

    serve_at: str
    actor: Optional[str] = None


class StaffCreate(BaseModel):
    name: str


class StaffUpdate(BaseModel):
    active: bool


class OrderPaymentUpdate(BaseModel):
    payment_status: str = "paid"  # unpaid / paid


# ---------- history ----------
class DayDeleteIn(BaseModel):
    """刪除營業日。兩個欄位都必填：restock 沒有預設值，一定要使用者自己選。"""

    confirm_date: str  # 使用者手動輸入的日期，要和網址上的營業日一樣
    restock: bool      # True：測試資料，加回庫存；False：真實營業資料，只刪紀錄


class CartItem(OrderItemIn):
    expected_price: int | None = None


class Cart(BaseModel):
    table_number: TableNumber
    items: list[CartItem]
