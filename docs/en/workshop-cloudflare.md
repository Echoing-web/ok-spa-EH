# Workshop Service (Cloudflare Workers)

The repository includes a self-hosted Cloudflare Workers workshop service under `workshop_worker/`. It shares the same `/api/v1` protocol as the local `workshop_server`, so the desktop client only needs `OK_SPA_WORKSHOP_URL` set to the deployed HTTPS origin.

!!! warning "Verification scope"
    The Worker backend, D1/R2 adapters, plugin archive and battle-axis validation have been verified with Node.js unit tests using an in-memory D1/R2 emulation, a Wrangler bundle check, and a local HTTP run against the repository's Python client. **No real Cloudflare account deployment has been verified yet.** Check actual free-tier limits, mainland-China connectivity and custom-domain behavior after deploying.

## Architecture and free tier

- **Worker**: `workshop_worker/src/index.js` and sibling modules implement HTTP routing, account sessions, submission review, community actions and input validation.
- **D1**: stores accounts, work/version metadata, votes, comments and reports; the schema is in `workshop_worker/schema.sql`.
- **R2 / KV**: stores plugin archives, battle-axis JSON and covers as original bytes (keys `content/<revision>` and `cover/<revision>`), keeping packages up to 8 MiB out of D1. When R2 is enabled on the account it is used first; if R2 is not enabled in the Dashboard yet (API error `10042`), the deploy script automatically uses the Workers KV namespace `ok-spa-workshop-blobs` (binding `BLOB_KV`, free tier about 100k reads/day, 1,000 writes/day and 1 GB storage). After enabling R2 in the Dashboard, rerun the deploy script to switch back to R2.
- **Secret / variables**: `ADMIN_TOKEN` is the administrator API token (`X-Admin-Token`); set `ALLOW_REGISTER` to `false` in `wrangler.toml` `[vars]` to disable self-registration.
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

Then point the client at the HTTPS origin:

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

The script hashes the password with the same PBKDF2-HMAC-SHA256 (210,000 iterations) settings as the Worker and runs `wrangler d1 execute --remote`. An existing account with that name is promoted to administrator and its password reset.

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
