"""學生酒吧點餐與庫存管理系統 — FastAPI 進入點。

啟動方式（在專案根目錄，需先設定 DATABASE_URL）:
    uvicorn backend.main:app --reload

資料表不會在啟動時自動建立，第一次部署請手動執行:
    python init_db.py --seed
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from backend import auth, scheduler, summary
from backend.database import engine, pending_migrations
from backend.routers import (
    drinks,
    history,
    ingredients,
    orders,
    recipes,
    reorder,
    staff,
    stats,
    stock_movements,
    substitutes,
)
from backend.ws import manager

logger = logging.getLogger("uvicorn.error")

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


class NoCacheStaticFiles(StaticFiles):
    """開發用：要求瀏覽器每次重新驗證 JS/CSS/HTML，
    避免改了前端檔案卻因快取而看不到更新。"""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    """啟動時只檢查連線與資料表是否就緒，不自動建表（交給 init_db.py）。"""
    ready = False
    try:
        with engine.connect() as conn:
            # 看 order_groups：orders 在多品項改版時已經拆掉，拿它判斷會永遠是 False，
            # 連帶讓下面的補結算與 05:01 結算排程不會啟動
            ready = conn.execute(
                text("SELECT to_regclass('public.order_groups')")
            ).scalar()
        if ready:
            logger.info("資料庫連線正常，資料表已就緒")
            # 程式已經更新、但資料庫還沒跑 init_db.py 的話，問題只會在使用者
            # 送出「吧台」這種文字桌號時才以 500 爆出來，從畫面上看不出原因。
            # 啟動時就把它講清楚。
            for note in pending_migrations():
                logger.warning("資料庫結構待升級：%s，請執行: python init_db.py", note)
        else:
            logger.warning("資料庫連線正常，但找不到資料表，請執行: python init_db.py --seed")
    except Exception as exc:
        logger.error("無法連線資料庫: %s", exc)

    if ready:
        # 服務在 05:01 前後重啟會錯過排程，啟動時補結算遺漏的日期
        try:
            summary.backfill_missing()
        except Exception:
            logger.exception("補結算失敗")
        scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown()


app = FastAPI(title="學生酒吧點餐與庫存管理系統", lifespan=lifespan)

app.middleware("http")(auth.protect)
app.include_router(auth.router)
app.include_router(drinks.router)
app.include_router(ingredients.router)
app.include_router(orders.router)
app.include_router(recipes.router)
app.include_router(stats.router)
app.include_router(substitutes.router)
app.include_router(reorder.router)
app.include_router(staff.router)
app.include_router(stock_movements.router)
app.include_router(history.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}


# ⚠ 動這個端點之前與之後，請跑 python -m pytest tests/test_live_update.py -v
#   （全部 passed 才算；規則見 CLAUDE.md）。這裡壞掉時，吧台與服務生的畫面
#   會退化成只靠 10 秒輪詢，再壞一點就是「要按 F5 才看得到新訂單」。
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    """即時更新通道（第四步實作廣播邏輯）。"""
    token = ws.cookies.get(auth.COOKIE)
    if not auth.same_site(ws) or not await asyncio.to_thread(auth.lookup, token):
        await ws.close(code=1008)
        return
    ws.state.session_token = token
    await manager.connect(ws)
    try:
        while True:
            # 目前只維持連線；訊息一律由伺服器端主動廣播
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)


# 前端頁面: /waiter.html、/bar.html、/manager.html
app.mount("/", NoCacheStaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
