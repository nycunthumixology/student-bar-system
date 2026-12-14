"""PostgreSQL 連線（SQLAlchemy）與資料表初始化。

所有連線設定都從環境變數讀取，程式碼裡不寫死任何密碼或連線字串：

    DATABASE_URL   必填，例如 postgresql://user:pw@host:5432/dbname
                   （Railway 會自動注入這個變數）
    APP_TIMEZONE   選填，顯示用時區，預設 Asia/Taipei
    SQL_ECHO       選填，設為 1 會把實際送出的 SQL 印到 log
"""

import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection

BASE_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = BASE_DIR / "schema.sql"

# 顯示用時區：時間在資料庫一律存 UTC，輸出前才轉成這個時區
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Asia/Taipei")

try:
    DISPLAY_TZ = ZoneInfo(APP_TIMEZONE)
except ZoneInfoNotFoundError as exc:
    raise RuntimeError(f"APP_TIMEZONE 不是有效的時區名稱: {APP_TIMEZONE}") from exc


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "缺少環境變數 DATABASE_URL。\n"
            "在執行指令的同一個視窗先設定（關掉視窗就會失效）：\n"
            "\n"
            "  Windows 命令提示字元 (cmd)\n"
            "    set DATABASE_URL=postgresql://使用者:密碼@主機:連接埠/資料庫名\n"
            "    （= 前後不要有空白、不要加引號；密碼裡的 % 要寫成 %%）\n"
            "\n"
            "  Windows PowerShell\n"
            '    $env:DATABASE_URL = "postgresql://使用者:密碼@主機:連接埠/資料庫名"\n'
            "\n"
            "  macOS / Linux\n"
            "    export DATABASE_URL=postgresql://postgres@127.0.0.1:5432/studentbar\n"
            "\n"
            "要連 Railway 上的資料庫請用「公開」連線字串（DATABASE_PUBLIC_URL，\n"
            "主機長得像 xxx.proxy.rlwy.net），不要用 postgres.railway.internal，\n"
            "那個名稱只有在 Railway 容器內部才解析得到。"
        )
    # Railway／Heroku 有時給的是 postgres:// 開頭，SQLAlchemy 2.x 需要完整 driver 名稱
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
    return url


engine = create_engine(
    _database_url(),
    pool_pre_ping=True,  # 連線被雲端服務閒置回收後自動重連
    echo=os.getenv("SQL_ECHO") == "1",
)


@event.listens_for(engine, "connect")
def _set_session_timezone(dbapi_conn, _record):
    """把每條連線的時區設成 APP_TIMEZONE。

    這樣 SQL 裡的 NOW()::date 等運算就是「當地日期」，
    不必在每個查詢裡重複傳時區參數。
    """
    with dbapi_conn.cursor() as cur:
        cur.execute(f"SET TIME ZONE '{APP_TIMEZONE}'")


def get_db():
    """取得一條資料庫連線（FastAPI dependency 用）。

    採 SQLAlchemy 2.0 的 commit-as-you-go：由呼叫端自行 db.commit()／db.rollback()。
    """
    with engine.connect() as conn:
        yield conn


# ---------- 查詢結果轉換 ----------
def _convert(value):
    """把 TIMESTAMPTZ 轉成帶時區位移的 ISO-8601 字串。

    例如 "2026-08-14T20:05:00+08:00"。一定要帶位移量：前端用 new Date() 解析時
    才會得到正確的絕對時刻（否則瀏覽器會用自己的時區去解讀，Andon 計時就會算錯）；
    前端顯示時取 slice(11, 16) 得到的則是酒吧當地的時:分。
    """
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(DISPLAY_TZ)
        else:  # 理論上不會發生（欄位都是 TIMESTAMPTZ），保險起見補上時區
            value = value.replace(tzinfo=DISPLAY_TZ)
        return value.isoformat(timespec="seconds")
    return value


def row_to_dict(row) -> dict:
    return {key: _convert(value) for key, value in row._mapping.items()}


def rows_to_dicts(result) -> list[dict]:
    return [row_to_dict(row) for row in result]


# ---------- 初始化與升級 ----------
# 舊資料庫升級用：(資料表, 欄位, 欄位定義)
# schema.sql 是 CREATE TABLE IF NOT EXISTS，已存在的資料表不會自動長出新欄位，
# 所以新增欄位時要同時登記在這裡。

# 補貨計算的六個參數欄位（_MIGRATIONS 與 reorder_ready 共用）
REORDER_COLUMNS = [
    ("bottle_ml", "DOUBLE PRECISION"),
    ("bottle_price", "DOUBLE PRECISION"),
    ("order_cost", "DOUBLE PRECISION"),
    ("holding_rate", "DOUBLE PRECISION"),
    ("lead_time_nights", "INTEGER"),
    ("service_level", "INTEGER"),
]
#
# 下面兩筆是為了把「多品項改版」之前的舊 orders 表讀進來才保留的
# （_data_migrations 會從這兩個欄位搬資料）。新建的資料庫沒有 orders 這張表，
# _migrate 會自動跳過。
_MIGRATIONS = [
    ("orders", "edit_count", "INTEGER NOT NULL DEFAULT 0"),
    # 舊資料無從得知當初的付款時間，補上欄位後只有之後的訂單才會有值
    ("orders", "payment_completed_at", "TIMESTAMPTZ"),
    # 無限制供應的原料（當天現買、不會缺貨）。既有原料一律預設 FALSE
    ("ingredients", "is_unlimited", "BOOLEAN NOT NULL DEFAULT FALSE"),
    # 售價。drinks.price 是目前定價，order_items.unit_price 是下單當下的快照，
    # 兩者都允許為空（未定價 / 這個欄位出現之前的舊訂單）
    ("drinks", "price", "INTEGER"),
    ("order_items", "unit_price", "INTEGER"),
    # 歷史訂單的備註（結算時組起來的文字）
    ("historical_orders", "notes", "TEXT"),
    # 從「已送達」退回時，被清掉的送達時間
    ("order_events", "prev_delivered_at", "TIMESTAMPTZ"),
    # 配方數字的來源註記（換算估值 vs 酒譜原始數字）
    ("recipes", "note", "TEXT"),
    # 換酒：原料所屬的可替換群組。substitute_groups 表由 schema.sql 先建好，
    # 這裡才參照得到。既有原料一律是 NULL（不屬於任何群組）
    ("ingredients", "substitute_group_id",
     "INTEGER REFERENCES substitute_groups (id) ON DELETE SET NULL"),
    # 這一杯扣的料有沒有記進 stock_movements。既有訂單一律 NULL（舊訂單）
    ("order_items", "stock_logged", "BOOLEAN"),
    # 每日結算的營業額。這個欄位出現之前結算的日子一律 NULL，不回頭重算
    ("daily_summary", "revenue", "INTEGER"),
    # 補貨計算的參數（backend/reorder.py），全部可以留空，空的用程式裡的預設值
    *[("ingredients", col, typ) for col, typ in REORDER_COLUMNS],
    # 認領的調酒師（名字快照）與認領時間；既有訂單一律 NULL
    ("order_groups", "claimed_by", "TEXT"),
    ("order_groups", "claimed_at", "TIMESTAMPTZ"),
    # 事件紀錄的補充說明（延後多久、由誰改由誰做）；既有紀錄一律 NULL
    ("order_events", "detail", "TEXT"),
    # 非營業使用的用途（after_service／other）；既有紀錄一律 NULL
    ("stock_movements", "purpose", "TEXT"),
]


def _migrate(conn: Connection) -> None:
    for table, column, definition in _MIGRATIONS:
        # 這些欄位是為了升級舊資料庫才留著的。新建的資料庫沒有 orders 這張表
        # （已拆成 order_groups / order_items），ALTER 下去會直接噴 UndefinedTable。
        if not table_exists(conn, table):
            continue
        exists = conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        ).fetchone()
        if not exists:
            conn.execute(
                text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
            )


def table_exists(conn: Connection, table: str) -> bool:
    """這張表在不在。to_regclass 只查系統目錄，查不到回 NULL 而不會報錯，
    所以可以拿來先探路，不會把交易打成 aborted 狀態。"""
    return bool(
        conn.execute(
            text("SELECT to_regclass(:name)"), {"name": f"public.{table}"}
        ).scalar()
    )


def stock_ledger_ready(conn: Connection) -> bool:
    """庫存異動紀錄需要的表與欄位都在不在。

    程式可能比 migration 先部署上去：還沒跑 init_db.py 的資料庫就照舊扣庫存、
    不記錄，也不會因為少了這張表而整個下單失敗。只查系統目錄，不會打壞交易。
    """
    return table_exists(conn, "stock_movements") and _column_exists(
        conn, "order_items", "stock_logged"
    )


def substitutions_ready(conn: Connection) -> bool:
    """換酒需要的表與欄位都在不在。不在時換酒功能整個不出現，其餘照常。"""
    return (
        table_exists(conn, "substitute_groups")
        and table_exists(conn, "order_item_substitutions")
        and _column_exists(conn, "ingredients", "substitute_group_id")
    )


def manual_moves_ready(conn) -> bool:
    """可以登錄非營業使用／進貨／盤點調整嗎（要有庫存異動紀錄與用途欄位）。"""
    return stock_ledger_ready(conn) and _column_exists(conn, "stock_movements", "purpose")


def claim_ready(conn) -> bool:
    """有沒有認領與工作人員名單的欄位／表（還沒跑 init_db.py 的資料庫沒有）。"""
    return (
        table_exists(conn, "staff")
        and _column_exists(conn, "order_groups", "claimed_by")
        and _column_exists(conn, "order_events", "detail")
    )


def delays_ready(conn) -> bool:
    return table_exists(conn, "order_delays")


def reorder_ready(conn) -> bool:
    """原料表有沒有補貨計算的參數欄位（還沒跑 init_db.py 的資料庫沒有）。"""
    return all(_column_exists(conn, "ingredients", col) for col, _ in REORDER_COLUMNS)


def _column_exists(conn: Connection, table: str, column: str) -> bool:
    return bool(
        conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": column},
        ).fetchone()
    )


def _column_type(conn: Connection, table: str, column: str) -> str | None:
    return conn.execute(
        text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    ).scalar()


#: 桌號欄位還停在數字型別時，存不下「吧台」「站位」「外帶」
_TEXT_SEAT_TABLES = ("order_groups", "historical_orders")
_INT_TYPES = ("integer", "bigint", "smallint")


def pending_migrations() -> list[str]:
    """回報資料庫結構落後於程式的地方（唯讀，啟動時用來提醒）。"""
    notes = []
    try:
        with engine.connect() as conn:
            for table in _TEXT_SEAT_TABLES:
                if table_exists(conn, table) and _column_type(
                    conn, table, "table_number"
                ) in _INT_TYPES:
                    notes.append(f"{table}.table_number 還是數字，存不下「吧台」等文字桌號")
            if table_exists(conn, "ingredients") and not _column_exists(
                conn, "ingredients", "is_unlimited"
            ):
                notes.append("ingredients 還沒有 is_unlimited 欄位，無法標記無限制供應")
            if table_exists(conn, "order_items") and not _column_exists(
                conn, "order_items", "unit_price"
            ):
                notes.append("order_items 還沒有 unit_price 欄位，下單會失敗")
            if table_exists(conn, "order_groups") and not table_exists(
                conn, "order_events"
            ):
                notes.append("還沒有 order_events 表，退回上一個狀態會失敗")
            if table_exists(conn, "order_items") and not stock_ledger_ready(conn):
                notes.append("還沒有 stock_movements 表，下單照常扣庫存，但不會記錄庫存異動")
            if table_exists(conn, "ingredients") and not substitutions_ready(conn):
                notes.append("還沒有換酒相關的資料表，換酒功能不會出現")
            if table_exists(conn, "daily_summary") and not _column_exists(
                conn, "daily_summary", "revenue"
            ):
                notes.append("daily_summary 還沒有 revenue 欄位，每日結算不會存營業額")
            if table_exists(conn, "daily_summary") and not table_exists(
                conn, "business_day_deletions"
            ):
                notes.append("還沒有 business_day_deletions 表，後台無法刪除營業日")
            if table_exists(conn, "stock_movements") and not _column_exists(
                conn, "stock_movements", "purpose"
            ):
                notes.append("stock_movements 還沒有 purpose 欄位，無法登錄庫存異動")
            if table_exists(conn, "order_groups") and not claim_ready(conn):
                notes.append("還沒有工作人員名單與認領欄位，吧台頁無法記錄是誰做的")
            if table_exists(conn, "order_groups") and not delays_ready(conn):
                notes.append("還沒有 order_delays 表，服務生頁無法延後出酒")
            if table_exists(conn, "ingredients") and not reorder_ready(conn):
                notes.append("ingredients 還沒有補貨參數欄位，補貨建議不會顯示")
    except Exception:  # 連不上資料庫時交給呼叫端既有的錯誤處理
        return []
    return notes


def _data_migrations(conn: Connection) -> list[str]:
    """結構改變時搬移既有資料。每一段都可重複執行。"""
    done = []

    # 桌號改成文字，才存得下「吧台」「站位」。
    # 既有的數字會原樣轉成字串（5 → '5'），不會遺失也不會補零；
    # table_number 上沒有索引、外鍵或 view，所以只是單純的欄位型別轉換。
    for table in _TEXT_SEAT_TABLES:
        if table_exists(conn, table) and _column_type(
            conn, table, "table_number"
        ) in _INT_TYPES:
            rows = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
            conn.execute(
                text(
                    f"ALTER TABLE {table} ALTER COLUMN table_number "
                    f"TYPE TEXT USING table_number::text"
                )
            )
            done.append(f"{table}.table_number 由數字改為文字（{rows} 筆資料原樣保留）")

    # 一張訂單多品項：舊的 orders 每一筆轉成「一張訂單 + 一個品項」。
    # 沿用原本的 id，historical_orders.order_id 才對得上。
    if table_exists(conn, "orders"):
        pending = conn.execute(text("SELECT COUNT(*) FROM orders")).scalar()
        already = conn.execute(text("SELECT COUNT(*) FROM order_groups")).scalar()
        if pending and not already:
            conn.execute(
                text(
                    """
                    INSERT INTO order_groups (id, table_number, status, payment_status,
                        payment_completed_at, edit_count, placed_at, started_at,
                        completed_at, delivered_at)
                    SELECT id, table_number, status, payment_status,
                           payment_completed_at, edit_count, placed_at, started_at,
                           completed_at, delivered_at
                    FROM orders
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO order_items (group_id, drink_id, quantity,
                                             special_request, status)
                    SELECT id, drink_id, quantity, special_request, status FROM orders
                    """
                )
            )
            conn.execute(
                text(
                    "SELECT setval('order_groups_id_seq', "
                    "COALESCE((SELECT MAX(id) FROM order_groups), 0) + 1, false)"
                )
            )
            done.append(f"搬移 {pending} 筆舊訂單到 order_groups / order_items")
        # 舊表保留成備份，並拿掉外鍵以免擋住飲品刪除
        conn.execute(
            text("ALTER TABLE orders DROP CONSTRAINT IF EXISTS orders_drink_id_fkey")
        )
        conn.execute(text("ALTER TABLE orders RENAME TO orders_backup"))
        done.append("舊的 orders 表已更名為 orders_backup（確認無誤後可自行刪除）")

    # historical_orders：單一飲品欄位改為品項摘要
    if table_exists(conn, "historical_orders") and _column_exists(
        conn, "historical_orders", "drink_name"
    ):
        conn.execute(
            text("ALTER TABLE historical_orders ADD COLUMN IF NOT EXISTS items TEXT")
        )
        conn.execute(
            text(
                "ALTER TABLE historical_orders "
                "ADD COLUMN IF NOT EXISTS item_count INTEGER"
            )
        )
        conn.execute(
            text(
                "UPDATE historical_orders "
                "SET items = drink_name || ' x' || quantity, item_count = 1 "
                "WHERE items IS NULL"
            )
        )
        conn.execute(text("ALTER TABLE historical_orders DROP COLUMN drink_name"))
        done.append("historical_orders 的 drink_name 已轉換為 items 品項摘要")

    return done


def init_db() -> None:
    """依 schema.sql 建立資料表（已存在則跳過），並補上缺少的欄位。"""
    # schema.sql 會整份送出，裡面可能出現 % 或 : 這類字元（例如註解文字）。
    # 只要經過參數替換就會出錯，所以直接用 DBAPI cursor 執行。
    raw = engine.raw_connection()
    try:
        with raw.cursor() as cur:
            cur.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        raw.commit()
    finally:
        raw.close()

    with engine.connect() as conn:
        _migrate(conn)
        for note in _data_migrations(conn):
            print(f"  · {note}")
        conn.commit()
