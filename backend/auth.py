"""個人帳號、登入階段與後台權限。"""
import asyncio
import hashlib
import secrets
from contextvars import ContextVar
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, SecretStr
from sqlalchemy import text

from backend.database import engine

router = APIRouter(prefix="/api/auth")
identity = ContextVar("identity", default=None)
COOKIE = "bar_session"
LIFETIME = 8 * 3600
slots = asyncio.Semaphore(2)


def actor(fallback):
    user = identity.get()
    return user["name"] if user else fallback


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    key = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=32768,
                         r=8, p=3, maxmem=67108864)
    return salt + "." + key.hex()


def provision(db, staff_id, password, admin=False):
    if not 4 <= len(password) <= 128:
        raise HTTPException(400, "密碼需為 4 至 128 個字元")
    if not db.scalar(text("SELECT id FROM staff WHERE id=:id AND active FOR UPDATE"),
                     {"id": staff_id}):
        raise HTTPException(400, "請先啟用工作人員")
    db.execute(text("""
        INSERT INTO staff_credentials(staff_id,password_hash,is_admin)
        VALUES (:id,:hash,:admin) ON CONFLICT (staff_id) DO UPDATE SET
        password_hash=EXCLUDED.password_hash, verified_at=NULL, failures=0, locked_until=NULL,
        is_admin=staff_credentials.is_admin OR EXCLUDED.is_admin
    """), {"id": staff_id, "hash": password_hash(password), "admin": admin})
    db.execute(text("DELETE FROM staff_sessions WHERE staff_id=:id"), {"id": staff_id})


def lookup(token):
    if not token:
        return None
    with engine.connect() as db:
        row = db.execute(text("""
            SELECT s.id,s.name,c.is_admin FROM staff_sessions t
            JOIN staff s ON t.staff_id=s.id JOIN staff_credentials c ON c.staff_id=s.id
            WHERE t.digest=:digest AND t.expires>now() AND s.active
        """), {"digest": digest(token)}).mappings().first()
        return dict(row) if row else None


class Login(BaseModel):
    name: str
    password: SecretStr


def verify_password(db, stored, key, password):
    if len(stored) != 161:
        return False
    attempt = password_hash(password.get_secret_value()[:129], stored.split(".")[0])
    if secrets.compare_digest(stored, attempt):
        return True
    db.execute(text("""
        UPDATE staff_credentials SET failures=(failures+1)%5,
        locked_until=CASE WHEN failures>=4 THEN now()+interval '5 minutes' END
        WHERE staff_id=:id
    """), {"id":key})
    return False


def authenticate(data, previous):
    with engine.begin() as db:
        row = db.execute(text("""
            SELECT c.*, c.locked_until>now() AS locked FROM staff_credentials c
            JOIN staff s ON s.id=c.staff_id WHERE s.name=:name AND s.active FOR UPDATE OF c
        """), {"name": data.name.strip()[:41]}).mappings().first()
        if row and row["locked"]:
            return None
        if not row:
            password_hash(data.password.get_secret_value()[:129])
            return None
        args = {"id": row["staff_id"]}
        if not verify_password(db, row["password_hash"], row["staff_id"], data.password):
            return None
        db.execute(text("UPDATE staff_credentials SET verified_at=now(), failures=0, locked_until=NULL "
                        "WHERE staff_id=:id"), args)
        db.execute(text("DELETE FROM staff_sessions WHERE expires<=now() OR digest=:old"),
                   {"old": digest(previous)})
        token = secrets.token_urlsafe(32)
        db.execute(text("INSERT INTO staff_sessions VALUES "
                        "(:digest,:id,now()+:seconds * interval '1 second')"),
                   {**args, "digest": digest(token), "seconds": LIFETIME})
        return token


@router.post("/login")
async def login(data: Login, request: Request, response: Response):
    async with slots:
        token = await asyncio.to_thread(authenticate, data, request.cookies.get(COOKIE, ""))
    if not token:
        raise HTTPException(401, "帳密錯誤或帳號無法使用。連錯五次請等五分鐘。")
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=LIFETIME,
                        secure=request.url.hostname not in ("localhost", "127.0.0.1", "testserver"))
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response):
    with engine.begin() as db:
        db.execute(text("DELETE FROM staff_sessions WHERE digest=:d"),
                   {"d": digest(request.cookies.get(COOKIE, ""))})
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/me")
async def me():
    return identity.get()


class Password(BaseModel):
    password: SecretStr


@router.put("/password/{staff_id}")
def reset(staff_id: int, data: Password):
    with engine.begin() as db:
        lock_accounts(db, staff_id)
        provision(db, staff_id, data.password.get_secret_value())
    return {"ok": True}


def lock_accounts(db, target, *, demoting=False):
    """Serialize account edits with transfers and recheck authority after waiting."""
    user = identity.get()
    if not user or not user["is_admin"]:
        raise HTTPException(403, "限管理員操作")
    ids = [user["id"], target]
    db.execute(text("SELECT id FROM staff WHERE id=ANY(:ids) ORDER BY id FOR UPDATE"),
               {"ids": ids}).all()
    accounts = {r.staff_id: r for r in db.execute(text("""
        SELECT c.*, s.name, s.active, c.locked_until > clock_timestamp() AS locked
        FROM staff_credentials c JOIN staff s ON s.id=c.staff_id
        WHERE c.staff_id=ANY(:ids) ORDER BY c.staff_id FOR UPDATE OF c
    """), {"ids": ids})}
    owner = accounts.get(user["id"])
    if not owner or not owner.active or not owner.is_admin:
        raise HTTPException(403, "管理權限已變更，請重新登入")
    if target in accounts and accounts[target].is_admin and (not demoting or target == user["id"]):
        raise HTTPException(400, "管理員帳號受保護，請先移交權限。管理員忘記密碼請使用管理終端。")
    return accounts


@router.post("/transfer/{staff_id}")
def transfer(staff_id: int, data: Password, request: Request, response: Response):
    return change_role("transfer", staff_id, data, request, response)


@router.post("/promote/{staff_id}")
def promote(staff_id: int, data: Password, request: Request, response: Response):
    return change_role("promote", staff_id, data, request, response)


@router.post("/demote/{staff_id}")
def demote(staff_id: int, data: Password, request: Request, response: Response):
    return change_role("demote", staff_id, data, request, response)


def change_role(action, staff_id, data, request, response):
    user = identity.get()
    if not user or not user["is_admin"]:
        raise HTTPException(403, "限管理員操作")
    with engine.begin() as db:
        accounts = lock_accounts(db, staff_id, demoting=action == "demote")
        owner, successor = accounts[user["id"]], accounts.get(staff_id)
        if action == "demote":
            if not successor or not successor.is_admin:
                raise HTTPException(409, "對方已無管理員權限，請重新整理。")
        elif not successor or not successor.active or not successor.verified_at or successor.locked:
            raise HTTPException(409, "接任者須啟用、未鎖定，並曾以目前密碼登入。")
        args = {"old": owner.staff_id, "new": staff_id, "sender": owner.name,
                "recipient": successor.name, "token": digest(request.cookies.get(COOKIE, ""))}
        if not db.scalar(text("SELECT 1 FROM staff_sessions WHERE staff_id=:old "
                              "AND digest=:token AND expires>clock_timestamp() FOR UPDATE"), args):
            raise HTTPException(401, "請重新登入")
        if owner.locked:
            raise HTTPException(429, "請等五分鐘再試")
        if not verify_password(db, owner.password_hash, owner.staff_id, data.password):
            # Return normally so failed attempts count towards the lockout.
            return JSONResponse({"detail": "密碼錯誤，連錯五次請等五分鐘。"}, 403)
        if action != "transfer":
            db.execute(text("UPDATE staff_credentials SET is_admin=:role WHERE staff_id=:new"),
                       {**args, "role": action == "promote"})
            db.execute(text("DELETE FROM staff_sessions WHERE staff_id=:new"), args)
            db.execute(text("UPDATE staff_credentials SET failures=0, locked_until=NULL WHERE staff_id=:old"), args)
            return {"ok": True}
        db.execute(text("""
            UPDATE staff_credentials SET is_admin=(staff_id=:new), failures=0, locked_until=NULL
            WHERE staff_id IN (:old,:new)
        """), args)
        db.execute(text("DELETE FROM staff_sessions WHERE staff_id IN (:old,:new)"), args)
        db.execute(text("""
            INSERT INTO admin_transfers(previous_id,previous_name,successor_id,successor_name)
            VALUES (:old,:sender,:new,:recipient)
        """), args)
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/transfers")
def history():
    with engine.connect() as db:
        return [dict(r) for r in db.execute(text("""
            SELECT previous_name, successor_name, transferred_at
            FROM admin_transfers ORDER BY id DESC LIMIT 10
        """)).mappings()]


def same_site(request):
    origin = request.headers.get("origin")
    return (request.headers.get("sec-fetch-site") != "cross-site" and
            (not origin or urlsplit(origin).netloc == request.headers.get("host")))


def staff_route(path):
    if path in ("/", "/index.html", "/waiter.html", "/bar.html", "/manager.html",
                "/history.html", "/api/auth/me", "/api/auth/logout"):
        return True
    return path.startswith("/api/") and path.split("/", 3)[2] in {
        "orders", "stats", "drinks", "recipes", "substitutes", "ingredients",
        "stock-movements", "reorder", "history",
    }


async def protect(request, call_next):
    path = request.url.path
    if request.method not in ("GET", "HEAD") and not same_site(request):
        return JSONResponse({"detail": "來源不符"}, 403)
    if path in ("/login.html", "/api/auth/login", "/api/health") or path.startswith(("/js/", "/css/")):
        return await call_next(request)
    user = await asyncio.to_thread(lookup, request.cookies.get(COOKIE))
    if not user:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "請重新登入"}, 401)
        return RedirectResponse("/login.html", 303)
    if not user["is_admin"] and not staff_route(path):
        return JSONResponse({"detail": "限管理員操作"}, 403)
    marker = identity.set(user)
    try:
        res = await call_next(request)
        res.headers["Cache-Control"] = "no-store"
        return res
    finally:
        identity.reset(marker)
