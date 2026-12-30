# Gather Route Recording and Patrol (Experimental)

**Gather Route Patrol (Experimental)** (`Gather Route Patrol (Experimental)`, task ID `src.tasks.AutoGatherRouteTask.AutoGatherRouteTask`) is a manually started experimental foreground task with a **Gather Routes** sidebar page for managing local routes. It supports **passive recording** of the player's W/A/S/D direction and duration, and **duration-based playback** of one or more routes over multiple rounds.

> [!WARNING]
> **Playback is duration-based, without position correction**: a route stores only directions, durations and segments. It does not read minimap position, camera yaw or landmarks for correction. This repository has no native 16:9 gather-route minimap calibration verified on the live game, so playback only replays keys in recorded order for the recorded milliseconds; collisions, repositioning, getting stuck or different movement speed will make it drift. Start each route from the position and facing where it was recorded. Only offline fake-input and synthetic-frame tests exist today; **live recording, playback and combat hand-off have not been verified end to end**.

## Requirements

- A visible, foreground 16:9 game window whose frame can be recognized as the open world by the existing world check and normalized to the 1920×1080 reference frame.
- Default foreground keyboard/mouse backend (`Pynput` → `PyDirect`) only. Playback refuses background PostMessage / `CursorSyncBackground` and `ChildSession` input before sending any movement key. Recording only passively reads the physical W/A/S/D key state and never creates foreground key injection.
- Shared repository capabilities: `ForegroundSession` / `StreetSession` foreground checks, pause/stop, input ownership and reliable release; the `held_inputs` key ledger; `StreetCombat` / `BountyCombatSession` shared simplified auto combat and the `combat_input` mutual-exclusion lock.
- Registered in the task list. Start it from the task page or select routes on the **Gather Routes** sidebar page and start/stop from there.

## Gather Routes page

The page lists routes from the runtime `configs/routes` folder with columns for Use, Route, Duration, Segments, Start note and Last completed. Checked route order is playback order; checkbox changes are written to the task's `Routes` config immediately.

- **Refresh / Delete selected / Export selected / Import route**: multi-select delete and export are supported; deletion asks for confirmation. A corrupt route is reported while its original file stays untouched; nothing is silently deleted or repaired.
- **Recording**: enter an optional route name and start note, then click Start recording. While recording, neither the page nor the task moves the player or sends keys. Click the stop control (page button, task stop or the global stop hotkey) to end and save. F10 is the global pause/resume hotkey, not a save key; sampling pauses while paused and continues after resume.
- **Playback**: set Rounds (1–99) and Start segment (0–999, first route only), then click Start patrol. While running, list editing and start buttons are disabled and Stop plus progress status are available.
- **Import / export**: exports use a strict allowlist containing only directions, durations, segments, name and the optional start note. Imports validate format, version, segment consistency and duplicates; duplicate names or files carrying local-only fields are rejected and never overwrite an existing route.

All page actions use the public input and task start/stop interfaces; the page itself sends no keyboard or mouse input to the game.

## Settings

| Setting (config key) | Default | Meaning |
| --- | --- | --- |
| `Mode` | `Playback` | `Playback` replays saved routes; `Record` passively listens for W/A/S/D presses and saves the route without moving the player |
| `Routes` | empty list | Playback order; choose and order routes on the Gather Routes page or through the task config dialog. Start Segment applies to the first route only |
| `Rounds` | 1 | Complete passes over all selected routes (1–99); each route records its local completion time only after a full pass |
| `Start Segment` | 0 | 0 starts at the beginning; a value from 1 to the first route's segment count starts the first route of the first round at that segment, while later routes and rounds still start from the beginning. Out-of-range stops before sending movement input |
| `Record Name` | empty | Empty generates `Route YYYYMMDD-HHMMSS` (with a numbered suffix on collision); up to 32 letters, digits, Chinese characters, spaces, underscores or hyphens, Windows reserved names (CON/PRN/AUX/NUL/COM1–9/LPT1–9) rejected. Existing routes are never overwritten |
| `Start Note` | empty | Optional reminder such as standing position and facing; up to 120 printable characters, included in shared exports |
| `Fight When Attacked` | on | When a playback frame shows the shared simplified-combat HUD or fight objective, hand the fight to the existing shared automatic combat input and stop the patrol after the fight; when off, release movement keys and stop immediately on combat detection. Startup is refused while another flow holds `combat_input` |
| `Combat Timeout (seconds)` | 180 | Maximum active seconds for one encounter fight during playback (10–900); timeout stops the task and releases input |

## Recording behavior

1. Recording first checks the name and target folder; an explicit name that collides with an existing route is rejected before reading a frame and the existing file stays intact. The preflight frame must be recognized as the open world.
2. Recording passively reads the physical W/A/S/D pressed state (Windows `GetAsyncKeyState` high bit) about every 20 ms and sends no key, click or mouse movement to the game; the player controls the character.
3. Active-clock time is accumulated per key combination. Leading and trailing idle time is trimmed while internal key-release waits are kept; chunks longer than 5000 ms are split and adjacent identical directions are merged.
4. About every 0.25 s the current frame is inspected: a combat frame ends recording and saves the existing segment; a frame not recognized as the open world (unknown) conservatively ends and saves what exists; stop, focus loss or unexpected errors likewise end and save existing movement segments when present (otherwise report not saved).
5. Limits: at least one movement segment, at most 3000 steps, 1–5000 ms per step, at most 180000 ms (3 minutes) total, and at most 384 KiB per file.
6. Saves use a temporary file plus atomic rename and never overwrite an existing name; failed validation or writes leave no partial file.
7. Recording only observes keys and does not check "user occupying input", so the player pressing W/A/S/D is what is recorded; task stop/disable, focus loss and unknown frames still end recording.

## Route storage and sharing format

Routes live under the runtime `configs/routes/<route name>.json` (UTF-8 JSON, version 1), for example:

```json
{
  "version": 1,
  "name": "Forest - North",
  "duration_ms": 3200,
  "steps": [
    {"keys": ["W"], "ms": 2000},
    {"keys": [], "ms": 200},
    {"keys": ["A", "W"], "ms": 1000}
  ],
  "segments": [
    {"index": 1, "start_ms": 0, "duration_ms": 2000, "keys": ["W"]},
    {"index": 2, "start_ms": 2000, "duration_ms": 200, "keys": []},
    {"index": 3, "start_ms": 2200, "duration_ms": 1000, "keys": ["A", "W"]}
  ],
  "start": "Forest camp waypoint, facing north",
  "last_completed": "2026-12-28 12:34:56"
}
```

- Direction keys are canonical uppercase `W`, `A`, `S`, `D`; the first and last steps cannot be idle waits, and empty `keys` is only an internal key-release wait.
- `duration_ms` must equal the sum of step durations, and `segments` is derived from `steps` and must match exactly. Unknown fields, wrong versions, oversized files, invalid names/timestamps or corrupt JSON are rejected.
- Local files may hold `last_completed` (YYYY-MM-DD HH:MM:SS), updated atomically only when a route fully finishes a pass. An encounter interruption, stuck detection, unknown frame or stop does not mark the route completed.
- The **share export allowlist** contains only `version`, `name`, `duration_ms`, `steps`, `segments` and optional `start`. `last_completed` and any unknown fields are never written; the format itself stores no position images, screenshots, file paths, window information, account identifiers or credentials. Imports likewise reject fields outside the allowlist.

## Playback and patrol behavior

1. Before starting, all settings, selected routes and the first route's start segment are validated. Missing/corrupt routes, no routes, invalid config or an out-of-range segment stop without reading a frame or sending movement input.
2. The default foreground input backend and shared-combat lock (when Fight When Attacked is on) are checked, then one frame is read to confirm the open world; combat or an unrecognized frame stops immediately without movement input.
3. Playback runs "rounds → route order → segments after the start segment": each movement step holds the direction keys through `StreetSession.hold_keys` for that exact duration while inspecting a fresh frame about every 0.1 s.
4. Internal idle steps press no direction key, wait for the duration and inspect the frame.
5. While moving, a motion signature is computed from downsampled grayscale side bands: if the scene stops showing visible change for about 2.5 s after changing, the route is treated as stuck and the task stops conservatively, releasing held direction keys.
6. The following immediately end and release input: task stop/cancel; game loses foreground (keys are never kept or resumed across focus loss, and the patrol does not auto-resume); an input guard refusal (input state cannot be confirmed); combat frame; frame not recognizable as the open world; unexpected errors. User keyboard/mouse occupation only pauses synthetic input and waits for release, then resumes the patrol.
7. **Encounters**: when the shared simplified-combat HUD or fight objective is detected, movement keys are released first. With Fight When Attacked on, the fight is handed to `StreetCombat` (shared automatic combat settings, target lock and resolve/dodge handling) while `combat_input` keeps exclusive ownership; after the fight ends (or times out/fails) the patrol **stops conservatively** without resuming remaining steps and without marking the route completed. With the option off, combat detection stops immediately.
8. A local completion timestamp is written atomically only after a route finishes completely; multiple routes and rounds continue in order until all finish, an encounter occurs or the task stops.
9. The task never presses `F` to open boxes, collect or interact (walk-over auto pickup only), never seeks or attacks enemies, and never changes any in-game setting.
10. Every exit path releases held keys through `release_held` / the input ledger; manual F10 pause logically records held movement keys and re-presses them on resume, while focus pause stops conservatively without auto-resume.

## Stop reasons and conservative boundaries

The task records and reports specific stop/save reasons, such as: recording saved (stop/limit/focus loss/combat/unknown frame), duplicate or invalid recording name, missing/corrupt/format-error route, out-of-range start segment, unsupported input backend, combat input busy, unknown frame, encounter (fight handed off then stopped, or combat while disabled), stuck detection, lost foreground, task stop or unexpected error. User input occupation only waits for release and is not a stop reason. Any state that cannot be confirmed reliably stops and releases input instead of guessing or continuing.

## Assets and verification boundaries

- New `src/key_state.py` reuses Windows `GetAsyncKeyState` for read-only physical key observation, and `src/axis/keys.py` reuses the same probe while keeping the test replacement seam. ok-script 3.0.31 has no public physical key-state observation API, so this is a read-only adapter contained in the project with tests.
- Playback reuses the existing `StreetSession`, `held_inputs`, `StreetCombat` and `PatrolVision` (shared `StreetVision` reference frame and `battle_vision`/`fight_icon` combat indicators); it does not build a parallel scheduling, input or combat system.
- All automated tests use offline fake clocks, fake sessions, fake key probes and synthetic frames: route validation/storage/atomic writes/no-overwrite/private export, recording accumulation and stop reasons, playback order/multi-round/start segment/stuck/encounter automatic combat and disabled mode/unknown frame/focus loss/input occupation/key release, plus offscreen page interaction and task config validation.
- **Not verified on a live game**: real W/A/S/D sampling feel, open-world and combat recognition thresholds across graphics/resolutions, real movement timing drift from camera/collision/terrain, shared auto combat stability in gathering areas, the packaged runtime path and window switching. Passing offline tests does not mean live-device adaptation is complete.
