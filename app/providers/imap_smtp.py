"""Generic IMAP (reading/managing) + SMTP (sending). Covers Gmail, Yandex, iCloud, own servers, etc."""
from __future__ import annotations

import base64
import datetime as dt
import imaplib
import re
import smtplib
import ssl
import time

from .. import config, mime, netguard
from .base import Provider, ProviderError

MAX_NEW_PER_FOLDER = 100
LIST_RE = re.compile(rb'\((?P<flags>[^)]*)\) (?P<delim>"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)')
TRASH_NAMES = ["Trash", "[Gmail]/Trash", "[Gmail]/Çöp Kutusu", "Deleted Items", "Deleted Messages", "Deleted",
               "INBOX.Trash", "Çöp Kutusu", "Silinmiş Öğeler", "Papierkorb"]
SENT_NAMES = ["Sent", "[Gmail]/Sent Mail", "Sent Items", "Sent Messages", "INBOX.Sent", "Gönderilmiş Öğeler",
              "Gönderilenler"]


# ------------------------------------------------------------------ IMAP modified UTF-7 (RFC 3501)
def utf7_decode(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        if s[i] == "&":
            j = s.index("-", i)
            if j == i + 1:
                out.append("&")
            else:
                chunk = s[i + 1:j].replace(",", "/")
                out.append(base64.b64decode(chunk + "=" * (-len(chunk) % 4)).decode("utf-16-be"))
            i = j + 1
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def utf7_encode(s: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            b = base64.b64encode("".join(buf).encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append(f"&{b}-")
            buf.clear()
    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def q(folder: str) -> str:
    """Quote a folder name for an IMAP command. Control characters (CR/LF) are refused so that a folder
    name can never smuggle a second IMAP command."""
    if not folder or any(ord(c) < 0x20 or ord(c) == 0x7F for c in folder):
        raise ProviderError("Geçersiz klasör adı")
    return '"' + utf7_encode(folder).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _uid(msg: dict) -> str:
    uid = str(msg.get("remote_id") or "")
    if not uid.isdigit():
        raise ProviderError("Mailin sunucudaki yeri bilinmiyor (taşınmış olabilir); hesabı eşitleyip yeniden deneyin")
    return uid


def _uids(data) -> list[int]:
    if not data or not data[0]:
        return []
    return sorted(int(x) for x in data[0].split())


class ImapSmtp(Provider):
    kind = "imap"

    # -------------------------------------------------------------- connections
    def _ctx(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        if self.cfg.get("verify_tls") is False:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _imap(self) -> imaplib.IMAP4:
        c = self.cfg.get("imap") or {}
        host, port, sec = c.get("host"), int(c.get("port") or 993), c.get("security", "ssl")
        if not host:
            raise ProviderError("IMAP sunucu adresi eksik")
        try:
            if sec == "ssl":
                M = imaplib.IMAP4_SSL(host, port, ssl_context=self._ctx(), timeout=60)
            else:
                M = imaplib.IMAP4(host, port, timeout=60)
                if sec == "starttls":
                    M.starttls(ssl_context=self._ctx())
        except ssl.SSLCertVerificationError as e:
            raise ProviderError(f"Sunucu sertifikası doğrulanamadı ({e.verify_message}). Kendi sunucunuzsa "
                                "'Sertifikayı doğrulama' seçeneğini kapatın.") from e
        except OSError as e:
            raise ProviderError(f"IMAP sunucusuna ulaşılamadı ({host}:{port}): {e}") from e
        try:
            M.login(self.cfg.get("username") or self.account["email"], self.secret.get("password", ""))
        except imaplib.IMAP4.error as e:
            hint = " Bu sağlayıcı normal şifreyi kabul etmez; uygulama şifresi gerekir." \
                if self.cfg.get("preset") in ("gmail", "yahoo", "yandex", "icloud", "aol", "fastmail") else ""
            raise ProviderError(f"Giriş reddedildi: {e}.{hint}") from e
        return M

    def _select(self, M, folder: str, readonly: bool = True) -> str:
        typ, data = M.select(q(folder), readonly=readonly)
        if typ != "OK":
            raise ProviderError(f"Klasör açılamadı: {folder}")
        uv = (M.response("UIDVALIDITY")[1] or [b"0"])[0]
        return uv.decode() if isinstance(uv, bytes) else str(uv)

    @staticmethod
    def _close(M) -> None:
        try:
            M.logout()
        except Exception:
            pass

    # -------------------------------------------------------------- reading
    def test(self) -> dict:
        M = self._imap()
        try:
            typ, d = M.select(q("INBOX"), readonly=True)
            info = {"inbox_count": int(d[0]) if typ == "OK" else None}
        finally:
            self._close(M)
        if (self.cfg.get("smtp") or {}).get("host"):
            info["smtp"] = self._smtp_test()
        return info

    def _fetch(self, M, uid: int, folder: str, limit: int | None = config.MAX_FETCH_BYTES) -> dict | None:
        part = f"BODY.PEEK[]<0.{limit}>" if limit else "BODY.PEEK[]"
        typ, d = M.uid("FETCH", str(uid), f"(FLAGS {part})")
        if typ != "OK":
            return None
        for item in d:
            if isinstance(item, tuple):
                flags = imaplib.ParseFlags(item[0])
                m = mime.parse(item[1])
                m.update(folder=folder, remote_id=str(uid), seen=b"\\Seen" in flags, flagged=b"\\Flagged" in flags)
                return m
        return None

    def fetch_new(self, state: dict, first_count: int) -> tuple[list[dict], dict]:
        M = self._imap()
        new: list[dict] = []
        try:
            for folder in self.cfg.get("folders") or ["INBOX"]:
                uv = self._select(M, folder)
                st = state.setdefault("folders", {}).setdefault(folder, {})
                initial = st.get("uidvalidity") != uv
                if initial:
                    since = (dt.date.today() - dt.timedelta(days=30)).strftime("%d-%b-%Y")
                    _, d = M.uid("SEARCH", None, "SINCE", since)
                    uids = _uids(d)[-first_count:]
                    _, d = M.uid("SEARCH", None, "ALL")
                    allu = _uids(d)
                    st.update(uidvalidity=uv, last_uid=allu[-1] if allu else 0)
                else:
                    last = int(st.get("last_uid", 0))
                    _, d = M.uid("SEARCH", None, f"UID {last + 1}:*")
                    uids = [u for u in _uids(d) if u > last][:MAX_NEW_PER_FOLDER]
                    if uids:
                        st["last_uid"] = max(last, uids[-1])
                for uid in uids:
                    m = self._fetch(M, uid, folder)
                    if m:
                        m["initial"] = initial
                        new.append(m)
        finally:
            self._close(M)
        return new, state

    def list_folders(self) -> list[dict]:
        M = self._imap()
        try:
            return self._folders(M)
        finally:
            self._close(M)

    def _folders(self, M) -> list[dict]:
        typ, data = M.list()
        out = []
        for line in data or []:
            if not isinstance(line, bytes):
                continue
            m = LIST_RE.match(line)
            if not m:
                continue
            flags = m["flags"].decode(errors="replace").split()
            if "\\Noselect" in flags or "\\NonExistent" in flags:
                continue
            raw = m["name"].strip()
            if raw.startswith(b'"') and raw.endswith(b'"'):
                raw = raw[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
            name = utf7_decode(raw.decode(errors="replace"))
            special = next((f[1:].lower() for f in flags if f in
                            ("\\Trash", "\\Sent", "\\Drafts", "\\Junk", "\\Archive", "\\All", "\\Flagged")), None)
            if name.upper() == "INBOX":
                special = "inbox"
            out.append({"name": name, "special": special})
        return out

    def _special(self, M, kind: str, fallbacks: list[str]) -> str | None:
        folders = self._folders(M)
        hit = next((f["name"] for f in folders if f["special"] == kind), None)
        if hit:
            return hit
        names = {f["name"].lower(): f["name"] for f in folders}
        return next((names[n.lower()] for n in fallbacks if n.lower() in names), None)

    # -------------------------------------------------------------- managing
    def set_flags(self, msg, seen=None, flagged=None) -> None:
        M = self._imap()
        try:
            self._select(M, msg["folder"], readonly=False)
            for flag, val in (("\\Seen", seen), ("\\Flagged", flagged)):
                if val is not None:
                    typ, _ = M.uid("STORE", _uid(msg), "+FLAGS" if val else "-FLAGS", f"({flag})")
                    if typ != "OK":
                        raise ProviderError("İşaret değiştirilemedi")
        finally:
            self._close(M)

    def _move(self, M, uid: str, dest: str) -> None:
        caps = M.capabilities
        if "MOVE" in caps:
            typ, d = M.uid("MOVE", uid, q(dest))
        else:
            typ, d = M.uid("COPY", uid, q(dest))
            if typ == "OK":
                M.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
                if "UIDPLUS" in caps:
                    M.uid("EXPUNGE", uid)
                else:
                    M.expunge()
        if typ != "OK":
            raise ProviderError(f"Taşınamadı: {d!r}")

    def _locate(self, M, folder: str, message_id: str | None) -> str | None:
        message_id = netguard.safe_message_id(message_id)  # header text comes from the sender: whitelist it
        if not message_id:
            return None
        self._select(M, folder)
        for _ in range(3):
            typ, d = M.uid("SEARCH", None, "HEADER", "Message-ID", f'"{message_id}"')
            u = _uids(d) if typ == "OK" else []
            if u:
                return str(u[-1])
            time.sleep(0.5)
        return None

    def move(self, msg, folder) -> str | None:
        M = self._imap()
        try:
            self._select(M, msg["folder"], readonly=False)
            self._move(M, _uid(msg), folder)
            return self._locate(M, folder, msg.get("message_id"))
        finally:
            self._close(M)

    def delete(self, msg, permanent=False) -> None:
        M = self._imap()
        try:
            trash = None if permanent else self._special(M, "trash", TRASH_NAMES)
            self._select(M, msg["folder"], readonly=False)
            if trash and trash != msg["folder"]:
                self._move(M, _uid(msg), trash)
                return
            if not permanent:
                raise ProviderError("Çöp kutusu klasörü bulunamadı. Kalıcı silmek için permanent=true gönderin.")
            M.uid("STORE", _uid(msg), "+FLAGS", "(\\Deleted)")
            if "UIDPLUS" in M.capabilities:
                M.uid("EXPUNGE", _uid(msg))
            else:
                M.expunge()
        finally:
            self._close(M)

    def get_attachment(self, msg, index) -> tuple[str, str, bytes]:
        M = self._imap()
        try:
            self._select(M, msg["folder"])
            typ, d = M.uid("FETCH", _uid(msg), "(BODY.PEEK[])")
            raw = next((x[1] for x in d if isinstance(x, tuple)), None)
            if not raw:
                raise ProviderError("Mail sunucuda bulunamadı (taşınmış ya da silinmiş olabilir)")
            return mime.attachment(raw, index)
        except KeyError as e:
            raise ProviderError("Bu numarada ek yok") from e
        finally:
            self._close(M)

    # -------------------------------------------------------------- sending
    def _smtp(self) -> smtplib.SMTP:
        c = self.cfg.get("smtp") or {}
        host, port, sec = c.get("host"), int(c.get("port") or 587), c.get("security", "starttls")
        if not host:
            raise ProviderError("Bu hesap için SMTP (gönderme) sunucusu tanımlı değil")
        try:
            if sec == "ssl":
                S = smtplib.SMTP_SSL(host, port, context=self._ctx(), timeout=60)
            else:
                S = smtplib.SMTP(host, port, timeout=60)
                if sec == "starttls":
                    S.starttls(context=self._ctx())
        except OSError as e:
            raise ProviderError(f"SMTP sunucusuna ulaşılamadı ({host}:{port}): {e}") from e
        user = self.cfg.get("smtp_username") or self.cfg.get("username") or self.account["email"]
        pw = self.secret.get("smtp_password") or self.secret.get("password", "")
        if user and pw and S.has_extn("auth"):
            try:
                S.login(user, pw)
            except smtplib.SMTPAuthenticationError as e:
                raise ProviderError(f"SMTP girişi reddedildi: {e.smtp_error.decode(errors='replace')}") from e
        return S

    def _smtp_test(self) -> str:
        try:
            S = self._smtp()
            S.quit()
            return "ok"
        except ProviderError as e:
            return str(e)

    def send(self, to, subject, text="", html="", cc=None, bcc=None, attachments=None, reply_to_msg=None) -> None:
        name = self.cfg.get("display_name")
        sender = f"{name} <{self.account['email']}>" if name else self.account["email"]
        m = mime.build(sender, to, subject, text, html, cc, bcc, attachments,
                       in_reply_to=(reply_to_msg or {}).get("message_id"))
        S = self._smtp()
        try:
            S.send_message(m)
        finally:
            try:
                S.quit()
            except Exception:
                pass
        if self.cfg.get("save_sent", True):
            try:
                del m["Bcc"]
                M = self._imap()
                try:
                    sent = self._special(M, "sent", SENT_NAMES)
                    if sent:
                        M.append(q(sent), "(\\Seen)", imaplib.Time2Internaldate(time.time()), m.as_bytes())
                finally:
                    self._close(M)
            except Exception:
                pass  # sending succeeded; a missing copy in Sent is not worth failing the request
