"""Recording and conservative playback engines for route patrol.

Recording only observes key states and the screen; it never sends input.  It
stops and saves a partial route when the task stops, focus is lost, combat or
an unknown screen appears, keyboard observation fails, or a duration/step cap
is reached.  Playback replays W/A/S/D directions and durations, inspecting the
16:9 frame between inputs, stops and releases keys on unknown screens, stuck
motion, stop/focus loss or user takeover, and hands fights only when attacked
to the existing shared combat session.  Patrol then stops conservatively
instead of resuming the route after an encounter.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from src.street_hunt.combat import StreetCombat
from src.street_hunt.model import HuntExit
from src.task_control import is_task_cancel

from .input import held_movement
from .routes import (
    RecordingAccumulator,
    RouteError,
    RouteExistsError,
    clean_name,
    default_route_folder,
    load_route,
    mark_completed,
    route_exists,
    unique_route_name,
    write_route,
)
from .session import PatrolExit
from .settings import MODE_RECORD, PatrolSettings
from .vision import STATE_COMBAT, STATE_WORLD, scene_changed

RECORD_POLL_SECONDS = 0.02
VISION_POLL_SECONDS = 0.25
PLAYBACK_POLL_SECONDS = 0.10
WAIT_POLL_SECONDS = 0.05
STUCK_SECONDS = 2.5


@dataclass(frozen=True)
class RecordResult:
    saved: bool
    name: str
    reason: str
    duration_ms: int = 0
    steps: tuple = ()


@dataclass(frozen=True)
class PlaybackResult:
    outcome: str
    completed_routes: int
    completed_rounds: int
    fights: int = 0
    last_completed: str = ""


def _recording_reason(error):
    code = getattr(error, "code", "")
    if code in ("stopped", "not_foreground"):
        return code
    return "error"


def _record_message(result: RecordResult):
    seconds = result.duration_ms / 1000.0
    if result.saved:
        detail = {
            "stopped": f'Recording stopped; saved route "{result.name}" ({seconds:.1f}s).',
            "limit": (
                f'Recording limit reached; saved route "{result.name}" '
                f"({seconds:.1f}s)."
            ),
            "not_foreground": (
                "Game lost foreground focus; stopped and saved the recorded part "
                f'as "{result.name}" ({seconds:.1f}s).'
            ),
            "combat": (
                "Combat detected; stopped and saved the recorded part "
                f'as "{result.name}" ({seconds:.1f}s).'
            ),
            "unknown": (
                "Could not confirm the open world; stopped and saved the recorded "
                f'part as "{result.name}" ({seconds:.1f}s).'
            ),
            "input_unavailable": (
                "Could not read keyboard state; stopped and saved the recorded part "
                f'as "{result.name}" ({seconds:.1f}s).'
            ),
            "error": (
                f"Recording stopped on a screen/input guard error; saved the recorded "
                f'part as "{result.name}" ({seconds:.1f}s).'
            ),
        }.get(result.reason, f'Recording stopped; saved route "{result.name}" ({seconds:.1f}s).')
        return detail
    detail = {
        "stopped": "Recording stopped, but no movement steps were recorded; no route was saved.",
        "limit": "Recording limit reached before any movement was recorded; no route was saved.",
        "not_foreground": "Game lost foreground focus before any movement was recorded; no route was saved.",
        "combat": "Combat was detected before any movement was recorded; no route was saved.",
        "unknown": "The open world could not be confirmed before any movement was recorded; no route was saved.",
        "input_unavailable": "Keyboard state could not be read; no route was saved.",
    }.get(result.reason, "Recording ended without movement steps; no route was saved.")
    return detail


def record_message(result: RecordResult):
    return _record_message(result)


def play_message(result: PlaybackResult):
    if result.outcome == "encounter":
        return (
            "Encountered combat during patrol; the fight was handled by the shared "
            f"combat session ({result.fights} fight(s)) and patrol stopped conservatively. "
            f"Completed routes before stopping: {result.completed_routes}."
        )
    return (
        "Patrol completed: "
        f"{result.completed_routes} route(s) over {result.completed_rounds} round(s)."
    )


def _safe_now(session, fallback):
    try:
        return float(session.now())
    except Exception:
        return float(fallback)


def record_route(
    session,
    vision,
    settings: PatrolSettings,
    folder=None,
    *,
    key_reader=held_movement,
    accumulator=None,
    name_now=None,
    poll_seconds=RECORD_POLL_SECONDS,
    inspect_interval=VISION_POLL_SECONDS,
):
    """Passively record held W/A/S/D presses into a new local route."""
    folder = default_route_folder() if folder is None else folder
    explicit_name = clean_name(settings.record_name) if settings.record_name else ""
    if explicit_name and route_exists(folder, explicit_name):
        raise PatrolExit(
            f'Route "{explicit_name}" already exists; the existing route was not overwritten.'
        )
    try:
        session.recording_gate()
        initial = vision.inspect(session.screen())
    except PatrolExit:
        raise
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        raise PatrolExit(f"Recording could not start: {exc}") from exc
    if initial.state == STATE_COMBAT:
        raise PatrolExit("Currently in combat; recording did not start.")
    if initial.state != STATE_WORLD:
        raise PatrolExit(
            "Could not confirm the open world before recording; no input was sent."
        )
    acc = accumulator if accumulator is not None else RecordingAccumulator()
    reason = "stopped"
    safe_now = _safe_now(session, 0.0)
    last_vision = safe_now
    try:
        while True:
            session.recording_gate()
            now = _safe_now(session, safe_now)
            safe_now = now
            try:
                keys = key_reader()
            except OSError:
                reason = "input_unavailable"
                break
            if acc.sample(now, keys):
                reason = "limit"
                break
            if last_vision is None or now - last_vision >= float(inspect_interval):
                observation = vision.inspect(session.screen())
                last_vision = _safe_now(session, now)
                if observation.state == STATE_COMBAT:
                    reason = "combat"
                    break
                if observation.state != STATE_WORLD:
                    reason = "unknown"
                    break
            session.sleep(float(poll_seconds))
            safe_now = _safe_now(session, safe_now)
    except PatrolExit as exc:
        reason = _recording_reason(exc)
    except Exception as exc:
        if is_task_cancel(exc):
            reason = "stopped"
        else:
            raise
    finish_now = _safe_now(session, safe_now)
    try:
        steps = acc.finish(finish_now)
    except RouteError as exc:
        raise PatrolExit(f"Recorded steps were invalid: {exc}") from exc
    if not steps:
        return RecordResult(saved=False, name=explicit_name, reason=reason)
    if explicit_name:
        name = explicit_name
    else:
        clock = name_now() if callable(name_now) else datetime.now()
        if isinstance(clock, str):
            stamp = clock
        else:
            stamp = clock.strftime("%Y%m%d-%H%M%S")
        base = clean_name(f"Route {stamp}")
        name = unique_route_name(folder, base)
    try:
        document = write_route(
            folder, name, steps, start=settings.start_note,
        )
    except RouteExistsError as exc:
        raise PatrolExit(
            f'Route "{name}" already exists; the existing route was not overwritten.'
        ) from exc
    except RouteError as exc:
        raise PatrolExit(f"Route could not be saved: {exc}") from exc
    except OSError as exc:
        raise PatrolExit(f"Route could not be saved: {exc}") from exc
    return RecordResult(
        saved=True,
        name=document["name"],
        reason=reason,
        duration_ms=document["duration_ms"],
        steps=tuple(document["steps"]),
    )


def _run_fight(session, combat, timeout):
    if combat is None:
        raise PatrolExit("Combat assistance is unavailable; patrol stopped.")
    try:
        if hasattr(combat, "fight"):
            result = combat.fight(float(timeout))
        else:
            result = combat(float(timeout))
    except PatrolExit:
        raise
    except HuntExit as exc:
        raise PatrolExit(str(exc)) from exc
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        raise PatrolExit(f"Shared combat assistance failed: {exc}") from exc
    finally:
        release = getattr(session, "release_held", None)
        if callable(release):
            try:
                release()
            except Exception:
                pass
    return result


def _play_steps(
    session,
    vision,
    steps,
    *,
    settings: PatrolSettings,
    combat,
    poll_seconds=PLAYBACK_POLL_SECONDS,
    stuck_seconds=STUCK_SECONDS,
):
    tracker = {"signature": None, "changed_at": None}

    def inspect_frame(flags, *, detect_stuck):
        observation = vision.inspect(session.screen())
        if observation.state == STATE_COMBAT:
            flags["encounter"] = True
            return True
        if observation.state != STATE_WORLD:
            flags["unknown"] = True
            return True
        if detect_stuck:
            now = float(session.now())
            if tracker["signature"] is None:
                tracker["signature"] = observation.motion
                tracker["changed_at"] = now
            elif scene_changed(tracker["signature"], observation.motion):
                tracker["signature"] = observation.motion
                tracker["changed_at"] = now
            elif (
                tracker["changed_at"] is not None
                and now - tracker["changed_at"] >= float(stuck_seconds)
            ):
                flags["stuck"] = True
                return True
        return False

    def handle_encounter(flags, fights):
        if flags["encounter"]:
            if not settings.fight_when_attacked:
                raise PatrolExit(
                    "Combat was detected; movement keys were released and patrol stopped "
                    "because Fight When Attacked is disabled."
                )
            _run_fight(session, combat, settings.combat_timeout)
            return fights + 1, True
        if flags["unknown"]:
            raise PatrolExit(
                "Could not confirm the open world; held keys were released and patrol stopped."
            )
        if flags["stuck"]:
            raise PatrolExit(
                "The scene did not change while moving, so the player may be blocked; "
                "held keys were released and patrol stopped."
            )
        return fights, False

    fights = 0
    for step in steps:
        keys = tuple(str(key).lower() for key in step["keys"])
        duration = float(step["ms"]) / 1000.0
        flags = {"encounter": False, "unknown": False, "stuck": False}
        if keys:
            last_poll = {"at": None}

            def probe():
                now = float(session.now())
                if (
                    last_poll["at"] is not None
                    and now - last_poll["at"] < float(poll_seconds)
                ):
                    return False
                last_poll["at"] = now
                return inspect_frame(flags, detect_stuck=True)

            session.hold_keys(keys, duration, session.check_input, while_held=probe)
            session.check_input()
            fights, stop_after = handle_encounter(flags, fights)
            if stop_after:
                return "encounter", fights
        else:
            started = float(session.now())
            last_poll = None
            while True:
                session.check_input()
                now = float(session.now())
                if last_poll is None or now - last_poll >= float(poll_seconds):
                    last_poll = now
                    inspect_frame(flags, detect_stuck=False)
                    fights, stop_after = handle_encounter(flags, fights)
                    if stop_after:
                        return "encounter", fights
                remaining = duration - (float(session.now()) - started)
                if remaining <= 0:
                    break
                session.sleep(min(WAIT_POLL_SECONDS, remaining))
            tracker["signature"] = None
            tracker["changed_at"] = None
    return "completed", fights


def play_routes(
    session,
    vision,
    settings: PatrolSettings,
    folder=None,
    route_names=None,
    *,
    combat=None,
    wall_now=None,
    poll_seconds=PLAYBACK_POLL_SECONDS,
    stuck_seconds=STUCK_SECONDS,
):
    """Replay saved routes conservatively through the guarded foreground session."""
    folder = default_route_folder() if folder is None else folder
    names = list(settings.routes if route_names is None else route_names)
    if not names:
        raise PatrolExit("No routes are selected; no movement input was sent.")
    loaded = []
    for raw_name in names:
        try:
            name = clean_name(raw_name)
            document = load_route(folder, name)
        except RouteError as exc:
            raise PatrolExit(f"Route could not be loaded: {exc}") from exc
        loaded.append(document)
    steps_per_route = []
    start = int(settings.start_segment)
    if start < 0:
        raise PatrolExit("Start Segment cannot be negative; no movement input was sent.")
    if start > 0 and start > len(loaded[0]["segments"]):
        raise PatrolExit(
            f'Start Segment {start} exceeds route "{loaded[0]["name"]}" '
            f'({len(loaded[0]["segments"])} segment(s)); no movement input was sent.'
        )
    for document in loaded:
        steps_per_route.append(list(document["steps"]))
    if combat is None:
        try:
            combat = StreetCombat(session, clock=session.now)
        except Exception:
            combat = None
    try:
        session.check_input()
        initial = vision.inspect(session.screen())
    except PatrolExit:
        raise
    if initial.state == STATE_COMBAT:
        raise PatrolExit("Currently in combat; patrol did not start and no movement input was sent.")
    if initial.state != STATE_WORLD:
        raise PatrolExit(
            "Could not confirm the open world before patrol; no movement input was sent."
        )
    completed_routes = 0
    completed_rounds = 0
    fights = 0
    last_completed = ""
    try:
        for round_index in range(int(settings.rounds)):
            for route_index, document in enumerate(loaded):
                steps = steps_per_route[route_index]
                if round_index == 0 and route_index == 0 and start > 0:
                    steps = steps[start - 1:]
                outcome, fights = _play_steps(
                    session,
                    vision,
                    steps,
                    settings=settings,
                    combat=combat,
                    poll_seconds=poll_seconds,
                    stuck_seconds=stuck_seconds,
                )
                if outcome == "encounter":
                    return PlaybackResult(
                        outcome="encounter",
                        completed_routes=completed_routes,
                        completed_rounds=completed_rounds,
                        fights=fights,
                        last_completed=last_completed,
                    )
                when = wall_now() if callable(wall_now) else None
                try:
                    updated = mark_completed(folder, document["name"], when=when)
                except RouteError as exc:
                    raise PatrolExit(
                        f'Route "{document["name"]}" finished, but its completion time '
                        f"could not be saved: {exc}"
                    ) from exc
                last_completed = updated.get("last_completed", "")
                completed_routes += 1
            completed_rounds += 1
    finally:
        release = getattr(session, "release_held", None)
        if callable(release):
            try:
                release()
            except Exception:
                pass
    return PlaybackResult(
        outcome="completed",
        completed_routes=completed_routes,
        completed_rounds=completed_rounds,
        fights=fights,
        last_completed=last_completed,
    )


__all__ = [
    "RecordResult",
    "PlaybackResult",
    "record_route",
    "play_routes",
    "record_message",
    "play_message",
    "RECORD_POLL_SECONDS",
    "VISION_POLL_SECONDS",
    "PLAYBACK_POLL_SECONDS",
    "STUCK_SECONDS",
]
