# Accounts and server settings (optional)

Account rotation is an **opt-in** feature and is off by default. Using the game's own saved-login list, it switches to the next account, verifies the UID after entering the open world, then loads that account's own task profile into the task configuration; each account's plan progress and plan resource ledger are stored separately. The same page also stores the game server channel, server timezone, daily reset time and timed rotation schedule.

It **never stores a password and never types a password or a verification code**, does not bypass the game's login flow, contacts no online service, and never records a full phone number, a full UID or the raw OCR text of the login screen.

!!! warning "Confirm this is acceptable for you first"
    Multi-account automation may conflict with the game's terms of service or its risk controls. Make sure it is acceptable for your account before enabling it; if you are unsure, leave it off.

## Server channel and account information

The **Server and reset** card on the **Accounts** sidebar page is saved under the top-level `server` key of `configs/accounts.json`:

| Setting | Meaning |
| --- | --- |
| Game channel | `auto` (detect), `official_cn`, `bilibili_cn`, or `global`; the page shows localized choices |
| Server name | Optional server label up to 40 characters, such as `B-01` |
| Bound UID | Optional masked UID (`12***89` style); a full UID typed here is masked before saving |
| Server timezone | Empty follows the PC timezone, or an offset such as `UTC+08:00` / `UTC-05:30` (UTC-12:00 through UTC+14:00) |
| Daily reset | `HH:MM`, default `04:00`; Task Profiles judge its run weekday by the game day (local wall time minus the daily reset time) |
| Weekly reset day | Monday–Sunday, default Monday, stored as 1–7 for game-week start calculations |

When launching the game, the configured channel filters and pre-checks the official launcher:

- `auto` applies no channel filter and keeps the previous behavior.
- Explicit `official_cn` still accepts a legacy CN install without SDK markers; `bilibili_cn` and `global` require positive evidence (launcher file name, install-folder name, or a bundled `PCGameSDK.dll` / `GlobalSDK.dll` / `SilverPalaceSDK.dll` marker).
- An installation with evidence for several channels, with evidence for a different channel, or without evidence for Bilibili CN/Global is rejected with a reason before launch, so the wrong client is never started.
- If a launcher for another channel is already running, launch is refused and asks you to close it first.
- On Bilibili CN, Global, or when a bound UID is set, the **Auto Login** task and launch-time automatic login click **pause** with a one-time notice and wait for manual login; these channels never auto-click the saved-login login button or rotate phone numbers.

!!! note "Offline verification limit"
    Channel detection uses launcher names, path tokens and SDK marker DLLs with temporary folders and test doubles; real Bilibili CN/Global install layouts and login screens have not been calibrated on a live client. When evidence is uncertain, ok-spa refuses to launch or pauses automatic login instead of guessing.

## How an account is recognised

The sidebar account table has six columns: label, phone first-3/last-4, masked UID, profile, channel and server. Each entry stores:

| Field | Meaning | Stored as |
| --- | --- | --- |
| First 3 phone digits | How the phone number starts in the saved-login list | 3 digits |
| Last 4 phone digits | How the phone number ends in the saved-login list | 4 digits |
| UID | Only readable in the open world | Masked only, e.g. `12***89` |
| Label | The name you give the account in the sidebar | Up to 32 characters |
| Profile | `Selected Profile` written into the task config after a switch | `A` or `B` |
| Channel | Channel this account belongs to, default auto | `auto` / `official_cn` / `bilibili_cn` / `global` |
| Server | Optional server label | Up to 40 characters |

The first three and last four digits tell accounts apart inside one phone-number column while being far from the whole number. The UID is read only after the switch, to confirm the game landed on the intended account. Per-entry channel/server settings are checked together with the global **Server and reset** settings: under global `auto`, entries explicitly marked Bilibili CN or Global are never rotated to; under an explicit global channel, a mismatching explicit entry channel or server name stops the rotation.

## Profile binding and per-account data isolation

**Task Profiles** supports two profiles, A and B. When a task config already declares `Selected Profile`, a successful switch writes that account's profile and reads it back immediately; if the task config refuses the write (the value did not stick), the rotation stops instead of keeping the previous account's profile. Only the profile selection is bound today: training-goal mode, goal lists and material inventory snapshots are **not** written, and keys the task config does not declare are never invented.

A successful switch also writes two runtime state files:

- `configs/account_data/active.json`: the active account's isolation key (first 16 hex digits of a SHA-256 over the masked phone pair and masked UID — no full number or full UID), label, profile, channel and server.
- `configs/account_data/rotation_state.json`: the last rotated account's isolation key, last trigger timestamp, schedule arming time and last result.

Task Profiles plan progress (`profile-A.json`, etc.) and plan resource ledgers then go under `configs/account_data/<key>/profiles/`, so accounts never share progress or pending resource records. Until an active-account marker exists (for example an existing single-account user), the previous shared directory is used and old progress remains readable. A corrupt or invalid `active.json` makes the profile task refuse to start and ask you to re-select the account; it never guesses a directory. The pending-charge ledger stays global and fail-closed: any unreconciled charge blocks rotation at the first step.

## Timed rotation

The **Timed rotation** card on the Accounts page offers three modes:

- **Off**: manual behavior; while account rotation is enabled and no rotation is completed or halted, it runs one rotation in order.
- **Interval**: run every N minutes, 1–10080, default 240.
- **Daily time**: run once per day at a wall-clock time in the server timezone (default `04:30`), optionally limited to selected weekdays (1–7 for Monday–Sunday; empty means every day).

First enabling a timed schedule only records the baseline (arms it) and does not rotate immediately; it fires only when the interval or daily slot becomes due. The Auto Login task checks due time on its existing one-second polling cadence — there is no extra timer thread. Missed slots are never replayed or burst after restart; the anchor simply moves to the current trigger. After a timed rotation succeeds, the next target starts **after the last rotated account** and wraps around in the sidebar order. A halted rotation is not retried automatically; handle the login screen manually and restart the app.

Rotation rides on the **Auto Login** trigger task. The login screen is a static picture polled once per second, so a switch advances one step per frame: one frame recognises the list and clicks the account, the next recognises the confirmation dialog and clicks confirm, and the following one reads the world UID to finish the check. While the rotation runs, that task **no longer gates on the login title**: after a successful switch the screen is the open world, which has no login template, so gating on it would make the UID check unreachable. Only when no rotation owns the frame does the original login click resume. A stop is reported once and afterwards **no further input is sent**, including no `CLICK TO START` click.

Editing `configs/accounts.json` (entries, order, enable flag, server settings or schedule) needs no restart: the task checks the file's modification time every frame and reloads when it changed.

## Every step of a switch

1. Before reading the login list, check the server policy, channel/server match, enable flag and pending-charge ledger; stop if any check fails.
2. Observe the saved-login list and find the entry matching the stored first-3/last-4 pair; stop when it is absent.
3. Click that entry, then click confirm only when the confirmation dialog names the same account.
4. In the open world, read the UID and compare it with the masked value stored on the entry.
5. Only after they match does the switch count as done, and only then is the account's profile written into the task config and active-account/rotation progress recorded; a failed write stops again.

Anything unexpected **stops the rotation immediately** and that frame sends no input at all: a captcha or agreement screen, a screen that cannot be identified, an empty login list, a confirmation dialog this run did not trigger, several rows showing the same phone mask, more than one confirm button, a UID that cannot be read or does not match, or more than 24 accumulated steps. Once stopped, that frame never falls through to clicking "CLICK TO START" until you deal with it and restart the app.

## Interaction with the pending charge ledger

Rotation **cannot bypass** the pending charge records: while any charge is still unreconciled the rotation stops at the first step and asks you to reconcile it from the task settings first. A corrupt or unreadable ledger stops it just as firmly — the feature never switches accounts on top of an unclear record. The pending-charge ledger remains global rather than per-account so one account's pending charge cannot be ignored by another.

## The sidebar "Accounts" page

- Rotation only runs while **Enable account rotation** is checked; with no entries the page asks you to add one first.
- **Add** asks for the label, first three digits, last four digits, UID, channel and server; **Edit** changes that account's profile, channel and server; **Remove** takes it out of the list.
- **Move up** and **Move down** change the rotation order, and **Save** writes `configs/accounts.json`.
- The page also loads and saves the server/reset settings and timed-rotation schedule; invalid times, timezones, weekdays or channels are reported on save and never written.
- A corrupt file is backed up as `accounts.corrupt-<time>.json` and the page reports that no account is in use, so an empty list never overwrites it. An invalid server or schedule section invalidates the whole file with a notice instead of guessing.

## Limitations

- This feature is **experimental**: recognition matches text formats (the phone mask, the confirm button label, the bottom-left UID). Offline tests cover every branch, but real font weight, scaling and interface versions can still make a read fail — a failure only stops the rotation, it never clicks the wrong account.
- Bilibili CN/Global launcher channel checks, login pause, server timezone/reset calculations and timed rotation have offline tests only; they have not been verified on a live client or login screen.
- Only accounts already saved inside the game are supported; an account that needs a verification code cannot be switched by this feature.
- Profile binding supports A/B only and writes only an **existing** `Selected Profile` key in the task config; if a task has no such key, the stored profile is kept without inventing a setting.
- The `enabled` flag only accepts a boolean or an explicit `true`/`false` spelling; any other string is treated as off. A non-list `entries` value, an invalid server section or an invalid schedule section invalidates the whole file and the page reports it instead of raising.
