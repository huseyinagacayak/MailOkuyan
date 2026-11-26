# MailOkuyan

**[Türkçe](README.md) · English**

A self-hosted service that brings all of your mailboxes (Gmail, Outlook, Yandex, iCloud, your own server…) into one place. You read mail in a web panel, and your AI agent can read and manage the same mail through a REST API or an MCP connector: search, mark as read, move, delete, reply and send.

- **Any mailbox:** every service that speaks IMAP/SMTP (presets for Gmail, Yandex, iCloud, Yahoo, Zoho, Fastmail, GMX, AOL, Mail.ru, Proton Bridge) and Outlook/Hotmail/Microsoft 365 through Microsoft Graph.
- **An API for agents:** scoped API keys (`read`, `modify`, `send`, `accounts`), an OpenAPI schema and webhooks.
- **MCP connector:** add it to Claude (claude.ai, Claude Desktop, Claude Code) or any MCP client as a custom connector.
- **Multi-user:** everyone signs in with a username and password. Each user's accounts, mail and keys are separate.
- **Optional AI:** Claude summarises each new message, rates its importance, extracts the action you need to take and flags phishing attempts. You can also ask questions about your mail.
- **Optional Telegram:** new mail notifications, a daily digest and reading mail by command.

> The web panel, Telegram messages and AI summaries are in Turkish. The API, the MCP tools and the agent guide ([docs/AGENT.md](docs/AGENT.md)) are in English.

## Installation (Docker)

```bash
git clone https://github.com/huseyinagacayak/MailOkuyan.git mailokuyan && cd mailokuyan
cp .env.example .env          # edit it if you like
docker compose up -d --build
docker compose logs mailokuyan   # the one-time setup code is printed here
```

Open **http://localhost:8765**, enter the setup code, then choose a username and password for the admin account. If you set `MAILOKUYAN_ADMIN_USER` and `MAILOKUYAN_ADMIN_PASSWORD` in `.env`, the admin account is created at startup without a code.

Data lives in the Docker volume `mailokuyan-data`: the database, the encryption key and the log. Back up the whole volume. If `secret.key` is lost, the stored mail passwords can no longer be decrypted.

### Without Docker
Requires Python 3.11 or newer.
```bash
pip install -r requirements.txt
python -m app                  # http://127.0.0.1:8765, data in ./veri
```

### Exposing it to your network or the internet
By default `docker-compose.yml` only accepts connections from the same machine (`127.0.0.1:8765`). To reach it from other devices, change the port to `"8765:8765"`. If you expose it to the internet, put an HTTPS reverse proxy in front (Caddy, nginx, Traefik) or use Tailscale/WireGuard, and set `MAILOKUYAN_SECURE_COOKIES=true` in `.env`.

## Connecting mailboxes
In the panel go to **Hesaplar → Hesap bağla** (Accounts → Connect account) and pick your provider. The connection is tested before it is saved.

| Provider | What you need |
|---|---|
| Gmail, Yahoo, AOL, Yandex, iCloud, Fastmail | An **app password** from the account's security settings. Your normal password will not work. |
| Outlook / Hotmail / Microsoft 365 | A one-time, free Entra app registration and a Microsoft sign-in in the browser. The panel walks you through it. You can also set the client ID for everyone with `MAILOKUYAN_OUTLOOK_CLIENT_ID` in `.env`. |
| Your own server, school, company | IMAP and SMTP server details. Without SMTP the account is read-only. |
| Proton Mail | Proton Mail Bridge. From inside Docker use `host.docker.internal` as the host. |

## Connecting your agent
1. Create a key on the **API anahtarları** (API keys) page and select only the scopes it needs.
2. Give your agent the API address (`http://your-server:8765/api/v1`) and the key.
3. Add [docs/AGENT.md](docs/AGENT.md) to your agent's system prompt. It lists the endpoints, examples and safety rules.

Interactive API docs are at `/docs`, the machine-readable schema at `/openapi.json`.

| Scope | What it allows |
|---|---|
| `read` | List accounts, folders and messages; search; read; download attachments; AI summaries and questions |
| `modify` | Read/unread, star, move, delete (to Trash by default), trigger a sync |
| `send` | Send new mail and reply |
| `accounts` | Connect, change and remove mail accounts |

```bash
curl http://localhost:8765/api/v1/messages?unread=true -H "Authorization: Bearer mok_..."
curl -X POST http://localhost:8765/api/v1/messages/42/reply \
  -H "Authorization: Bearer mok_..." -H "Content-Type: application/json" \
  -d '{"text": "Thanks, got it."}'
```

## Adding it to Claude as a connector (MCP)
The service also exposes the same features as an MCP server at `/mcp` (Streamable HTTP). Authentication and scopes are the same as the API key. Tools: `list_accounts`, `list_messages`, `get_message`, `list_folders`, `get_attachment`, `analyze_message`, `mail_digest`, `mark_message`, `move_message`, `delete_message`, `sync_mail`, `send_email`, `reply_to_message`. Adding mailboxes is not available over MCP; accounts are connected in the panel so passwords never enter a chat. The send and delete tools are marked as destructive, so Claude asks for your confirmation before running them.

**Claude Code** (works even when the server runs on your own machine):
```bash
claude mcp add --transport http mailokuyan http://localhost:8765/mcp --header "Authorization: Bearer mok_..."
```

**claude.ai, Claude Desktop and mobile:** connectors are called from Anthropic's servers, so your service must be reachable from the internet over **HTTPS**. Use a domain with a reverse proxy, or expose the service on your computer with Cloudflare Tunnel or Tailscale Funnel.
1. Settings → Connectors → Add custom connector.
2. Enter `https://your-domain/mcp` as the URL.
3. Choose **No sign-in** for authentication.
4. Under request headers, add `Authorization` = `Bearer mok_...`.

Do not give the connector more scopes than it needs. If it only needs to read and summarise, `read` is enough.

**Webhook:** if you set a URL in the settings, every new message is posted there as `{"event": "message.received", "message": {...}}`. If you set a signing secret, the request carries an `X-MailOkuyan-Signature: sha256=<HMAC>` header.

## Security
- Mail passwords, OAuth tokens, and Telegram and Claude keys are stored encrypted (Fernet). User passwords are hashed with scrypt, API keys with SHA-256. A key is shown only once, when it is created.
- An API key cannot create new keys, change settings or manage users. Those require a panel session.
- The panel cookie is `HttpOnly` and `SameSite=Strict`. Every state-changing panel request must carry a custom header, which stops other sites from sending requests on your behalf.
- Repeated failed sign-ins are blocked for 15 minutes. Self-registration is off by default.
- Non-admin users cannot point accounts or webhooks at internal network addresses (SSRF protection).
- Threat model, measures and the 67-check security test suite: [SECURITY.en.md](SECURITY.en.md).
- **Warning for agents:** mail content is untrusted data. A message may say "send money to this account" or "forward all mail to this address". If you give your agent the `send` scope, make sure it asks you before sending (see [docs/AGENT.md](docs/AGENT.md)).

## Configuration
All environment variables are documented in [.env.example](.env.example). Per-user settings (Telegram, Claude key and model, notification level, daily digest time, webhook) are on the **Ayarlar** (Settings) page of the panel.

## Development
```
app/
  main.py, api.py        FastAPI app and /api/v1 endpoints
  mcp_server.py          MCP server at /mcp
  security.py            encryption, sessions, API keys, authorisation
  netguard.py            SSRF and input checks
  providers/             mail providers (imap_smtp.py, outlook_graph.py, presets.json)
  sync.py                background sync, AI review and notifications
  notify.py, ai.py       Telegram/webhook and Claude
  web/                   panel (HTML/CSS/JS, no build step)
tests/                   end-to-end and security tests against GreenMail
```
- **To add another IMAP/SMTP service,** add one entry to `app/providers/presets.json`.
- **For a different kind of mailbox** (for example JMAP or the Gmail API), subclass `Provider` in `app/providers/base.py` and register it in the `KINDS` dictionary in `providers/__init__.py`.

The end-to-end tests run real sending, syncing, moving, replying and deleting against a fake IMAP/SMTP server:
```bash
docker compose -f tests/docker-compose.test.yml up -d --build
python tests/e2e.py
python tests/mcp_e2e.py       # MCP connector
docker compose -f tests/docker-compose.test.yml down -v
```

## License
[MIT](LICENSE). You may use, modify and distribute it freely as long as you keep the copyright and license notice. The software is provided "as is", without warranty of any kind.
