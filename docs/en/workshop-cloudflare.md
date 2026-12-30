# Workshop Service (Cloudflare Workers)

The repository includes a self-hosted Cloudflare Workers workshop service under `workshop_worker/`, sharing the same `/api/v1` protocol as the local `workshop_server`. The desktop connects to `https://workshop.ok-spa.bond` by default; for your own deployment, set `OK_SPA_WORKSHOP_URL` to its HTTPS origin without changing desktop code. The official [workshop website](https://workshop.ok-spa.bond/) offers public browsing and desktop pairing through GitHub browser sign-in; see Verifying and enabling browser GitHub sign-in below.

!!! warning "Verification scope"
    The official deployment runs on Cloudflare (D1 + KV) at `https://workshop.ok-spa.bond`, avoiding the shared `*.workers.dev` domain that is unreachable on some networks. The code here supports self-hosting; never paste live credentials into documentation or deployment logs. See [Workshop](workshop.md) for the verification scope. Free-tier limits, connectivity, TLS and long-term custom-domain availability still depend on your own deployment tests.

## Architecture and free tier

- **Worker**: `workshop_worker/src/index.js` and sibling modules implement HTTP routing, account sessions, submission review, community actions and input validation.
- **D1**: stores accounts, work/version metadata, votes, comments and reports; the schema is in `workshop_worker/schema.sql`.
- **R2 / KV**: stores plugin archives, battle-axis JSON and covers as original bytes (keys `content/<revision>` and `cover/<revision>`), keeping packages up to 8 MiB out of D1. When R2 is enabled on the account it is used first; if R2 is not enabled in the Dashboard yet (API error `10042`), the deploy script automatically uses the Workers KV namespace `ok-spa-workshop-blobs` (binding `BLOB_KV`, free tier about 100k reads/day, 1,000 writes/day and 1 GB storage). After enabling R2 in the Dashboard, rerun the deploy script to switch back to R2.
- **Secret / variables**: `ADMIN_TOKEN` is the administrator API token (`X-Admin-Token`); set `ALLOW_REGISTER` to `false` in `wrangler.toml` `[vars]` to disable self-registration; `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` are GitHub browser OAuth credentials stored as Worker Secrets, never committed.
- Small communities typically fit in the Cloudflare free tier: about 100k Worker requests/day, 100k D1 rows written and 5M rows read/day, and about 10 GB of R2 storage with no egress charges. Consider Workers Paid (about `$5/month`) only when quota, concurrency or CPU limits are exceeded. The default `*.workers.dev` subdomain is free; a custom domain requires owning one. See Cloudflare's current pricing documentation for authoritative limits.

## Deployment

Prerequisites: a Cloudflare account and Node.js 20+ with `npx`. From the repository root:

```powershell
# 1. Sign in and authorize Cloudflare in a browser window (once; stored locally by Wrangler)
npx wrangler login

# 2. Create D1/R2, apply the schema, store ADMIN_TOKEN and deploy
node workshop_worker/scripts/deploy.mjs
```

`deploy.mjs` will:

1. Verify Wrangler authentication;
2. If `database_id` in `wrangler.toml` is still the placeholder, create the D1 database `ok-spa-workshop` (location hint `apac`) and write its `database_id` back to `wrangler.toml`;
3. Create the R2 bucket `ok-spa-workshop`; if R2 has not been enabled on the account, create or reuse the KV namespace `ok-spa-workshop-blobs` as blob storage instead;
4. Apply `workshop_worker/schema.sql` to remote D1 (idempotent `CREATE TABLE IF NOT EXISTS` statements);
5. Generate or read `configs/workshop-admin-token.txt` and upload it with `wrangler secret put ADMIN_TOKEN` (the Cloudflare account email must be verified);
6. Run `wrangler deploy` and print `https://ok-spa-workshop.<subdomain>.workers.dev`.

Then point the client at your own HTTPS origin (the built-in official origin needs no variable):

```powershell
$env:OK_SPA_WORKSHOP_URL = "https://ok-spa-workshop.<subdomain>.workers.dev"
```

If the D1 database already exists while `wrangler.toml` still holds the placeholder, the script tries `npx wrangler d1 list --json`; otherwise fill `database_id` in `wrangler.toml` manually and rerun.

### Creating an administrator

Administrators can review submissions and handle reports. Either:

- **Use the administrator token**: send `X-Admin-Token: <token from configs/workshop-admin-token.txt>` with admin requests; or
- **Create an administrator account** (then sign in from the desktop client to review works):

```powershell
$env:ADMIN_PASSWORD = "your-admin-password"
node workshop_worker/scripts/create-admin.mjs admin --remote --display-name Admin
Remove-Item Env:ADMIN_PASSWORD
```

The script hashes the password with the same PBKDF2-HMAC-SHA256 (100,000 iterations, the Workers Web Crypto cap) settings as the Worker and runs `wrangler d1 execute --remote`. An existing account with that name is promoted to administrator and its password reset.

### Enabling browser GitHub sign-in

The Worker serves the workshop website at `/` and supports the desktop **Sign in with GitHub** browser pairing flow: the desktop creates a random secret and opens `<origin>/#pair=<challenge>`, the website signs in with GitHub and approves the pairing, and the desktop polls `/api/v1/auth/poll` for a session token.

1. Create an OAuth App under GitHub → Settings → Developer settings → OAuth Apps: set Homepage URL to `https://<workshop-domain>` and Authorization callback URL to `https://<workshop-domain>/api/v1/auth/github/callback`.
2. Store the Worker secrets (`GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`):

```powershell
npx wrangler secret put GITHUB_CLIENT_ID
npx wrangler secret put GITHUB_CLIENT_SECRET
```

3. Existing databases need the new column and pairing table:

```sql
ALTER TABLE users ADD COLUMN github_id INTEGER;
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_github ON users(github_id) WHERE github_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS pairings (
    challenge TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires INTEGER NOT NULL
);
```

Once configured, `/api/v1/meta` advertises `github_login: true` and `pairing: true`, and the desktop login button becomes **Sign in with GitHub**; administrators and local accounts can still use **⋯ → Sign in with password…**.

New submissions enter `pending` and only become public after review:

```powershell
# Publish version 1 of SP-1
curl.exe -X POST "https://ok-spa-workshop.<subdomain>.workers.dev/api/v1/admin/works/1/review" `
  -H "Content-Type: application/json" `
  -H "X-Admin-Token: <admin token>" `
  -d "{\"revision\":1,\"action\":\"publish\"}"
```

`action` accepts `publish`, `reject` (requires `reason`) or `withdraw` (omitting `revision` withdraws all published versions). Report queue endpoints are `GET /api/v1/admin/reports` and `POST /api/v1/admin/reports/{id}`.

## Custom domain

1. Add the domain to Cloudflare DNS.
2. In Cloudflare Dashboard → Workers & Pages → `ok-spa-workshop` → Settings → Domains & Routes, add a Custom Domain such as `workshop.example.com`.
3. Set `$env:OK_SPA_WORKSHOP_URL = "https://workshop.example.com"` in the client.

If most users are in mainland China, Cloudflare connectivity may be less reliable than a mainland-hosted server; the bundled `workshop_server` on a small VPS with the same client protocol remains an alternative.

## Local development and tests

```powershell
# Worker unit tests (Node built-in SQLite emulates D1; in-memory map emulates R2)
node --test workshop_worker/tests/worker.test.mjs

# Run the Worker locally with Wrangler local mode
npx wrangler d1 execute ok-spa-workshop --local --file workshop_worker/schema.sql
npx wrangler dev
```

`wrangler dev` listens on `http://127.0.0.1:8787`; loopback HTTP is accepted when configured through `OK_SPA_WORKSHOP_URL`.

## Boundaries compared with the self-hosted service

- Both services share API v1 and the same validation rules: plugin archives follow ok-script public archive rules for paths, symlinks, duplicate paths, sizes, `manifest.json`, work ID, version and entry modules; battle axes follow the local axis model checks for text, lines, steps and script commands.
- Worker rate limiting is **best-effort per isolate** (not globally shared; a cold isolate or another isolate resets counts). For strict global limits add Cloudflare WAF / Rate Limiting rules or accept limits sized for a small community.
- The Worker exposes only `/api/v1`, with no web submission/moderation UI; the desktop Workshop page supports browsing, installing, signing in, community actions and submissions.
- Backups: export structured data with `npx wrangler d1 export ok-spa-workshop --remote --output workshop-backup.sql`; export R2 objects from the Cloudflare Dashboard or the R2 API/CLI. Stop writes and verify the export before restoring.
- If free quota is exhausted, PBKDF2 login work exceeds the Workers Free CPU limit, or another platform limit is hit, the Worker returns an error and the client keeps its existing catalog with a prompt; upgrade to Workers Paid or switch back to the self-hosted service.

## Related docs

- [Workshop](workshop.md)
- [Workshop Service (self-hosted)](workshop-server.md)
