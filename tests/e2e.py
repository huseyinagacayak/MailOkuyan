"""End-to-end test against the containers in tests/docker-compose.test.yml.

Walks the path a real user and their agent take: log in, create a scoped API key, connect two IMAP/SMTP
accounts, send mail with an attachment, sync, read, flag, move, reply, delete, and check that scopes hold.
"""
from __future__ import annotations

import base64
import imaplib
import sys
import time

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787"
API = BASE + "/api/v1"
ok = 0


def check(cond, what):
    global ok
    if not cond:
        raise SystemExit(f"FAIL: {what}")
    ok += 1
    print(f"  ok  {what}")


def wait_for(fn, what, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        r = fn()
        if r:
            return r
        time.sleep(2)
    raise SystemExit(f"FAIL: timed out waiting for {what}")


# ---------------------------------------------------------------- service up, panel login
for _ in range(60):
    try:
        if requests.get(BASE + "/healthz", timeout=3).ok:
            break
    except requests.RequestException:
        pass
    time.sleep(2)
s = requests.Session()
s.headers["X-MailOkuyan"] = "1"
check(s.post(API + "/auth/login", json={"username": "testadmin", "password": "test-sifre-123"}).ok, "admin logs in")
check(s.get(API + "/setup").json()["needed"] is False, "setup no longer needed")

full = s.post(API + "/keys", json={"name": "e2e-full", "scopes": ["read", "modify", "send", "accounts"]}).json()
ro = s.post(API + "/keys", json={"name": "e2e-readonly", "scopes": ["read"]}).json()
check(full["key"].startswith("mok_"), "full-scope API key created")
A = {"Authorization": f"Bearer {full['key']}"}
R = {"Authorization": f"Bearer {ro['key']}"}


def acc(email, pw):
    return requests.post(API + "/accounts", headers=A, json={
        "preset": "custom", "email": email, "password": pw, "verify_tls": False, "display_name": email.split("@")[0].title(),
        "imap": {"host": "greenmail", "port": 3143, "security": "none"},
        "smtp": {"host": "greenmail", "port": 3025, "security": "none"}})


# ---------------------------------------------------------------- accounts
bad = acc("ali@test.local", "yanlis")
check(bad.status_code == 502 and "reddedildi" in bad.json()["detail"], "wrong password is rejected with a clear error")
check(requests.post(API + "/accounts", headers=R, json={"preset": "custom", "email": "x@y", "password": "z"}).status_code == 403,
      "read-only key cannot add accounts")
ali = acc("ali@test.local", "ali-sifre").json()
veli = acc("veli@test.local", "veli-sifre").json()
check(ali["can_send"] and veli["id"], "two accounts connected via API key")

# ---------------------------------------------------------------- send with attachment
att = base64.b64encode("merhaba ek dosyasi".encode()).decode()
r = requests.post(API + "/send", headers=A, json={
    "account_id": ali["id"], "to": ["veli@test.local"], "subject": "Toplantı notları ğüşıöç",
    "text": "Merhaba Veli,\nYarın 10:00'da görüşelim.", "attachments": [
        {"filename": "not.txt", "content_type": "text/plain", "content_base64": att}]})
check(r.ok, "send mail with attachment over SMTP")
check(requests.post(API + "/send", headers=R, json={"account_id": ali["id"], "to": ["a@b.c"], "subject": "x", "text": "y"}).status_code == 403,
      "read-only key cannot send")

requests.post(API + f"/accounts/{veli['id']}/sync", headers=A)
msg = wait_for(lambda: next((m for m in requests.get(API + "/messages", headers=R, params={"account_id": veli["id"]}).json()["messages"]
                             if m["subject"].startswith("Toplantı")), None), "message to arrive")
check(msg["subject"] == "Toplantı notları ğüşıöç" and not msg["seen"], "message synced with Turkish subject, unread")
full_msg = requests.get(API + f"/messages/{msg['id']}", headers=R).json()
check("10:00" in full_msg["body_text"] and full_msg["attachments"][0]["filename"] == "not.txt", "body and attachment metadata")
data = requests.get(API + f"/messages/{msg['id']}/attachments/0", headers=R)
check(data.content.decode() == "merhaba ek dosyasi", "attachment downloads intact")

# ---------------------------------------------------------------- search, flags
check(any(m["id"] == msg["id"] for m in requests.get(API + "/messages", headers=R, params={"q": "görüşelim"}).json()["messages"]),
      "full-text search finds the message")
check(requests.patch(API + f"/messages/{msg['id']}", headers=R, json={"seen": True}).status_code == 403,
      "read-only key cannot modify")
r = requests.patch(API + f"/messages/{msg['id']}", headers=A, json={"seen": True, "flagged": True}).json()
check(r["seen"] and r["flagged"], "mark read + flag via API")
M = imaplib.IMAP4("127.0.0.1", 3143)
M.login("veli@test.local", "veli-sifre")
M.select("INBOX", readonly=True)
_, d = M.search(None, "SEEN", "FLAGGED")
check(bool(d[0].split()), "flags really changed on the IMAP server")
M.create("Arsiv")
M.logout()

# ---------------------------------------------------------------- folders, move
folders = [f["name"] for f in requests.get(API + f"/accounts/{veli['id']}/folders", headers=R).json()]
check("Arsiv" in folders and "INBOX" in folders, "folder listing")
moved = requests.post(API + f"/messages/{msg['id']}/move", headers=A, json={"folder": "Arsiv"}).json()
check(moved["folder"] == "Arsiv" and not moved["message_id"] is None, "move to another folder")
check(requests.get(API + f"/messages/{msg['id']}/attachments/0", headers=R).ok, "message still reachable after move")

# ---------------------------------------------------------------- reply, threading
check(requests.post(API + f"/messages/{msg['id']}/reply", headers=A, json={"text": "Tamam, görüşürüz."}).ok, "reply")
requests.post(API + f"/accounts/{ali['id']}/sync", headers=A)
rep = wait_for(lambda: next((m for m in requests.get(API + "/messages", headers=R, params={"account_id": ali["id"]}).json()["messages"]
                             if m["subject"].startswith("Re:")), None), "reply to arrive")
check(rep["in_reply_to"] == full_msg["message_id"], "reply is threaded (In-Reply-To)")
check("Tamam, görüşürüz." in requests.get(API + f"/messages/{rep['id']}", headers=R).json()["body_text"], "reply body")

# ---------------------------------------------------------------- delete
r = requests.delete(API + f"/messages/{rep['id']}", headers=A)
check(r.status_code == 502 and "permanent" in r.json()["detail"], "delete without a Trash folder asks for permanent=true")
check(requests.delete(API + f"/messages/{rep['id']}", headers=A, params={"permanent": "true"}).ok, "permanent delete")
check(requests.get(API + f"/messages/{rep['id']}", headers=R).status_code == 404, "deleted message is gone")

# ---------------------------------------------------------------- pagination, isolation, docs
p1 = requests.get(API + "/messages", headers=R, params={"limit": 1}).json()
check(len(p1["messages"]) == 1, "pagination limit")
check(requests.get(BASE + "/openapi.json").json()["info"]["title"] == "MailOkuyan API", "OpenAPI spec served")
s.post(API + "/users", json={"username": "baskasi", "password": "baska-sifre-1"})
o = requests.Session(); o.headers["X-MailOkuyan"] = "1"
o.post(API + "/auth/login", json={"username": "baskasi", "password": "baska-sifre-1"})
check(o.get(API + "/messages").json()["messages"] == [] and o.get(API + f"/messages/{msg['id']}").status_code == 404,
      "another user cannot see these messages")
check(s.delete(API + f"/keys/{ro['id']}").ok and requests.get(API + "/messages", headers=R).status_code == 401,
      "revoked key stops working")
print(f"\nALL {ok} CHECKS PASSED")
