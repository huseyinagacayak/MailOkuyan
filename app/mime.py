"""Parsing raw RFC 822 mail and building outgoing messages."""
from __future__ import annotations

import base64
import datetime as dt
import email
import email.policy
import email.utils
import html
import re
from email.header import decode_header, make_header
from email.message import EmailMessage

UTC = dt.timezone.utc
MAX_HTML = 1_000_000


def header(x) -> str:
    if not x:
        return ""
    try:
        return str(make_header(decode_header(str(x)))).strip()
    except Exception:
        return str(x).strip()


def tidy(s: str) -> str:
    s = s.replace("\r", "")
    s = re.sub(r"[ \t ‌​]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


def html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>|</h\d>", "\n", s)
    s = re.sub(r"(?i)</?(b|i|u|em|strong|span|font|a|small|sup|sub)\b[^>]*>", "", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    return tidy(html.unescape(s))


def iso(d: dt.datetime | None) -> str:
    if d is None:
        d = dt.datetime.now(UTC)
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    text, html_body = "", ""
    try:
        p = msg.get_body(preferencelist=("plain",))
        if p is not None:
            text = tidy(p.get_content())
    except Exception:
        pass
    try:
        p = msg.get_body(preferencelist=("html",))
        if p is not None:
            html_body = p.get_content()[:MAX_HTML]
    except Exception:
        pass
    if not text and html_body:
        text = html_to_text(html_body)
    if not text and not html_body:
        try:
            text = tidy((msg.get_payload(decode=True) or b"").decode("utf-8", "replace"))
        except Exception:
            text = ""
    attachments = []
    try:
        for i, a in enumerate(msg.iter_attachments()):
            payload = a.get_payload(decode=True) or b""
            attachments.append({"index": i, "filename": header(a.get_filename()) or f"ek-{i + 1}",
                                "content_type": a.get_content_type(), "size": len(payload)})
    except Exception:
        pass
    try:
        date = email.utils.parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
    except Exception:
        date = None
    return {
        "message_id": (msg["Message-ID"] or "").strip() or None,
        "in_reply_to": (msg["In-Reply-To"] or "").strip() or None,
        "references": (msg["References"] or "").strip(),
        "date": iso(date),
        "sender": header(msg["From"]),
        "recipients": header(msg["To"]),
        "cc": header(msg["Cc"]),
        "subject": header(msg["Subject"]) or "(konu yok)",
        "body_text": text,
        "body_html": html_body,
        "attachments": attachments,
    }


def attachment(raw: bytes, index: int) -> tuple[str, str, bytes]:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    for i, a in enumerate(msg.iter_attachments()):
        if i == index:
            return header(a.get_filename()) or f"ek-{i + 1}", a.get_content_type(), a.get_payload(decode=True) or b""
    raise KeyError("attachment not found")


def build(sender: str, to: list[str], subject: str, text: str = "", html_body: str = "",
          cc: list[str] | None = None, bcc: list[str] | None = None, attachments: list[dict] | None = None,
          in_reply_to: str | None = None, references: str | None = None) -> EmailMessage:
    m = EmailMessage()
    m["From"] = sender
    m["To"] = ", ".join(to)
    if cc:
        m["Cc"] = ", ".join(cc)
    if bcc:
        m["Bcc"] = ", ".join(bcc)
    m["Subject"] = subject
    m["Date"] = email.utils.formatdate(localtime=True)
    m["Message-ID"] = email.utils.make_msgid(domain=(sender.rsplit("@", 1)[-1].strip("> ") or None))
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
        m["References"] = ((references or "") + " " + in_reply_to).strip()
    m.set_content(text or html_to_text(html_body) or "")
    if html_body:
        m.add_alternative(html_body, subtype="html")
    for a in attachments or []:
        data = base64.b64decode(a["content_base64"])
        maintype, _, subtype = (a.get("content_type") or "application/octet-stream").partition("/")
        m.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=a["filename"])
    return m


def reply_subject(subject: str) -> str:
    return subject if re.match(r"(?i)^\s*(re|ynt|yanıt)\s*:", subject or "") else f"Re: {subject or ''}".strip()


def addresses(s: str) -> list[str]:
    return [a for _, a in email.utils.getaddresses([s or ""]) if a]
