"""REST API v1. Interactive docs: /docs, machine-readable spec: /openapi.json."""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator

from . import ai, config, db, netguard, notify, runtime, security, store
from .log import warn
from .providers import PRESET_BY_ID, PRESETS, ProviderError, make
from .providers import outlook_graph
from .security import Principal, admin_only, current, need, session_only

router = APIRouter(prefix="/api/v1")
Scope = Literal["read", "modify", "send", "accounts"]


def provider_error(e: Exception) -> HTTPException:
    if isinstance(e, ProviderError):
        return HTTPException(502, str(e))
    if isinstance(e, (netguard.BlockedAddress, ValueError)):
        return HTTPException(400, str(e))
    warn(f"unexpected provider error: {e!r}")  # details go to the log, not to the client
    return HTTPException(500, "Beklenmeyen bir hata oluştu; ayrıntılar sunucu günlüğünde")


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


USERNAME_RE = re.compile(r"^[\w.@-]{2,64}$")
EMAIL_RE = re.compile(r'^[^\s@<>,;"\\]{1,200}@[^\s@<>,;"\\]{1,200}$')


# =============================================================== auth
class Credentials(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=8, max_length=256)

    @field_validator("username")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not USERNAME_RE.match(v):
            raise ValueError("Kullanıcı adı 2-64 karakter olmalı; harf, rakam ve . _ @ - kullanılabilir")
        return v


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class SetupIn(Credentials):
    code: str = Field(description="One-time setup code printed in the server log on first start")


class UserOut(BaseModel):
    id: int
    username: str
    is_admin: bool


def _set_cookie(resp: Response, token: str) -> None:
    resp.set_cookie(security.SESSION_COOKIE, token, max_age=security.SESSION_DAYS * 86400, httponly=True,
                    samesite="strict", secure=config.SECURE_COOKIES, path="/")


@router.get("/setup", tags=["auth"], summary="Is first-run setup needed?")
def setup_status():
    return {"needed": db.one("SELECT 1 FROM users LIMIT 1") is None, "registration": config.ALLOW_REGISTRATION}


@router.post("/setup", tags=["auth"], response_model=UserOut, summary="Create the first admin (first run only)")
def setup(body: SetupIn, request: Request, response: Response):
    security.throttle_check("setup:" + _ip(request), "setup")
    if db.one("SELECT 1 FROM users LIMIT 1"):
        raise HTTPException(409, "Kurulum zaten yapılmış")
    if not secrets.compare_digest(body.code.strip(), db.kv_get("setup_code") or ""):
        security.throttle_fail("setup:" + _ip(request), "setup")
        raise HTTPException(403, "Kurulum kodu yanlış. Kodu sunucu günlüğünde bulabilirsiniz (docker compose logs).")
    uid = db.run("INSERT INTO users (username,password_hash,is_admin,created_at) VALUES (?,?,1,?)",
                 (body.username.strip(), security.hash_password(body.password), db.now()))
    db.kv_set("setup_code", None)
    runtime.import_legacy()
    _set_cookie(response, security.create_session(uid))
    return UserOut(id=uid, username=body.username.strip(), is_admin=True)


@router.post("/register", tags=["auth"], response_model=UserOut, summary="Self-registration (if enabled)")
def register(body: Credentials, request: Request, response: Response):
    if not config.ALLOW_REGISTRATION:
        raise HTTPException(403, "Kayıt kapalı; yöneticiden hesap isteyin")
    security.throttle_check("register:" + _ip(request))
    security.throttle_fail("register:" + _ip(request))  # at most 8 sign-ups per address per 15 minutes
    if db.one("SELECT 1 FROM users WHERE username=?", (body.username.strip(),)):
        raise HTTPException(409, "Bu kullanıcı adı alınmış")
    uid = db.run("INSERT INTO users (username,password_hash,is_admin,created_at) VALUES (?,?,0,?)",
                 (body.username.strip(), security.hash_password(body.password), db.now()))
    _set_cookie(response, security.create_session(uid))
    return UserOut(id=uid, username=body.username.strip(), is_admin=False)


@router.post("/auth/login", tags=["auth"], response_model=UserOut, summary="Log in to the web panel")
def login(body: LoginIn, request: Request, response: Response):
    keys = ("login:" + _ip(request), "user:" + body.username.strip().lower())
    security.throttle_check(*keys)
    r = db.one("SELECT * FROM users WHERE username=?", (body.username.strip(),))
    if r is None:
        security.burn_password_check(body.password)
    if not r or not security.verify_password(body.password, r["password_hash"]):
        security.throttle_fail(*keys)
        time.sleep(0.5)
        raise HTTPException(401, "Kullanıcı adı ya da şifre yanlış")
    _set_cookie(response, security.create_session(r["id"]))
    return UserOut(id=r["id"], username=r["username"], is_admin=bool(r["is_admin"]))


@router.post("/auth/logout", tags=["auth"])
def logout(request: Request, response: Response, p: Principal = Depends(session_only)):
    tok = request.cookies.get(security.SESSION_COOKIE)
    if tok:
        security.delete_session(tok)
    response.delete_cookie(security.SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me", tags=["auth"], summary="Who am I (works with session or API key)")
def me(p: Principal = Depends(current)):
    return {"id": p.user_id, "username": p.username, "is_admin": p.is_admin, "via": p.via,
            "scopes": sorted(security.SCOPES) if p.via == "session" else sorted(p.scopes)}


class PasswordIn(BaseModel):
    current: str
    new: str = Field(min_length=8, max_length=256)


@router.post("/me/password", tags=["auth"])
def change_password(body: PasswordIn, request: Request, p: Principal = Depends(session_only)):
    security.throttle_check(f"pw:{p.user_id}")
    r = db.one("SELECT password_hash FROM users WHERE id=?", (p.user_id,))
    if not security.verify_password(body.current, r["password_hash"]):
        security.throttle_fail(f"pw:{p.user_id}")
        raise HTTPException(403, "Mevcut şifre yanlış")
    db.run("UPDATE users SET password_hash=? WHERE id=?", (security.hash_password(body.new), p.user_id))
    security.delete_other_sessions(p.user_id, request.cookies.get(security.SESSION_COOKIE))
    return {"ok": True, "other_sessions_closed": True}


# ---------------------------------------------------------------- users (admin)
class NewUserIn(Credentials):
    is_admin: bool = False


@router.get("/users", tags=["admin"], response_model=list[UserOut])
def users(p: Principal = Depends(admin_only)):
    return [UserOut(id=r["id"], username=r["username"], is_admin=bool(r["is_admin"]))
            for r in db.all("SELECT * FROM users ORDER BY id")]


@router.post("/users", tags=["admin"], response_model=UserOut)
def add_user(body: NewUserIn, p: Principal = Depends(admin_only)):
    if db.one("SELECT 1 FROM users WHERE username=?", (body.username.strip(),)):
        raise HTTPException(409, "Bu kullanıcı adı alınmış")
    uid = db.run("INSERT INTO users (username,password_hash,is_admin,created_at) VALUES (?,?,?,?)",
                 (body.username.strip(), security.hash_password(body.password), int(body.is_admin), db.now()))
    return UserOut(id=uid, username=body.username.strip(), is_admin=body.is_admin)


@router.delete("/users/{user_id}", tags=["admin"])
def delete_user(user_id: int, p: Principal = Depends(admin_only)):
    if user_id == p.user_id:
        raise HTTPException(400, "Kendinizi silemezsiniz")
    db.run("DELETE FROM users WHERE id=?", (user_id,))
    return {"ok": True}


# =============================================================== API keys
class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80, description="e.g. 'my-agent'")
    scopes: list[Scope] = Field(default=["read"], min_length=1)


class KeyOut(BaseModel):
    id: int
    name: str
    prefix: str
    scopes: list[str]
    created_at: str
    last_used_at: str | None


class KeyCreated(KeyOut):
    key: str = Field(description="Shown only once. Send as 'Authorization: Bearer <key>'.")


@router.get("/keys", tags=["api keys"], response_model=list[KeyOut])
def keys(p: Principal = Depends(session_only)):
    return [KeyOut(id=r["id"], name=r["name"], prefix=r["prefix"], scopes=r["scopes"].split(","),
                   created_at=r["created_at"], last_used_at=r["last_used_at"])
            for r in db.all("SELECT * FROM api_keys WHERE user_id=? AND revoked=0 ORDER BY id DESC", (p.user_id,))]


@router.post("/keys", tags=["api keys"], response_model=KeyCreated, summary="Create an API key for an agent")
def create_key(body: KeyIn, p: Principal = Depends(session_only)):
    scopes = sorted(set(body.scopes))
    kid, raw = security.create_api_key(p.user_id, body.name.strip(), scopes)
    return KeyCreated(id=kid, name=body.name.strip(), prefix=raw[:10], scopes=scopes, created_at=db.now(),
                      last_used_at=None, key=raw)


@router.delete("/keys/{key_id}", tags=["api keys"])
def revoke_key(key_id: int, p: Principal = Depends(session_only)):
    db.run("UPDATE api_keys SET revoked=1 WHERE id=? AND user_id=?", (key_id, p.user_id))
    return {"ok": True}


@router.get("/scopes", tags=["api keys"])
def scopes():
    return security.SCOPES


# =============================================================== accounts
class ServerIn(BaseModel):
    host: str = Field("", max_length=253)
    port: int | None = Field(None, ge=1, le=65535)
    security: Literal["ssl", "starttls", "none"] = "ssl"


def _folders(v):
    if v is None:
        return v
    if len(v) > 50:
        raise ValueError("En fazla 50 klasör izlenebilir")
    return [netguard.clean_folder(x) for x in v]


def _email(v: str) -> str:
    v = v.strip()
    if not EMAIL_RE.match(v):
        raise ValueError(f"Geçersiz e-posta adresi: {v[:80]}")
    return v


class AccountIn(BaseModel):
    preset: str = Field(description="Provider preset id from GET /providers, e.g. 'gmail' or 'custom'")
    email: str
    password: str = Field(description="Password or app password. Stored encrypted.")
    name: str | None = Field(None, description="Short label; generated from the address if omitted")
    username: str | None = Field(None, description="IMAP login if different from the address")
    imap: ServerIn | None = Field(None, description="Overrides the preset's IMAP server")
    smtp: ServerIn | None = Field(None, description="Overrides the preset's SMTP server; host '' disables sending")
    smtp_username: str | None = None
    smtp_password: str | None = None
    verify_tls: bool | None = None
    folders: list[str] = Field(default=["INBOX"], description="Folders to sync")
    display_name: str | None = Field(None, description="Sender name for outgoing mail")
    save_sent: bool | None = Field(None, description="Append sent mail to the Sent folder via IMAP")

    _v_folders = field_validator("folders")(classmethod(lambda cls, v: _folders(v)))
    _v_email = field_validator("email")(classmethod(lambda cls, v: _email(v)))


class AccountPatch(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    folders: list[str] | None = None
    display_name: str | None = None
    password: str | None = None
    smtp_password: str | None = None

    _v_folders = field_validator("folders")(classmethod(lambda cls, v: _folders(v)))


class AccountOut(BaseModel):
    id: int
    name: str
    provider: str
    preset: str | None
    email: str
    enabled: bool
    folders: list[str]
    can_send: bool
    last_sync: str | None
    error: str | None
    message_count: int


def _acc_out(a: dict) -> AccountOut:
    n = db.one("SELECT COUNT(*) n FROM messages WHERE account_id=?", (a["id"],))["n"]
    cfg = a["config"]
    return AccountOut(id=a["id"], name=a["name"], provider=a["provider"], preset=cfg.get("preset"), email=a["email"],
                      enabled=bool(a["enabled"]), folders=cfg.get("folders") or [],
                      can_send=a["provider"] == "outlook" or bool((cfg.get("smtp") or {}).get("host")),
                      last_sync=a["health"].get("last_sync"), error=a["health"].get("error"), message_count=n)


def _unique_name(user_id: int, email: str, wanted: str | None) -> str:
    wanted = re.sub(r"[\x00-\x1f\x7f<>]", "", wanted or "")[:60]
    base = wanted.strip() or re.sub(r"[^a-z0-9]+", "-", email.lower().replace("@", "-")).strip("-")[:40]
    names = {r["name"] for r in db.all("SELECT name FROM accounts WHERE user_id=?", (user_id,))}
    name, i = base or "hesap", 2
    while name in names:
        name, i = f"{base}-{i}", i + 1
    return name


def _account_or_404(p: Principal, account_id: int) -> dict:
    a = store.get_account(p.user_id, account_id)
    if not a:
        raise HTTPException(404, "Hesap bulunamadı")
    return a


@router.get("/providers", tags=["accounts"], summary="Supported providers and their presets")
def providers(p: Principal = Depends(current)):
    return PRESETS


@router.get("/accounts", tags=["accounts"], response_model=list[AccountOut])
def accounts(p: Principal = Depends(need("read"))):
    return [_acc_out(a) for a in store.list_accounts(p.user_id)]


@router.post("/accounts", tags=["accounts"], response_model=AccountOut,
             summary="Connect an IMAP/SMTP account (Gmail, Yandex, own server, ...). The connection is tested first.")
def add_account(body: AccountIn, p: Principal = Depends(need("accounts"))):
    preset = PRESET_BY_ID.get(body.preset)
    if not preset or preset["kind"] != "imap":
        raise HTTPException(400, "Geçersiz preset. Outlook için /accounts/outlook/start kullanın.")
    imap = dict(preset["imap"])
    smtp = dict(preset.get("smtp") or {})
    if body.imap:
        imap.update({k: v for k, v in body.imap.model_dump().items() if v not in (None, "")})
    if body.smtp:
        smtp.update({k: v for k, v in body.smtp.model_dump().items() if v is not None})
    if not imap.get("port"):
        imap["port"] = 993 if imap.get("security") == "ssl" else 143
    if smtp.get("host") and not smtp.get("port"):
        smtp["port"] = 465 if smtp.get("security") == "ssl" else 587
    try:
        netguard.check_host(imap.get("host", ""), imap.get("port"), allow_private=p.is_admin)
        if smtp.get("host"):
            netguard.check_host(smtp["host"], smtp.get("port"), allow_private=p.is_admin)
    except netguard.BlockedAddress as e:
        raise HTTPException(400, str(e))
    cfg = {"preset": body.preset, "imap": imap, "smtp": smtp, "folders": body.folders or ["INBOX"],
           "username": (body.username or body.email).strip(),
           "verify_tls": preset.get("verify_tls", True) if body.verify_tls is None else body.verify_tls,
           "save_sent": preset.get("save_sent", True) if body.save_sent is None else body.save_sent}
    if body.smtp_username:
        cfg["smtp_username"] = body.smtp_username
    if body.display_name:
        cfg["display_name"] = body.display_name
    secret = {"password": body.password.replace(" ", "") if body.preset == "gmail" else body.password}
    if body.smtp_password:
        secret["smtp_password"] = body.smtp_password
    acc = {"id": 0, "user_id": p.user_id, "provider": "imap", "email": body.email.strip(), "config": cfg}
    try:
        info = make(acc, secret, {}).test()
    except Exception as e:
        raise provider_error(e)
    if info.get("smtp") not in (None, "ok"):
        raise HTTPException(502, f"IMAP çalışıyor ama gönderme (SMTP) başarısız: {info['smtp']}")
    name = _unique_name(p.user_id, body.email, body.name)
    aid = db.run("INSERT INTO accounts (user_id,name,provider,email,config,secret,created_at) VALUES (?,?,?,?,?,?,?)",
                 (p.user_id, name, "imap", body.email.strip(), json.dumps(cfg), security.encrypt(secret), db.now()))
    runtime.worker.request(aid)
    return _acc_out(store.get_account(p.user_id, aid))


# ---------------------------------------------------------------- Outlook device-code sign-in
class OutlookStartIn(BaseModel):
    client_id: str | None = Field(None, description="Entra app (client) id; defaults to your settings / server env")
    name: str | None = None


_flows: dict[str, dict] = {}


def _finish_outlook(fid: str) -> None:
    f = _flows[fid]
    try:
        email_, cache = outlook_graph.finish_device_flow(f.pop("state"))
        cfg = {"preset": "outlook", "client_id": f["client_id"], "folders": ["inbox"]}
        secret = {"token_cache": cache}
        acc = {"id": 0, "user_id": f["user_id"], "provider": "outlook", "email": email_, "config": cfg}
        make(acc, secret, {}).test()
        name = _unique_name(f["user_id"], email_ or "outlook", f.get("name"))
        aid = db.run("INSERT INTO accounts (user_id,name,provider,email,config,secret,created_at) VALUES (?,?,?,?,?,?,?)",
                     (f["user_id"], name, "outlook", email_, json.dumps(cfg), security.encrypt(secret), db.now()))
        runtime.worker.request(aid)
        f.update(status="done", account_id=aid, email=email_)
    except Exception as e:
        f.update(status="error", error=str(e)[:300])


@router.post("/accounts/outlook/start", tags=["accounts"],
             summary="Start Microsoft sign-in; show verification_uri and user_code to the user")
def outlook_start(body: OutlookStartIn, p: Principal = Depends(need("accounts"))):
    cid = (body.client_id or security.get_settings(p.user_id).get("outlook_client_id")
           or config.OUTLOOK_CLIENT_ID or "").strip()
    if not cid:
        raise HTTPException(400, "Outlook için bir Entra uygulama (istemci) kimliği gerekli")
    try:
        st = outlook_graph.start_device_flow(cid)
    except Exception as e:
        raise provider_error(e)
    if body.client_id:
        security.set_settings(p.user_id, {"outlook_client_id": cid})
    fid = uuid.uuid4().hex
    now = time.time()
    for k in [k for k, f in _flows.items() if now - f.get("t", now) > 1800]:
        _flows.pop(k, None)  # forget finished / abandoned sign-ins
    _flows[fid] = {"t": now, "user_id": p.user_id, "client_id": cid, "name": body.name, "state": st, "status": "pending"}
    threading.Thread(target=_finish_outlook, args=(fid,), daemon=True).start()
    fl = st["flow"]
    return {"flow_id": fid, "verification_uri": fl["verification_uri"], "user_code": fl["user_code"],
            "expires_in": fl.get("expires_in", 900)}


@router.get("/accounts/outlook/{flow_id}", tags=["accounts"], summary="Poll an Outlook sign-in")
def outlook_status(flow_id: str, p: Principal = Depends(need("accounts"))):
    f = _flows.get(flow_id)
    if not f or f["user_id"] != p.user_id:
        raise HTTPException(404, "Giriş bulunamadı")
    return {k: f.get(k) for k in ("status", "account_id", "email", "error")}


@router.get("/accounts/{account_id}", tags=["accounts"], response_model=AccountOut)
def account(account_id: int, p: Principal = Depends(need("read"))):
    return _acc_out(_account_or_404(p, account_id))


@router.patch("/accounts/{account_id}", tags=["accounts"], response_model=AccountOut)
def patch_account(account_id: int, body: AccountPatch, p: Principal = Depends(need("accounts"))):
    a = _account_or_404(p, account_id)
    cfg = a["config"]
    if body.folders is not None:
        cfg["folders"] = body.folders or cfg.get("folders")
    if body.display_name is not None:
        cfg["display_name"] = body.display_name
    if body.password or body.smtp_password:
        sec = security.decrypt(a["secret"], {})
        if body.password:
            sec["password"] = body.password
        if body.smtp_password:
            sec["smtp_password"] = body.smtp_password
        db.run("UPDATE accounts SET secret=? WHERE id=?", (security.encrypt(sec), account_id))
    if body.name:
        db.run("UPDATE accounts SET name=? WHERE id=?", (_unique_name(p.user_id, a["email"], body.name), account_id))
    if body.enabled is not None:
        db.run("UPDATE accounts SET enabled=? WHERE id=?", (int(body.enabled), account_id))
    db.run("UPDATE accounts SET config=? WHERE id=?", (json.dumps(cfg), account_id))
    return _acc_out(store.get_account(p.user_id, account_id))


@router.delete("/accounts/{account_id}", tags=["accounts"],
               summary="Disconnect an account. Mail on the server is not touched.")
def delete_account(account_id: int, p: Principal = Depends(need("accounts"))):
    _account_or_404(p, account_id)
    db.run("DELETE FROM accounts WHERE id=? AND user_id=?", (account_id, p.user_id))
    return {"ok": True}


@router.post("/accounts/{account_id}/test", tags=["accounts"])
def test_account(account_id: int, p: Principal = Depends(need("read"))):
    a = _account_or_404(p, account_id)
    try:
        prov = store.provider_for(a)
        info = prov.test()
        store.save_secret_if_changed(a, prov)
        return info
    except Exception as e:
        raise provider_error(e)


@router.post("/accounts/{account_id}/sync", tags=["accounts"], summary="Fetch new mail now (asynchronous)")
def sync_account(account_id: int, p: Principal = Depends(need("modify"))):
    _account_or_404(p, account_id)
    runtime.worker.request(account_id)
    return {"ok": True}


@router.post("/sync", tags=["accounts"], summary="Fetch new mail for all your accounts now (asynchronous)")
def sync_all(p: Principal = Depends(need("modify"))):
    runtime.worker.request(None, p.user_id)
    return {"ok": True}


@router.get("/accounts/{account_id}/folders", tags=["accounts"])
def folders(account_id: int, p: Principal = Depends(need("read"))):
    a = _account_or_404(p, account_id)
    try:
        return store.provider_for(a).list_folders()
    except Exception as e:
        raise provider_error(e)


# =============================================================== messages
class Attachment(BaseModel):
    index: int
    filename: str
    content_type: str | None = None
    size: int | None = None


class MessageOut(BaseModel):
    id: int
    account_id: int
    folder: str
    message_id: str | None
    in_reply_to: str | None
    date: str | None
    sender: str | None
    recipients: str | None
    cc: str | None
    subject: str | None
    seen: bool
    flagged: bool
    attachments: list[Attachment]
    summary: str | None = Field(None, description="AI summary (Turkish) if AI is enabled")
    importance: str | None = Field(None, description="high | normal | low (AI)")
    category: str | None = None
    action: str | None = Field(None, description="What the user needs to do (AI)")
    suspicious: bool | None = Field(None, description="Possible phishing (AI)")
    preview: str | None = None


class MessageFull(MessageOut):
    body_text: str
    body_html: str


class MessageList(BaseModel):
    messages: list[MessageOut]
    next_cursor: str | None = Field(None, description="Pass as ?cursor= to get the next (older) page")


@router.get("/messages", tags=["messages"], response_model=MessageList, summary="List / search messages, newest first")
def list_messages(
    p: Principal = Depends(need("read")),
    account_id: int | None = None,
    folder: str | None = None,
    q: str | None = Query(None, description="Search in subject, sender and body"),
    unread: bool | None = None,
    flagged: bool | None = None,
    important: bool | None = Query(None, description="Only AI-high importance or messages with an action"),
    since: str | None = Query(None, description="ISO date/time, e.g. 2026-11-20 or 2026-11-20T08:00:00Z"),
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
):
    where, params = ["user_id=?"], [p.user_id]
    if account_id:
        where.append("account_id=?"); params.append(account_id)
    if folder:
        where.append("folder=?"); params.append(folder)
    if q:
        like = f"%{q}%"
        where.append("(subject LIKE ? OR sender LIKE ? OR body_text LIKE ?)"); params += [like, like, like]
    if unread is not None:
        where.append("seen=?"); params.append(0 if unread else 1)
    if flagged is not None:
        where.append("flagged=?"); params.append(1 if flagged else 0)
    if important:
        where.append("(importance='high' OR (action IS NOT NULL AND action!=''))")
    if since:
        where.append("date>=?"); params.append(since)
    if cursor:
        try:
            cd, cid = cursor.rsplit("|", 1)
            where.append("(date<? OR (date=? AND id<?))"); params += [cd, cd, int(cid)]
        except ValueError:
            raise HTTPException(400, "Geçersiz cursor")
    # `where` holds only fixed SQL fragments written above; every user value goes through `params`.
    rows = db.all(f"SELECT * FROM messages WHERE {' AND '.join(where)} ORDER BY date DESC, id DESC LIMIT ?",  # nosec B608
                  (*params, limit + 1))
    more = len(rows) > limit
    rows = rows[:limit]
    return MessageList(messages=[MessageOut(**store.message_row(r)) for r in rows],
                       next_cursor=f"{rows[-1]['date']}|{rows[-1]['id']}" if more else None)


def _msg_or_404(p: Principal, mid: int):
    m = store.get_message(p.user_id, mid)
    if not m:
        raise HTTPException(404, "Mail bulunamadı")
    return m


def _provider_for_msg(p: Principal, m):
    a = store.get_account(p.user_id, m["account_id"])
    if not a:
        raise HTTPException(404, "Mailin hesabı bulunamadı")
    return a, store.provider_for(a)


@router.get("/messages/{message_id}", tags=["messages"], response_model=MessageFull)
def get_message(message_id: int, p: Principal = Depends(need("read"))):
    return MessageFull(**store.message_row(_msg_or_404(p, message_id), full=True))


class FlagsIn(BaseModel):
    seen: bool | None = None
    flagged: bool | None = None


@router.patch("/messages/{message_id}", tags=["messages"], response_model=MessageOut,
              summary="Mark read/unread or flag/unflag (applied on the mail server)")
def patch_message(message_id: int, body: FlagsIn, p: Principal = Depends(need("modify"))):
    m = _msg_or_404(p, message_id)
    a, prov = _provider_for_msg(p, m)
    try:
        prov.set_flags(dict(m), body.seen, body.flagged)
        store.save_secret_if_changed(a, prov)
    except Exception as e:
        raise provider_error(e)
    if body.seen is not None:
        db.run("UPDATE messages SET seen=? WHERE id=?", (int(body.seen), message_id))
    if body.flagged is not None:
        db.run("UPDATE messages SET flagged=? WHERE id=?", (int(body.flagged), message_id))
    return MessageOut(**store.message_row(store.get_message(p.user_id, message_id)))


class MoveIn(BaseModel):
    folder: str = Field(description="Destination folder name (see GET /accounts/{id}/folders)")

    _v = field_validator("folder")(classmethod(lambda cls, v: netguard.clean_folder(v)))


@router.post("/messages/{message_id}/move", tags=["messages"], response_model=MessageOut)
def move_message(message_id: int, body: MoveIn, p: Principal = Depends(need("modify"))):
    m = _msg_or_404(p, message_id)
    a, prov = _provider_for_msg(p, m)
    try:
        new_id = prov.move(dict(m), body.folder)
        store.save_secret_if_changed(a, prov)
    except Exception as e:
        raise provider_error(e)
    with db.conn() as c:
        c.execute("DELETE FROM messages WHERE account_id=? AND folder=? AND remote_id=? AND id!=?",
                  (m["account_id"], body.folder, new_id or "", message_id))
        c.execute("UPDATE messages SET folder=?, remote_id=? WHERE id=?",
                  (body.folder, new_id or f"?{message_id}", message_id))
    return MessageOut(**store.message_row(store.get_message(p.user_id, message_id)))


@router.delete("/messages/{message_id}", tags=["messages"],
               summary="Delete: moves to Trash by default; permanent=true removes it for good")
def delete_message(message_id: int, permanent: bool = False, p: Principal = Depends(need("modify"))):
    m = _msg_or_404(p, message_id)
    a, prov = _provider_for_msg(p, m)
    try:
        prov.delete(dict(m), permanent)
        store.save_secret_if_changed(a, prov)
    except Exception as e:
        raise provider_error(e)
    db.run("DELETE FROM messages WHERE id=?", (message_id,))
    return {"ok": True, "permanent": permanent}


@router.get("/messages/{message_id}/attachments/{index}", tags=["messages"],
            summary="Download an attachment (fetched live from the server)")
def attachment(message_id: int, index: int, p: Principal = Depends(need("read"))):
    m = _msg_or_404(p, message_id)
    a, prov = _provider_for_msg(p, m)
    try:
        name, ctype, data = prov.get_attachment(dict(m), index)
        store.save_secret_if_changed(a, prov)
    except Exception as e:
        raise provider_error(e)
    from urllib.parse import quote
    # Always a download, never rendered: an HTML/SVG attachment must not run scripts on the panel's origin.
    safe_type = ctype if (ctype or "").split(";")[0].strip().lower() in SAFE_INLINE_TYPES else "application/octet-stream"
    return Response(data, media_type=safe_type, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-MailOkuyan-Original-Type": re.sub(r"[^\w./+-]", "", ctype or "")[:100]})


SAFE_INLINE_TYPES = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain",
                     "text/csv", "application/zip", "application/json"}


class OutAttachment(BaseModel):
    filename: str
    content_type: str = "application/octet-stream"
    content_base64: str


class SendIn(BaseModel):
    account_id: int = Field(description="Account to send from")
    to: list[str] = Field(min_length=1)
    cc: list[str] = []
    bcc: list[str] = []
    subject: str = Field(max_length=998)
    text: str = ""
    html: str = ""
    attachments: list[OutAttachment] = []

    @field_validator("to", "cc", "bcc")
    @classmethod
    def _addrs(cls, v: list[str]) -> list[str]:
        if len(v) > 100:
            raise ValueError("En fazla 100 alıcı")
        return [_email(a) for a in v]

    @field_validator("subject")
    @classmethod
    def _subj(cls, v: str) -> str:
        if re.search(r"[\r\n\x00]", v):
            raise ValueError("Konu satır sonu içeremez")
        return v


class ReplyIn(BaseModel):
    text: str = ""
    html: str = ""
    reply_all: bool = False
    attachments: list[OutAttachment] = []


@router.post("/send", tags=["sending"], summary="Send a new message")
def send(body: SendIn, p: Principal = Depends(need("send"))):
    if not body.text and not body.html:
        raise HTTPException(400, "text ya da html gerekli")
    a = store.get_account(p.user_id, body.account_id)
    if not a:
        raise HTTPException(404, "Hesap bulunamadı")
    prov = store.provider_for(a)
    try:
        prov.send(body.to, body.subject, body.text, body.html, body.cc, body.bcc,
                  [x.model_dump() for x in body.attachments])
        store.save_secret_if_changed(a, prov)
    except Exception as e:
        raise provider_error(e)
    return {"ok": True}


@router.post("/messages/{message_id}/reply", tags=["sending"], summary="Reply (or reply-all) to a message")
def reply(message_id: int, body: ReplyIn, p: Principal = Depends(need("send"))):
    if not body.text and not body.html:
        raise HTTPException(400, "text ya da html gerekli")
    m = _msg_or_404(p, message_id)
    a, prov = _provider_for_msg(p, m)
    try:
        prov.reply(dict(m), body.text, body.html, body.reply_all, [x.model_dump() for x in body.attachments])
        store.save_secret_if_changed(a, prov)
    except Exception as e:
        raise provider_error(e)
    return {"ok": True}


# =============================================================== AI
class AskIn(BaseModel):
    question: str = Field(min_length=1)
    limit: int = Field(40, ge=1, le=100, description="How many recent messages to consider")


class DigestIn(BaseModel):
    hours: float = Field(24, gt=0, le=24 * 31)


@router.post("/messages/{message_id}/analyze", tags=["ai"], response_model=MessageOut,
             summary="Summarize, rate importance, extract the action and check for phishing")
def analyze(message_id: int, p: Principal = Depends(need("read"))):
    m = _msg_or_404(p, message_id)
    if not ai.resolve(security.get_settings(p.user_id)):
        raise HTTPException(400, "Yapay zekâ kapalı: ayarlardan bir Claude API anahtarı ekleyin")
    if not ai.review(p.user_id, m):
        raise HTTPException(502, "Yapay zekâ bu maili inceleyemedi")
    return MessageOut(**store.message_row(store.get_message(p.user_id, message_id)))


@router.post("/ask", tags=["ai"], summary="Ask a question about your recent mail")
def ask(body: AskIn, p: Principal = Depends(need("read"))):
    try:
        return {"answer": ai.ask(p.user_id, body.question,
                                 list(reversed(store.recent_messages(p.user_id, limit=body.limit))))}
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@router.post("/digest", tags=["ai"], summary="Digest of the last N hours")
def digest(body: DigestIn, p: Principal = Depends(need("read"))):
    ms = list(reversed(store.recent_messages(p.user_id, body.hours, 60)))
    try:
        return {"answer": ai.digest(p.user_id, ms, f"Son {body.hours:g} saatte {len(ms)} mail."), "count": len(ms)}
    except RuntimeError as e:
        raise HTTPException(400, str(e))


# =============================================================== settings
class SettingsPatch(BaseModel):
    telegram_token: str | None = None
    notify_level: Literal["all", "important_normal", "important", "off"] | None = None
    daily_digest_time: str | None = Field(None, description="HH:MM, empty to disable")
    timezone: str | None = None
    anthropic_api_key: str | None = None
    model: str | None = None
    effort: Literal["low", "medium", "high"] | None = None
    ai_enabled: bool | None = None
    webhook_url: str | None = None
    webhook_secret: str | None = None
    outlook_client_id: str | None = None
    clear: list[Literal["telegram_token", "anthropic_api_key", "webhook_secret", "telegram_chat_id"]] = []


@router.get("/settings", tags=["settings"])
def get_settings(p: Principal = Depends(session_only)):
    s = security.get_settings(p.user_id)
    out = {k: v for k, v in s.items() if k not in security.SECRET_SETTINGS}
    out.update({f"{k}_set": bool(s.get(k)) for k in security.SECRET_SETTINGS})
    out["telegram_paired"] = bool(s.get("telegram_chat_id"))
    out.pop("telegram_chat_id", None)
    out["server_ai_key"] = bool(config.ANTHROPIC_API_KEY)
    out["server_outlook_client_id"] = bool(config.OUTLOOK_CLIENT_ID)
    out["default_model"] = config.DEFAULT_MODEL
    return out


@router.patch("/settings", tags=["settings"])
def patch_settings(body: SettingsPatch, p: Principal = Depends(session_only)):
    vals = {k: v for k, v in body.model_dump(exclude={"clear"}).items() if v is not None}
    if vals.get("webhook_url"):
        try:
            netguard.check_url(vals["webhook_url"], allow_private=p.is_admin)
        except netguard.BlockedAddress as e:
            raise HTTPException(400, f"Webhook adresi: {e}")
    if vals.get("daily_digest_time") and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", vals["daily_digest_time"]):
        raise HTTPException(400, "Günlük özet saati SS:DD biçiminde olmalı")
    for k in security.SECRET_SETTINGS:  # empty secret means "keep the stored one"
        if k in vals and not vals[k]:
            vals.pop(k)
    if "telegram_token" in vals:
        vals["telegram_chat_id"] = ""  # a new bot needs a new pairing
    if vals.get("timezone"):
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(vals["timezone"])
        except Exception:
            raise HTTPException(400, "Geçersiz saat dilimi (ör. Europe/Istanbul)")
    for k in body.clear:
        vals[k] = ""
    security.set_settings(p.user_id, vals)
    return get_settings(p)


@router.post("/telegram/pair", tags=["settings"], summary="Get a code to send to your bot to link the chat")
def telegram_pair(p: Principal = Depends(session_only)):
    if not security.get_settings(p.user_id).get("telegram_token"):
        raise HTTPException(400, "Önce bot token'ını kaydedin")
    return {"code": notify.new_pairing_code(p.user_id)}


@router.post("/telegram/test", tags=["settings"])
def telegram_test(p: Principal = Depends(session_only)):
    if not notify.user_tg(p.user_id):
        raise HTTPException(400, "Telegram henüz eşleşmedi")
    if not notify.tell(p.user_id, "✅ MailOkuyan deneme mesajı."):
        raise HTTPException(502, "Telegram mesajı gönderilemedi; token'ı kontrol edin")
    return {"ok": True}


@router.get("/stats", tags=["settings"])
def stats(p: Principal = Depends(need("read"))):
    r = db.one("SELECT COUNT(*) total, SUM(seen=0) unread, SUM(importance='high') important FROM messages "
               "WHERE user_id=?", (p.user_id,))
    return {"total": r["total"] or 0, "unread": r["unread"] or 0, "important": r["important"] or 0,
            "ai": bool(ai.resolve(security.get_settings(p.user_id))), "telegram": bool(notify.user_tg(p.user_id))}
