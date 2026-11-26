"""Passwords, at-rest encryption, browser sessions, API keys and request authorization."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request

from . import config, db
from .log import warn

# ------------------------------------------------------------------ encryption at rest
_fernet: Fernet | None = None


def fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        key = config.SECRET_KEY
        if not key:
            path = config.DATA_DIR / "secret.key"
            if not path.exists():
                path.write_text(Fernet.generate_key().decode())
                try:
                    path.chmod(0o600)
                except OSError:
                    pass
            key = path.read_text().strip()
        try:
            _fernet = Fernet(key.encode())
        except ValueError:  # allow any passphrase: derive a proper Fernet key from it
            _fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))
    return _fernet


def encrypt(obj) -> str:
    return fernet().encrypt(json.dumps(obj).encode()).decode()


def decrypt(token: str | None, default=None):
    if not token:
        return default
    try:
        return json.loads(fernet().decrypt(token.encode()))
    except InvalidToken:
        warn("could not decrypt a stored secret: was MAILOKUYAN_SECRET_KEY / secret.key changed?")
        return default


# ------------------------------------------------------------------ passwords
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


_DUMMY_HASH = hash_password(secrets.token_hex(16))


def burn_password_check(pw: str) -> None:
    """Same work as a real check, so a missing username cannot be told apart by response time."""
    verify_password(pw, _DUMMY_HASH)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# ------------------------------------------------------------------ login throttling
_fails: dict[str, list[float]] = {}
_lock = threading.Lock()
MAX_FAILS, WINDOW = 8, 900


def throttle_check(*keys: str) -> None:
    now = time.time()
    with _lock:
        for k in [k for k, v in _fails.items() if not v or now - v[-1] > WINDOW]:
            del _fails[k]  # keep the table small
        for key in keys:
            recent = [t for t in _fails.get(key, []) if now - t < WINDOW]
            if recent:
                _fails[key] = recent
            if len(recent) >= MAX_FAILS:
                raise HTTPException(429, "Çok fazla hatalı deneme. 15 dakika sonra tekrar deneyin.")


def throttle_fail(*keys: str) -> None:
    with _lock:
        for key in keys:
            _fails.setdefault(key, []).append(time.time())


# ------------------------------------------------------------------ sessions
SESSION_COOKIE = "mok_session"
SESSION_DAYS = 30


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    exp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.run("INSERT INTO sessions VALUES (?,?,?,?)", (_sha(token), user_id, db.now(), exp))
    return token


def delete_session(token: str) -> None:
    db.run("DELETE FROM sessions WHERE token_hash=?", (_sha(token),))


def delete_other_sessions(user_id: int, keep_token: str | None) -> None:
    db.run("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", (user_id, _sha(keep_token or "")))


# ------------------------------------------------------------------ API keys
SCOPES = {
    "read": "Read accounts, folders, messages and attachments; ask the AI about mail",
    "modify": "Mark read/unread, flag, move and delete messages; trigger sync",
    "send": "Send new mail and replies",
    "accounts": "Add, change and remove mail accounts",
}
KEY_PREFIX = "mok_"


def create_api_key(user_id: int, name: str, scopes: list[str]) -> tuple[int, str]:
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    kid = db.run(
        "INSERT INTO api_keys (user_id,name,prefix,key_hash,scopes,created_at) VALUES (?,?,?,?,?,?)",
        (user_id, name, raw[:10], _sha(raw), ",".join(scopes), db.now()))
    return kid, raw


# ------------------------------------------------------------------ request principal
@dataclass
class Principal:
    user_id: int
    username: str
    is_admin: bool
    via: str                      # "session" | "api_key"
    scopes: set[str] = field(default_factory=set)
    key_id: int | None = None

    def can(self, scope: str) -> bool:
        return self.via == "session" or scope in self.scopes


def from_bearer(header: str) -> Principal | None:
    """Resolve an 'Authorization: Bearer mok_...' header value to its owner, or None."""
    if not header.lower().startswith("bearer "):
        return None
    raw = header[7:].strip()
    r = db.one("SELECT k.id, k.scopes, k.last_used_at, u.id AS uid, u.username, u.is_admin FROM api_keys k "
               "JOIN users u ON u.id=k.user_id WHERE k.key_hash=? AND k.revoked=0", (_sha(raw),))
    if not r:
        return None
    if not r["last_used_at"] or r["last_used_at"][:16] != db.now()[:16]:  # at most one write per minute
        db.run("UPDATE api_keys SET last_used_at=? WHERE id=?", (db.now(), r["id"]))
    return Principal(r["uid"], r["username"], bool(r["is_admin"]), "api_key",
                     set(filter(None, r["scopes"].split(","))), r["id"])


def _from_request(request: Request) -> Principal | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return from_bearer(auth)
    token =request.cookies.get(SESSION_COOKIE)
    if token:
        r = db.one("SELECT u.id, u.username, u.is_admin, s.expires_at FROM sessions s JOIN users u ON u.id=s.user_id "
                   "WHERE s.token_hash=?", (_sha(token),))
        if r and r["expires_at"] > db.now():
            # Browser requests that change state must carry our custom header: a foreign site
            # cannot add it to a cross-origin request without a CORS preflight we never allow.
            if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-mailokuyan") != "1":
                raise HTTPException(403, "Missing X-MailOkuyan header")
            return Principal(r["id"], r["username"], bool(r["is_admin"]), "session")
    return None


def current(request: Request) -> Principal:
    p = _from_request(request)
    if not p:
        raise HTTPException(401, "Not authenticated: send 'Authorization: Bearer <API key>' or log in")
    return p


def need(scope: str):
    def dep(p: Principal = Depends(current)) -> Principal:
        if not p.can(scope):
            raise HTTPException(403, f"This API key lacks the '{scope}' scope")
        return p
    return dep


def session_only(p: Principal = Depends(current)) -> Principal:
    if p.via != "session":
        raise HTTPException(403, "This action is only allowed from the web panel, not with an API key")
    return p


def admin_only(p: Principal = Depends(session_only)) -> Principal:
    if not p.is_admin:
        raise HTTPException(403, "Admin only")
    return p


# ------------------------------------------------------------------ per-user settings
SECRET_SETTINGS = {"telegram_token", "anthropic_api_key", "webhook_secret", "outlook_client_secret"}
DEFAULT_SETTINGS = {
    "telegram_token": "", "telegram_chat_id": "", "notify_level": "important_normal",
    "daily_digest_time": "08:30", "timezone": "Europe/Istanbul",
    "anthropic_api_key": "", "model": "", "effort": "low", "ai_enabled": True,
    "webhook_url": "", "webhook_secret": "", "outlook_client_id": "",
}


def get_settings(user_id: int) -> dict:
    s = dict(DEFAULT_SETTINGS)
    for r in db.all("SELECT key, value FROM settings WHERE user_id=?", (user_id,)):
        v = r["value"]
        s[r["key"]] = decrypt(v, "") if r["key"] in SECRET_SETTINGS else json.loads(v)
    return s


def set_settings(user_id: int, values: dict) -> None:
    with db.conn() as c:
        for k, v in values.items():
            if k not in DEFAULT_SETTINGS:
                continue
            stored = encrypt(v) if k in SECRET_SETTINGS else json.dumps(v)
            c.execute("INSERT OR REPLACE INTO settings VALUES (?,?,?)", (user_id, k, stored))


def users_with_setting(key: str) -> list[int]:
    return [r["user_id"] for r in db.all("SELECT user_id FROM settings WHERE key=?", (key,))]
