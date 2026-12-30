# Workshop

The **Workshop** sidebar page is a public catalog, local plugin import entry and community client. It has the official workshop service `https://workshop.ok-spa.bond` built in, so the public catalog works on first open; **browsing, searching and installing public works needs no account**, and only submitting, liking, favoriting, subscribing, rating, commenting and reporting require signing in. You can also open `https://workshop.ok-spa.bond/` in a browser to browse the public catalog, sign in with GitHub and confirm desktop pairing.

To use your own compatible service, set the `OK_SPA_WORKSHOP_URL` environment variable to an HTTPS origin or a loopback HTTP origin (`127.0.0.1` / `localhost`); setting it to `off` disables workshop networking completely and keeps only local import. An invalid address shows an explanation and keeps only local import.

The repository ships a small standalone self-hosted service; see [Workshop Service (self-hosted)](workshop-server.md) for deployment and operations, and the [Cloudflare Workers service](workshop-cloudflare.md) for the D1 + R2 option with the same client protocol.

!!! warning "Official service and test coverage"
    The official Cloudflare Workers service is available at `https://workshop.ok-spa.bond` (the default `*.workers.dev` subdomain is unreachable from some networks, so it is not the client default). The [workshop website](https://workshop.ok-spa.bond/) offers a public catalog without installing the app; GitHub sign-in on the website pairs with the desktop app using an 8-character code. The real official service has also been exercised by the page using isolated credentials and a temporary Axis folder; offline coverage for delayed capabilities, pairing and downloads does not establish support for every theme, language, window size or self-hosted service. Trust the service and plugin before installing anything.

## Browsing and installing plugins

- Opening the Workshop page shows the public catalog as a card grid (no sign-in needed): each card shows the cover (a locally generated placeholder when absent), title, author and category, tags, short description, download/like/rating stats and the install/update/download-to-Axis button. The top tabs switch between Browse works, My submissions, My favorites, My subscriptions and Installed; category chips, sorting, search and paging are available. Clicking a card opens the work details dialog with the full description, all versions, comments, likes, favorites, subscriptions, ratings and submission actions. Works can also be found by share code `SP-<number>`. Catalog rows and response bodies have hard limits; redirects, duplicate JSON keys and malformed JSON are rejected. When the service supports `/api/v1/meta`, the page shows its version and capabilities; older services without it are accepted silently.
- Install, update, uninstall and local import are confirmed on the page first (explaining that plugins can run Python code), then staged through the ok-script 3.0.31 public plugin entry points `install_or_stage_plugin` / `stage_plugin_delete`; changes take effect after restart through the framework. The workshop never unpacks or runs downloaded Python itself.
- Before download it checks published status, compatible app version, size limits (8 MiB plugins, archive validation size and SHA-256), archive paths/manifest/entries; failures are reported and existing installations are kept.
- **Local import**: pick a local `.zip` / `.okscript` plugin package, validated through public `prepare_local_plugin` and then installed. Manual imports carry no workshop source record and are **never taken over by workshop auto-update**.
- **Import from GitHub**: enter a public repository, list and choose a `.zip` / `.okscript` asset from its published Releases, confirm the risk, and import it through the ok-script public download/install entry points. The source is recorded as GitHub (repository/tag/asset); it is not managed by this workshop, never participates in workshop auto-update, and never replaces a same-named installed plugin. Only published assets of public repositories are supported; GitHub credentials or tokens are neither needed nor stored. The downloaded package is checked only by the framework's size, archive, manifest and entry checks, and the SHA-256 of the actual downloaded bytes is returned for recording.

## Accounts and token security

- The official service offers **Sign in with GitHub**: clicking it opens the workshop website and shows an 8-character pairing code; sign in with GitHub in the browser, check the matching code and approve, and the desktop polls and completes sign-in automatically (valid for 5 minutes; retry after timeout). Public browsing works signed out; likes, favorites, subscriptions, ratings, comments, reports, author profiles and submissions only show a prompt and send no write request when signed out.
- Self-hosted/local services without GitHub pairing keep the username/password **Sign in / register…** dialog; on the official service the same dialog is available from **⋯ → Sign in with password…** (for administrators or local accounts).
- The login token is scoped to the current workshop service and stored per origin: on Windows it is encrypted with current-user DPAPI under `configs/workshop/<first 20 chars of origin digest>.bin`; other platforms use a 0600 file readable only by the current user. Passwords are never written to disk or logs, and tokens never appear in logs or error messages. Signing out revokes the server session and clears the saved local token; corrupt or expired tokens are treated as signed out and cleaned up safely.
- The server stores only salted PBKDF2-HMAC-SHA256 password hashes and SHA-256 digests of tokens, never plaintext passwords, plaintext tokens or GitHub access tokens. GitHub sign-in records only the numeric GitHub account ID and public login; sessions last 30 days.

## Likes, favorites, subscriptions, ratings, comments and reports

- The details area offers Like, Favorite, Subscribe and Rate (0–5 stars; 0 clears) actions. They require sign-in and refresh the current work's counts after success while preserving list state.
- The comments area can refresh, post comments (up to 500 characters and 12 lines) and delete your own comments; rows show author, time, body and a “mine” marker, and administrators may delete any comment. Comment text is length/control-character/HTML-metacharacter validated on the server and rendered as plain text on the page; rich text and scripts are not accepted.
- Works or comments can be reported with a reason (up to 200 characters); reports enter the administrator queue, where they are dismissed or the reported content is removed. Details can also show the author's public profile (display name, bio, join time and work counts) without exposing passwords, roles or local paths.
- There is no dedicated “my submissions/favorites” view on the page, but the client `search`, `collections`, `my_works` and `report` APIs are complete and covered by tests.
- Network failures or a stopped service keep the existing catalog and show an error/offline state without clearing local state. Listing/detail/comment reads retry transient network failures with a bound; writes and submissions are never retried automatically, avoiding duplicate submissions.

## Submissions and review

- Once signed in, pick a local `.zip` / `.okscript` plugin archive to submit as `plugin/1` or a battle-axis JSON file as `axis/1` (pure data, never executed). The submission dialog offers work ID (optional: plugins can infer the manifest `file_name` and axes get an automatic ID), title, version, minimum app version, category, tags (up to 8), an SPDX license (default `AGPL-3.0-or-later`), description and update notes.
- The client validates inputs and sizes first, then uploads strict JSON/Base64; the server re-validates fully: plugin archives reuse the ok-script public archive checks (size, paths, manifest, entry), axis data reuses local axis model constraints, covers accept only PNG/JPEG/WebP up to 256 KiB, and text fields reject control characters and `<`/`>`.
- Submissions enter review and become public only after an administrator publishes them; rejection requires a reason, and authors can read status and reasons through `GET /api/v1/me` and `GET /api/v1/me/works`. A new version must be strictly higher than all historical versions of that work, and a work with a pending submission cannot receive another; version conflicts or insufficient permissions keep existing state and show an error.
- Install/update downloads still reuse the existing installer and security checks (published status, compatible app version, size limits and SHA-256); submissions and review do not change the install path.

## Auto-update: off by default and requires explicit consent

The install confirmation offers “agree to auto-update this plugin”, **unchecked by default**; auto-update applies only after that consent is recorded persistently. Each catalog refresh updates only plugins that simultaneously come from the same workshop origin and work, are published, are compatible with the current app version, have a strictly higher version than installed, have no pending plugin change, remain managed by this workshop, and carry recorded consent. Matches are downloaded, verified and staged with a restart notice; failures keep the old version and the same failed revision is not retried automatically, though a manual retry is available. Unconsented managed plugins, manual imports, manually replaced plugins and plugins from other sources appear only as manual update candidates.

Uninstall is allowed only for plugins managed by the current workshop with no pending change and also takes effect after restart.

## Battle-axis data works (read-only)

When the service supports the new type, the catalog also lists battle-axis data works (read-only data, `kind=axis, schema=1`; pure data, never executed):

- After download the work is fully verified: status, compatible version, size (up to 256 KiB), SHA-256, strict JSON (top level exactly `kind`/`schema`/`data`) and local Axis model limits — at most 8000 characters, 120 lines and 200 steps, rejecting control characters, invalid axes, over-long names/character names and similar.
- **Read-only preview** shows only the name, four team slots and opening/loop steps. It never executes submitted data, sends game input or hands the work to the plugin installer.
- **Download to Axis** confirms first, then downloads and verifies the work again and saves it as a new local axis: a same-named axis is kept and the new one renamed (for example `Name 2`), the active axis is unchanged, no battle starts, and open Axis pages refresh after saving. In the other direction, **Share to workshop** on the Axis page submits the current axis to the workshop directly (sign in first; public after review).
- Withdrawn, unreviewed, incompatible, unknown-type or checksum-mismatched works cannot be previewed or downloaded. Data works cannot be installed as plugins.

## Known limits

- The official Cloudflare Workers service is deployed behind the custom domain `workshop.ok-spa.bond`; real public protocol compatibility, whether `kind=axis` is enabled there, and third-party authorization are unconfirmed. The old `src/workshop_mock.py` is only a loopback test fixture.
- Auto-update failure branches, account/community/submission key paths and GitHub import have offline coverage; live-network validation does not establish support for every proxy, rate limit or dialog state.
- Real post-restart activation of install/update/uninstall, the default `ok_import` directory branch and immediate in-app loading still need live/project-MCP review; plugin installation through the real GUI was not tested.

## Related pages

- [Workshop Service (self-hosted)](workshop-server.md)
- [Settings and Configuration](configuration.md)
- [Task overview](tasks.md)
- [Axis: manual reminder and automatic input](axis.md)
