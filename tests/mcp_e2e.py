"""End-to-end test of the MCP connector (/mcp) against tests/docker-compose.test.yml, using the official MCP client."""
from __future__ import annotations

import asyncio
import json
import sys
import time

import httpx2
import requests
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787"
API = BASE + "/api/v1"
ok = 0


def check(cond, what):
    global ok
    if not cond:
        raise SystemExit(f"FAIL: {what}")
    ok += 1
    print(f"  ok  {what}")


def data(res):
    """Structured result of a tool call (or the error text)."""
    if res.is_error:
        return {"_error": " ".join(c.text for c in res.content if getattr(c, "text", None))}
    if res.structured_content is not None:
        return res.structured_content
    return json.loads(res.content[0].text)


async def session(key: str | None):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    client = httpx2.AsyncClient(headers=headers, timeout=60)
    return client, streamable_http_client(BASE + "/mcp", http_client=client)


async def main():
    for _ in range(60):
        try:
            if requests.get(BASE + "/healthz", timeout=3).ok:
                break
        except requests.RequestException:
            pass
        time.sleep(2)
    s = requests.Session()
    s.headers["X-MailOkuyan"] = "1"
    check(s.post(API + "/auth/login", json={"username": "testadmin", "password": "test-sifre-123"}).ok, "panel login")
    full = s.post(API + "/keys", json={"name": "mcp-full", "scopes": ["read", "modify", "send", "accounts"]}).json()["key"]
    ro = s.post(API + "/keys", json={"name": "mcp-read", "scopes": ["read"]}).json()["key"]
    A = {"Authorization": f"Bearer {full}"}
    accs = {}
    for who, pw in (("ali", "ali-sifre"), ("veli", "veli-sifre")):
        r = requests.post(API + "/accounts", headers=A, json={
            "preset": "custom", "email": f"{who}@test.local", "password": pw, "name": f"mcp-{who}", "verify_tls": False,
            "imap": {"host": "greenmail", "port": 3143, "security": "none"},
            "smtp": {"host": "greenmail", "port": 3025, "security": "none"}})
        accs[who] = r.json()["id"]
    check(len(accs) == 2, "test accounts connected (REST)")

    # unauthenticated access is refused before MCP
    r = requests.post(BASE + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                      headers={"Accept": "application/json, text/event-stream"})
    check(r.status_code == 401 and "Bearer" in r.headers.get("www-authenticate", ""), "no key -> 401 with WWW-Authenticate")

    client, transport = await session(full)
    async with client, transport as streams, ClientSession(streams[0], streams[1]) as c:
        init = await c.initialize()
        check(init.server_info.name == "MailOkuyan" and "untrusted" in (init.instructions or ""),
              "initialize: server name + safety instructions")
        tools = {t.name: t for t in (await c.list_tools()).tools}
        check({"list_messages", "get_message", "send_email", "reply_to_message", "delete_message", "move_message",
               "mark_message", "list_folders", "get_attachment", "sync_mail", "list_accounts", "analyze_message",
               "mail_digest"} <= set(tools), f"{len(tools)} tools listed")
        check(tools["list_messages"].annotations.read_only_hint and tools["send_email"].annotations.destructive_hint
              and tools["delete_message"].annotations.destructive_hint, "tool annotations (read-only / destructive)")

        a = data(await c.call_tool("list_accounts", {}))
        check(any(x["id"] == accs["veli"] for x in a["accounts"]), "list_accounts")
        r = data(await c.call_tool("send_email", {"account_id": accs["ali"], "to": ["veli@test.local"],
                                                 "subject": "MCP deneme ğüş", "text": "Bu mail MCP üzerinden gönderildi."}))
        check(r.get("ok"), "send_email")
        data(await c.call_tool("sync_mail", {"account_id": accs["veli"]}))
        msg = None
        for _ in range(30):
            ms = data(await c.call_tool("list_messages", {"query": "MCP deneme", "account_id": accs["veli"]}))["messages"]
            if ms:
                msg = ms[0]
                break
            await asyncio.sleep(2)
        check(msg and msg["subject"] == "MCP deneme ğüş", "sync_mail + list_messages finds the new mail")
        full_msg = data(await c.call_tool("get_message", {"message_id": msg["id"]}))
        check("MCP üzerinden" in full_msg["body_text"] and "body_html" not in full_msg, "get_message (text, no html)")
        r = data(await c.call_tool("mark_message", {"message_id": msg["id"], "seen": True, "flagged": True}))
        check(r["seen"] and r["flagged"], "mark_message")
        folders = [f["name"] for f in data(await c.call_tool("list_folders", {"account_id": accs["veli"]}))["folders"]]
        check("INBOX" in folders, "list_folders")
        r = data(await c.call_tool("reply_to_message", {"message_id": msg["id"], "text": "Aldım, teşekkürler."}))
        check(r.get("ok"), "reply_to_message")
        r = data(await c.call_tool("delete_message", {"message_id": msg["id"]}))
        check("_error" in r and "permanent" in r["_error"], "delete without Trash returns a clear tool error")
        r = data(await c.call_tool("delete_message", {"message_id": msg["id"], "permanent": True}))
        check(r.get("ok"), "delete_message permanent")
        r = data(await c.call_tool("get_message", {"message_id": 999999}))
        check("_error" in r, "unknown message -> tool error")
        r = data(await c.call_tool("mail_digest", {"hours": 24}))
        check("_error" in r and "Yapay zekâ kapalı" in r["_error"], "AI tool explains that AI is off")

    client, transport = await session(ro)
    async with client, transport as streams, ClientSession(streams[0], streams[1]) as c:
        await c.initialize()
        check("messages" in data(await c.call_tool("list_messages", {"limit": 5})), "read-only key can list")
        r = data(await c.call_tool("send_email", {"account_id": accs["ali"], "to": ["x@test.local"], "subject": "x", "text": "y"}))
        check("_error" in r and "'send' scope" in r["_error"], "read-only key cannot send")
        r = data(await c.call_tool("delete_message", {"message_id": 1}))
        check("_error" in r and "'modify' scope" in r["_error"], "read-only key cannot delete")
    print(f"\nALL {ok} MCP CHECKS PASSED")


asyncio.run(main())
