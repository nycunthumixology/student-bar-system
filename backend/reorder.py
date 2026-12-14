"""庫存補貨計算：安全庫存、補貨點、經濟訂購量（EOQ）。

分兩層：
- compute()：純計算，給一串每晚用量和參數就算出結果，不碰資料庫（有獨立測試）
- nightly_usage()：從庫存異動紀錄撈出每個原料每個營業夜的淨用量

每晚用量 = 營業扣除 − 取消加回 + 非營業使用（stock_movements 的數量加總後取負號）。
進貨與盤點調整不算用量。

「營業夜」是有營業扣料紀錄的營業日（凌晨 5 點換日）。營業扣除與取消加回依發生
時間歸到營業夜；非營業使用依登記時選的用途歸類：
  營業後社員用酒（after_service）→ 最近一次已經過去的營業夜（週一補登也算週五）
  社課／其他時段使用（other）     → 下一個營業夜（下一晚還沒營業前，先不算進去；
                                    學期最後一次營業後的社課會算進下學期第一晚）

數量單位一律是原料自己的單位（酒類是 ml），最後才用「每瓶容量」換算成瓶。
"""

import math
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

# 注意：這個檔案頂層不 import backend.database／business_day。
# compute() 是純計算，測試要能在沒有資料庫的環境直接 import；
# 用到資料庫的函式才在裡面載入營業日的 SQL。

# 決定「營業夜」的類型（有這兩種紀錄的營業日才算營業過）
SALE_KINDS = ("sale_deduct", "cancel_return")
# 算進「用量」的庫存異動類型
USAGE_KINDS = SALE_KINDS + ("non_sale_use",)

# 預設少於這麼多個營業夜就不算，顯示「資料不足」（頁面上可以調）
MIN_NIGHTS = 6

DEFAULT_WINDOW = 12            # 預設看最近幾個營業夜
DEFAULT_NIGHTS_PER_YEAR = 16   # 預設一年營業幾晚
DEFAULT_HOLDING_RATE = 20.0    # 年持有成本率（%）
DEFAULT_LEAD_TIME = 1          # 前置時間（營業夜）
DEFAULT_SERVICE_LEVEL = 95     # 服務水準（%）

# 服務水準 → z 值（常態分配單尾）
Z_BY_SERVICE_LEVEL = {90: 1.28, 95: 1.65, 99: 2.33}

STATUS_OK = "正常"
STATUS_NO_DATA = "資料不足"
STATUS_NO_PARAMS = "缺少參數"


@dataclass
class Params:
    """一個原料的補貨參數。None 代表沒填，用預設值或視為缺少。"""

    bottle_ml: float | None = None       # 每瓶容量
    bottle_price: float | None = None    # 每瓶單價（元）
    order_cost: float | None = None      # 每次訂購成本（元）
    holding_rate: float | None = None    # 年持有成本率（%），預設 20
    lead_time: float | None = None       # 前置時間（營業夜），預設 1
    service_level: int | None = None     # 90／95／99，預設 95


def mean_and_std(values: list[float]) -> tuple[float, float]:
    """平均與樣本標準差（n−1）。只有一個值時標準差為 0。"""
    n = len(values)
    mean = sum(values) / n
    if n < 2:
        return mean, 0.0
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    return mean, math.sqrt(var)


def compute(nightly: list[float], current_stock: float, params: Params,
            nights_per_year: float = DEFAULT_NIGHTS_PER_YEAR,
            min_nights: int = MIN_NIGHTS) -> dict:
    """依每晚用量算補貨建議。

    nightly 是已經取好的最近 N 個營業夜用量（沒用到的那晚要放 0）。
    回傳的數量單位都是原料自己的單位；bottles 開頭的是換算成瓶。
    """
    result = {
        "nights": len(nightly),
        "status": STATUS_OK,
        "avg_per_night": None, "std_per_night": None,
        "safety_stock": None, "reorder_point": None,
        "should_reorder": None,
        "annual_demand": None, "eoq_bottles": None, "suggested_bottles": None,
        "missing": [],
    }
    if len(nightly) < min_nights:
        result["status"] = STATUS_NO_DATA
        return result

    z = Z_BY_SERVICE_LEVEL[params.service_level or DEFAULT_SERVICE_LEVEL]
    lead = params.lead_time if params.lead_time is not None else DEFAULT_LEAD_TIME
    d, sigma = mean_and_std(nightly)
    ss = z * sigma * math.sqrt(lead)
    rop = d * lead + ss
    result.update(
        avg_per_night=d, std_per_night=sigma,
        safety_stock=ss, reorder_point=rop,
        should_reorder=current_stock <= rop,
        annual_demand=d * nights_per_year,
    )

    # EOQ 要三個參數都有，而且容量、單價要大於 0 才能除
    missing = [label for label, value in (
        ("每瓶容量", params.bottle_ml), ("每瓶單價", params.bottle_price),
        ("每次訂購成本", params.order_cost),
    ) if not value]
    rate = params.holding_rate if params.holding_rate is not None else DEFAULT_HOLDING_RATE
    if not missing and not rate:
        missing.append("年持有成本率")
    if missing:
        result["status"] = STATUS_NO_PARAMS
        result["missing"] = missing
        return result

    demand_bottles = result["annual_demand"] / params.bottle_ml
    holding = params.bottle_price * rate / 100  # 每瓶每年持有成本 H
    eoq = math.sqrt(2 * demand_bottles * params.order_cost / holding)
    # 先四捨五入到小數第 6 位再無條件進位，避免 3.0000000001 被進位成 4
    result["eoq_bottles"] = eoq
    result["suggested_bottles"] = max(1, math.ceil(round(eoq, 6)))
    return result


# ---------------------------------------------------------------------------
# 從資料庫撈每晚用量
# ---------------------------------------------------------------------------
def _sql():
    """(異動所屬營業夜的運算式, 目前營業夜的運算式)。營業夜以異動發生時間分。"""
    from backend.business_day import TODAY_SQL, business_date_sql

    return business_date_sql("m.created_at"), TODAY_SQL


def logged_nights(conn: Connection, window: int) -> list:
    """最近 window 個營業夜（有營業扣料紀錄的營業日），不含還在進行中的這一晚，新到舊。

    沒營業的日子（例如只有社課）不算一晚，不會被當成用量 0 的一晚。
    """
    bd, today = _sql()
    return conn.execute(
        text(
            f"""
            SELECT DISTINCT {bd} AS night
            FROM stock_movements m
            WHERE m.kind = ANY(:kinds) AND {bd} < {today}
            ORDER BY night DESC
            LIMIT :window
            """
        ),
        {"kinds": list(SALE_KINDS), "window": window},
    ).scalars().all()


def _moves_cte(conn: Connection) -> str:
    """每一筆用量紀錄歸到哪一個營業夜（night 可能是 NULL：社課之後還沒有下一晚）。"""
    from backend.database import _column_exists

    bd, _ = _sql()
    purpose = "m.purpose" if _column_exists(conn, "stock_movements", "purpose") else "NULL"
    return f"""
        WITH all_nights AS (
            SELECT DISTINCT {bd} AS n FROM stock_movements m WHERE m.kind = ANY(:sale)
        ),
        moves AS (
            SELECT m.ingredient_id, {bd} AS night, m.quantity
            FROM stock_movements m WHERE m.kind = ANY(:sale)
            UNION ALL
            SELECT m.ingredient_id,
                   CASE WHEN {purpose} = 'after_service'
                        THEN (SELECT MAX(n) FROM all_nights WHERE n <= {bd})
                        ELSE (SELECT MIN(n) FROM all_nights WHERE n >= {bd}) END,
                   m.quantity
            FROM stock_movements m WHERE m.kind = 'non_sale_use'
        )
    """


def nightly_usage(conn: Connection, window: int) -> dict[int, list[float]]:
    """{原料 id: 每晚淨用量（舊到新）}。

    每個原料只從它「第一次出現用量紀錄的那晚」開始算，之後沒用到的晚上記 0。
    這樣後來才加進來的牌子，不會被前面還沒進貨的晚上拉低平均。
    「已累積幾晚」就是這串的長度。
    """
    nights = logged_nights(conn, window)
    if not nights:
        return {}
    cte = _moves_cte(conn)
    params = {"sale": list(SALE_KINDS), "nights": list(nights)}
    rows = conn.execute(
        text(cte + """
            SELECT ingredient_id, night, -SUM(quantity) AS used
            FROM moves WHERE night = ANY(:nights)
            GROUP BY ingredient_id, night
        """),
        params,
    ).fetchall()
    first_seen = dict(
        conn.execute(
            text(cte + """
                SELECT ingredient_id, MIN(night) FROM moves
                WHERE night IS NOT NULL GROUP BY ingredient_id
            """),
            params,
        ).fetchall()
    )
    used: dict[int, dict] = {}
    for r in rows:
        used.setdefault(r.ingredient_id, {})[r.night] = float(r.used)
    ordered = sorted(nights)
    return {
        ing: [used.get(ing, {}).get(n, 0.0) for n in ordered if n >= start]
        for ing, start in first_seen.items()
    }


def suggestions(conn: Connection, window: int = DEFAULT_WINDOW,
                nights_per_year: float = DEFAULT_NIGHTS_PER_YEAR,
                min_nights: int = MIN_NIGHTS) -> list[dict]:
    """後台「補貨建議」每個原料一列。無限制供應的原料不扣庫存、沒有用量，不列。"""
    usage = nightly_usage(conn, window)
    rows = conn.execute(
        text(
            "SELECT id, name, unit, current_stock, bottle_ml, bottle_price, order_cost, "
            "holding_rate, lead_time_nights, service_level "
            "FROM ingredients WHERE NOT is_unlimited ORDER BY name"
        )
    ).mappings().all()
    out = []
    for ing in rows:
        params = Params(
            bottle_ml=ing["bottle_ml"], bottle_price=ing["bottle_price"],
            order_cost=ing["order_cost"], holding_rate=ing["holding_rate"],
            lead_time=ing["lead_time_nights"], service_level=ing["service_level"],
        )
        calc = compute(usage.get(ing["id"], []), ing["current_stock"], params,
                       nights_per_year, min_nights)
        bottles = (ing["current_stock"] / ing["bottle_ml"]) if ing["bottle_ml"] else None
        out.append({
            "ingredient_id": ing["id"], "name": ing["name"], "unit": ing["unit"],
            "current_stock": ing["current_stock"], "current_bottles": bottles,
            "min_nights": min_nights, **calc,
        })
    return out
