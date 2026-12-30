# Workshop Service (self-hosted)

The repository ships a small standalone workshop service (`workshop_server`) for self-hosting plugin catalogs, battle-axis data works and community features. It depends only on the Python standard library and SQLite, speaks the compatible API v1 protocol, and is **never started automatically by the client**. The client uses the built-in official Cloudflare Workers service by default; point `OK_SPA_WORKSHOP_URL` at the local service to use it instead.

!!! warning "Offline and loopback tests only; not verified as a public deployment"
    The server, client and page have been verified only with local loopback services, temporary SQLite databases and Qt offscreen tests. No public deployment, HTTPS reverse proxy, real-network latency, stress concurrency or complete clicking flow in a real ok-spa window has been verified. Assess security and operations yourself before exposing it publicly.

## Quick start

From the repository root (source checkout), create an administrator account and start the service:

```powershell
.\.venv\Scripts\python.exe -m workshop_server create-user --db configs\workshop.db --username admin --admin
.\.venv\Scripts\python.exe -m workshop_server serve --db configs\workshop.db --host 127.0.0.1 --port 8787
```

`create-user` prompts for the password twice by default, or reads it with `--password-stdin`; passwords are stored only as salted hashes and are never logged. `serve` listens only on `127.0.0.1:8787` by default.

Point the client at the local service:

```powershell
$env:OK_SPA_WORKSHOP_URL = "http://127.0.0.1:8787"
```

The client accepts only HTTPS, or loopback HTTP (`127.0.0.1` / `localhost`). For a public deployment put the service behind an HTTPS reverse proxy and keep the service bound to loopback or a trusted private address; the service does not terminate TLS itself.

## Moderation, reports and CLI

Submissions enter review and become public only after an administrator publishes them. Use the CLI or an administrator session/token:

```powershell
# Publish a submission revision; reject requires --reason
.\.venv\Scripts\python.exe -m workshop_server admin-review --db configs\workshop.db --number 1 --revision 1 --action publish
.\.venv\Scripts\python.exe -m workshop_server admin-review --db configs\workshop.db --number 1 --revision 1 --action reject --reason "Incomplete description"
# List open reports and dismiss or remove the reported item
.\.venv\Scripts\python.exe -m workshop_server list-reports --db configs\workshop.db
.\.venv\Scripts\python.exe -m workshop_server resolve-report --db configs\workshop.db --report 1 --action remove --note "Violation"
```

`--admin-login` selects an administrator account; without it the command uses local database operator access. HTTP admin endpoints accept an administrator session or the `X-Admin-Token` header (configured at startup with `--admin-token` or `OK_SPA_WORKSHOP_ADMIN_TOKEN`; the token is never printed to logs or startup output). `serve --no-register` disables self-registration so accounts are created with `create-user`.

## Data and persistence

- The default database path is `configs/workshop.db` (change with `--db`). It uses SQLite WAL mode, foreign keys and a generous busy timeout for small-scale local concurrent reads and writes.
- Startup migrates the schema atomically inside an explicit transaction and records `PRAGMA user_version`; interruption cannot leave a half-migrated database.
- Submitted content and covers are stored as BLOBs in SQLite, never under user-controlled file paths on disk. `configs/workshop/` is the client-side folder for the saved login token, not server data.
- Account passwords are stored with PBKDF2-HMAC-SHA256 (210,000 iterations, 16-byte random salt); login tokens are 32 random bytes in hex and the database stores only their SHA-256 digest. Sessions last 30 days; changing the password revokes all sessions for that account, and logging out revokes the current token.
- To back up, stop the service and copy the database file (with WAL/SHM files if present), or use SQLite online backup; do not copy only the main database file while the service is running.

## API overview

Responses are JSON (covers and downloads are raw bytes) and carry `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer`. Errors return only a short category and message, never tracebacks, passwords or tokens.

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/health` | Health check |
| `GET /api/v1/meta` | Service version, API/schema versions, license list, capabilities and limits |
| `GET /api/v1/works` | Public catalog with `q`, `category`, `sort` and `limit` (up to 150) |
| `GET /api/v1/works/{number}` | Work details and versions; authors/admins can also see unpublished versions |
| `GET /api/v1/download/{revision}` | Download a published revision with size, status and digest checks |
| `GET /api/v1/cover/{revision}` | Work cover (PNG/JPEG/WebP) |
| `GET /api/v1/works/{number}/comments` | Comment list (deleted comments are omitted) |
| `GET /api/v1/authors/{login}` | Public author profile (no passwords, roles or other sensitive fields) |
| `POST /api/v1/auth/register`, `login`, `logout` | Register, sign in, sign out |
| `GET /api/v1/me`, `me/works`, `me/collections` | Current account, my submissions, likes/favorites/subscriptions |
| `POST /api/v1/works` | Submit a new work or new version (enters review first) |
| `POST /api/v1/vote/{number}` | Like/favorite/subscribe (0/1) or rate (0–5 stars) |
| `POST /api/v1/works/{number}/comments`, `DELETE /api/v1/comments/{id}` | Post a comment, delete your own comment (admins may delete any) |
| `POST /api/v1/report` | Report a work or comment |
| `POST /api/v1/admin/works/{number}/review` | Publish, reject or withdraw a submission |
| `GET /api/v1/admin/reports`, `POST /api/v1/admin/reports/{id}` | List and resolve reports (dismiss or remove) |

## Validation, permissions and rate limits

- Submissions accept only `plugin/1` (`.zip`/`.okscript` plugin archive, up to 8 MiB) and `axis/1` (battle-axis JSON data, up to 256 KiB). Plugin archives reuse the ok-script public `inspect_script_archive` archive/path/manifest/entry validation; axis data reuses the local axis model checks (8000 characters, 120 lines, 200 steps and so on); covers accept only PNG/JPEG/WebP magic bytes up to 256 KiB.
- Text fields reject `<`, `>`, NUL and non-printable control characters. Request JSON is parsed strictly and rejects duplicate keys, `NaN`/`Infinity` and invalid UTF-8; request paths reject backslashes, `..` and percent-encoding bypasses. Ordinary request bodies are capped at 64 KiB and submission bodies at 16 MiB; larger bodies return 413.
- Login, registration, submission, comments, votes and reports are rate-limited per source IP or account (defaults: login 20/min/IP, registration 10/hour/IP, submissions 20/hour/account, comments 20/min/account, votes 120/min/account, reports 20/hour/account); excess requests return 429 with a retry delay.
- Regular users may change only their own votes, comments and submissions; deleting someone else's comment, reviewing submissions and resolving reports require administrator privileges. Authors may delete their own comments, and administrators may delete any comment or withdraw works.
- Versions must be strictly higher than all previous versions of the work, and a work with a pending submission cannot receive another; authors can use `GET /api/v1/me` and `GET /api/v1/me/works` to see submission status and rejection/withdrawal reasons.

## Client protocol and degradation

- After `OK_SPA_WORKSHOP_URL` is configured, the client first requests `/api/v1/meta` for capability discovery; older services without it are ignored automatically and keep the compatible catalog/detail/download features.
- Only `GET` retries connection errors, timeouts and 502/503/504 with a bounded retry count (2 by default with a short backoff); `POST`/`DELETE` are never retried automatically, avoiding duplicate submissions, comments or votes.
- Errors are classified by HTTP status as validation failure (400/422), unauthenticated (401), forbidden (403), not found (404), conflict (409), response too large (413), rate limited (429), transport error or other protocol/data format error. Write actions when signed out only show a prompt and send no request; network failures keep the existing catalog on the page and mark it offline.
- On Windows the login token is encrypted with current-user DPAPI under `configs/workshop/<first 20 chars of origin digest>.bin`; other platforms use a 0600 file readable only by the current user. Passwords are sent only to the configured service during login/registration, are never written to disk and never logged; client logs and error messages never include the token.

## Known limits

- No public deployment, HTTPS reverse proxy, real TLS/proxy/CORS or high-concurrency stress test has been done; add backup, monitoring and access control yourself for production.
- The service sends no e-mail verification code and has no web password-recovery flow; administrators can create accounts from the CLI or maintain the database directly.
- The repository provides no deployment script, Docker image or system-service installer; when needed, hand `python -m workshop_server serve ...` to your existing process manager.
- Real ok-spa window layout, dialog clicks, post-restart activation and the default `ok_import` path are still covered only by Qt offscreen/loopback tests; no game keyboard/mouse or project MCP verification in a live window was performed.

## Related pages

- [Workshop](workshop.md)
- [Workshop Service (Cloudflare Workers)](workshop-cloudflare.md)
- [Settings and Configuration](configuration.md)
