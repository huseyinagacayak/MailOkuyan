"""FastAPI application: REST API under /api/v1, docs at /docs, web panel at /."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, config, mcp_server, runtime
from .api import router

DESCRIPTION = """
MailOkuyan connects any mailbox (Gmail, Outlook, Yandex, iCloud, your own IMAP/SMTP server, ...) and exposes it
through one API, so you or your AI agent can read, search, triage, move, delete and send mail.

**Authentication for agents:** create an API key in the web panel (*API anahtarları*) and send
`Authorization: Bearer mok_...`. Each key carries scopes:

| scope | allows |
|---|---|
| `read` | list/search/read messages, folders, attachments, AI summaries and questions |
| `modify` | mark read/unread, flag, move, delete, trigger sync |
| `send` | send new mail and replies |
| `accounts` | connect, change and disconnect mail accounts |

Pagination: `GET /api/v1/messages` returns `next_cursor`; pass it back as `?cursor=` for older mail.

**MCP:** the same features are available as an MCP server (Streamable HTTP) at `/mcp`, authenticated with the same
API key. Add it to Claude as a custom connector or with `claude mcp add --transport http`.
"""


PANEL_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
             "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
             "frame-ancestors 'none'")
# Swagger UI / ReDoc load their assets from jsDelivr and start with an inline script.
DOCS_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: https://fastapi.tiangolo.com "
            "https://cdn.jsdelivr.net https://cdn.redoc.ly; worker-src 'self' blob:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'")
BASE_HEADERS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                (b"referrer-policy", b"no-referrer"), (b"cross-origin-opener-policy", b"same-origin"),
                (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()")]


class Guard:
    """Pure ASGI middleware (also covers /mcp): security headers on every response, and a hard cap on
    request body size so a client cannot exhaust memory with a huge upload."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        for k, v in scope.get("headers", []):
            if k == b"content-length" and v.isdigit() and int(v) > config.MAX_BODY_BYTES:
                return await self._reject(send)
        seen = 0
        too_big = False

        async def limited_receive():
            nonlocal seen, too_big
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > config.MAX_BODY_BYTES:
                    too_big = True
                    raise RuntimeError("request body too large")
            return msg

        async def send_with_headers(msg):
            if msg["type"] == "http.response.start":
                headers = list(msg.get("headers", []))
                present = {k.lower() for k, _ in headers}
                csp = DOCS_CSP if path in ("/docs", "/redoc") or path.startswith("/docs/") else PANEL_CSP
                extra = BASE_HEADERS + [(b"content-security-policy", csp.encode())]
                if path.startswith("/api/") or path == "/mcp":
                    extra.append((b"cache-control", b"no-store"))
                if config.SECURE_COOKIES:
                    extra.append((b"strict-transport-security", b"max-age=31536000"))
                headers += [(k, v) for k, v in extra if k not in present]
                msg = {**msg, "headers": headers}
            await send(msg)

        try:
            await self.app(scope, limited_receive, send_with_headers)
        except RuntimeError:
            if not too_big:
                raise
            await self._reject(send)

    @staticmethod
    async def _reject(send):
        body = b'{"detail":"Istek cok buyuk"}'
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


@asynccontextmanager
async def lifespan(app: FastAPI):
    runtime.start()
    async with mcp_server.mcp.session_manager.run():
        yield


app = FastAPI(title="MailOkuyan API", version=__version__, description=DESCRIPTION, lifespan=lifespan,
              openapi_tags=[{"name": n} for n in ("messages", "sending", "ai", "accounts", "api keys", "settings",
                                                  "auth", "admin")])
app.add_middleware(Guard)
app.include_router(router)
app.router.routes.extend(mcp_server.routes())  # MCP connector endpoint: /mcp


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True, "version": __version__}


@app.exception_handler(404)
async def not_found(request, exc):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": getattr(exc, "detail", "Not found")}, status_code=404)
    return FileResponse(config.WEB_DIR / "index.html")


app.mount("/", StaticFiles(directory=config.WEB_DIR, html=True), name="web")
