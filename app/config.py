"""Runtime configuration, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on", "evet")


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("MAILOKUYAN_DATA", ROOT / "veri")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "mailokuyan.db"
LOG_PATH = DATA_DIR / "mailokuyan.log"
WEB_DIR = ROOT / "app" / "web"

HOST = os.environ.get("MAILOKUYAN_HOST", "127.0.0.1")
PORT = int(os.environ.get("MAILOKUYAN_PORT", "8765"))

# Encrypts mail passwords, OAuth tokens and per-user API keys at rest.
# If unset, a key is generated once into DATA_DIR/secret.key (back it up together with the database).
SECRET_KEY = os.environ.get("MAILOKUYAN_SECRET_KEY", "").strip()

# First admin account, created on startup if no user exists yet.
ADMIN_USER = os.environ.get("MAILOKUYAN_ADMIN_USER", "").strip()
ADMIN_PASSWORD = os.environ.get("MAILOKUYAN_ADMIN_PASSWORD", "")

ALLOW_REGISTRATION = _bool("MAILOKUYAN_ALLOW_REGISTRATION", False)
SECURE_COOKIES = _bool("MAILOKUYAN_SECURE_COOKIES", False)  # set true behind HTTPS

SYNC_INTERVAL = max(30, int(os.environ.get("MAILOKUYAN_SYNC_INTERVAL", "180")))
SYNC_WORKERS = max(1, int(os.environ.get("MAILOKUYAN_SYNC_WORKERS", "4")))

# Optional server-wide defaults; every user can override them in their own settings.
OUTLOOK_CLIENT_ID = os.environ.get("MAILOKUYAN_OUTLOOK_CLIENT_ID", "").strip()
ANTHROPIC_API_KEY = os.environ.get("MAILOKUYAN_ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_BASE_URL = os.environ.get("MAILOKUYAN_ANTHROPIC_BASE_URL", "https://api.anthropic.com").strip()
DEFAULT_MODEL = os.environ.get("MAILOKUYAN_MODEL", "claude-opus-5-5").strip()

# Reverse proxies whose X-Forwarded-For header is trusted (comma separated IPs). Empty = trust nobody, so a
# client cannot fake its address to dodge the login throttle. Behind Caddy/nginx on the same host: 127.0.0.1;
# behind a proxy container: its address on the Docker network (e.g. 172.18.0.2) or the network range.
TRUSTED_PROXIES = os.environ.get("MAILOKUYAN_TRUSTED_PROXIES", "").strip()

# Let non-admin users point accounts/webhooks at private, loopback or link-local addresses. Off by default so
# a regular user cannot use the server to reach the internal network (SSRF). Admins are always allowed.
ALLOW_PRIVATE_HOSTS = _bool("MAILOKUYAN_ALLOW_PRIVATE_HOSTS", False)

MAX_BODY_BYTES = int(float(os.environ.get("MAILOKUYAN_MAX_BODY_MB", "35")) * 1_000_000)

MAX_FETCH_BYTES = 8_000_000  # per message during sync; larger messages are truncated (attachments fetched on demand)
