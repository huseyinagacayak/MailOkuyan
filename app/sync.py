"""Background worker: pulls new mail from every enabled account, then reviews and notifies."""
from __future__ import annotations

import datetime as dt
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

from . import ai, config, db, notify, security, store
from .log import log, warn

FIRST_SYNC_COUNT = 25


class SyncWorker:
    def __init__(self):
        self.wake = threading.Event()
        self.pool = ThreadPoolExecutor(config.SYNC_WORKERS, thread_name_prefix="sync")
        self.running: set[int] = set()
        self.forced: set[int] = set()
        self.lock = threading.Lock()
        threading.Thread(target=self.loop, name="sync", daemon=True).start()

    def request(self, account_id: int | None = None, user_id: int | None = None) -> None:
        """Sync one account, all accounts of a user, or everything, as soon as possible."""
        with self.lock:
            if account_id:
                self.forced.add(account_id)
            else:
                # only fixed SQL text is concatenated; the user id is a bound parameter
                q = "SELECT id FROM accounts WHERE enabled=1" + (" AND user_id=?" if user_id else "")  # nosec B608
                self.forced.update(r["id"] for r in db.all(q, (user_id,) if user_id else ()))
        self.wake.set()

    # -------------------------------------------------------------- main loop
    def loop(self) -> None:
        while True:
            try:
                self.schedule()
                self.process_pending()
                self.daily_digests()
            except Exception as e:
                warn(f"sync loop error: {e!r}")
            self.wake.wait(15)
            self.wake.clear()

    def schedule(self) -> None:
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=config.SYNC_INTERVAL)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        for r in db.all("SELECT * FROM accounts WHERE enabled=1"):
            acc = store.account_row(r)
            last = acc["health"].get("last_attempt") or ""
            with self.lock:
                due = acc["id"] in self.forced or last < cutoff
                if not due or acc["id"] in self.running:
                    continue
                self.forced.discard(acc["id"])
                self.running.add(acc["id"])
            self.pool.submit(self.sync_account, acc)

    def sync_account(self, acc: dict) -> None:
        h = dict(acc["health"])
        h["last_attempt"] = db.now()
        try:
            p = store.provider_for(acc)
            msgs, state = p.fetch_new(acc["sync_state"], FIRST_SYNC_COUNT)
            store.save_secret_if_changed(acc, p)
            store.insert_messages(acc["user_id"], acc["id"], msgs)
            db.run("UPDATE accounts SET sync_state=? WHERE id=?", (json.dumps(state), acc["id"]))
            if h.get("error") and h.get("fails", 0) >= 3:
                notify.tell(acc["user_id"], f"🟢 <b>{notify.E(acc['name'])}</b> hesabına yeniden bağlanıldı.")
            h.update(last_sync=db.now(), error=None, fails=0)
            if msgs:
                log(f"account {acc['id']} ({acc['name']}): {len(msgs)} new")
        except Exception as e:
            h["fails"] = h.get("fails", 0) + 1
            h["error"] = str(e)[:300] or repr(e)
            warn(f"account {acc['id']} ({acc['name']}) sync failed: {e!r}")
            if h["fails"] == 3:  # do not alarm on a single network blip
                notify.tell(acc["user_id"], f"🔴 <b>{notify.E(acc['name'])}</b> hesabına ulaşılamıyor:\n"
                                            f"<code>{notify.E(h['error'])}</code>")
        finally:
            store.set_health(acc["id"], h)
            with self.lock:
                self.running.discard(acc["id"])
            self.wake.set()

    def process_pending(self) -> None:
        for m in db.all("SELECT * FROM messages WHERE notified=0 ORDER BY date LIMIT 50"):
            try:
                notify.handle_new(m)
            except Exception as e:
                warn(f"processing message {m['id']} failed: {e!r}")
            db.run("UPDATE messages SET notified=1 WHERE id=?", (m["id"],))

    def daily_digests(self) -> None:
        for uid in security.users_with_setting("telegram_chat_id"):
            s = security.get_settings(uid)
            at = s.get("daily_digest_time") or ""
            if not at or not ai.resolve(s) or not notify.user_tg(uid):
                continue
            try:
                now = dt.datetime.now(ZoneInfo(s.get("timezone") or "UTC"))
                hh, mm = map(int, at.split(":"))
            except Exception:
                continue
            if (now.hour, now.minute) < (hh, mm) or db.kv_get(f"digest:{uid}") == now.date().isoformat():
                continue
            db.kv_set(f"digest:{uid}", now.date().isoformat())
            ms = list(reversed(store.recent_messages(uid, 24, 60)))
            if ms:
                try:
                    text = ai.digest(uid, ms, f"Son 24 saatte {len(ms)} mail.")
                    notify.tell(uid, "☀️ <b>Günlük mail özeti</b>\n\n" + notify.E(text))
                except Exception as e:
                    warn(f"daily digest failed for user {uid}: {e}")
