# Quest Follow and Prologue Assist (experimental)

This page covers two experimental background trigger tasks that are off by default: **Auto Follow Tracked Quest** (`Auto Follow Tracked Quest`) and **Auto Prologue Assist** (`Auto Prologue Assist`). They act only while the game is in the foreground, the input guard allows it, and the task is not stopped or paused. They never create or reset accounts, never buy, spend stamina/items, draw, delete or abandon anything, and never choose story branches automatically.

> [!WARNING]
> **Not calibrated on live screenshots yet**: the tracked-objective marker first tries the optional `assets/quest/objective_marker.png`; the repository currently has no calibrated template for it, so it falls back to a warm-colour blob detector. Tutorial pages and interaction/grapple prompts use conservative OCR text rules that have not been calibrated on real layouts; the full English flow is uncalibrated. Trial these tasks only where you can stop them at any time; unconfirmed pages stop and wait for manual handling.

## Auto Follow Tracked Quest {#auto-follow-quest}

When enabled on the Tasks page, the task checks the screen about every 0.15 seconds and follows the tracked objective:

- **Read the objective**: it reads the objective title, text and distance from the upper-left tracked objective area. The text and distance must match on two consecutive observations before any action is allowed. Risk wording (payment, purchase, consumption, gacha, delete, abandon, account/agreement screens, manual confirmation, branch choices), completed objectives, combat objectives and unsupported objectives latch a stop without sending input until the task is turned off and on again.
- **Approach**: it locates the objective marker, turns toward it relative to screen centre when needed, and walks in short configured guarded steps once roughly aligned. It waits without blind movement when no reliable marker or distance is read. Repeated lack of distance progress or failure to align stops it.
- **Interact on arrival**: within `Interaction Distance (m)`, it presses the interact key (default `F`, following key bindings) only when a safe prompt matching the current objective is stably recognized at close range; a conservative arrival fallback presses interact for a talk objective when no prompt is shown. Mismatched or risky prompts wait, stop or latch a stop; repeated unconfirmed prompts stop.
- **Story and choices**: it reuses the existing **Auto Advance Story** task as an internal delegate configured with `Option Handling = Pause on Options`, so it never clicks story choices. If the global Auto Advance Story task is already enabled, this task yields story handling and does not create a second delegate. Story choice/branch menus stop it for manual selection.
- **Skip Story**: off by default (advance dialogue only). When explicitly enabled, the existing Auto Advance Story logic clicks Skip and its confirmation under its own risky-wording protection.
- **Stop and release**: focus loss, a denying input guard (paused or stopped task, or input state that cannot be confirmed), another task or combat session owning input (`combat_input.can_drive` is false), frame/OCR errors, repeated lack of progress, or a risky/branch/completed page stop further input and latch a stop. When the user is operating keyboard or mouse input, the task only pauses synthetic input and waits for release, then continues. Walking uses short key chunks, each guard-checked and released; no held key is kept across polls.

Settings:

| Setting | Default | Meaning |
| --- | --- | --- |
| `Walk to Objective` | on | Move toward the tracked marker when objective text and distance are readable |
| `Interact on Arrival` | on | Press interact for a matching prompt or a talk target fallback |
| `Skip Story` | off | Reuse story Skip buttons and confirmations through the existing story logic |
| `Interaction Distance (m)` | 4 | Maximum objective distance in metres for accepting a prompt (1–50) |
| `Action Cooldown (s)` | 0.4 | Minimum seconds between follow actions (0–10) |
| `Walk Step (s)` | 0.45 | Seconds the walk key is held per forward step (0.1–2) |

## Auto Prologue Assist {#auto-prologue-assist}

Starting from a tracked main/story quest, the task checks story, tutorials, combat and prompts about every 0.2 seconds:

- **Story handling** (`Story Handling`): `Off` by default (no story input); `Advance Dialogue` reuses the existing Auto Advance Story logic to advance dialogue only; `Skip Story` reuses its Skip buttons and confirmations. The internal delegate always uses `Pause on Options`; story branch choices stop the task for manual selection. It yields when the global Auto Advance Story task is enabled. After a story action it waits briefly for the screen to settle.
- **Tutorial pages** (`Turn Tutorial Pages`, on by default): it turns a page only when OCR sees both tutorial/guide context and a Next/Finish/Continue/Start/Done button of one kind in a safe lower-centre or right-side position. Ambiguous multiple buttons or risky wording (account, agreement, payment, gacha, delete and similar) stop it. Clicks use the shared standard UI timing (hover 0.03s → recheck guard and stop state → hold 0.08s → settle 0.06s), require two stable observations, retry the same page at most 3 times and stop if it still has not changed.
- **Combat** (`Combat Assist`, on by default): it reuses the existing **Auto Battle** task as an internal delegate for simplified combat while no global Auto Battle task is enabled. If global Auto Battle is enabled, it creates no internal delegate and yields while the combat HUD is present. Turn this off to keep combat fully manual.
- **Interaction and grapple prompts** (`Interact Prompts` on by default, `Auto Grapple` off by default): only when the open-world exploration HUD is confirmed, no combat HUD is shown, and no other prompt response is active, it presses the interact key (default `F`) after recognizing a unique keycap and a safe label. Interact prompts must match a known whitelist; grapple/hook/swing prompts are ignored unless `Auto Grapple` is explicitly enabled. A hint must be stable for two observations, is attempted at most 3 times, and stops when unconfirmed; risky wording or account/agreement/payment pages latch a stop.
- **Conservative stops**: unknown or unconfirmed pages, focus loss, a denying guard, task stop/pause, combat input exclusion and OCR errors stop the current input and latch a stop for focus/guard/risk causes; user keyboard/mouse occupation alone is not a denial and waits for release before continuing. Confirm the game screen first, then turn the task off and on again to resume.

Settings:

| Setting | Default | Meaning |
| --- | --- | --- |
| `Story Handling` | `Off` | `Off` / `Advance Dialogue` / `Skip Story` |
| `Turn Tutorial Pages` | on | Turn tutorials by recognized Next/Finish buttons |
| `Interact Prompts` | on | Press interact for recognized open-world prompts |
| `Auto Grapple` | off | Also answer grapple prompts (uncalibrated; off by default) |
| `Combat Assist` | on | Reuse Auto Battle's simplified-combat logic |
| `Action Cooldown (s)` | 0.8 | Minimum seconds between actions (0–10) |

## Relationship to existing tasks

- Both are background trigger tasks with `_enabled = false` by default and are switched on from the Tasks page like other trigger tasks.
- **No duplicate implementations**: story advance/skip reuses `AutoSkipStoryTask`, combat reuses `AutoBattleTask`, camera turning reuses shared `src.camera_control.turn_view`, UI clicks reuse `src.click_timing.click_task_relative`, and input ownership/stop protection reuses `combat_input`, `InputGuard` and `ForegroundGuard`.
- When the global Auto Advance Story or Auto Battle task is also enabled, that task owns the capability and these tasks yield so two input owners never compete.
- Only existing foreground keyboard/mouse, ChildSession and other supported input routes are used; the `PostMessage` background backend cannot bypass the guards. The Simplified Chinese UI and a 16:9 foreground screen are required; English objective/prompt parsing has basic rules only and is uncalibrated end to end.

## Unverified areas and known limits

- There is no live-game template for the objective marker; the warm-colour fallback can miss or mis-detect. Real 16:9 captures are required to calibrate `assets/quest/objective_marker.png` and the objective text/distance OCR regions.
- Tutorial button layout, prompt keycap and text regions are conservative defaults; they have not been verified on real tutorial, combat and exploration screens.
- Following uses simple turning and short forward steps; it does not handle terrain, obstacles, pathfinding, mounts, fast travel or combat, and stops after bounded lack of progress.
- All behaviour currently has offline unit tests only (synthetic frames, fake input and simulated OCR); it has not completed a real-game end-to-end verification.
