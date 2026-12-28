"""在可信任的部署終端建立或重設管理員。"""
from getpass import getpass
from sqlalchemy import text
from backend.auth import engine, provision

if __name__ == "__main__":
    name = input("管理員名字（可用現有名單） ").strip()
    password = getpass("個人密碼（12 至 128 字） ")
    if not 1 <= len(name) <= 40 or not 12 <= len(password) <= 128 or password != getpass("再次輸入 "):
        raise SystemExit("請確認名字長度、密碼長度及兩次輸入是否相同")
    with engine.begin() as db:
        key = db.scalar(text("INSERT INTO staff(name) VALUES (:n) "
                             "ON CONFLICT(name) DO UPDATE SET active=true RETURNING id"), {"n": name})
        provision(db, key, password, admin=True)
    print("已設定管理員。舊登入已失效。")
