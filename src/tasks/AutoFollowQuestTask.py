"""Experimental trigger task: follow the tracked quest objective."""
from __future__ import annotations

from pathlib import Path

from ok import Logger

from src.combat_input import combat_input
from src.diagnostic_log import record_diagnostic
from src.keybindings import key_for
from src.quest_follow import FollowEngine
from src.quest_session import GuardedInput, QuestInputRefused
from src.quest_vision import (
    PROMPT_OCR_REGION,
    QuestOCRError,
    classify_interaction_prompt,
    find_objective_marker,
    normalize_quest_frame,
    read_objective,
    read_ocr_region,
)
from src.runtime_clock import active_monotonic
from src.story_vision import (
    STORY_OCR_UNAVAILABLE_LABEL,
    STORY_OPTION_CONFIG_KEY,
    STORY_OPTION_PAUSE,
    STORY_OPTIONS_LABEL,
    STORY_OPTIONS_UNCERTAIN_LABEL,
    STORY_WAITING_FOR_PROMPT_LABEL,
)
from src.task_diagnostics import record_poll
from src.task_icons import task_icon
from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.foreground import ForegroundGuard
from src.tasks.fresh_frame import FreshFrameMixin

logger = Logger.get_logger(__name__)

_MARKER_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "assets" / "quest" / "objective_marker.png"

_STORY_BRANCH_LABELS = frozenset({
    STORY_OPTIONS_LABEL,
    STORY_OPTIONS_UNCERTAIN_LABEL,
})
_STORY_ACTIVE_LABELS = frozenset({
    *_STORY_BRANCH_LABELS,
    STORY_WAITING_FOR_PROMPT_LABEL,
    STORY_OCR_UNAVAILABLE_LABEL,
    "waiting_for_skip_confirmation",
    "next",
    "skip",
    "space",
    "advance_dialogue",
    "skip_story",
    "confirm_skip_story",
    "confirm_skip_story_synopsis",
})
_BOOL_KEYS = ("Walk to Objective", "Interact on Arrival", "Skip Story")


class AutoFollowQuestTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Follow the on-screen tracked objective using conservative visual checks."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("quest")
        self.name = "Auto Follow Tracked Quest"
        self.description = (
            "Experimental foreground-only helper that follows the tracked objective on screen. "
            "It reads the objective text and distance, turns toward the marker, walks closer, and "
            "presses the interact key when a matching prompt appears. Dangerous, completed, choice "
            "or unrecognized objectives stop it until it is turned off and on again. It never buys, "
            "consumes, draws, deletes, abandons or changes accounts, and never clicks story choice "
            "options. Story screens are handled by the existing Auto Advance Story logic unless that "
            "task is enabled separately."
        )
        self.trigger_interval = 0.15
        self.decision_frame_timeout = 0.2
        self.default_config.update({
            "_enabled": False,
            "Walk to Objective": True,
            "Interact on Arrival": True,
            "Skip Story": False,
            "Interaction Distance (m)": 4,
            "Action Cooldown (s)": 0.4,
            "Walk Step (s)": 0.45,
        })
        self.config_description.update({
            "Walk to Objective": (
                "Move toward the tracked objective marker when the objective text and distance are readable."
            ),
            "Interact on Arrival": (
                "Press the configured interact key at close range when the prompt matches the objective, "
                "or for a talk target with no other prompt."
            ),
            "Skip Story": (
                "Use story Skip buttons and confirmations while following. Off: only advance story "
                "dialogue with the advance key."
            ),
            "Interaction Distance (m)": (
                "Maximum objective distance in metres for accepting an interaction prompt (1-50; default 4)."
            ),
            "Action Cooldown (s)": (
                "Minimum seconds between follow actions (0-10; default 0.4)."
            ),
            "Walk Step (s)": (
                "How long each forward walking step holds the walk key (0.1-2; default 0.45)."
            ),
        })
        self._engine = FollowEngine()
        self._input = GuardedInput(self, feature="跟随追踪任务")
        self._story_task = None
        self._story_acted_at = float("-inf")
        self._had_foreground = False
        self._logged_halt = ""
        self._story_error_logged = False

    def validate_config(self, key, value):
        if key in _BOOL_KEYS:
            if not isinstance(value, bool):
                return f"{key} must be true or false."
            return None
        if key in ("Interaction Distance (m)", "Action Cooldown (s)", "Walk Step (s)"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"{key} must be a number."
            if key == "Interaction Distance (m)":
                if not 1 <= value <= 50:
                    return "Interaction Distance (m) must be between 1 and 50."
            elif key == "Action Cooldown (s)":
                if not 0 <= value <= 10:
                    return "Action Cooldown (s) must be between 0 and 10 seconds."
            else:
                if not 0.1 <= value <= 2:
                    return "Walk Step (s) must be between 0.1 and 2 seconds."
            return None
        return None

    def enable(self):
        self._engine.reset()
        self._input.release_all("enable")
        self._story_task = None
        self._story_acted_at = float("-inf")
        self._had_foreground = False
        self._logged_halt = ""
        self._story_error_logged = False
        super().enable()

    def disable(self):
        self._input.release_all("disable")
        self._story_task = None
        super().disable()

    def on_destroy(self):
        self._input.release_all("destroy")
        self._story_task = None
        super().on_destroy()

    def _now(self):
        return active_monotonic(self)

    def _read_frame(self):
        return self.frame

    def _ocr_call(self, frame, threshold=0.8):
        return self.ocr(frame=frame, threshold=threshold)

    def _sync_config(self):
        try:
            distance = int(self.config.get("Interaction Distance (m)", 4))
        except (TypeError, ValueError):
            distance = 4
        try:
            cooldown = float(self.config.get("Action Cooldown (s)", 0.4))
        except (TypeError, ValueError):
            cooldown = 0.4
        self._engine.interact_distance = max(1, min(50, distance))
        self._engine.action_cooldown = max(0.0, min(10.0, cooldown))

    def _find_marker(self, normalized):
        template = None
        try:
            if _MARKER_TEMPLATE_PATH.exists():
                template = _MARKER_TEMPLATE_PATH
        except OSError:
            template = None
        return find_objective_marker(normalized, template=template)

    def _read_prompt(self, normalized):
        words = read_ocr_region(self._ocr_call, normalized, PROMPT_OCR_REGION)
        return classify_interaction_prompt(words, key_for("interact"))

    def _trigger_tasks(self):
        try:
            tasks = self.executor.trigger_tasks
        except Exception:
            return ()
        try:
            return tuple(tasks or ())
        except Exception:
            return ()

    def _external_task_enabled(self, class_name):
        for other in self._trigger_tasks():
            if other is self:
                continue
            try:
                names = {base.__name__ for base in type(other).__mro__}
                if class_name in names and bool(getattr(other, "enabled", False)):
                    return str(getattr(other, "name", "") or class_name)
            except Exception:
                continue
        return ""

    def _story_assist(self):
        if self._story_task is None:
            delegate = AutoSkipStoryTask(self.executor, None)
            delegate.config = dict(delegate.default_config)
            delegate._enabled = True
            self._story_task = delegate
        delegate = self._story_task
        try:
            cooldown = float(self.config.get("Action Cooldown (s)", 0.4))
        except (TypeError, ValueError):
            cooldown = 0.4
        delegate.config["Skip Story"] = bool(self.config.get("Skip Story", False))
        delegate.config["Click Cooldown (s)"] = max(0.15, min(10.0, cooldown))
        delegate.config[STORY_OPTION_CONFIG_KEY] = STORY_OPTION_PAUSE
        delegate.config["Match Threshold"] = 0.8
        return delegate

    def _halt_message(self, reason):
        messages = {
            "focus_lost": "Quest follow stopped: the game window lost the foreground.",
            "payment_or_consumption": "Quest follow stopped: the objective or prompt involves payment or consumption.",
            "gacha_or_draw": "Quest follow stopped: the objective or prompt involves drawing.",
            "account_or_login": "Quest follow stopped: the screen involves an account or login page.",
            "agreement_or_consent": "Quest follow stopped: the screen asks for agreement or consent.",
            "destructive_or_irreversible": "Quest follow stopped: the objective involves an irreversible or destructive action.",
            "branch_or_choice": "Quest follow stopped: a branch or choice needs a manual decision.",
            "manual_confirmation_or_action": "Quest follow stopped: the objective needs manual confirmation.",
            "objective_complete": "Quest follow stopped: the tracked objective is complete.",
            "manual_combat": "Quest follow stopped: a combat objective needs the combat assist.",
            "unsupported_objective": "Quest follow stopped: the objective wording is not a supported walk or talk command.",
            "no_progress": "Quest follow stopped: the objective distance did not improve.",
            "cannot_align_marker": "Quest follow stopped: the objective marker could not be aligned.",
            "camera_error": "Quest follow stopped: the camera could not be turned safely.",
        }
        return messages.get(reason, f"Quest follow stopped: {reason}")

    def _halt(self, reason, message=None):
        self._engine.halt(reason)
        self._input.release_all(reason)
        if self._logged_halt != reason:
            self._logged_halt = reason
            text = message or self._halt_message(reason)
            self.info_set("Quest Follow", f"Stopped: {reason}")
            self.log_info(text, notify=True)

    def _note_halt(self, reason):
        self._halt(reason)

    def run(self):
        if self._engine.halted:
            return False
        if not combat_input.can_drive(self):
            record_poll(self, "combat_input_owned", interval=1.0)
            return False
        if not self._input.foreground():
            self._input.release_all("not_foreground")
            paused = getattr(self.executor, "paused", False) is True
            if self._had_foreground and not paused:
                self._halt("focus_lost")
            record_poll(self, "not_foreground", interval=1.0)
            return False
        guard = self._input.guard()
        if not guard.ok:
            self._input.release_all(guard.code)
            self._engine.reset_stability()
            record_poll(self, guard.code, interval=1.0, detail=guard.detail)
            return False
        self._had_foreground = True
        self._sync_config()

        frame = self._read_frame()
        if frame is None:
            self._engine.reset_stability()
            record_poll(self, "no_frame", interval=1.0)
            return False
        now = self._now()

        if self._external_task_enabled("AutoSkipStoryTask"):
            record_poll(self, "story_handled_externally", interval=2.0)
        else:
            if now - self._story_acted_at < max(1.0, self._engine.action_cooldown + 0.5):
                record_poll(self, "story_recovery", interval=0.5)
                return False
            try:
                story = self._story_assist()
                acted = bool(story.run())
            except Exception as error:
                if not self._story_error_logged:
                    self._story_error_logged = True
                    record_poll(self, "story_error", error=f"{type(error).__name__}: {error}")
                return False
            label = str(getattr(story, "last_decision_label", "") or "")
            if acted:
                self._story_acted_at = now
                self._engine.reset_stability()
                self.info_set("Quest Follow", f"Story: {label or 'handled'}")
                return True
            if label in _STORY_BRANCH_LABELS:
                self._halt("branch_or_choice")
                return False
            if label in _STORY_ACTIVE_LABELS:
                self._engine.reset_stability()
                record_poll(self, "story_active", interval=1.0, label=label)
                return False

        try:
            normalized = normalize_quest_frame(frame)
        except (ValueError, TypeError) as error:
            self._engine.reset_stability()
            record_poll(self, "invalid_frame", error=str(error))
            return False
        try:
            objective = read_objective(self._ocr_call, normalized)
        except QuestOCRError as error:
            self._engine.reset_stability()
            record_poll(self, "objective_ocr_failed", error=str(error))
            return False

        prompt_label = ""
        prompt_present = False
        try:
            distance = objective.distance
        except Exception:
            distance = None
        if (
            isinstance(distance, (int, float))
            and 0 <= distance <= self._engine.interact_distance + 2
        ):
            try:
                hint = self._read_prompt(normalized)
            except QuestOCRError as error:
                record_poll(self, "prompt_ocr_failed", error=str(error))
                hint = None
            if hint is not None:
                if hint.kind == "blocked":
                    self._halt(hint.reason or "blocked_interaction_prompt")
                    return False
                if hint.kind == "interact":
                    prompt_label = hint.label
                prompt_present = bool(hint.kind or hint.label)

        marker = self._find_marker(normalized)
        decision = self._engine.decide(
            objective=objective,
            marker=marker,
            prompt_label=prompt_label,
            prompt_present=prompt_present,
            now=now,
            allow_walk=bool(self.config.get("Walk to Objective", True)),
            allow_interact=bool(self.config.get("Interact on Arrival", True)),
        )
        if decision.action == "stop":
            self._note_halt(decision.reason)
            return False
        if decision.action == "idle":
            record_poll(self, decision.reason, interval=0.5,
                        objective=objective.name, distance=decision.distance)
            return False
        if decision.action == "interact":
            key = key_for("interact")
            if not self._input.press_key(key, down_time=0.06, after_sleep=0.05):
                record_poll(self, "interact_refused", objective=objective.name)
                return False
            record_diagnostic(
                self, "acted", action="interact", key=key,
                objective=objective.name, label=decision.label,
                distance=decision.distance, reason=decision.reason,
            )
            self.info_set("Quest Follow", f"Interact: {objective.name}")
            self.log_info(
                f"Quest follow: pressed {key} for objective '{objective.name}' "
                f"({decision.label or decision.reason})."
            )
            return True
        if decision.action in ("turn_left", "turn_right"):
            direction = "right" if decision.action == "turn_right" else "left"
            step = decision.turn_step if direction == "right" else -decision.turn_step
            try:
                self._input.turn(direction, step)
            except QuestInputRefused as error:
                self._input.release_all(error.code)
                record_poll(self, "turn_refused", detail=error.detail)
                return False
            except RuntimeError as error:
                self._input.release_all("camera_error")
                self._halt("camera_error", f"Quest follow stopped: {error}")
                return False
            record_diagnostic(
                self, "acted", action=decision.action, step=step,
                objective=objective.name, marker_x=decision.marker_x,
                distance=decision.distance,
            )
            self.info_set("Quest Follow", f"{decision.action}: {objective.name}")
            return True
        if decision.action in ("walk", "near"):
            try:
                seconds = float(self.config.get("Walk Step (s)", 0.45))
            except (TypeError, ValueError):
                seconds = 0.45
            seconds = max(0.1, min(2.0, seconds))
            key = key_for("walk")
            if not self._input.hold_key(key, seconds):
                record_poll(self, "walk_refused", objective=objective.name)
                return False
            record_diagnostic(
                self, "acted", action=decision.action, key=key, seconds=seconds,
                objective=objective.name, marker_x=decision.marker_x,
                distance=decision.distance,
            )
            self.info_set("Quest Follow", f"{decision.action}: {objective.name}")
            return True
        return False


__all__ = ["AutoFollowQuestTask"]
