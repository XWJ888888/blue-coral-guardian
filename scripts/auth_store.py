#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auth_store.py —— 蓝珊珊瑚卫士 账号体系（轻量、无外部依赖）
============================================================
设计：SQLite 存用户（独立库，不碰图鉴库）+ HMAC 无状态 token + PBKDF2 密码哈希。
角色：public（公众版）/ pro（专业版，保育人员，高精度修复珊瑚数据）/ admin（管理员）。

预置账号（首次初始化自动建，密码见 PASSWORDS 注释；部署后可改环境变量覆盖）：
  · 专业版：coralpro / CoralPro@2026   —— 保育/修复人员专用
  · 管理员：coraladmin / CoralAdmin@2026 —— 后台账号管理

接口（供 serve_cloud.py 调用）：
  init()                         建表 + 预置账号
  authenticate(username, password) -> dict|None   校验密码
  issue_token(user)              -> str
  verify_token(token)            -> dict|None
  register(username, password, nickname, invite) -> (ok, msg, user)
  list_users() / set_role(uid, role) / delete_user(uid) / change_password(...)
  activate_pro(username_or_uid, days)  开通专业版
"""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUTH_DIR = ROOT / "data" / "auth"
DB = AUTH_DIR / "users.db"
SECRET = os.environ.get("CORAL_AUTH_SECRET", "blue-coral-guardian-2026-local-secret").encode()
TOKEN_TTL = 30 * 24 * 3600          # 30 天

# 预置账号初始密码（首次初始化写入；用户可自行改）
SEED = [
    ("coraladmin", "CoralAdmin@2026", "管理员", "admin"),
    ("coralpro", "CoralPro@2026", "珊瑚保育专业版", "pro"),
]


def _hash_pw(pw: str, salt: bytes = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 120000)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def _check_pw(pw: str, stored: str) -> bool:
    try:
        s, d = stored.split("$", 1)
        salt = base64.b64decode(s)
        return hmac.compare_digest(_hash_pw(pw, salt).split("$", 1)[1], d)
    except Exception:
        return False


def _db() -> sqlite3.Connection:
    AUTH_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    return con


def init():
    con = _db()
    con.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        nickname TEXT DEFAULT '',
        role TEXT DEFAULT 'public',
        pro_until REAL DEFAULT 0,
        created_at REAL NOT NULL,
        last_login REAL DEFAULT 0,
        enabled INTEGER DEFAULT 1
    )""")
    con.commit()
    for u, p, nick, role in SEED:
        if not con.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
            until = time.time() + 365 * 24 * 3600 if role == "pro" else 0
            con.execute("INSERT INTO users (username,password_hash,nickname,role,pro_until,created_at) VALUES (?,?,?,?,?,?)",
                        (u, _hash_pw(p), nick, role, until, time.time()))
    con.commit()
    con.close()


def _pub(row) -> dict:
    role = row["role"]
    if role == "pro" and float(row["pro_until"] or 0) < time.time():
        role = "public"           # 专业版过期降级
    return {"id": row["id"], "username": row["username"], "nickname": row["nickname"] or row["username"],
            "role": role, "pro": role == "pro", "proUntil": float(row["pro_until"] or 0)}


def authenticate(username: str, password: str) -> dict | None:
    con = _db()
    row = con.execute("SELECT * FROM users WHERE username=?", (str(username).strip(),)).fetchone()
    con.close()
    if not row or not row["enabled"]:
        return None
    if not _check_pw(password or "", row["password_hash"]):
        return None
    con = _db()
    con.execute("UPDATE users SET last_login=? WHERE id=?", (time.time(), row["id"]))
    con.commit()
    con.close()
    return _pub(row)


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def issue_token(user: dict) -> str:
    payload = {"uid": user["id"], "u": user["username"], "r": user["role"],
               "exp": int(time.time()) + TOKEN_TTL, "iat": int(time.time())}
    body = _b64u(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    sig = _b64u(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
    return body + "." + sig


def verify_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".", 1)
        expect = _b64u(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            return None
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if int(payload.get("exp", 0)) < time.time():
            return None
        con = _db()
        row = con.execute("SELECT * FROM users WHERE id=?", (payload["uid"],)).fetchone()
        con.close()
        if not row or not row["enabled"]:
            return None
        return _pub(row)
    except Exception:
        return None


def register(username: str, password: str, nickname: str = "", invite: str = "") -> tuple[bool, str, dict | None]:
    username = str(username or "").strip()
    password = str(password or "")
    if len(username) < 3 or len(username) > 30:
        return False, "账号长度须 3–30 位", None
    if len(password) < 6:
        return False, "密码至少 6 位", None
    if not username.isalnum() and "_" not in username:
        return False, "账号仅支持字母、数字、下划线", None
    con = _db()
    if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        con.close()
        return False, "账号已存在", None
    # 邀请码决定角色：PRO 邀请码 → 专业版；ADMIN 邀请码→管理员（仅部署者知道）
    role = "public"
    pro_until = 0
    inv = str(invite or "").strip().upper()
    admin_inv = os.environ.get("CORAL_ADMIN_INVITE", "").strip()
    if inv and inv == os.environ.get("CORAL_PRO_INVITE", "CORALPRO2026"):
        role, pro_until = "pro", time.time() + 365 * 24 * 3600
    elif inv and admin_inv and inv == admin_inv:
        role = "admin"
    con.execute("INSERT INTO users (username,password_hash,nickname,role,pro_until,created_at) VALUES (?,?,?,?,?,?)",
                (username, _hash_pw(password), nickname or username, role, pro_until, time.time()))
    con.commit()
    row = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    con.close()
    return True, "注册成功", _pub(row)


def list_users() -> list[dict]:
    con = _db()
    rows = con.execute("SELECT * FROM users ORDER BY id").fetchall()
    con.close()
    return [{**_pub(r), "createdAt": r["created_at"], "lastLogin": r["last_login"], "enabled": bool(r["enabled"])} for r in rows]


def set_role(uid: int, role: str) -> bool:
    if role not in ("public", "pro", "admin"):
        return False
    con = _db()
    con.execute("UPDATE users SET role=?, pro_until=? WHERE id=?",
                (role, time.time() + 365 * 24 * 3600 if role == "pro" else 0, uid))
    con.commit()
    con.close()
    return True


def set_enabled(uid: int, enabled: bool) -> bool:
    con = _db()
    con.execute("UPDATE users SET enabled=? WHERE id=?", (1 if enabled else 0, uid))
    con.commit()
    con.close()
    return True


def delete_user(uid: int) -> bool:
    con = _db()
    con.execute("DELETE FROM users WHERE id=?", (uid,))
    con.commit()
    con.close()
    return True


def change_password(uid: int, new_pw: str) -> bool:
    if len(str(new_pw or "")) < 6:
        return False
    con = _db()
    con.execute("UPDATE users SET password_hash=? WHERE id=?", (_hash_pw(new_pw), uid))
    con.commit()
    con.close()
    return True


def activate_pro(identifier: str, days: int = 365) -> dict | None:
    con = _db()
    row = con.execute("SELECT * FROM users WHERE username=? OR CAST(id AS TEXT)=?",
                      (str(identifier), str(identifier))).fetchone()
    if not row:
        con.close()
        return None
    until = max(float(row["pro_until"] or 0), time.time()) + int(days) * 24 * 3600
    con.execute("UPDATE users SET role='pro', pro_until=? WHERE id=?", (until, row["id"]))
    con.commit()
    row = con.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
    con.close()
    return _pub(row)


def stats() -> dict:
    con = _db()
    total = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    pro = con.execute("SELECT COUNT(*) FROM users WHERE role='pro' AND pro_until>?", (time.time(),)).fetchone()[0]
    active = con.execute("SELECT COUNT(*) FROM users WHERE last_login>?", (time.time() - 30 * 86400,)).fetchone()[0]
    con.close()
    return {"total": total, "pro": pro, "active30d": active}


if __name__ == "__main__":
    init()
    print("auth db initialized at", DB)
    for u in list_users():
        print(" ", u)
