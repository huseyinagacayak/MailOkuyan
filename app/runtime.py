"""Process-wide services started once at startup."""
from __future__ import annotations

import json
import secrets

from . import config, db, security
from .log import log, warn

worker = None   # sync.SyncWorker
bots = None     # notify.BotManager


def ensure_first_user() -> None:
    if db.one("SELECT 1 FROM users LIMIT 1"):
        return
    if config.ADMIN_USER and config.ADMIN_PASSWORD:
        if len(config.ADMIN_PASSWORD) < 8:
            warn("MAILOKUYAN_ADMIN_PASSWORD must be at least 8 characters; ignoring it")
        else:
            db.run("INSERT INTO users (username,password_hash,is_admin,created_at) VALUES (?,?,1,?)",
                   (config.ADMIN_USER, security.hash_password(config.ADMIN_PASSWORD), db.now()))
            log(f"created admin user '{config.ADMIN_USER}' from environment")
            return
    code = db.kv_get("setup_code")
    if not code:
        code = secrets.token_hex(4).upper()
        db.kv_set("setup_code", code)
    banner = "=" * 60
    log(f"\n{banner}\n  MailOkuyan ilk kurulum kodu: {code}\n"
        f"  Paneli açın (http://localhost:{config.PORT}) ve bu kodla yönetici hesabını oluşturun.\n{banner}")


def import_legacy() -> None:
    """One-time import from the earlier single-user Windows version: settings (veri/legacy_ayarlar.json) and
    IMAP accounts (veri/eski_surum/hesaplar.json, passwords from the Windows credential store)."""
    r = db.one("SELECT id FROM users WHERE is_admin=1 ORDER BY id LIMIT 1")
    if not r:
        return
    _import_legacy_accounts(r["id"])
    path = config.DATA_DIR / "legacy_ayarlar.json"
    if not path.exists():
        return
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        vals = {"telegram_token": old.get("telegram_token", ""), "telegram_chat_id": str(old.get("chat_id", "")),
                "anthropic_api_key": old.get("anthropic_api_key", ""),
                "outlook_client_id": old.get("outlook_client_id", "")}
        security.set_settings(r["id"], {k: v for k, v in vals.items() if v})
        path.rename(path.with_suffix(".json.imported"))
        log("imported settings from the earlier version")
    except Exception as e:
        warn(f"legacy import failed: {e}")


def _import_legacy_accounts(user_id: int) -> None:
    path = config.DATA_DIR / "eski_surum" / "hesaplar.json"
    if not path.exists():
        return
    try:
        import keyring
    except ImportError:
        keyring = None
    from .providers import PRESET_BY_ID
    imported = 0
    for h in json.loads(path.read_text(encoding="utf-8")).get("hesaplar", []):
        if h.get("tur") == "outlook":
            warn(f"legacy Outlook account {h.get('adres')} must be reconnected (new version needs more permissions)")
            continue
        pw = None
        try:
            pw = keyring.get_password("MailOkuyan", h["ad"]) if keyring else None
        except Exception:
            pass
        if not pw:
            warn(f"legacy account {h.get('ad')}: password not found in the credential store, skipped")
            continue
        gmail = h.get("tur") == "gmail"
        sec = {"yok": "none"}.get(h.get("guvenlik", "ssl"), h.get("guvenlik", "ssl"))
        cfg = {"preset": "gmail" if gmail else "custom",
               "imap": {"host": h["sunucu"], "port": int(h.get("port", 993)), "security": sec},
               "smtp": dict(PRESET_BY_ID["gmail"]["smtp"]) if gmail else {"host": "", "port": 587, "security": "starttls"},
               "username": h.get("kullanici") or h["adres"], "folders": h.get("klasorler") or ["INBOX"],
               "verify_tls": h.get("ssl_dogrulama", True) is not False, "save_sent": not gmail}
        if db.one("SELECT 1 FROM accounts WHERE user_id=? AND email=?", (user_id, h["adres"])):
            continue
        db.run("INSERT INTO accounts (user_id,name,provider,email,config,secret,created_at) VALUES (?,?,?,?,?,?,?)",
               (user_id, h["ad"], "imap", h["adres"], json.dumps(cfg), security.encrypt({"password": pw}), db.now()))
        imported += 1
    path.rename(path.with_suffix(".json.imported"))
    log(f"imported {imported} account(s) from the earlier version")


def start() -> None:
    global worker, bots
    from . import notify, sync
    db.init()
    security.fernet()
    ensure_first_user()
    import_legacy()
    worker = sync.SyncWorker()
    bots = notify.BotManager(worker.request)
