# Axis (manual reminder / automatic driving)

An **axis** is a prepared sequence of key presses. A single trigger task, **Axis** (`AxisTask`, off by default), picks between two modes in its **Mode** setting: **Reminder** (提醒打轴, default) advances only from the keys you press, without reading frames, the combat HUD, the team wheel or skill icons, and **never sends any input**; **Auto** (自动打轴) sends the selected axis' keys only after the team and skill state can be confirmed, and releases every held control on any unsafe or unknown condition. Only the selected mode runs at a time.

## Scope and limits

- Reminder mode shows the strip only while the game window is in the foreground; losing the foreground or pausing hides it and clears the current progress at once, and returning starts again from the Opening section without treating keys already held as new presses. If key state cannot be read for more than about 2 seconds, the strip also hides and clears its progress, then restarts from Opening when readings return. It needs neither the simplified-combat HUD nor combat detection, and an unknown frame, leaving combat, an unreadable team or an ultimate animation never clears its progress; while enabled with the game in the foreground it also stays visible outside combat, and after a fight it keeps its current progress so the next fight continues from the current Loop step. Auto mode still requires confirmed simplified-combat HUD, team and skill state, as described below.
- Auto mode uses the four bundled character wheel avatar templates (侦探, 汀思黎, 馨西亚二世 and 法索) and the lit combat-wheel badge are bundled (bundled assets, see `src/axis/wheel/README.md` for licensing); other characters are filled in by the 21-character portrait features in `assets/axis/silver_heads.npz` (common aliases supported, thresholds and calibration in `src/axis/roster.py`), and slots neither path recognizes stay unknown instead of being guessed. Switch tiles display the character's bundled avatar (`assets/axis/avatars/`), falling back to the first character of the typed name when unknown or missing. Manual advice only follows your own presses and does not read skill/ultimate brightness or the "attack until the disc is full" gauge; 「Skip if dark」 relies on your own judgement and `普攻到充满` advances on its configured timer in manual mode. Automatic mode (below) reads those icons and the gauge separately.
- In auto mode, on entering combat the task checks both the lit wheel badge (hidden, absent or switching wheels stop the reminder) and the four avatar slots, normalized from 16:9 resolutions between 1280×720 and 3840×2160: wheel-template avatars need a score ≥0.85 with a ≥0.08 margin (badge lit ≥0.75, gone <0.60), and slots without a template match fall back to the portrait features (thresholds in `src/axis/roster.py`). Every filled axis slot must read as the same character; a readable but different character stops guidance at once and names the slot, the axis name and what was seen. When the wheel or avatars are temporarily unreadable (for example hidden or covered by an ultimate animation or an unreadable frame), the current steps and progress are kept for up to 6 seconds (`TEAM_LOST_AFTER` in `src/axis/reminder.py`); confirming the lineup again resumes from the same step, and only after that timeout does the axis hide with the reason. Confirmed non-combat (combat HUD gone) also hides the axis. Blank/undeclared axis slots are ignored (see `src/axis/team_wheel.py`). Reminder mode does not run this wheel/avatar recognition.

## The Axis page

The page lives on the left side of the main window (registered and added to navigation by I1).

| Area | Purpose |
| --- | --- |
| Top bar | Pick a saved axis; Open, New, Duplicate, Import from clipboard, Export to clipboard, Share to workshop, Delete; when no axis exists, Use sample creates an editable Cinderella sample |
| Name | Renaming saves at once; a duplicate name gets a numeric suffix (e.g. 「周本 2」) and never overwrites the existing axis |
| Team | Up to four slots in field order with character-catalog completion; leave a slot blank to keep it as an empty placeholder (you cannot skip a middle slot); recognized characters show avatars below the fields; Suggest reference axis fills an opening/loop from common role patterns |
| Step editor | Opening (played once) and Loop (repeated); add an action with slot/duration/optional/joined, then move up/down, toggle joined or skip-if-dark, or remove; switch steps show the character avatar in the list |
| Status and tips | Shows 「还不能用：…」 or 「已保存，这套轴可以用。」 and tips derived from the current axis |

- **Sample and reference-axis presets.** When empty, Use sample saves the built-in Cinderella sample as a new axis (name collisions get a suffix and never overwrite). In the editor, Suggest reference axis builds opening and loop steps from each team member's common pattern and saves them to the current axis after asking before replacing existing steps; script axes disable this replacement. Treat the reference axis as a starting point and adjust it for positions, investment and game version.

- One axis is remembered as the active one. Opening, creating, importing or renaming selects it. A running reminder keeps the axis loaded at its start; disable then re-enable the task, or restart it, to use the latest selection. After the strip resets because of lost foreground, a pause or unreadable keys, it also reloads the axis selected at that time.
- Export requires an axis that already passes validation. Incomplete drafts cannot be exported.
- **Share to workshop** submits the current validated axis to the Workshop as battle-axis data: it switches to the Workshop page and opens a prefilled submission dialog (signing in first when needed). Submissions enter review; once published, other users can download the axis straight into Axis.
- Imports with invalid text, oversized text, control characters or a team mismatch are rejected; the current axis, selection and all other files stay as they were.
- Deletion asks for confirmation first; afterwards the page falls back to another saved axis or the empty state.
- New, Duplicate and Import all avoid name collisions with a suffix instead of overwriting.

## Storage and text format

Axes are UTF-8 text files at `configs/axes/<name>.axis`, written atomically; the active name is kept in `正在使用.txt` in the same folder. These are local runtime data and are not committed.

```text
名称: 灰姑娘队（示例）
队伍: 灰姑娘, 汀思黎, 馨西亚二世, 库拉蒂
[启动]
库拉蒂 绝技?, 技能
+馨西亚二世 绝技?, 技能
[循环]
灰姑娘 技能?, 普攻 2.5秒, 绝技?
库拉蒂 绝技?, 技能?
```

- `名称:` holds a name of up to 30 characters without leading/trailing spaces. `队伍:` accepts comma/、/slash separators, up to 4 names of up to 20 characters each.
- `[启动]` (opening; aliases 「开场」「起手」) and `[循环]` (loop). Each line starts with the character on field, followed by the actions to perform; `#` starts a comment.
- Actions: 技能, 长按技能, 绝技, 点按普攻, 普攻, 长按普攻, 普攻到充满, 闪避, 等待. 「点按普攻」 taps left mouse once without holding for a duration (aliases `单击普攻`, `单击左键`, `轻点普攻`); other aliases include `e`, `q`, `a`, `重击`, `充满`, `等`. A number plus `秒` or `s` sets duration; `?` means skip-if-dark (only for lit skills/ultimates); a leading/inline `+` joins a step to the previous one without waiting for it to finish.
- Lines over 1000 characters, text over 65536 characters, more than 500 lines, unknown actions/sections, a character not in the team, a switch slot beyond the team, out-of-range durations, or a loop with nothing executable are rejected with a Chinese explanation naming the line or section.

## How the manual strip follows you

Switch steps expect `1`–`4`; 技能/长按技能 expect `E`; 绝技 expects `Q`; 点按普攻 expects one left-mouse click, while 普攻/长按普攻/普攻到充满 expect left mouse held down; 闪避 expects `Shift`. Switch tiles show the character's avatar (or the first character of the name when unknown or missing) together with the slot colour and number badge; other tiles show the key icon or mouse glyph. The strip advances on the keys you actually press:

- Correct press: the arrow moves on. Timed steps complete when held for their duration; releasing a hold after about 60% of the required time also counts. A background `KeyMonitor` samples key state read-only every 5 ms and keeps press events, so `AxisTask` receives quick taps that happened between ticks and a normal key press is not missed; the strip does not wait for frame or team recognition.
- Wrong skill/switch: the current tile turns red and shakes with 「按错了，该…」 while the arrow stays put; the note fades after 1.8 seconds. Dodge and attack-class actions are always allowed and never count as wrong.
- Pressing a later step early (switching to someone or using the next skill): the arrow catches up to where you are and reports 「漏了 N 步」 or the specific missed step, crossing out the skipped tiles.
- Pressing before it is ready (or a skip-if-dark action that is still dark): explains 「技能还没好」 or asks you to wait; nothing advances.
- Unreadable keys: steps are replaced by 「读不到按键状态，先别照着按」. After it becomes readable again, keys that were already held are not treated as fresh presses. Reminder mode does not read frames or the team, so recognition failures, ultimate cut-scenes or an unclear combat screen never interrupt it.
- Missing, corrupt or invalid axis: the strip hides and explains whether it could not be found, read or which validation failed; it never shows steps from a broken axis.
- The strip is click-through and never takes focus, and is shown only while the game window is in the foreground at a supported 16:9 size; geometry and painting live in `src/axis/overlay.py`.

## Automatic driving (N2b)

**Axis** (`AxisTask`) is a trigger task that is off by default; when its **Mode** setting is **Auto** (自动打轴) it drives the selected axis (reusing the `AxisAutoTask` engine; the experimental `AxisLoopTask` is also built on it). It requires confirmed simplified-combat HUD evidence, and turns `src/axis/play.py` decisions into input: attacks/charge hold the left mouse button, hold-skill holds `E`, and switches/skills/ultimates/dodge tap through the task's public `send_key`. 点按普攻 taps the left mouse button once in both simplified and classic modes, waits briefly, then moves on. For 1.5 seconds after its own ultimate press, auto mode ignores a misread or hidden wheel during the cut-scene; a sustained wrong-slot reading after that still catches up to the step where that character enters. Every press and release uses the task's public input helpers and the shared `held_inputs` ledger. Any failed guard, unreadable frame/state, judgement error or unconfirmed release releases held controls first and stops; it never keeps driving blind.

- Enabling it disables conflicting automatic combat (Auto Battle already includes Auto Resolve/Auto Dodge locally). While another task exclusively owns training/daily combat input (`combat_input.can_drive`), Axis Auto does not compete and stops.
- Pause, stop, losing the foreground, keyboard/mouse activity by the user, focus loss or an exception in a guard check releases held controls; `executor_paused` and the held-inputs release event also clear the session. On foreground loss it releases before touching the frame source, so a stalled capture cannot keep a button held.
- The production default path reads the current combat frame directly. `src/axis/combat_vision.py` reuses the `team_wheel` roster reader and combines the bundled calibrated templates with the `any_skill` / `any_ultimate` pixel readers for the `E` skill, `Q` ultimate, attack/disc and combat icons. Six original-byte PNGs live in `assets/axis/` (`sp_auto_combat_e_lit_1920x1080_1784_845.png`, `sp_auto_combat_q_lit_1920x1080_1665_935.png`, `sp_auto_combat_q_key_1920x1080_1649_969.png`, `sp_auto_combat_q_alt_1920x1080_1673_940.png`, `sp_auto_fight_icon_1920x1080_38_258.png`, `sp_auto_fight_simple_1920x1080_1814_497.png`); SHA-256 and licensing are in `assets/axis/README.md`. Thresholds and positions (such as `(x+38, y+258)`) use the 1920×1080 baseline scaled proportionally for 16:9 frames from 1280×720 through 3840×2160; no unmeasured coordinates or thresholds were invented.
- Operability is confirmed conservatively: when the HUD is absent, `E` or `Q` is neither clearly lit nor clearly dark (for example a colored/unknown icon), attack/disc icons cannot be confirmed, or the frame cannot be read, `_read_seen` returns `None` with a 「看不清…」 reason, and the task releases held controls and stops before pressing. An unknown brightness is never treated as castable or uncastable. Multi-member teams must pass the strict wheel roster check above (unreadable or mismatched stops); a solo team does not require the wheel (hidden is accepted) but still requires readable `E`/`Q`/attack/disc state. `Play` keeps its normal/optional/joined/loop decisions, skipping optional skills after sustained dark plus recovery and skipping an unlit required skill after a bounded wait with a note.
- No new scheduling or input framework: it remains `GameTriggerTask` + `FreshFrameMixin` (only acts after confirmed combat HUD), and reuses `ForegroundGuard` / `InputGuard`, `combat_input` and `held_inputs` forced release. It does not read/write game memory or touch low-level devices.

## Script axes (axis DSL)

Besides the step editor, an axis can be written as a script in the Script box on the Axis page, validated, saved and exported. The sections are `[脚本]` or `[启动脚本]`; old `.axis` files still load and run unchanged. Scripts are compiled by a safe allowlist parser into data structures; no Python is executed:

- Actions: `E`/`Q`/`holdE`/`attack`/`wait` (with seconds), `switch(n)`, and classic/movement commands `keydown`/`keyup`/`mousedown`/`mouseup`/`l_click`/`r_click`/`l_hold`/`r_hold`/`jump`/`walk`/`arc`; an action may carry `?` (skip if dark) or `+` (join). Unknown actions or keys are rejected at validation time, and at runtime unknown state stops conservatively.
- Conditions and loops: `if_`/`until` can test `full`, `empty` and resource slots `slot('ammo'|'charge'|'gauge'|'lance')`; `spend` watches for a bounded drop in a resource. `until` has count/time caps, `spend` never waits forever, switching has a minimum interval and a 4-second give-up, and skill icons that stay unlit for about 3 seconds are skipped. `opening_script` runs once and then the loop repeats from its start.
- Scripts are limited in length, step count, nesting depth and command allowlist; script axes and plain steps cannot be mixed. Resource meters are read on frames normalized to 1280×720 using calibrated coordinates and thresholds (reactor, 1501/1502 gauges, 1001 ammo/charge, 1509 lance); unreadable meters or occluded/flat reactor discs return unknown and stop conservatively.
- **Classic mode**: when the simplified-combat HUD is absent, the task tries to identify the classic combat layout from the combat icon; in classic mode axis attacks become left-mouse taps. If neither layout can be confirmed the task stops and releases held inputs instead of pressing blind.
- **Yielding to the player**: when user keyboard/mouse use is detected, all held keys are released immediately and the task yields for about 1 second without reading frames or sending input, showing 「玩家接管中，已让开并松开按键」; after yielding it rechecks state before continuing.

## Axis Loop task (off by default)

`AxisLoopTask` is an experimental trigger task that is off by default. After confirming the current four-member party and combat HUD, it loops a script axis built from a built-in team or character profile:

- Built-in teams: **Cinderella Team** (灰姑娘, 考狄莱, 馨西亚二世, 库拉蒂; positions adjustable), **Detective Team** (侦探, 汀思黎, 考狄莱, 馨西亚二世; fixed order) and **Detective Four-Role Rotation** (侦探, 汀思黎, 梭闪, 菲斯; fixed order). Before starting, the whole party is confirmed on two consecutive frames using the wheel avatars and fused features; an unreadable slot, mismatched party or unclear state stops and resets confirmation. The roster, avatars and skill icon templates cover 21 characters and 23 skin aliases, including 「厄什栗」 (SHA-256 in `assets/axis/README.md`); unknown characters stay unknown and are never guessed.
- Character profiles: `configs/axis_profiles.json` stores resolve/dodge rules keyed by `角色` or `角色 · 皮肤` (allow/deny/resolve-only etc.) and local portrait templates (similarity ≥0.90 with a ≥0.06 lead over the runner-up; ambiguous templates do not match). Templates take priority over character/skin rules; rules only constrain resolve and dodge and never change the party. A corrupt file is logged as a problem and ignored. Resolve/dodge switches, prompt cooldown and skill-icon recognition are task settings; resolve takes priority over dodge with an about 0.8-second cooldown.
- On each frame, when the generic skill reader cannot decide, the task uses the character E/Q icon templates (`rid+'2'`/`rid+'3'`, with a gold-ring fallback and bright-pixel threshold) to decide whether the skill is lit; if still unclear it stops conservatively. No input is sent before the four-member party is confirmed; pause, stop, focus loss or any failed guard releases every held control first.

## Integration still owned by I1

Done:

- registered the single `['src.axis.task', 'AxisTask']` in `src/config.py` `trigger_tasks` (off by default; **Mode** selects 提醒打轴 read-only reminder or 自动打轴 automatic driving that stops when state cannot be confirmed); `src.axis.auto.AxisAutoTask` is no longer registered separately and only serves as the Auto engine and base for the experimental `AxisLoopTask`;
- added `src.axis.page.AxisPage` to the left side of the main window;
- `src.axis.overlay.install()` is called once on the Qt main thread after the main window is shown; the trigger task drives `overlay.show(reminder)` / `overlay.hide()`;
- localized the task name, mode options and description (e.g. `Axis`, `提醒打轴`, `自动打轴`) and added the mkdocs navigation entry for this page.

## Verification scope

Unit tests cover storage, naming/collisions, import/export, illegal/oversized/control-character input, unknown actions and states, team mismatch, manual following and stop rules, sample and team-based reference axes (including character aliases), character-avatar mapping, plus an offscreen Qt page workflow. Task tests confirm that manual mode never calls any executor input method. Team-wheel tests cover synthetic 16:9 frames at four sizes, hidden/switching/missing badges, unreadable slots, wrong/missing characters, and one local 1920×1080 combat fixture whose visible wheel yields two recognised names while the other slots fail closed. Auto mode adds decision and trigger-safety tests: taps, holds and ledger releases, no re-press on repeated attack, hold-skill, optional/required/joined/loop steps, release on pause/stop/foreground loss/user keyboard or mouse/exceptions/conflicting tasks, release-failure ledger kept with forced-release fallback, and exclusive training/daily input ownership. The production default `combat_vision`/`AxisAutoTask` path is tested with the bundled real templates, the local 1920×1080 combat fixture, and a 1280×720 compact-HUD fixture assembled from the bundled icons and lit/dark templates: lit/dark state, combos, unknown `E`/`Q` icons stopping, mismatched or unreadable wheel stopping, solo team ignoring a hidden wheel, foreground-loss release, pause, and a zero-action safe frame — all through the real `_read_team` / `_read_seen`, not hooks overridden by tests. Script axes, automatic looping and character profiles have additional offline tests in `tests/TestAxisDsl.py`, `tests/TestAxisResources.py` and `tests/TestAxisLoop.py` plus page-editor cases, all using synthetic frames, local fixtures or mocks and never sending real keyboard/mouse input. Not verified in the real game: live per-frame wheel and skill-brightness recognition (including other UI scales and motion), HUD recognition on live frames, strip position/readability/click-through, real key probing, and actual automatic key delivery. Synthetic tests, static fixtures, offscreen tests and injected-state auto-mode tests are not live-game delivery or operation evidence.
