# Auto Street Hunt

**Auto Street Hunt** (`Auto Street Hunt`) is a manually started, foreground-only one-time task: it opens the dangerous-person map, picks and travels to patrol points, watches the street world for disguised werewolves, wax corpses or banshees using the ring and HUD cues, approaches and reveals a target, and hands the fight to the repository's shared automatic combat input. By default it only hunts and never claims; claiming happens only when explicitly enabled in the settings, within a bounded count and the idle-stamina billing boundary.

> [!WARNING]
> **Resolution verification scope (no profile is enabled yet)**: the repository and the upstream snapshot only contain **cropped templates** in the 1920×1080 reference space (four street HUD glyphs + four combat glyphs, largest side under 100 px) plus coordinates/algorithms. There is **no eligible native full-frame 16:9 game capture**, so **2304×1296 (preferred), 1920×1080 and 1280×720 are all `verified: false` and the task refuses to start without sending any input**. Upstream 1080p crops do not count as locally verified support, and composited or rescaled images are not native samples; 16:10 is always rejected and never stretched. A profile may only be marked `verified` after real full native frames are captured and calibrated; see the gap list under "Resolution and verification status".

## Requirements

- Simplified Chinese game UI and a visible, foreground 16:9 game window; no profile has native full-frame evidence yet, so the task refuses to start (see the table and "Resolution and verification status").
- Default foreground keyboard/mouse input (`Pynput` → `PyDirect`). Keep the game in the foreground, unobstructed, and do not compete for keyboard/mouse while the task runs. Child sessions are not supported.
- Shared repository capabilities: the `ForegroundSession` foreground session and input ownership, the `click_sequence` standard UI click timing (0.03s hover → recheck → 0.08s hold → 0.06s settle), `src.bounty.combat.BountyCombatSession` simplified auto combat, the `src.combat_input` mutual-exclusion coordinator and the `ClaimBudget` reward ledger.
- Task registration (`src/config.py`), i18n catalogues and documentation navigation are merged by the integration step (I1); until then the task does not appear in the task list.

## How it runs

1. **Startup validation.** Settings are parsed and validated; one frame is read only to determine the resolution profile (no input is sent). Unverified profiles or non-16:9 frames are refused.
2. **Optional claim preflight.** Only with "Claim Rewards" enabled does it register this run's claim quota and ledger and read the idle stamina. Pending unverified records or an unreadable/abnormal balance stop the task before any map input.
3. **Home and into the city.** It backs out to the open world (`back` action; unknown pages are only waited on, no keys pressed), then walks the real pages: main menu → city affairs → universal affairs → dangerous-person map, reading the current patrol-point description.
4. **Pick a patrol point.** Selected points are visited in configured order (empty = all 16 points in data order). On the map it drags by the real positional offset, clicks the target patrol icon and reads the right-hand description back to confirm the selected point; a wrong point stops immediately with no further click. A unique "Fast Travel / Go" button is clicked and the task waits for the world page. No drag/click is needed when the current spot already equals the target.
5. **Search.** At a patrol point it watches for targets during the search window: four HUD state glyphs (AIM / LOCK / EXPOSE / MARK), red/gold rings (colour + tip angle), the enemy kind in the side description (werewolf / wax corpse / banshee), the expose prompt and the "tracked" state. A red ring or expose prompt triggers approach: only when "tracked" is readable, the real `marker_walk` strategy (`W` forward, `A/D` strafe, `S` back, with cooldown, timeout and stop guards) closes in along the ring tip direction, then bounded camera-turn chunks go through the shared `src.camera_control.turn_view` wrapper (foreground/occlusion/cursor-bounds/input guards) to bring the target to the screen centre; the task itself never calls native mouse device APIs directly. In LOCK state it only aims without approaching.
6. **Reveal.** When the expose prompt or the gold ring appears it presses the reveal key once (default `F`) through the shared input path and waits for combat; the four real templates map to the four state glyphs.
7. **Combat handoff and settlement wait.** Combat is delegated to the shared `BountyCombatSession` (middle-click lock, hold left click for basic attacks, resolve/dodge prompts through the `src.combat_input` coordinator, mutually exclusive with bound tasks) while stop/focus-loss/user-occupation are checked. After combat it waits to return to the world (closing a settlement page with the shared key at most 3 times with cooldown); timeout or an unconfirmed page stops the task. Each finished fight counts as one hunt.
8. **Optional claim.** Only when the settlement page shows a claim offer, claiming is enabled and quota remains does the billing boundary below apply; when claiming is off it clicks the decline button and returns to the world, never the claim button. Default is hunt-only.
9. **Stop conditions.** Reaching the hunt count, exhausting the claim quota, finishing the selected patrol round, task stop, focus loss or user occupation all release held mouse buttons/keys and record the reason.

## Settings

| Setting (config key) | Default | Meaning |
| --- | --- | --- |
| `Hunts Per Run` | 3 | Maximum targets revealed and fought this run (1–99) |
| `Patrol Points` | empty (all 16) | Multi-select (`Patrol Point 1`…`Patrol Point 16` in map data order for the 16 real patrol points); empty (or none selected) = all 16 points in order |
| `Claim Rewards` | off | Hunt only by default; when off the claim count is always 0, "Claim Limit" is ignored and the claim button is never clicked |
| `Claim Limit` | 0 | Maximum confirmed claims per run (0–99); only effective with "Claim Rewards" enabled, where it must be at least 1 |
| `Search Window (seconds)` | 20 | Time to look for a target after arriving at a patrol point (1–120) |
| `Expose Timeout (seconds)` | 8 | Maximum wait to enter combat after revealing |
| `Combat Timeout (seconds)` | 180 | Maximum seconds for one fight; releasing the mouse and stopping on timeout |
| `Settlement Timeout (seconds)` | 25 | Time to leave the settlement page, read the receipt and return to the world |
| `Street Hunt Poll Interval (seconds)` | 0.25 | Observation interval, minimum 0.05 |

## Claim billing boundary

- **No claiming by default**: with `Claim Rewards` off, `Claim Limit` must be 0 and the claim count is always 0; the flow never clicks the claim button and only clicks "Decline / Skip" to leave the claim page.
- **Only 10 / 20 idle stamina accepted**: the offer's cost must read as the integer 10 or 20 (anything else, unknown or unreadable is not recognised) and the idle stamina read from the top-right of the claim page must cover it; insufficient, abnormal or non-unique offers are refused and the task stops without clicking claim.
- **Record before clicking**: each claim registers a local pending record (`ClaimBudget`), marks it dispatched, then clicks claim; it polls for the stamina deduction and the receipt; only a read deduction (balance drop) plus a receipt confirms the claim and settles the record.
- **Stop when the result is unknown**: no deduction/receipt, a failed state save or a click error stops with "pending record …"; pending unverified records make the next run refuse new claiming until manually checked — no retry, no clearing, no directory workaround.
- **Quota boundary**: the quota is charged when dispatched; once exhausted the task does not start the next patrol and ends with "claim quota used up"; restarts do not refill it (the persistent ledger is authoritative).
- **Never buys stamina**: the task never purchases idle stamina or any refill item.

## Stop, focus loss and user occupation

- On task stop, pause, game focus loss or user taking over the keyboard/mouse (`_input_guard_check` denies), no new click/key/drag is sent and any held mouse buttons and walking keys are released immediately; long presses/walks have timeouts and cooldowns and never repeat forever.
- Every key, click, drag, camera turn and walk passes the same `StreetSession(ForegroundSession)` input ownership check; UI clicks (claim, decline, map pick, drag start) use the standard timing: move → hover 0.03s → recheck → hold 0.08s → settle 0.06s. Camera turning delegates each bounded chunk to the shared `src.camera_control.turn_view` with the same `check_input` guard and a recheck afterwards; lost foreground, an occluded cursor/target or a denying guard is refused by the shared wrapper and stops the task. No test-only private native mouse hook is kept.
- After focus returns, keys held across the focus loss are released; unknown, blank or geometry-abnormal frames never send input.

## Resolution and verification status

| Profile | Status | Notes |
| --- | --- | --- |
| 1920×1080 | **Unverified (refused at start)** | Reference space of the four upstream cropped templates, algorithms and coordinates only; no native 1920×1080 full-frame sample exists, `verified: false`, refused at start — upstream crops are not treated as locally verified |
| 2304×1296 (preferred) | **Unverified (refused at start)** | No native sample; `verified: false`, refused at start; 1920×1080 coordinates are not migrated to pretend support |
| 1280×720 | **Unverified (refused at start)** | No native sample; `verified: false`, refused at start |
| 16:10 and other aspects | Unsupported | Refused before running, never stretched |

**Known verification limits**: offline tests only verify that the real cropped template PNGs load, their matching thresholds, and red/gold ring and tip-angle decisions on **synthetic** 16:9 canvases (crops pasted at their reference positions into 1920×1080 composites, then rescaled to 2304×1296 / 1280×720 and normalised to show no crash). Those composited/rescaled images are **not native full-frame samples and do not enable anything**; `TestStreetHuntNative.py` additionally verifies that every registered profile and 16:10/unknown/blank/missing frames fail closed before any input. The task flow, map drag/pick, claiming and stop/focus-loss/user-occupation paths are covered by scripted fake sessions, and camera turning by the shared `turn_view` off-screen regression (shared mouse moves, focus loss, occlusion, mid-turn guard refusal). This machine has no project MCP real-device access, so **the task has not yet been run in the real game**: real OCR, real walking/camera turning, real combat and claim receipts remain to be verified on device.

**Environment blocker and required samples**: each target profile (preferred 2304×1296, and also 1920×1080 and 1280×720) needs **original 16:9 full-frame screenshots** captured at that exact window client size (day and night, unobstructed window; never cropped, rescaled or stitched): the street world with red/gold rings, the patrol map with its 16 icons and side description, the "Fast Travel / Go" button, the three disguise kinds, the expose prompt, the combat HUD, the claim page and receipt. Only after checking hit stability and completing templates/coordinates may that profile's `verified` be set to true in `assets/street_hunt/calibration.json`; until then the task keeps refusing to start.

## Assets and provenance

- The 8 PNGs under `assets/street_hunt/templates/` (4 street `sp_auto_street_{aim,lock,expose,mark}_1920x1080_*.png` and 4 combat `sp_auto_fight_*.png`) are 1920×1080 real-device calibrated templates, included byte-for-byte from upstream `ef105d9`; upstream and this repository are both AGPL-3.0-or-later, the licence text is in `assets/street_hunt/LICENSE` and provenance/use are in `assets/street_hunt/README.md`.
- The algorithms (`street_ui.py`, `street_vision.py`, `marker_vision.py`, `marker_walk.py`, `fight_icon.py`, `turn_rate.py`, `ocr.py`) are ported from the upstream real 1920×1080 logic and adapted to this repository's shared abstractions (`ForegroundSession`, `click_sequence`, `combat_input`, `FrameGeometry`, `ClaimBudget`); no upstream author/repository comment declarations are retained.

## Known boundaries

- Only project MCP is allowed for real-device verification; this delivery did no real-device/MCP verification (no real frames or permission), all behaviour is backed by offline tests.
- Claim receipts, fight results and settlement/combat recognition depend on Simplified Chinese OCR and 1920×1080 templates; different UI language, quality or HUD scale may fail recognition and stop by "stop when unconfirmed".
- Combat handoff depends on the shared bounty simplified-combat session and auto-battle settings; without in-game simplified combat the task cannot guarantee combat behaviour.
- Walking, camera turns and coordinate reads depend on actual game movement speed and camera sensitivity; offline tests only cover the logic and key whitelist — on-device sampling is needed.

## Registration and integration (merged by I1)

This task does not edit shared files; the integration step adds:

- `src/config.py` `onetime_tasks`: `['src.tasks.AutoStreetHuntTask', 'AutoStreetHuntTask'],  # one-time task: automatic street hunt (foreground input)`
- i18n (`i18n/zh_CN`, `i18n/en_US` `ok.po`/`ok.mo`): task name, description, 9 config keys and help texts, the 16 patrol multi-select option names, config validation errors and log messages.
- Documentation navigation `mkdocs.yml`: `- 自动刷狼人: street-hunt.md` (Chinese), `- Auto Street Hunt: en/street-hunt.md` (English).
- Optional task overview / README introduction handled together by the integration step.
