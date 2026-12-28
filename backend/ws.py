"""WebSocket 連線管理。

所有角色頁面連到 /ws，伺服器在訂單建立 / 狀態變更 /
庫存警示時廣播 JSON 事件，例如:
    {"event": "order_created", "order": {...}}
    {"event": "order_updated", "order": {...}}
    {"event": "stock_alert", "ingredient": {...}}
"""

import asyncio
import json
import logging

from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder

logger = logging.getLogger("uvicorn.error")


class ConnectionManager:
    def __init__(self) -> None:
        self.active: dict[WebSocket, asyncio.Task] = {}
        self.queues = {}

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        queue = asyncio.Queue(maxsize=64)
        self.queues[ws] = queue
        self.active[ws] = asyncio.create_task(self._send(ws, queue))

    def disconnect(self, ws: WebSocket) -> None:
        self.queues.pop(ws, None)
        task = self.active.pop(ws, None)
        if task and task is not asyncio.current_task():
            task.cancel()

    async def _send(self, ws, queue):
        # 每台裝置只有一個傳送者，訊息依序送達；慢連線不阻塞其他裝置。
        try:
            while True:
                payload = await queue.get()
                if hasattr(ws, "state"):
                    from backend.auth import lookup
                    if not await asyncio.to_thread(lookup, ws.state.session_token):
                        return
                await asyncio.wait_for(ws.send_text(payload), timeout=3)
        except Exception:
            logger.exception("WebSocket 推播失敗")
        finally:
            self.disconnect(ws)
            try:
                await asyncio.wait_for(ws.close(), timeout=1)
            except Exception:
                pass

    # ⚠ 動 broadcast 之前與之後，請跑 python -m pytest tests/test_live_update.py -v
    #   （全部 passed 才算；規則見 CLAUDE.md）。第一次「要按 F5 才看得到新訂單」
    #   就是這裡造成的：送不出去的例外被吞掉，連線卻沒關，前端不知道要重連。
    async def broadcast(self, message: dict) -> None:
        """把事件推播給所有連線中的頁面。"""
        # 訂單裡有 datetime.date（business_date），json.dumps 處理不了，
        # 先讓 FastAPI 的編碼器轉成字串。整批只轉一次，不必每條連線重做。
        payload = json.dumps(jsonable_encoder(message), ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False)
        for ws, queue in list(self.queues.items()):
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                # 不靜默丟棄更新，關閉並由重連補抓。
                self.disconnect(ws)


manager = ConnectionManager()
