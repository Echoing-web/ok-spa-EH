# Auto Street Hunt

**Auto Street Hunt** (`Auto Street Hunt`) is a manually started, foreground-only one-time task: it opens the map, travels to patrol points, looks for disguised werewolves, wax corpses or banshees, approaches and reveals a target, and then hands the fight to the repository's existing automatic combat input. By default it only hunts and never claims; only when claiming is explicitly enabled does it claim a fight reward under a count limit and idle-stamina billing boundary.

> [!WARNING]
> **No real resolution has been calibrated yet; the task treats every profile as unverified and refuses to start.** Neither this repository nor the read-only upstream reference contains usable real 16:9 street, patrol, reveal, settlement or claim screenshots, so only the three 16:9 calibration profiles (template slot names and action keys) are registered, no template images are shipped, and none has been verified against real frames. All three profiles (2304×1296, 1920×1080, 1280×720) have `verified: false` in `assets/street_hunt/calibration.json`; starting the task ends with "the calibration of this resolution profile has not been verified with real samples" without sending any input. See "Resolution and verification status" below.

## Requirements

- Simplified Chinese game UI and a visible, foreground 16:9 game window (2304×1296 preferred; 1920×1080 and 1280×720 registered). 16:10 and other non-16:9 frames are rejected rather than stretched.
- Default foreground keyboard/mouse input (`Pynput` → `PyDirect`). Keep the game in the foreground, unobstructed, and do not compete for keyboard/mouse while the task runs.
- Task registration in `src/config.py`, i18n catalogues and documentation navigation are merged by the integration step (I1); until then the task does not appear in the task list.

## How it runs

1. **Confirm the scene.** Each round starts by reading the frame. The map key is pressed only in the positively recognised street world screen; blank, unknown or wrong-aspect frames never cause blind input.
2. **Pick a patrol point and travel.** In the configured patrol order it opens the map, locates and clicks the matching patrol pin, recognises the "Fast Travel / Go" button (and a confirmation button when present), then waits to return to the street world. If the pin or a button cannot be recognised it stops instead of guessing coordinates.
3. **Search.** At a patrol point it watches for the three target kinds (werewolf / wax corpse / banshee). If the search window finds nothing it moves to the next selected patrol point; when a full round over the selected points finds nothing, the task stops.
4. **Approach and reveal.** It clicks the target position and waits for the reveal prompt (default `F`) or a direct combat screen. When the prompt appears it sends the reveal key, at most 3 presses. Combat is handed over only after the battle screen is recognised.
5. **Combat handoff.** It reuses the repository's existing `src.bounty.combat.BountyCombatSession`: one middle-click target lock, hold left click for basic attacks, answer resolve prompts with `Space` and dodge prompts with `Shift` through the shared `src.combat_input` coordinator (mutually exclusive with bound auto-battle/prompt tasks), and release the left button once the combat HUD disappears. No second combat loop and no child sessions.
6. **Settlement.** A recognised settlement/claim screen counts the hunt (+1); the task closes it, returns to the street and continues with the next patrol point. Missing settlement, a settlement that does not return to the street, or a defeat screen stops the task with a reason and no reward is claimed.
7. **Optional claim.** Only with "Claim Rewards" enabled and a recognised claim offer does the claim boundary below apply.
8. **Stop conditions.** Reaching the hunt count, exhausting the claim count, an empty patrol round, or any unconfirmed screen/timeout stops the task with a logged reason.

## Settings

| Setting (config key) | Default | Meaning |
| --- | --- | --- |
| `Hunts Per Run` | 3 | Maximum targets revealed and fought this run (1–99) |
| `Patrol Points` | empty (all 16) | Multi-select; empty (or none selected) visits all 16 patrol points in order |
| `Claim Rewards` | off | Hunt only by default. When off the claim button is never clicked, even on a claim screen |
| `Claim Limit` | 0 | Maximum confirmed claims per run (0–99); only effective with claiming enabled, and then at least 1 |
| `Search Window (seconds)` | 20 | Seconds to watch for a disguised target after arriving at a patrol point |
| `Expose Timeout (seconds)` | 8 | Seconds to wait for the reveal prompt or combat screen after clicking a target |
| `Combat Timeout (seconds)` | 180 | Maximum seconds per fight; the mouse is released and the task stops on timeout |
| `Settlement Timeout (seconds)` | 25 | Seconds to wait for the result/claim screen, the claim receipt and leaving settlement |
| `Street Hunt Poll Interval (seconds)` | 0.25 | Observation interval; minimum 0.05 |

## Claim billing boundary

- **No claiming by default.** With `Claim Rewards` off, the claim count stays 0, claim-screen text is not parsed and the claim button is never clicked.
- **Per-claim ledger record.** Each claim first begins a street-hunt reward record in the local pending ledger, marks it dispatched, and only then clicks the claim button. The claim is counted as confirmed and the record settled only after a claim receipt is recognised.
- **Only 10 or 20 idle-stamina.** The cost read from the claim screen must be the integer 10 or 20 (anything else, unknown or fractional is never claimed), and the readable remaining idle-stamina must cover it. Insufficient, unreadable or out-of-range balance stops without claiming.
- **No stamina purchases.** The task never buys idle-stamina or any refill.
- **Count boundary.** A claim consumes its count when dispatched (before the click); once the limit is used up the task stops with "claim limit reached" before starting another patrol. Restarting does not restore counts.
- **Unknown outcome stops.** If no receipt arrives after clicking, or saving the state/clicking fails, the task stops with "check pending record …"; while an unsettled record exists the next start refuses to begin new claiming until it is checked. If beginning the record fails or no click is sent, the count is not consumed.

## Stop, focus loss and user takeover

- On stop, pause, foreground loss or user takeover no new clicks/keys are sent and any held mouse button is released immediately; every key has bounded retries/cooldowns and never auto-repeats indefinitely.
- Claim clicks, map clicks, reveal keys and the combat lock/left/prompt keys all pass the foreground session's input-ownership checks; the reveal prompt is pressed at most 3 times, and settlement is closed at most 3 times with a 1 s cooldown.
- Claim clicks use the standard UI click timing: move → hover 0.03 s → re-check → hold 0.08 s → settle 0.06 s.

## Resolution and verification status

| Profile | Status | Note |
| --- | --- | --- |
| 2304×1296 (preferred) | **Not verified** | Profile registered, real samples missing, `verified: false`, task refuses to start |
| 1920×1080 | **Not verified** | Same |
| 1280×720 | **Not verified** | Same |
| 16:10 and other non-16:9 | Unsupported | Rejected before any input; never stretched |

The only verification so far is on **synthetic offline images** (16:9 canvases with drawn UI) for recognition, the state machine, billing, release and combat handoff; synthetic frames do not replace real game screenshots. Enabling a profile requires real 16:9 captures at that resolution for: the street world, all 16 patrol pins, the patrol detail panel's "Fast Travel / Go" button, the travel confirmation button, the three disguised target kinds, the reveal prompt, the combat HUD, victory settlement, defeat settlement, the claim offer (button and "cost N / remaining M idle-stamina" text) and the claim receipt — ideally in day and night scenes — followed by updating the assets and the profile's `verified` flag in `calibration.json`. Until then the profile stays unverified and the task does not start.

## Known boundaries

- Only the project MCP may be used for real-device verification; this delivery did not run any real-device/MCP verification (no real frames or permissions available), so behaviour is verified by offline tests only.
- Receipt, victory/defeat and settlement detection depend on Simplified Chinese OCR and template matching; a different UI language or quality preset may fail recognition, in which case the task stops rather than guessing.
- Combat handoff relies on the shared simplified-combat session and in-game simplified combat / offensive assistance settings; without those in-game options the task cannot guarantee combat behaviour.

## Registration and integration (merged by I1)

This task does not edit shared files directly. Integration must add:

- `src/config.py` `onetime_tasks`: `['src.tasks.AutoStreetHuntTask', 'AutoStreetHuntTask'],  # one-time task: automatic street werewolf hunt (foreground input)`
- i18n (`i18n/zh_CN`, `i18n/en_US` `ok.po`/`ok.mo`): task name, description, the 9 config keys and help texts, the 16 patrol-point option labels, config validation messages and log texts.
- `mkdocs.yml` navigation: `- 自动刷狼人: street-hunt.md` (Chinese) and `- Auto Street Hunt: en/street-hunt.md` (English).
- Optional README / task overview entries are handled by the integration step.
