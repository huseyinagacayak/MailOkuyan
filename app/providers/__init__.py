"""Provider registry and presets."""
from __future__ import annotations

import json
from pathlib import Path

from .. import mime
from .base import Provider, ProviderError
from .imap_smtp import ImapSmtp
from .outlook_graph import OutlookGraph

KINDS: dict[str, type[Provider]] = {"imap": ImapSmtp, "outlook": OutlookGraph}
PRESETS: list[dict] = json.loads((Path(__file__).parent / "presets.json").read_text(encoding="utf-8"))
PRESET_BY_ID = {p["id"]: p for p in PRESETS}


def _reply(self: Provider, msg: dict, text: str = "", html: str = "", reply_all: bool = False, attachments=None):
    """Default reply for providers without a native reply call: quote the original and send."""
    to = mime.addresses(msg.get("sender") or "")
    cc: list[str] = []
    if reply_all:
        me = self.account["email"].lower()
        cc = [a for a in mime.addresses(msg.get("recipients") or "") + mime.addresses(msg.get("cc") or "")
              if a.lower() != me and a not in to]
    quoted = "\n".join("> " + line for line in (msg.get("body_text") or "")[:6000].splitlines())
    body = f"{text}\n\n{msg.get('date', '')}, {msg.get('sender', '')} yazdı:\n{quoted}" if text else ""
    self.send(to, mime.reply_subject(msg.get("subject") or ""), body, html, cc=cc, attachments=attachments,
              reply_to_msg=msg)


if not hasattr(Provider, "reply"):
    Provider.reply = _reply  # type: ignore[attr-defined]


def make(account: dict, secret: dict, user_settings: dict) -> Provider:
    cls = KINDS.get(account["provider"])
    if not cls:
        raise ProviderError(f"Bilinmeyen hesap türü: {account['provider']}")
    return cls(account, secret, user_settings)


__all__ = ["KINDS", "PRESETS", "PRESET_BY_ID", "Provider", "ProviderError", "make"]
