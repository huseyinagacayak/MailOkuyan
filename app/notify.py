"""Outgoing notifications (Telegram, webhook) and the per-user Telegram command bot."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import html
import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import requests

from . import ai, db, netguard, security, store
from .log import log, warn

E = html.escape
IMP_ICON = {"high": "🔴", "normal": "🟡", "low": "⚪"}
_pool = ThreadPoolExecutor(4, thread_name_prefix="notify")


# ------------------------------------------------------------------ Telegram API
def tg_call(token: str, method: str, _wait: int = 30, **params):
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=_wait)
    d = r.json()
    if not d.get("ok"):
        raise RuntimeError(f"Telegram {method}: {d.get('description')}")
    return d["result"]


def tg_send(token: str, chat_id: str, text: str, buttons: list | None = None) -> None:
    parts = [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]
    for i, p in enumerate(parts):
        kw = {"reply_markup": {"inline_keyboard": buttons}} if buttons and i == len(parts) - 1 else {}
        try:
            tg_call(token, "sendMessage", chat_id=chat_id, text=p, parse_mode="HTML",
                    disable_web_page_preview=True, **kw)
        except RuntimeError as e:
            if "parse" not in str(e).lower():
                raise
            tg_call(token, "sendMessage", chat_id=chat_id, text=p, disable_web_page_preview=True, **kw)


def user_tg(user_id: int) -> tuple[str, str] | None:
    s = security.get_settings(user_id)
    if s.get("telegram_token") and s.get("telegram_chat_id"):
        return s["telegram_token"], str(s["telegram_chat_id"])
    return None


def tell(user_id: int, text: str, buttons: list | None = None) -> bool:
    t = user_tg(user_id)
    if not t:
        return False
    try:
        tg_send(t[0], t[1], text, buttons)
        return True
    except Exception as e:
        warn(f"telegram send failed for user {user_id}: {e}")
        return False


# ------------------------------------------------------------------ formatting
def local_time(iso: str | None, tz: str) -> str:
    if not iso:
        return "?"
    try:
        d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ZoneInfo(tz or "UTC"))
    except Exception:
        return iso
    today = dt.datetime.now(d.tzinfo).date()
    if d.date() == today:
        return d.strftime("%H:%M")
    if d.date() == today - dt.timedelta(days=1):
        return d.strftime("dün %H:%M")
    return d.strftime("%d.%m %H:%M")


def account_names(user_id: int) -> dict[int, str]:
    return {r["id"]: r["name"] for r in db.all("SELECT id, name FROM accounts WHERE user_id=?", (user_id,))}


def short_sender(s: str) -> str:
    s = s or "?"
    if "<" in s and not s.startswith("<"):
        s = s.split("<")[0].strip().strip('"')
    return s[:40]


def line(m, names: dict, tz: str) -> str:
    return (f"{IMP_ICON.get(m['importance'] or '', '▫️')} <b>#{m['id']}</b> {E(local_time(m['date'], tz))}, "
            f"<i>{E(names.get(m['account_id'], '?'))}</i>\n    {E(short_sender(m['sender']))}: {E((m['subject'] or '')[:80])}")


def card(m, names: dict, tz: str) -> str:
    s = [f"{IMP_ICON.get(m['importance'] or '', '📩')} <b>{E(m['subject'] or '')}</b>",
         f"👤 {E(m['sender'] or '?')}",
         f"📬 {E(names.get(m['account_id'], '?'))}, {E(local_time(m['date'], tz))}, #{m['id']}"]
    if m["summary"]:
        s.append("\n" + E(m["summary"]))
    else:
        body = m["body_text"] or ""
        s.append("\n" + E(body[:400]) + ("…" if len(body) > 400 else ""))
    if m["suspicious"]:
        s.append("\n⚠️ <b>Şüpheli olabilir:</b> linklere tıklamayın, bilgi vermeyin.")
    if m["action"]:
        s.append(f"\n✅ <b>Yapılacak:</b> {E(m['action'])}")
    atts = json.loads(m["attachments"] or "[]")
    if atts:
        s.append("📎 " + E(", ".join(a["filename"] for a in atts)[:200]))
    return "\n".join(s)


def should_notify(level: str, m) -> bool:
    if level == "off":
        return False
    if level == "all" or not m["importance"]:
        return True
    if level == "important":
        return m["importance"] == "high"
    return m["importance"] != "low"


# ------------------------------------------------------------------ new message pipeline
def webhook(user_id: int, settings: dict, m) -> None:
    url = settings.get("webhook_url")
    if not url:
        return
    body = json.dumps({"event": "message.received", "message": store.message_row(m)}, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "MailOkuyan-Webhook"}
    if settings.get("webhook_secret"):
        sig = hmac.new(settings["webhook_secret"].encode(), body, hashlib.sha256).hexdigest()
        headers["X-MailOkuyan-Signature"] = f"sha256={sig}"

    def post():
        try:
            # Re-checked at send time (DNS may have changed since the URL was saved); redirects are not
            # followed, so a public URL cannot bounce the request into the internal network.
            admin = bool((db.one("SELECT is_admin FROM users WHERE id=?", (user_id,)) or {"is_admin": 0})["is_admin"])
            netguard.check_url(url, allow_private=admin)
            requests.post(url, data=body, headers=headers, timeout=10, allow_redirects=False)
        except Exception as e:
            warn(f"webhook failed for user {user_id}: {e}")
    _pool.submit(post)


def handle_new(m) -> None:
    """Review with AI, then notify via Telegram and webhook. Called once per newly synced message."""
    uid = m["user_id"]
    settings = security.get_settings(uid)
    if ai.resolve(settings):
        ai.review(uid, m)
        m = store.get_message(uid, m["id"])
    if should_notify(settings.get("notify_level", "important_normal"), m):
        tell(uid, card(m, account_names(uid), settings.get("timezone")),
             [[{"text": "📖 Tamamını oku", "callback_data": f"read:{m['id']}"}]])
    webhook(uid, settings, m)


# ------------------------------------------------------------------ Telegram command bot
COMMANDS = [
    ("son", "Son mailler (ör. /son 20)"), ("onemli", "Son 2 günün önemli mailleri"),
    ("ozet", "Yapay zekâ özeti (ör. /ozet 24)"), ("oku", "Bir maili tam oku (ör. /oku 42)"),
    ("sor", "Maillerine soru sor"), ("ara", "Mailler içinde ara"), ("hesaplar", "Bağlı hesaplar"),
    ("kontrol", "Şimdi yeni mail kontrolü yap"), ("yardim", "Komut listesi"),
]


class Bot:
    def __init__(self, user_id: int, token: str, wake_sync):
        self.user_id, self.token, self.wake_sync = user_id, token, wake_sync
        self.stop = threading.Event()
        threading.Thread(target=self.run, name=f"telegram-{user_id}", daemon=True).start()

    def reply(self, text: str) -> None:
        tell(self.user_id, text)

    def answer(self, text: str) -> str:
        uid = self.user_id
        s = security.get_settings(uid)
        tz = s.get("timezone")
        names = account_names(uid)
        cmd, _, arg = (text[1:] if text.startswith("/") else "sor " + text).partition(" ")
        cmd, arg = cmd.split("@")[0].lower(), arg.strip()
        if cmd in ("start", "yardim", "help"):
            return "<b>MailOkuyan komutları</b>\n" + "\n".join(f"/{k}: {E(a)}" for k, a in COMMANDS) + \
                "\n\nKomutsuz yazdığınız her mesaj maillerinize sorulan bir soru sayılır."
        if cmd == "son":
            n = min(int(arg), 50) if arg.isdigit() else 10
            ms = store.recent_messages(uid, limit=n)
            return "\n".join(line(m, names, tz) for m in ms) or "Henüz mail yok."
        if cmd == "onemli":
            ms = [m for m in store.recent_messages(uid, 48, 300) if m["importance"] == "high" or m["action"]]
            return "\n\n".join(line(m, names, tz) + (f"\n    ✅ {E(m['action'])}" if m["action"] else "")
                               for m in ms[:20]) or "Son 2 günde önemli mail yok."
        if cmd == "oku":
            mid = arg.lstrip("#")
            m = store.get_message(uid, int(mid)) if mid.isdigit() else None
            if not m:
                return "Kullanım: /oku 42"
            if not m["summary"] and ai.resolve(s):
                ai.review(uid, m)
                m = store.get_message(uid, m["id"])
            body = m["body_text"] or "(gövde boş)"
            return card(m, names, tz) + "\n\n" + E(body[:3000]) + ("\n\n… (devamı panelde)" if len(body) > 3000 else "")
        if cmd == "ozet":
            hours = float(arg) if arg.replace(".", "", 1).isdigit() else 24
            ms = list(reversed(store.recent_messages(uid, hours, 60)))
            return f"🧠 <b>Son {hours:g} saat</b>\n\n" + E(ai.digest(uid, ms, f"Son {hours:g} saatte {len(ms)} mail."))
        if cmd == "sor":
            if not arg:
                return "Kullanım: /sor bu hafta ödemem gereken bir şey var mı?"
            return "🧠 " + E(ai.ask(uid, arg, list(reversed(store.recent_messages(uid, limit=40)))))
        if cmd == "ara":
            like = f"%{arg}%"
            ms = db.all("SELECT * FROM messages WHERE user_id=? AND (subject LIKE ? OR sender LIKE ? OR body_text LIKE ?) "
                        "ORDER BY date DESC LIMIT 15", (uid, like, like, like))
            return "\n".join(line(m, names, tz) for m in ms) or "Bulunamadı."
        if cmd == "hesaplar":
            out = []
            for a in store.list_accounts(uid):
                h = a["health"]
                st = "⏸ duraklatıldı" if not a["enabled"] else (f"🔴 {E(h['error'][:120])}" if h.get("error") else
                                                                 f"🟢 son kontrol {E(local_time(h.get('last_sync'), tz))}")
                out.append(f"<b>{E(a['name'])}</b> ({E(a['email'])})\n    {st}")
            return "\n".join(out) or "Bağlı hesap yok. Panelden ekleyin."
        if cmd == "kontrol":
            self.wake_sync(None, self.user_id)
            return "🔄 Kontrol başladı."
        return "Bilinmeyen komut. /yardim"

    def _pairing(self, msg: dict) -> bool:
        code = db.kv_get(f"pair:{self.user_id}")
        text = (msg.get("text") or "").replace("/start", "").strip()
        if not code or time.time() > code.get("until", 0):
            return False
        if text != code.get("code"):
            if text.isdigit() and len(text) == 6:
                # Anyone can message the bot: after 5 wrong codes the code is burned and a new one is needed.
                code["tries"] = code.get("tries", 0) + 1
                db.kv_set(f"pair:{self.user_id}", None if code["tries"] >= 5 else code)
                if code["tries"] >= 5:
                    warn(f"telegram pairing code for user {self.user_id} burned after 5 wrong attempts")
            return False
        if (msg.get("chat") or {}).get("type") != "private":
            return False
        security.set_settings(self.user_id, {"telegram_chat_id": str(msg["chat"]["id"])})
        db.kv_set(f"pair:{self.user_id}", None)
        self.reply("✅ Bu sohbet MailOkuyan hesabınıza bağlandı. /yardim")
        log(f"telegram paired for user {self.user_id}")
        return True

    def handle(self, text: str) -> None:
        try:
            out = self.answer(text)
        except Exception as e:
            warn(f"telegram command failed: {e!r}")
            out = f"Bir sorun çıktı: {E(str(e)[:200])}"
        self.reply(out)

    def run(self) -> None:
        try:
            tg_call(self.token, "setMyCommands", commands=[{"command": k, "description": a} for k, a in COMMANDS])
        except Exception as e:
            warn(f"telegram setMyCommands failed for user {self.user_id}: {e}")
        offset = None
        while not self.stop.is_set():
            try:
                params = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
                if offset:
                    params["offset"] = offset
                for u in tg_call(self.token, "getUpdates", _wait=40, **params):
                    offset = u["update_id"] + 1
                    owner = str(security.get_settings(self.user_id).get("telegram_chat_id") or "")
                    if "callback_query" in u:
                        cq = u["callback_query"]
                        if owner and str(cq["from"]["id"]) == owner:
                            tg_call(self.token, "answerCallbackQuery", callback_query_id=cq["id"])
                            data = cq.get("data", "")
                            if data.startswith("read:"):
                                _pool.submit(self.handle, "/oku " + data[5:])
                        continue
                    msg = u.get("message") or {}
                    if self._pairing(msg):
                        continue
                    if not owner or str((msg.get("chat") or {}).get("id")) != owner:
                        continue  # only the paired owner may use the bot
                    if msg.get("text"):
                        _pool.submit(self.handle, msg["text"].strip())
            except Exception as e:
                warn(f"telegram polling error (user {self.user_id}): {e}")
                self.stop.wait(15)


class BotManager:
    """Keeps exactly one polling bot per user that configured a Telegram token."""

    def __init__(self, wake_sync):
        self.wake_sync = wake_sync
        self.bots: dict[int, Bot] = {}
        threading.Thread(target=self.loop, name="telegram-manager", daemon=True).start()

    def loop(self) -> None:
        while True:
            try:
                wanted: dict[int, str] = {}
                seen_tokens = set()
                for uid in security.users_with_setting("telegram_token"):
                    tok = security.get_settings(uid).get("telegram_token")
                    if tok and tok not in seen_tokens:
                        wanted[uid] = tok
                        seen_tokens.add(tok)
                for uid, bot in list(self.bots.items()):
                    if wanted.get(uid) != bot.token:
                        bot.stop.set()
                        del self.bots[uid]
                for uid, tok in wanted.items():
                    if uid not in self.bots:
                        self.bots[uid] = Bot(uid, tok, self.wake_sync)
            except Exception as e:
                warn(f"telegram manager error: {e}")
            time.sleep(20)


def new_pairing_code(user_id: int) -> str:
    code = f"{secrets.randbelow(900000) + 100000}"
    db.kv_set(f"pair:{user_id}", {"code": code, "until": time.time() + 600})
    return code
