# FILE: C:\Users\PC\GenomeX\genx\bridge\auth_service.py
# --- BEGIN FILE ---
"""
auth_service.py — user store, password verification, license management.

Storage: SQLite (bridge_auth.db next to this file).
Passwords: bcrypt(sha256(password)) — client sends sha256; server bcrypts at
rest.
Licenses: HMAC-signed tokens embedding user_id, plan, expiry, symbol whitelist.

This module is for user/license auth on the /ws endpoint. It is NOT the
engine Bearer token check — that lives in engine_endpoint.py (GENX_ENGINE_TOKEN,
constant-time compare).

§7.1: no MT5, no operator imports.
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
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

try:
    from passlib.hash import bcrypt as _bcrypt
except ImportError:
    _bcrypt = None
    print("[AUTH] passlib not installed — run `pip install passlib[bcrypt]`")


DB_PATH = Path(__file__).resolve().parent / "bridge_auth.db"
LICENSE_SECRET_ENV = "GENX_LICENSE_SECRET"
LICENSE_VERSION = "1"
LICENSE_PREFIX = "GENX"
EXPIRY_GRACE_HOURS = 24

_FALLBACK_SECRET: Optional[bytes] = None


def _get_secret() -> bytes:
    global _FALLBACK_SECRET
    secret_hex = os.environ.get(LICENSE_SECRET_ENV)
    if secret_hex:
        try:
            return bytes.fromhex(secret_hex)
        except ValueError:
            print(f"[AUTH] {LICENSE_SECRET_ENV} is not valid hex; ignoring")
    if _FALLBACK_SECRET is None:
        _FALLBACK_SECRET = secrets.token_bytes(32)
        print(f"[AUTH] No {LICENSE_SECRET_ENV} set — using an ephemeral secret.")
    return _FALLBACK_SECRET


@dataclass
class User:
    user_id: str
    username: str
    password_hash: str
    plan: str
    created_at: str
    active: bool = True
    notes: str = ""


@dataclass
class License:
    license_key: str
    user_id: str
    plan: str
    issued_at: str
    expires_at: str
    symbol_whitelist: list = field(default_factory=list)
    max_positions: int = 7
    revoked: bool = False
    hw_fingerprint: str = ""
    activated_at: str = ""


@dataclass
class AuthResult:
    ok: bool
    reason: str = ""
    user_id: str = ""
    username: str = ""
    plan: str = ""
    license_key: str = ""
    expires_at: str = ""
    max_positions: int = 7
    symbol_whitelist: list = field(default_factory=list)


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(DB_PATH), timeout=10)
    c.row_factory = sqlite3.Row
    return c


_db_initialized = False


def init_db() -> None:
    global _db_initialized
    if _db_initialized:
        return
    with _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id       TEXT PRIMARY KEY,
            username      TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            plan          TEXT NOT NULL DEFAULT 'free',
            created_at    TEXT NOT NULL,
            active        INTEGER NOT NULL DEFAULT 1,
            notes         TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS licenses (
            license_key      TEXT PRIMARY KEY,
            user_id          TEXT NOT NULL,
            plan             TEXT NOT NULL,
            issued_at        TEXT NOT NULL,
            expires_at       TEXT NOT NULL,
            symbol_whitelist TEXT NOT NULL DEFAULT '[]',
            max_positions    INTEGER NOT NULL DEFAULT 7,
            revoked          INTEGER NOT NULL DEFAULT 0,
            hw_fingerprint   TEXT NOT NULL DEFAULT '',
            activated_at     TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_licenses_user ON licenses(user_id);
        CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);
        """)
    _db_initialized = True


# Call once at module load. Idempotent.
try:
    init_db()
except Exception as _e:
    print(f"[AUTH] init_db at import failed: {_e}")


def hash_password(sha256_hex: str) -> str:
    if _bcrypt is None:
        raise RuntimeError("passlib not installed")
    return _bcrypt.hash(sha256_hex)


def verify_password(sha256_hex: str, stored_bcrypt: str) -> bool:
    if _bcrypt is None:
        return False
    try:
        return _bcrypt.verify(sha256_hex, stored_bcrypt)
    except Exception:
        return False


def _b32_encode(data: bytes) -> str:
    return base64.b32encode(data).decode("ascii").rstrip("=")


def _b32_decode(s: str) -> bytes:
    s = s.upper().replace("-", "")
    pad = (-len(s)) % 8
    return base64.b32decode(s + ("=" * pad))


def encode_license_payload(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return _b32_encode(raw)


def sign_payload(encoded_payload: str) -> str:
    secret = _get_secret()
    mac = hmac.new(secret, encoded_payload.encode("ascii"), hashlib.sha256).digest()
    return _b32_encode(mac[:16])


def build_license_key(
    user_id: str, plan: str, expires_at: str,
    symbol_whitelist: list, max_positions: int,
) -> str:
    payload = {
        "v": LICENSE_VERSION, "uid": user_id, "plan": plan,
        "exp": expires_at, "sym": symbol_whitelist, "cap": max_positions,
        "iat": int(time.time()),
    }
    enc = encode_license_payload(payload)
    sig = sign_payload(enc)
    return f"{LICENSE_PREFIX}-{enc}-{sig}"


def parse_license_key(key: str) -> tuple[Optional[dict], Optional[str]]:
    parts = key.strip().split("-")
    if len(parts) < 3 or parts[0].upper() != LICENSE_PREFIX:
        return None, "malformed key (prefix)"
    sig = parts[-1]
    enc = "".join(parts[1:-1])
    if not enc or not sig:
        return None, "malformed key (empty parts)"
    expected_sig = sign_payload(enc)
    if not hmac.compare_digest(sig.upper(), expected_sig.upper()):
        return None, "signature mismatch"
    try:
        raw = _b32_decode(enc)
        payload = json.loads(raw.decode("utf-8"))
    except Exception as e:
        return None, f"payload decode failed: {e}"
    if payload.get("v") != LICENSE_VERSION:
        return None, f"unsupported license version {payload.get('v')}"
    return payload, None


def _new_user_id() -> str:
    return f"u_{secrets.token_hex(6)}"


def create_user(username: str, sha256_hex: str, plan: str = "free",
                notes: str = "") -> User:
    init_db()
    uid = _new_user_id()
    now = datetime.now(timezone.utc).isoformat()
    ph = hash_password(sha256_hex)
    with _conn() as c:
        try:
            c.execute(
                "INSERT INTO users (user_id, username, password_hash, plan, "
                "created_at, active, notes) VALUES (?, ?, ?, ?, ?, 1, ?)",
                (uid, username, ph, plan, now, notes),
            )
        except sqlite3.IntegrityError:
            raise ValueError(f"Username '{username}' already exists")
    return User(uid, username, ph, plan, now, True, notes)


def get_user_by_username(username: str) -> Optional[User]:
    with _conn() as c:
        row = c.execute("SELECT * FROM users WHERE username = ?",
                        (username,)).fetchone()
    if not row:
        return None
    return User(
        user_id=row["user_id"], username=row["username"],
        password_hash=row["password_hash"], plan=row["plan"],
        created_at=row["created_at"], active=bool(row["active"]),
        notes=row["notes"] or "",
    )


def get_user_by_id(user_id: str) -> Optional[User]:
    with _conn() as c:
        row = c.execute("SELECT * FROM users WHERE user_id = ?",
                        (user_id,)).fetchone()
    if not row:
        return None
    return User(
        user_id=row["user_id"], username=row["username"],
        password_hash=row["password_hash"], plan=row["plan"],
        created_at=row["created_at"], active=bool(row["active"]),
        notes=row["notes"] or "",
    )


def set_user_active(username: str, active: bool) -> bool:
    with _conn() as c:
        cur = c.execute("UPDATE users SET active = ? WHERE username = ?",
                        (1 if active else 0, username))
        return cur.rowcount > 0


def list_users() -> list[User]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    return [
        User(r["user_id"], r["username"], r["password_hash"], r["plan"],
             r["created_at"], bool(r["active"]), r["notes"] or "")
        for r in rows
    ]


def issue_license(user_id: str, plan: str = "", expires_at: str = "",
                  symbol_whitelist: Optional[list] = None,
                  max_positions: int = 7) -> License:
    init_db()
    with _conn() as c:
        user_row = c.execute("SELECT * FROM users WHERE user_id = ?",
                             (user_id,)).fetchone()
    if not user_row:
        raise ValueError(f"Unknown user_id {user_id}")
    plan = plan or user_row["plan"]
    whitelist = symbol_whitelist or []
    key = build_license_key(user_id, plan, expires_at, whitelist, max_positions)
    now = datetime.now(timezone.utc).isoformat()
    with _conn() as c:
        c.execute(
            "INSERT INTO licenses (license_key, user_id, plan, issued_at, "
            "expires_at, symbol_whitelist, max_positions, revoked, "
            "hw_fingerprint, activated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 0, '', '')",
            (key, user_id, plan, now, expires_at,
             json.dumps(whitelist), max_positions),
        )
    return License(key, user_id, plan, now, expires_at, whitelist,
                   max_positions, False, "", "")


def get_license(license_key: str) -> Optional[License]:
    with _conn() as c:
        row = c.execute("SELECT * FROM licenses WHERE license_key = ?",
                        (license_key,)).fetchone()
    if not row:
        return None
    return License(
        license_key=row["license_key"], user_id=row["user_id"],
        plan=row["plan"], issued_at=row["issued_at"],
        expires_at=row["expires_at"],
        symbol_whitelist=json.loads(row["symbol_whitelist"] or "[]"),
        max_positions=row["max_positions"], revoked=bool(row["revoked"]),
        hw_fingerprint=row["hw_fingerprint"] or "",
        activated_at=row["activated_at"] or "",
    )


def revoke_license(license_key: str) -> bool:
    with _conn() as c:
        cur = c.execute("UPDATE licenses SET revoked = 1 WHERE license_key = ?",
                        (license_key,))
        return cur.rowcount > 0


def list_licenses_for_user(user_id: str) -> list[License]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM licenses WHERE user_id = ? ORDER BY issued_at DESC",
            (user_id,)).fetchall()
    out = []
    for r in rows:
        out.append(License(
            license_key=r["license_key"], user_id=r["user_id"],
            plan=r["plan"], issued_at=r["issued_at"],
            expires_at=r["expires_at"],
            symbol_whitelist=json.loads(r["symbol_whitelist"] or "[]"),
            max_positions=r["max_positions"], revoked=bool(r["revoked"]),
            hw_fingerprint=r["hw_fingerprint"] or "",
            activated_at=r["activated_at"] or "",
        ))
    return out


def bind_hw_fingerprint(license_key: str, hw_fingerprint: str) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    with _conn() as c:
        cur = c.execute(
            "UPDATE licenses SET hw_fingerprint = ?, activated_at = ? "
            "WHERE license_key = ? AND hw_fingerprint = ''",
            (hw_fingerprint, now, license_key),
        )
        return cur.rowcount > 0


def reset_hw_fingerprint(license_key: str) -> bool:
    with _conn() as c:
        cur = c.execute(
            "UPDATE licenses SET hw_fingerprint = '', activated_at = '' "
            "WHERE license_key = ?",
            (license_key,),
        )
        return cur.rowcount > 0


def authenticate(username: str, sha256_password: str, license_key: str,
                 hw_fingerprint: str) -> AuthResult:
    init_db()

    user = get_user_by_username(username)
    if user is None:
        return AuthResult(ok=False, reason="user_not_found")
    if not user.active:
        return AuthResult(ok=False, reason="user_disabled")

    if not verify_password(sha256_password, user.password_hash):
        return AuthResult(ok=False, reason="bad_password")

    payload, err = parse_license_key(license_key)
    if payload is None:
        return AuthResult(ok=False, reason=f"license_invalid: {err}")

    lic = get_license(license_key)
    if lic is None:
        return AuthResult(ok=False, reason="license_not_found")
    if lic.revoked:
        return AuthResult(ok=False, reason="license_revoked")
    if lic.user_id != user.user_id:
        return AuthResult(ok=False, reason="license_user_mismatch")

    if lic.expires_at:
        try:
            exp = datetime.fromisoformat(lic.expires_at).replace(
                tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if now > exp + timedelta(hours=EXPIRY_GRACE_HOURS):
                return AuthResult(ok=False, reason="license_expired")
        except Exception:
            pass

    if not lic.hw_fingerprint:
        bind_hw_fingerprint(license_key, hw_fingerprint)
    elif lic.hw_fingerprint != hw_fingerprint:
        return AuthResult(ok=False, reason="hw_mismatch")

    return AuthResult(
        ok=True, user_id=user.user_id, username=user.username,
        plan=lic.plan, license_key=license_key, expires_at=lic.expires_at,
        max_positions=lic.max_positions,
        symbol_whitelist=lic.symbol_whitelist,
    )


def gen_secret() -> str:
    return secrets.token_hex(32)
# --- END FILE ---