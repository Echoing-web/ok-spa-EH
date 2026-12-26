# Workshop

The **Workshop** sidebar page is an optional-service public plugin catalog and a local plugin import entry. It embeds no workshop service address and never contacts third-party sites on its own: the network catalog is enabled only after a compatible service is explicitly configured through the `OK_SPA_WORKSHOP_URL` environment variable (or an `origin` injected into the page). The address must be HTTPS or a loopback HTTP origin (`127.0.0.1` / `localhost`). When it is unset or invalid, the page explains this and keeps only local plugin import.

!!! warning "Offline tests only; not verified in the real app or against a production service"
    The client, installer adapter, page and axis data works have so far been verified only with a loopback mock service, injected transports and Qt offscreen tests. No production workshop has been contacted, and layout, theme, dialogs, post-restart activation and the default `ok_import` path have not been checked in the real ok-spa window through project MCP. Real GitHub API downloads are also untested. Trust the service and plugin before installing anything.

## Browsing and installing plugins

- With a configured service, the page can refresh the public catalog, search, filter by category/order, find works by share code `SP-<number>`, and show details, release notes and all versions. Catalog rows and response bodies have hard limits; redirects, duplicate JSON keys and malformed JSON are rejected.
- Install, update, uninstall and local import are confirmed on the page first (explaining that plugins can run Python code), then staged through the ok-script 3.0.31 public plugin entry points `install_or_stage_plugin` / `stage_plugin_delete`; changes take effect after restart through the framework. The workshop never unpacks or runs downloaded Python itself.
- Before download it checks published status, compatible app version, size limits (8 MiB plugins, archive validation size and SHA-256), archive paths/manifest/entries; failures are reported and existing installations are kept.
- **Local import**: pick a local `.zip` / `.okscript` plugin package, validated through public `prepare_local_plugin` and then installed. Manual imports carry no workshop source record and are **never taken over by workshop auto-update**.
- **Import from GitHub**: enter a public repository, list and choose a `.zip` / `.okscript` asset from its published Releases, confirm the risk, and import it through the ok-script public download/install entry points. The source is recorded as GitHub (repository/tag/asset); it is not managed by this workshop, never participates in workshop auto-update, and never replaces a same-named installed plugin. Only published assets of public repositories are supported; GitHub credentials or tokens are neither needed nor stored. The downloaded package is checked only by the framework's size, archive, manifest and entry checks, and the SHA-256 of the actual downloaded bytes is returned for recording.

## Auto-update: off by default and requires explicit consent

The install confirmation offers “agree to auto-update this plugin”, **unchecked by default**; auto-update applies only after that consent is recorded persistently. Each catalog refresh updates only plugins that simultaneously come from the same workshop origin and work, are published, are compatible with the current app version, have a strictly higher version than installed, have no pending plugin change, remain managed by this workshop, and carry recorded consent. Matches are downloaded, verified and staged with a restart notice; failures keep the old version and the same failed revision is not retried automatically, though a manual retry is available. Unconsented managed plugins, manual imports, manually replaced plugins and plugins from other sources appear only as manual update candidates.

Uninstall is allowed only for plugins managed by the current workshop with no pending change and also takes effect after restart.

## Battle-axis data works (read-only)

When the service supports the new type, the catalog also lists battle-axis data works (read-only data, `kind=axis, schema=1`; pure data, never executed):

- After download the work is fully verified: status, compatible version, size (up to 256 KiB), SHA-256, strict JSON (top level exactly `kind`/`schema`/`data`) and local Axis model limits — at most 8000 characters, 120 lines and 200 steps, rejecting control characters, invalid axes, over-long names/character names and similar.
- **Read-only preview** shows only the name, four team slots and opening/loop steps. It never executes submitted data, sends game input or hands the work to the plugin installer.
- **Save to Axis…** confirms first, then downloads and verifies the work again and saves it as a new local axis: a same-named axis is kept and the new one renamed (for example `Name 2`), the active axis is unchanged, no battle starts, and open Axis pages refresh after saving.
- Withdrawn, unreviewed, incompatible, unknown-type or checksum-mismatched works cannot be previewed or saved. Data works cannot be installed as plugins.

## What is not provided

No built-in service address, credentials or tokens; no account login/pairing, likes, subscriptions, comments, ratings, uploads or production writes, and no access to the production Worker or other third-party production sites. Unknown work types that an older client does not support show “暂不支持该作品类型” and are neither downloaded nor installed.

## Known limits

- Compatibility with the real production service, whether `kind=axis` is enabled there, and third-party authorization are unconfirmed; local `src/workshop_mock.py` is only a loopback demo/test fixture.
- Auto-update failure branches, offscreen UI and GitHub import are covered only with mock transports/fake sessions; real networks, rate limits, TLS, proxies and real dialogs are unverified.
- Real post-restart activation of install/update/uninstall, the default `ok_import` directory branch and immediate in-app loading still need live/project-MCP review.

## Related pages

- [Settings and Configuration](configuration.md)
- [Task overview](tasks.md)
- [Axis: manual reminder and automatic input](axis.md)
