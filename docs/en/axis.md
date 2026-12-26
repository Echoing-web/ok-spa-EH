# Axis (manual reminder / automatic driving)

An **axis** is a prepared sequence of key presses. In manual mode the reminder strip at the top of the game shows the step to perform now and the next few steps and **never sends any input**. A separate trigger task, **Axis Auto**, is off by default; when enabled it sends the selected axis' keys only after the team and skill state can be confirmed, and releases every held control on any unsafe or unknown condition. Use only one of the two modes at a time.

## Scope and limits

- It uses the simplified-combat HUD anchors already available locally. It stays silent when no combat HUD is recognised; leaving combat, the game leaving the foreground, or pausing hides the strip immediately. A non-combat gap longer than 2 seconds ends the session, so the next fight starts again from the first step.
- Four character wheel avatars and the lit combat-wheel badge are bundled (from the upstream Xicheng `ef105d9` snapshot, see `src/axis/wheel/README.md` for licensing), so only 侦探, 汀思黎, 馨西亚二世 and 法索 (with common aliases) can be confirmed; other characters are never guessed. Character switches are drawn with the names typed in the team. Manual advice only follows your own presses and does not read skill/ultimate brightness or the "attack until the disc is full" gauge; 「Skip if dark」 relies on your own judgement and `普攻到充满` advances on its configured timer in manual mode. Automatic mode (below) reads those icons and the gauge separately.
- On entering combat the task checks both the lit wheel badge (hidden, absent or switching wheels stop the reminder) and the four avatar slots, normalized from 16:9 resolutions between 1280×720 and 3840×2160 (upstream thresholds: avatar score ≥0.85 with a ≥0.08 margin; badge lit ≥0.75, gone <0.60). Every filled axis slot must read as the same character; unreadable, outside the four templates, or a different character hides the steps and names the slot, the axis name and what was seen, without advancing or giving blind advice. Blank/undeclared axis slots are ignored (see `AxisReminderTask._read_team`, `src/axis/team_wheel.py`).

## The Axis page

The page lives on the left side of the main window (registered and added to navigation by I1).

| Area | Purpose |
| --- | --- |
| Top bar | Pick a saved axis; Open, New, Duplicate, Import from clipboard, Export to clipboard, Delete |
| Name | Renaming saves at once; a duplicate name gets a numeric suffix (e.g. 「周本 2」) and never overwrites the existing axis |
| Team | Up to four slots in field order; leave a slot blank to keep it as an empty placeholder (you cannot skip a middle slot) |
| Step editor | Opening (played once) and Loop (repeated); add an action with slot/duration/optional/joined, then move up/down, toggle joined or skip-if-dark, or remove |
| Status and tips | Shows 「还不能用：…」 or 「已保存，这套轴可以用。」 and tips derived from the current axis |

- One axis is remembered as the active one. Opening, creating, importing or renaming selects it; a running reminder reads the latest selection at the start of the next fight.
- Export requires an axis that already passes validation. Incomplete drafts cannot be exported.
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
- Actions: 技能, 长按技能, 绝技, 普攻, 长按普攻, 普攻到充满, 闪避, 等待, with aliases such as `e`, `q`, `a`, `重击`, `充满`, `等`. A number plus `秒` or `s` sets duration; `?` means skip-if-dark (only for lit skills/ultimates); a leading/inline `+` joins a step to the previous one without waiting for it to finish.
- Lines over 1000 characters, text over 65536 characters, more than 500 lines, unknown actions/sections, a character not in the team, a switch slot beyond the team, out-of-range durations, or a loop with nothing executable are rejected with a Chinese explanation naming the line or section.

## How the manual strip follows you

Switch steps expect `1`–`4`; 技能/长按技能 expect `E`; 绝技 expects `Q`; 普攻/长按普攻/普攻到充满 expect left mouse; 闪避 expects `Shift`. The strip advances on the keys you actually press:

- Correct press: the arrow moves on. Timed steps complete when held for their duration; releasing a hold after about 60% of the required time also counts.
- Wrong skill/switch: the current tile turns red and shakes with 「按错了，该…」 while the arrow stays put; the note fades after 1.8 seconds. Dodge and attack are always allowed and never count as wrong.
- Pressing a later step early (switching to someone or using the next skill): the arrow catches up to where you are and reports 「漏了 N 步」 or the specific missed step, crossing out the skipped tiles.
- Pressing before it is ready (or a skip-if-dark action that is still dark): explains 「技能还没好」 or asks you to wait; nothing advances.
- Unreadable keys or screen: steps are replaced by an explanation such as 「看不清战斗画面，先别照着按」. After it becomes readable again, keys that were already held are not treated as fresh presses.
- Missing, corrupt or invalid axis: the strip hides and explains whether it could not be found, read or which validation failed; it never shows steps from a broken axis.
- The strip is click-through and never takes focus, and is shown only while the game window is in the foreground at a supported 16:9 size; geometry and painting live in `src/axis/overlay.py`.

## Automatic driving (N2b)

**Axis Auto** is a trigger task (`AxisAutoTask`) that is off by default. It reads the axis selected on the Axis page, requires confirmed simplified-combat HUD evidence, and turns `src/axis/play.py` decisions into input: attacks/charge hold the left mouse button, hold-skill holds `E`, and switches/skills/ultimates/dodge tap through the task's public `send_key`. Every press and release uses the task's public input helpers and the shared `held_inputs` ledger. Any failed guard, unreadable frame/state, judgement error or unconfirmed release releases held controls first and stops; it never keeps driving blind.

- Enabling it disables conflicting automatic combat (Auto Battle already includes Auto Resolve/Auto Dodge locally). While another task exclusively owns training/daily combat input (`combat_input.can_drive`), Axis Auto does not compete and stops.
- Pause, stop, losing the foreground, keyboard/mouse activity by the user, focus loss or an exception in a guard check releases held controls; `executor_paused` and the held-inputs release event also clear the session. On foreground loss it releases before touching the frame source, so a stalled capture cannot keep a button held.
- The production default path reads the current combat frame directly. `src/axis/combat_vision.py` reuses the `team_wheel` roster reader and combines upstream Xicheng `ef105d9` calibrated templates with the upstream `any_skill` / `any_ultimate` pixel readers for the `E` skill, `Q` ultimate, attack/disc and combat icons. Six original-byte PNGs live in `assets/axis/` (`sp_auto_combat_e_lit_1920x1080_1784_845.png`, `sp_auto_combat_q_lit_1920x1080_1665_935.png`, `sp_auto_combat_q_key_1920x1080_1649_969.png`, `sp_auto_combat_q_alt_1920x1080_1673_940.png`, `sp_auto_fight_icon_1920x1080_38_258.png`, `sp_auto_fight_simple_1920x1080_1814_497.png`); provenance, SHA-256 and licensing are in `assets/axis/README.md`. Thresholds and positions (such as `(x+38, y+258)`) come from upstream's measurements, with the 1920×1080 baseline scaled proportionally for 16:9 frames from 1280×720 through 3840×2160; no unmeasured coordinates or thresholds were invented.
- Operability is confirmed conservatively: when the HUD is absent, `E` or `Q` is neither clearly lit nor clearly dark (for example a colored/unknown icon), attack/disc icons cannot be confirmed, or the frame cannot be read, `_read_seen` returns `None` with a 「看不清…」 reason, and the task releases held controls and stops before pressing. An unknown brightness is never treated as castable or uncastable. Multi-member teams must pass the strict wheel roster check above (unreadable or mismatched stops); a solo team does not require the wheel (hidden is accepted) but still requires readable `E`/`Q`/attack/disc state. `Play` keeps its normal/optional/joined/loop decisions, skipping optional skills after sustained dark plus recovery and skipping an unlit required skill after a bounded wait with a note.
- No new scheduling or input framework: it remains `GameTriggerTask` + `FreshFrameMixin` (only acts after confirmed combat HUD), and reuses `ForegroundGuard` / `InputGuard`, `combat_input` and `held_inputs` forced release. It does not read/write game memory or touch low-level devices.

## Integration still owned by I1

This branch does not touch shared registration files. I1 completes:

- registering `['src.axis.task', 'AxisReminderTask']` and `['src.axis.auto', 'AxisAutoTask']` in `src/config.py` `trigger_tasks` (both off by default; reminder only observes, auto drives the selected axis and stops when state cannot be confirmed);
- adding `src.axis.page.AxisPage` to the left side of the main window;
- calling `src.axis.overlay.install()` once on the Qt main thread after the main window is shown; the trigger task drives `overlay.show(reminder)` / `overlay.hide()`;
- the Chinese task name/description entries (e.g. `Axis Reminder`, `Axis Auto`) and the mkdocs navigation entry for this page.

## Verification scope

Unit tests cover storage, naming/collisions, import/export, illegal/oversized/control-character input, unknown actions and states, team mismatch, manual following and stop rules, plus an offscreen Qt page workflow. Task tests confirm that manual mode never calls any executor input method. Team-wheel tests cover synthetic 16:9 frames at four sizes, hidden/switching/missing badges, unreadable slots, wrong/missing characters, and one local 1920×1080 combat fixture whose visible wheel yields two recognised names while the other slots fail closed. Auto mode adds decision and trigger-safety tests: taps, holds and ledger releases, no re-press on repeated attack, hold-skill, optional/required/joined/loop steps, release on pause/stop/foreground loss/user keyboard or mouse/exceptions/conflicting tasks, release-failure ledger kept with forced-release fallback, and exclusive training/daily input ownership. The production default `combat_vision`/`AxisAutoTask` path is tested with upstream real templates, the local 1920×1080 combat fixture, and a 1280×720 compact-HUD fixture assembled from upstream `ef105d9` real icons and lit/dark templates: lit/dark state, combos, unknown `E`/`Q` icons stopping, mismatched or unreadable wheel stopping, solo team ignoring a hidden wheel, foreground-loss release, pause, and a zero-action safe frame — all through the real `_read_team` / `_read_seen`, not hooks overridden by tests. Not verified in the real game: live per-frame wheel and skill-brightness recognition (including other UI scales and motion), HUD recognition on live frames, strip position/readability/click-through, real key probing, and actual automatic key delivery. Synthetic tests, static fixtures, offscreen tests and injected-state auto-mode tests are not live-game delivery or operation evidence.
