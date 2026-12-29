"""Experimental manual gather-route recording and conservative patrol."""
from __future__ import annotations

from ok import Logger

from src.combat_input import combat_input
from src.compat.ok_script.interactions import (
    is_background_interaction,
    is_child_session_interaction,
)
from src.diagnostic_log import record_diagnostic
from src.patrol.engine import (
    play_message,
    play_routes,
    record_message,
    record_route,
)
from src.patrol.input import held_movement
from src.patrol.routes import (
    RouteError,
    default_route_folder,
    list_routes,
)
from src.patrol.session import PatrolExit, PatrolSession
from src.patrol.settings import (
    MAX_COMBAT_TIMEOUT,
    MAX_ROUNDS,
    MAX_START_SEGMENT,
    MIN_COMBAT_TIMEOUT,
    MIN_ROUNDS,
    MODE_RECORD,
    MODES,
    parse_settings,
    validate_setting,
)
from src.patrol.vision import PatrolVision
from src.task_control import is_task_cancel
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)


class AutoGatherRouteTask(ForegroundGuard, MyBaseTask):
    """Record or replay duration-based WASD gather routes (experimental)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("gather_route")
        self.name = "Gather Route Patrol (Experimental)"
        self.description = (
            "Experimental duration-based gather route recording and patrol for a "
            "16:9 foreground game window. Playback replays the selected routes' "
            "recorded WASD directions and durations, optionally starting at a "
            "chosen segment of the first route and repeating routes for several "
            "rounds. It is duration-only and conservative: it has no minimap "
            "position, camera-yaw or landmark correction (the repository has no "
            "verified native 16:9 minimap calibration for this), so start each "
            "route from its recorded starting point. Recording is passive: it "
            "only observes the player's W/A/S/D presses and never moves the "
            "player or sends keys; start it explicitly from the task or the "
            "Gather Routes page and stop it from the page/task stop control. "
            "F10 is the global pause/stop hotkey and is never used to save a "
            "recording. During playback, encountering combat hands the fight to "
            "the existing shared automatic combat input only when Fight When "
            "Attacked is enabled, then stops the patrol conservatively instead "
            "of resuming the route. It stops and releases held inputs on "
            "stopped tasks, lost focus or user input, unknown/non-world "
            "screens, scene stuck detection without movement, combat switch-off, "
            "or unexpected errors. It never presses F to open boxes or collect "
            "loot (only walk-over pickups), never actively seeks enemies, and "
            "never changes game settings. Routes are stored locally under "
            "configs/routes; exports contain only directions, durations, "
            "segments and the optional starting note, never position images, "
            "screenshots, paths, credentials or local completion timestamps."
        )
        self.default_config.update({
            "Mode": "Playback",
            "Routes": [],
            "Rounds": 1,
            "Start Segment": 0,
            "Record Name": "",
            "Start Note": "",
            "Fight When Attacked": True,
            "Combat Timeout (seconds)": 180,
        })
        self.config_description.update({
            "Mode": (
                "Playback replays saved routes; Record passively listens for your "
                "W/A/S/D presses and saves the resulting route without ever moving "
                "the player. Stop recording from the task or page stop control; F10 "
                "is the global pause hotkey and never saves a recording."
            ),
            "Routes": (
                "Saved routes to replay, in order. Use the Gather Routes page or the "
                "Modify dialog to select and order local routes. The Start Segment "
                "value applies to the first route; later routes start from the "
                "beginning."
            ),
            "Rounds": (
                "Number of full passes over the selected routes (1-99). Each fully "
                "completed route records its last completion time locally."
            ),
            "Start Segment": (
                "0 starts from the beginning of the first route. A value from 1 to "
                "the first route's segment count starts the first route of the first "
                "round at that recorded segment, skipping earlier segments; later "
                "routes and rounds start from the beginning. An out-of-range value "
                "stops before any movement input is sent."
            ),
            "Record Name": (
                "Optional name for the next recording (up to 32 letters, digits, "
                "Chinese characters, spaces, underscores or hyphens; reserved "
                "Windows device names are rejected). Leave empty to generate a "
                "timestamped name. Existing routes are never overwritten; use the "
                "page to delete or rename a route first."
            ),
            "Start Note": (
                "Optional reminder shown with the route, such as where to stand and "
                "which way to face before starting (up to 120 printable characters). "
                "It is included in shared exports."
            ),
            "Fight When Attacked": (
                "When a playback frame shows the simplified-combat HUD or fight "
                "objective, hand the fight to the existing shared automatic combat "
                "input and stop the patrol after the fight. When off, stop and "
                "release movement keys immediately on combat detection."
            ),
            "Combat Timeout (seconds)": (
                "Maximum active seconds for a shared-combat fight during playback "
                "(10-900). On timeout the task stops and releases held input."
            ),
        })
        self.config_type.update({
            "Mode": {"options": list(MODES)},
            "Routes": {"options_available": []},
            "Rounds": {"min": MIN_ROUNDS, "max": MAX_ROUNDS},
            "Start Segment": {"min": 0, "max": MAX_START_SEGMENT},
            "Combat Timeout (seconds)": {
                "min": MIN_COMBAT_TIMEOUT,
                "max": MAX_COMBAT_TIMEOUT,
            },
        })
        self.last_result = None
        self.last_error = None
        self._refresh_route_options()

    def _refresh_route_options(self):
        try:
            names = [route["name"] for route in list_routes(default_route_folder())]
        except Exception:
            names = []
        self.config_type["Routes"] = {"options_available": names}

    def refresh_route_options(self):
        """Called by the page after route create/import/delete."""
        self._refresh_route_options()

    def load_config(self):
        super().load_config()
        self._refresh_route_options()

    def validate_config(self, key, value):
        return validate_setting(key, value)

    def _fail(self, message, code):
        self.last_error = message
        self.info_set("Task Result", message)
        self.log_warning(message, notify=True)
        record_diagnostic(self, "task_outcome", outcome=code, result=False, error=message)
        self.capture_failure(message, code=code)
        return False

    def _playback_input_blocked_reason(self):
        interaction = getattr(getattr(self, "executor", None), "interaction", None)
        if interaction is not None and (
            is_background_interaction(interaction)
            or is_child_session_interaction(interaction)
        ):
            return (
                "Route patrol playback requires the default foreground keyboard/mouse "
                "backend (Pynput or PyDirect); background PostMessage/CursorSync and "
                "ChildSession input are not supported. No movement input was sent."
            )
        return ""

    def run(self):
        self.last_error = None
        self.last_result = None
        session = None
        try:
            try:
                settings = parse_settings(self.config)
            except ValueError as exc:
                return self._fail(str(exc), "invalid_config")
            folder = default_route_folder()
            if settings.mode == MODE_RECORD:
                session = PatrolSession(self)
                vision = PatrolVision(self)
                result = record_route(
                    session, vision, settings, folder, key_reader=held_movement,
                )
                self.last_result = result
                summary = record_message(result)
                self.info_set("Task Result", summary)
                if result.saved:
                    self._refresh_route_options()
                    self.log_info(summary, notify=True)
                    record_diagnostic(
                        self, "task_outcome", outcome=f"record_saved_{result.reason}",
                        result=True, error="",
                    )
                    return True
                return self._fail(summary, f"record_{result.reason}")
            blocked = self._playback_input_blocked_reason()
            if blocked:
                return self._fail(blocked, "background_input")
            if settings.fight_when_attacked and not combat_input.can_drive(self):
                return self._fail(
                    "Another combat flow is currently using automatic combat input; "
                    "route patrol did not start.",
                    "combat_input_busy",
                )
            session = PatrolSession(self)
            vision = PatrolVision(self)
            result = play_routes(session, vision, settings, folder)
            self.last_result = result
            summary = play_message(result)
            self.info_set("Task Result", summary)
            self.log_info(summary, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome=result.outcome, result=True, error="",
            )
            return True
        except PatrolExit as exc:
            code = getattr(exc, "code", "") or "patrol_exit"
            return self._fail(str(exc), code)
        except RouteError as exc:
            return self._fail(str(exc), "route_error")
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            return self._fail(
                f"Route patrol stopped after an unexpected {type(exc).__name__}: {exc}",
                "unexpected_error",
            )
        finally:
            if session is not None:
                session.close()


__all__ = ["AutoGatherRouteTask"]
