import secrets
import pytest
from sqlalchemy import text
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect


@pytest.fixture
def accounts(fresh_db):
    from backend.auth import provision
    from backend.main import app
    password = secrets.token_urlsafe(16)
    with fresh_db.begin() as db:
        for name in ("店長", "小林"):
            key = db.scalar(text("INSERT INTO staff(name) VALUES (:n) RETURNING id"), {"n":name})
            provision(db, key, password, name=="店長")
        db.execute(text("INSERT INTO drinks(name,category,price) VALUES ('測試','test',80)"))
    return TestClient(app), TestClient(app), password


def sign(client, name, password):
    return client.post("/api/auth/login", json={"name":name, "password":password}).status_code


def test_access_and_actual_actor(accounts):
    manager, user, pw = accounts
    assert user.get("/api/orders").status_code == 401
    assert user.get("/bar.html").url.path == "/login.html"
    with pytest.raises(WebSocketDisconnect):
        with user.websocket_connect("/ws"):
            pass
    assert sign(user, "小林", pw)==200
    assert user.get("/manager.html").status_code==200
    assert user.delete("/api/staff/1").status_code==403
    assert user.put("/api/auth/password/1", json={"password":pw}).status_code==403
    assert user.post("/api/auth/logout", headers={"Origin":"https://example.org"}).status_code==403
    order=user.post("/api/orders", json={"table_number":"1","items":[{"drink_id":1,"quantity":1}]})
    assert order.status_code==201
    url="/api/orders/"+str(order.json()["id"])
    assert user.patch(url+"/status",json={"status":"preparing","actor":"別人"}).json()["claimed_by"]=="小林"
    assert all(e["actor"]=="小林" for e in user.get(url+"/events").json())
    assert user.post("/api/auth/logout").is_success
    assert user.get("/api/orders").status_code==401


def test_revocation(accounts):
    admin, user, pw = accounts
    assert sign(admin,"店長",pw)==200
    assert sign(user,"小林",pw)==200
    assert admin.delete("/api/staff/1").status_code==400
    new = secrets.token_urlsafe(16)
    assert admin.put("/api/auth/password/2",json={"password":new}).is_success
    assert user.get("/api/orders").status_code==401
    assert sign(user,"小林",pw)==401
    assert sign(user,"小林",new)==200
    for active in (False,True):
        assert admin.patch("/api/staff/2",json={"active":active}).is_success
    assert user.get("/api/orders").status_code==401


def test_lock(accounts):
    _, user, pw = accounts
    for _ in range(5):
        assert sign(user,"小林","wrong")==401
    assert sign(user,"小林",pw)==401


def test_expired_session_and_admin_only_data(accounts, fresh_db):
    admin, user, password = accounts
    assert sign(admin, "店長", password) == 200
    assert sign(user, "小林", password) == 200
    for path in ["/api/staff", "/api/auth/transfers"]:
        assert user.get(path).status_code == 403
    with fresh_db.begin() as db:
        db.execute(text("UPDATE staff_sessions SET expires=now()-interval '1 second' WHERE staff_id=2"))
    assert user.get("/api/auth/me").status_code == 401
    assert admin.get("/api/auth/me").json()["name"] == "店長"
    with pytest.raises(WebSocketDisconnect):
        with user.websocket_connect("/ws"):
            pass


def test_create_credential_for_existing_staff(accounts):
    admin, user, password = accounts
    assert sign(admin, "店長", password) == 200
    response = admin.post("/api/staff", json={"name": "外場一"})
    assert response.status_code == 201
    key = response.json()["id"]
    assert sign(user, "外場一", password) == 401
    assert admin.put(f"/api/auth/password/{key}", json={"password": "abc"}).status_code == 400
    new_password = secrets.token_urlsafe(18)
    assert admin.put(f"/api/auth/password/{key}", json={"password": new_password}).is_success
    assert sign(user, "外場一", new_password) == 200
    assert user.get("/api/auth/me").json() == {"name":"外場一", "id":key, "is_admin":False}
    assert admin.delete(f"/api/staff/{key}").status_code == 204
    assert user.get("/api/orders").status_code == 401


def test_handover(accounts, fresh_db):
    old, new, pw = accounts
    assert sign(old,"店長",pw)==200
    path = "/api/auth/transfer/2"
    assert old.post(path, json={"password":pw}).status_code==409
    assert sign(new,"小林",pw)==200
    assert new.post("/api/auth/transfer/1",json={"password":pw}).status_code==403
    assert old.post("/api/auth/transfer/1",json={"password":pw}).status_code==400
    assert old.post(path,json={"password":"wrong"}).status_code==403
    assert old.get("/api/staff").is_success
    assert old.post(path,json={"password":pw}).is_success
    for client in (old,new):
        assert client.get("/api/auth/me").status_code==401
    assert sign(old,"店長",pw)==200
    assert old.get("/api/staff").status_code==403
    assert old.get("/api/orders").is_success
    assert sign(new,"小林",pw)==200
    assert new.get("/api/staff").is_success
    history=new.get("/api/auth/transfers").json()
    assert len(history)==1 and history[0]["previous_name"]=="店長" and history[0]["successor_name"]=="小林"
    assert new.post("/api/auth/transfer/1",json={"password":pw}).is_success
    assert sign(old,"店長",pw)==200
    assert old.get("/api/staff").is_success


def test_reset_or_inactive_cannot_receive(accounts):
    old, new, pw = accounts
    assert sign(old,"店長",pw)==200
    assert sign(new,"小林",pw)==200
    assert old.put("/api/auth/password/2",json={"password":pw}).is_success
    path="/api/auth/transfer/2"
    assert old.post(path,json={"password":pw}).status_code==409
    assert sign(new,"小林",pw)==200
    assert old.patch("/api/staff/2",json={"active":False}).is_success
    assert old.post(path,json={"password":pw}).status_code==409
    assert old.get("/api/auth/transfers").json()==[]


def test_transfer_rollback(accounts, fresh_db):
    old, new, pw = accounts
    assert sign(old,"店長",pw)==200 and sign(new,"小林",pw)==200
    with fresh_db.begin() as db:
        db.execute(text("ALTER TABLE admin_transfers ADD CONSTRAINT simulate_failure CHECK (false)"))
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        old.post("/api/auth/transfer/2",json={"password":pw})
    assert old.get("/api/staff").is_success
    assert new.get("/api/staff").status_code==403


def test_password_limits_and_admin_setup(fresh_db, monkeypatch):
    import runpy
    from pathlib import Path
    from backend.main import app
    admin, member = TestClient(app), TestClient(app)
    monkeypatch.setattr("builtins.input", lambda _: "管理員")
    script = str(Path(__file__).resolve().parents[1] / "create_admin.py")
    for bad in ("123", "a"*129):
        monkeypatch.setattr("getpass.getpass", lambda _, value=bad: value)
        with pytest.raises(SystemExit):
            runpy.run_path(script, run_name="__main__")
    monkeypatch.setattr("getpass.getpass", lambda _: "0421")
    runpy.run_path(script, run_name="__main__")
    assert sign(admin, "管理員", "0421") == 200
    key = admin.post("/api/staff", json={"name":"社員"}).json()["id"]
    url = f"/api/auth/password/{key}"
    for size, expected in [(3,400),(4,200),(128,200),(129,400)]:
        value = "字" * size
        assert admin.put(url, json={"password":value}).status_code == expected
        if expected == 200:
            assert sign(member, "社員", value) == 200


def test_shared_operations_and_private_accounts(accounts):
    admin, member, pw = accounts
    assert sign(member, "小林", pw) == 200
    for path in ("/manager.html", "/history.html", "/api/stats", "/api/history",
                 "/api/history/deletions", "/api/ingredients", "/api/recipes/1",
                 "/api/substitutes/groups", "/api/stock-movements", "/api/reorder"):
        assert admin.get(path, follow_redirects=False).status_code in (303, 401), path
        assert member.get(path).status_code == 200, path
    assert member.patch("/api/drinks/1", json={"price": 145}).is_success
    assert member.get("/api/drinks").json()[0]["price"] == 145
    created = member.post("/api/drinks", json={"name":"新飲品","category":"test"})
    assert created.status_code == 201
    assert member.delete(f"/api/drinks/{created.json()['id']}").status_code == 204
    ingredient = member.post("/api/ingredients", json={"name":"果汁","unit":"ml"})
    assert ingredient.status_code == 201
    assert member.put("/api/recipes/1", json=[
        {"ingredient_id":ingredient.json()["id"], "quantity_needed":25}
    ]).is_success
    for method, path in [
        ("GET", "history/2026-01-01/orders.csv"), ("GET", "history/2026-01-01/delete-preview"),
        ("POST", "ingredients"), ("PATCH", "ingredients/1"), ("DELETE", "ingredients/1"),
        ("POST", "substitutes/groups"), ("DELETE", "substitutes/groups/1"),
        ("PUT", "recipes/1"), ("POST", "stock-movements"), ("POST", "history/settle"),
        ("POST", "history/2026-01-01/delete"),
    ]:
        assert member.request(method, "/api/"+path, json={}).status_code not in (401,403,405), path
    for method, path in [
        ("POST", "auth/promote/2"), ("POST", "auth/demote/1"), ("POST", "staff"), ("PATCH", "staff/1"),
        ("DELETE", "staff/1"), ("POST", "auth/transfer/1"), ("PUT", "auth/password/1")
    ]:
        assert member.request(method, "/api/"+path, json={}).status_code == 403, path
    assert sign(admin, "店長", pw) == 200
    assert admin.patch("/api/drinks/1", json={"price": 150}).is_success
    assert member.get("/api/drinks").json()[0]["price"] == 150


def test_shared_admin_and_revocation(accounts):
    admin, member, pw = accounts
    assert sign(admin, "店長", pw) == 200
    def change(action, key, password=pw):
        return admin.post(f"/api/auth/{action}/{key}", json={"password":password}).status_code
    assert change("demote", 1) == 400
    assert change("promote", 2) == 409
    assert sign(member, "小林", pw) == 200
    assert change("promote", 2, "wrong") == 403
    assert member.get("/api/staff").status_code == 403
    assert change("promote", 2) == 200
    assert member.get("/api/auth/me").status_code == 401
    assert admin.get("/api/staff").is_success
    assert sign(member, "小林", pw) == 200
    assert member.get("/api/staff").is_success
    assert admin.delete("/api/staff/2").status_code == 400
    assert change("demote", 2, "wrong") == 403
    assert member.get("/api/staff").is_success
    assert change("demote", 2) == 200
    assert member.get("/api/auth/me").status_code == 401
    assert sign(member, "小林", pw) == 200
    assert member.get("/api/staff").status_code == 403
    assert admin.get("/api/auth/transfers").json() == []
