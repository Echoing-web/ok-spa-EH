# Axis Reminder (manual mode)

An **axis** is a prepared sequence of key presses. While you fight, the reminder strip at the top of the game shows the step to perform now and the next few steps. This delivery covers **manual mode only**: the strip watches the screen and the keys *you* press and **never sends keyboard or mouse input**. Letting the program press keys for you is the later N2b task, not part of this page.

## Scope and limits

- It uses the simplified-combat HUD anchors already available locally. It stays silent when no combat HUD is recognised; leaving combat, the game leaving the foreground, or pausing hides the strip immediately. A non-combat gap longer than 2 seconds ends the session, so the next fight starts again from the first step.
- Four character wheel avatars and the lit combat-wheel badge are bundled (from the upstream Xicheng `ef105d9` snapshot, see `src/axis/wheel/README.md` for licensing), so only 侦探, 汀思黎, 馨西亚二世 and 法索 (with common aliases) can be confirmed; other characters are never guessed. Character switches are drawn with the names typed in the team. Skill/ultimate icon brightness and the "attack until the disc is full" gauge are still not recognised. 「Skip if dark」 relies on your own judgement, and `普攻到充满` advances on its configured timer in manual mode; it does not claim the disc was seen full.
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

## Integration still owned by I1

This branch does not touch shared registration files. I1 completes:

- registering `['src.axis.task', 'AxisReminderTask']` in `src/config.py` `trigger_tasks` (off by default; when enabled it only reminds);
- adding `src.axis.page.AxisPage` to the left side of the main window;
- calling `src.axis.overlay.install()` once on the Qt main thread after the main window is shown; the trigger task drives `overlay.show(reminder)` / `overlay.hide()`;
- the Chinese task name/description entries (e.g. `Axis Reminder`) and the mkdocs navigation entry for this page.

## Verification scope

Unit tests cover storage, naming/collisions, import/export, illegal/oversized/control-character input, unknown actions and states, team mismatch, manual following and stop rules, plus an offscreen Qt page workflow. Task tests confirm that manual mode never calls any executor input method. Team-wheel tests cover synthetic 16:9 frames at four sizes, hidden/switching/missing badges, unreadable slots, wrong/missing characters, and one local 1920×1080 combat fixture whose visible wheel yields two recognised names while the other slots fail closed. Not verified in the real game: live per-frame wheel recognition (including other UI scales and motion), HUD recognition on live frames, strip position/readability/click-through, real key probing. Synthetic, fixture and offscreen tests are not live-game evidence.
