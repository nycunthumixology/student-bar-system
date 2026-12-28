"""舊有業務邏輯測試直接掛上各路由，保留無身分的相容性測試。
完整含認證的應用程式另見 test_accounts 和 test_live_update。
"""
from fastapi import FastAPI
from fastapi.testclient import TestClient


def router_client():
    from backend.routers import (drinks, history, ingredients, orders, recipes,
                                 reorder, staff, stats, stock_movements, substitutes)
    app = FastAPI()
    for module in (drinks, history, ingredients, orders, recipes, reorder, staff,
                   stats, stock_movements, substitutes):
        app.include_router(module.router)
    return TestClient(app)
