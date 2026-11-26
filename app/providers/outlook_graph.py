"""Outlook.com / Hotmail / Microsoft 365 through Microsoft Graph (OAuth device-code sign-in)."""
from __future__ import annotations

import base64

import requests

from .. import mime
from .base import Provider, ProviderError

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ["Mail.ReadWrite", "Mail.Send"]
WELL_KNOWN = {"inbox", "sentitems", "deleteditems", "drafts", "junkemail", "archive", "outbox"}
SELECT = ("id,internetMessageId,subject,from,toRecipients,ccRecipients,receivedDateTime,body,isRead,flag,"
          "hasAttachments")


def _app(client_id: str, cache_text: str | None):
    import msal
    cache = msal.SerializableTokenCache()
    if cache_text:
        cache.deserialize(cache_text)
    app = msal.PublicClientApplication(client_id, authority="https://login.microsoftonline.com/common",
                                       token_cache=cache)
    return app, cache


def start_device_flow(client_id: str) -> dict:
    app, cache = _app(client_id, None)
    flow = app.initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        raise ProviderError(f"Microsoft girişi başlatılamadı: {flow.get('error_description', flow)}")
    return {"app": app, "cache": cache, "flow": flow}


def finish_device_flow(state: dict) -> tuple[str, str]:
    """Blocks until the user signs in. Returns (email, serialized token cache)."""
    res = state["app"].acquire_token_by_device_flow(state["flow"])
    if "access_token" not in res:
        raise ProviderError(f"Microsoft girişi tamamlanmadı: {res.get('error_description', res)}")
    email_ = (res.get("id_token_claims") or {}).get("preferred_username", "")
    return email_, state["cache"].serialize()


def _addr(lst) -> str:
    return ", ".join(
        f'{(x.get("emailAddress") or {}).get("name", "")} <{(x.get("emailAddress") or {}).get("address", "")}>'.strip()
        for x in lst or [])


class OutlookGraph(Provider):
    kind = "outlook"

    def _token(self) -> str:
        cid = self.cfg.get("client_id")
        if not cid:
            raise ProviderError("Outlook uygulama (istemci) kimliği eksik")
        app, cache = _app(cid, self.secret.get("token_cache"))
        accts = app.get_accounts()
        res = app.acquire_token_silent(SCOPES, account=accts[0]) if accts else None
        if not res or "access_token" not in res:
            raise ProviderError("Outlook oturumunun süresi doldu; hesabı panelden yeniden bağlayın")
        if cache.has_state_changed:
            self.secret["token_cache"] = cache.serialize()
            self.secret_changed = True
        return res["access_token"]

    def _req(self, method: str, path: str, **kw):
        h = {"Authorization": f"Bearer {self._token()}"}
        h.update(kw.pop("headers", {}))
        r = requests.request(method, path if path.startswith("http") else GRAPH + path, headers=h, timeout=60, **kw)
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except Exception:
                msg = r.text[:200]
            raise ProviderError(f"Microsoft Graph {r.status_code}: {msg}")
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else None

    def _folder_id(self, name: str) -> str:
        if name.lower() in WELL_KNOWN:
            return name.lower()
        for f in self.list_folders():
            if f["name"].lower() == name.lower():
                return f["id"]
        return name  # assume an id

    def _to_msg(self, m: dict, folder: str) -> dict:
        body = m.get("body") or {}
        content = body.get("content") or ""
        is_html = body.get("contentType", "").lower() == "html"
        atts = []
        if m.get("hasAttachments"):
            res = self._req("GET", f"/me/messages/{m['id']}/attachments?$select=id,name,contentType,size")
            atts = [{"index": i, "filename": a.get("name"), "content_type": a.get("contentType"), "size": a.get("size")}
                    for i, a in enumerate((res or {}).get("value", []))]
        g = (m.get("from") or {}).get("emailAddress") or {}
        return {
            "folder": folder, "remote_id": m["id"], "message_id": m.get("internetMessageId"), "in_reply_to": None,
            "date": m.get("receivedDateTime"), "sender": f'{g.get("name", "")} <{g.get("address", "")}>'.strip(),
            "recipients": _addr(m.get("toRecipients")), "cc": _addr(m.get("ccRecipients")),
            "subject": m.get("subject") or "(konu yok)",
            "body_text": mime.html_to_text(content) if is_html else mime.tidy(content),
            "body_html": content[:mime.MAX_HTML] if is_html else "",
            "attachments": atts, "seen": bool(m.get("isRead")),
            "flagged": (m.get("flag") or {}).get("flagStatus") == "flagged",
        }

    # -------------------------------------------------------------- reading
    def test(self) -> dict:
        r = self._req("GET", "/me/mailFolders/inbox?$select=totalItemCount")
        return {"inbox_count": r.get("totalItemCount")}

    def fetch_new(self, state, first_count):
        new = []
        for folder in self.cfg.get("folders") or ["inbox"]:
            st = state.setdefault("folders", {}).setdefault(folder, {})
            fid = self._folder_id(folder)
            initial = "last_date" not in st
            params = {"$select": SELECT}
            if initial:
                params.update({"$top": str(first_count), "$orderby": "receivedDateTime desc"})
            else:
                params.update({"$top": "50", "$orderby": "receivedDateTime asc",
                               "$filter": f"receivedDateTime gt {st['last_date']}"})
            res = self._req("GET", f"/me/mailFolders/{fid}/messages", params=params)
            items = (res or {}).get("value", [])
            if initial:
                items.reverse()
            for m in items:
                msg = self._to_msg(m, folder)
                msg["initial"] = initial
                new.append(msg)
            if items:
                st["last_date"] = max(m["receivedDateTime"] for m in items)
            elif initial:
                st["last_date"] = mime.iso(None)
        return new, state

    def list_folders(self):
        res = self._req("GET", "/me/mailFolders?$top=200&$select=id,displayName,totalItemCount")
        return [{"name": f["displayName"], "id": f["id"], "special": None} for f in (res or {}).get("value", [])]

    # -------------------------------------------------------------- managing
    def set_flags(self, msg, seen=None, flagged=None):
        body = {}
        if seen is not None:
            body["isRead"] = seen
        if flagged is not None:
            body["flag"] = {"flagStatus": "flagged" if flagged else "notFlagged"}
        if body:
            self._req("PATCH", f"/me/messages/{msg['remote_id']}", json=body)

    def move(self, msg, folder):
        r = self._req("POST", f"/me/messages/{msg['remote_id']}/move", json={"destinationId": self._folder_id(folder)})
        return (r or {}).get("id")

    def delete(self, msg, permanent=False):
        if permanent:
            self._req("DELETE", f"/me/messages/{msg['remote_id']}")
        else:
            self.move(msg, "deleteditems")

    def get_attachment(self, msg, index):
        res = self._req("GET", f"/me/messages/{msg['remote_id']}/attachments")
        items = (res or {}).get("value", [])
        if index >= len(items):
            raise ProviderError("Bu numarada ek yok")
        a = items[index]
        if "contentBytes" not in a:
            raise ProviderError("Bu ek bir dosya değil (ör. bağlı öğe); indirilemez")
        return a.get("name") or f"ek-{index + 1}", a.get("contentType") or "application/octet-stream", \
            base64.b64decode(a["contentBytes"])

    # -------------------------------------------------------------- sending
    @staticmethod
    def _rcpt(lst):
        return [{"emailAddress": {"address": a}} for a in lst or []]

    @staticmethod
    def _att(lst):
        return [{"@odata.type": "#microsoft.graph.fileAttachment", "name": a["filename"],
                 "contentType": a.get("content_type") or "application/octet-stream",
                 "contentBytes": a["content_base64"]} for a in lst or []]

    def send(self, to, subject, text="", html="", cc=None, bcc=None, attachments=None, reply_to_msg=None):
        message = {"subject": subject,
                   "body": {"contentType": "HTML" if html else "Text", "content": html or text},
                   "toRecipients": self._rcpt(to), "ccRecipients": self._rcpt(cc), "bccRecipients": self._rcpt(bcc),
                   "attachments": self._att(attachments)}
        self._req("POST", "/me/sendMail", json={"message": message, "saveToSentItems": True})

    def reply(self, msg, text="", html="", reply_all=False, attachments=None):
        kind = "createReplyAll" if reply_all else "createReply"
        draft = self._req("POST", f"/me/messages/{msg['remote_id']}/{kind}", json={"comment": html or text})
        for a in self._att(attachments):
            self._req("POST", f"/me/messages/{draft['id']}/attachments", json=a)
        self._req("POST", f"/me/messages/{draft['id']}/send")
