"""Data access helpers shared by the API, the sync worker and the Telegram bot."""
from __future__ import annotations

import json

from . import db, security
from .providers import Provider, make


def account_row(r) -> dict:
    d = dict(r)
    d["config"] = json.loads(d.get("config") or "{}")
    d["sync_state"] = json.loads(d.get("sync_state") or "{}")
    d["health"] = json.loads(d.get("health") or "{}")
    return d


def get_account(user_id: int, account_id: int) -> dict | None:
    r = db.one("SELECT * FROM accounts WHERE id=? AND user_id=?", (account_id, user_id))
    return account_row(r) if r else None


def list_accounts(user_id: int) -> list[dict]:
    return [account_row(r) for r in db.all("SELECT * FROM accounts WHERE user_id=? ORDER BY id", (user_id,))]


def provider_for(acc: dict) -> Provider:
    return make(acc, security.decrypt(acc.get("secret"), {}), security.get_settings(acc["user_id"]))


def save_secret_if_changed(acc: dict, p: Provider) -> None:
    if p.secret_changed:
        db.run("UPDATE accounts SET secret=? WHERE id=?", (security.encrypt(p.secret), acc["id"]))


def set_health(account_id: int, health: dict) -> None:
    db.run("UPDATE accounts SET health=? WHERE id=?", (json.dumps(health, ensure_ascii=False), account_id))


def message_row(r, full: bool = False) -> dict:
    d = {k: r[k] for k in ("id", "account_id", "folder", "message_id", "in_reply_to", "date", "sender",
                           "recipients", "cc", "subject", "summary", "importance", "category", "action")}
    d["seen"], d["flagged"] = bool(r["seen"]), bool(r["flagged"])
    d["suspicious"] = None if r["suspicious"] is None else bool(r["suspicious"])
    d["attachments"] = json.loads(r["attachments"] or "[]")
    if full:
        d["body_text"] = r["body_text"] or ""
        d["body_html"] = r["body_html"] or ""
    else:
        d["preview"] = " ".join((r["body_text"] or "")[:240].split())
    return d


def get_message(user_id: int, mid: int):
    return db.one("SELECT * FROM messages WHERE id=? AND user_id=?", (mid, user_id))


def recent_messages(user_id: int, hours: float | None = None, limit: int = 40) -> list:
    if hours:
        import datetime as dt
        since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return db.all("SELECT * FROM messages WHERE user_id=? AND date>=? ORDER BY date DESC LIMIT ?",
                      (user_id, since, limit))
    return db.all("SELECT * FROM messages WHERE user_id=? ORDER BY date DESC LIMIT ?", (user_id, limit))


def insert_messages(user_id: int, account_id: int, msgs: list[dict]) -> list[int]:
    ids = []
    with db.conn() as c:
        for m in msgs:
            cur = c.execute(
                "INSERT OR IGNORE INTO messages (user_id,account_id,folder,remote_id,message_id,in_reply_to,date,sender,"
                "recipients,cc,subject,body_text,body_html,attachments,seen,flagged,notified,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, account_id, m["folder"], m["remote_id"], m.get("message_id"), m.get("in_reply_to"),
                 m.get("date"), m.get("sender"), m.get("recipients"), m.get("cc"), m.get("subject"),
                 m.get("body_text"), m.get("body_html"), json.dumps(m.get("attachments") or [], ensure_ascii=False),
                 int(bool(m.get("seen"))), int(bool(m.get("flagged"))), 1 if m.get("initial") else 0, db.now()))
            if cur.rowcount:
                ids.append(cur.lastrowid)
    return ids
