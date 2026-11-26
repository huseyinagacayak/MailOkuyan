"""Provider interface. A provider connects one mail account to a mail service.

Adding a new kind of mailbox means writing one subclass and registering it in providers/__init__.py.
Most services only need a new entry in presets.json because they speak IMAP/SMTP.
"""
from __future__ import annotations


class ProviderError(Exception):
    """A problem the user can act on (wrong password, folder missing...). The message is shown as is."""


class Provider:
    kind = "base"

    def __init__(self, account: dict, secret: dict, user_settings: dict):
        self.account = account          # row as dict, config parsed into account["config"]
        self.cfg = account.get("config") or {}
        self.secret = secret or {}      # decrypted credentials / tokens
        self.settings = user_settings
        self.secret_changed = False     # set True when tokens were refreshed and must be saved

    # --- required
    def test(self) -> dict:
        raise NotImplementedError

    def fetch_new(self, state: dict, first_count: int) -> tuple[list[dict], dict]:
        """Return new messages since `state` and the updated state.
        Each message dict: folder, remote_id, seen, flagged, initial + fields from mime.parse()."""
        raise NotImplementedError

    def list_folders(self) -> list[dict]:
        raise NotImplementedError

    # --- management
    def set_flags(self, msg: dict, seen: bool | None = None, flagged: bool | None = None) -> None:
        raise ProviderError("Bu hesap türü işaretlemeyi desteklemiyor")

    def move(self, msg: dict, folder: str) -> str | None:
        """Move and return the new remote id (or None if unknown)."""
        raise ProviderError("Bu hesap türü taşımayı desteklemiyor")

    def delete(self, msg: dict, permanent: bool = False) -> None:
        raise ProviderError("Bu hesap türü silmeyi desteklemiyor")

    def send(self, to: list[str], subject: str, text: str = "", html: str = "", cc=None, bcc=None,
             attachments=None, reply_to_msg: dict | None = None) -> None:
        raise ProviderError("Bu hesap türü gönderimi desteklemiyor")

    def get_attachment(self, msg: dict, index: int) -> tuple[str, str, bytes]:
        raise ProviderError("Bu hesap türü ek indirmeyi desteklemiyor")
