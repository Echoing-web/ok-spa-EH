"""Experimental trigger task: opening / prologue assistance."""
from __future__ import annotations

from ok import Logger

from src.battle_vision import find_combat_hud
from src.combat_input import combat_input
from src.diagnostic_log import record_diagnostic
from src.keybindings import key_for
from src.prologue_assist import PrologueTracker
from src.quest_session import GuardedInput
from src.quest_vision import (
    PROMPT_OCR_REGION,
    QUEST_HEIGHT,
    QUEST_WIDTH,
    TUTORIAL_OCR_REGION,
    QuestOCRError,
    classify_interaction_prompt,
    classify_tutorial,
    normalize_quest_frame,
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
    StoryVision,
    normalize_story_frame,
    story_gray,
)
from src.task_diagnostics import record_poll
from src.task_icons import task_icon
from src.tasks.AutoBattleTask import AutoBattleTask
from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.foreground import ForegroundGuard
from src.tasks.fresh_frame import FreshFrameMixin

logger = Logger.get_logger(__name__)

STORY_HANDLING_OFF = "Off"
STORY_HANDLING_ADVANCE = "Advance Dialogue"
STORY_HANDLING_SKIP = "Skip Story"
STORY_HANDLING_MODES = (
    STORY_HANDLING_OFF,
    STORY_HANDLING_ADVANCE,
    STORY_HANDLING_SKIP,
)
_BOOL_KEYS = ("Turn Tutorial Pages", "Interact Prompts", "Auto Grapple", "Combat Assist")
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


class AutoPrologueAssistTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Conservative opening helper reusing existing story and combat logic."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("prologue")
        self.name = "Auto Prologue Assist"
        self.description = (
            "Experimental foreground-only opening assistant for a tracked main or story quest. It can "
            "advance or skip story through the existing Auto Advance Story logic, turn OCR-recognized "
            "tutorial pages, reuse Auto Battle for simplified combat, press the interact key for "
            "recognized open-world interaction or grapple prompts, and pause on branch choices. It "
            "never creates or resets accounts, never buys, consumes, draws or deletes, and stops on "
            "unconfirmed or unsafe pages. Tutorial and prompt recognition are conservative OCR fallbacks "
            "and are not calibrated on live screenshots; English recognition is uncalibrated."
        )
        self.trigger_interval = 0.2
        self.decision_frame_timeout = 0.2
        self.default_config.update({
            "_enabled": False,
            "Story Handling": STORY_HANDLING_OFF,
            "Turn Tutorial Pages": True,
            "Interact Prompts": True,
            "Auto Grapple": False,
            "Combat Assist": True,
            "Action Cooldown (s)": 0.8,
        })
        self.config_description.update({
            "Story Handling": (
                "How story dialogue is handled. Off: no story input. Advance Dialogue: reuse the advance "
                "key on dialogue screens. Skip Story: reuse Skip buttons and confirmations. Choice menus "
                "always pause for manual selection."
            ),
            "Turn Tutorial Pages": (
                "Use OCR context and a recognized Next/Finish button to turn page tutorials. This fallback "
                "is not calibrated on live tutorial layouts."
            ),
            "Interact Prompts": (
                "Press the interact key when the open-world HUD, keycap and a recognized interaction label "
                "are all visible."
            ),
            "Auto Grapple": (
                "Press the interact key for a recognized grapple prompt in the open world. Off by default "
                "because the prompt fallback is uncalibrated."
            ),
            "Combat Assist": (
                "Reuse the existing Auto Battle simplified-combat logic while no Auto Battle task is "
                "enabled. Turn off to leave combat fully manual."
            ),
            "Action Cooldown (s)": (
                "Minimum seconds between tutorial, prompt and reused story actions (0-10; default 0.8)."
            ),
        })
        self.config_type.update({
            "Story Handling": {"options": list(STORY_HANDLING_MODES)},
        })
        self._tracker = PrologueTracker()
        self._input = GuardedInput(self, feature="开荒辅助")
        self._story_vision = StoryVision()
        self._story_task = None
        self._combat_task = None
        self._story_acted_at = float("-inf")
        self._had_foreground = False
        self._logged_halt = ""
        self._story_error_logged = False
        self._combat_error_logged = False

    def validate_config(self, key, value):
        if key == "Story Handling":
            if value not in STORY_HANDLING_MODES:
                return "Story Handling must be Off, Advance Dialogue or Skip Story."
            return None
        if key in _BOOL_KEYS:
            if not isinstance(value, bool):
                return f"{key} must be true or false."
            return None
        if key == "Action Cooldown (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "Action Cooldown (s) must be a number."
            if not 0 <= value <= 10:
                return "Action Cooldown (s) must be between 0 and 10 seconds."
            return None
        return None

    def enable(self):
        self._tracker.reset()
        self._input.release_all("enable")
        self._story_task = None
        self._dispose_combat_assist()
        self._story_acted_at = float("-inf")
        self._had_foreground = False
        self._logged_halt = ""
        self._story_error_logged = False
        self._combat_error_logged = False
        super().enable()

    def disable(self):
        self._input.release_all("disable")
        self._dispose_combat_assist()
        self._story_task = None
        super().disable()

    def on_destroy(self):
        self._input.release_all("destroy")
        self._dispose_combat_assist()
        self._story_task = None
        super().on_destroy()

    def _dispose_combat_assist(self):
        delegate = self._combat_task
        self._combat_task = None
        if delegate is None:
            return
        try:
            delegate.on_destroy()
        except Exception:
            logger.warning("could not dispose internal prologue combat delegate", exc_info=True)

    def _now(self):
        return active_monotonic(self)

    def _read_frame(self):
        return self.frame

    def _ocr_call(self, frame, threshold=0.8):
        return self.ocr(frame=frame, threshold=threshold)

    def _story_mode(self):
        mode = self.config.get("Story Handling", STORY_HANDLING_OFF)
        return mode if mode in STORY_HANDLING_MODES else STORY_HANDLING_OFF

    def _action_cooldown(self):
        try:
            value = float(self.config.get("Action Cooldown (s)", 0.8))
        except (TypeError, ValueError):
            value = 0.8
        return max(0.0, min(10.0, value))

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

    def _story_assist(self, mode):
        if self._story_task is None:
            delegate = AutoSkipStoryTask(self.executor, None)
            delegate.config = dict(delegate.default_config)
            delegate._enabled = True
            self._story_task = delegate
        delegate = self._story_task
        delegate.config["Skip Story"] = mode == STORY_HANDLING_SKIP
        delegate.config["Click Cooldown (s)"] = max(0.15, self._action_cooldown())
        delegate.config[STORY_OPTION_CONFIG_KEY] = STORY_OPTION_PAUSE
        delegate.config["Match Threshold"] = 0.8
        return delegate

    def _combat_assist(self):
        if self._combat_task is None:
            delegate = AutoBattleTask(self.executor, None)
            delegate.config = dict(delegate.default_config)
            delegate.config["_enabled"] = True
            delegate._enabled = True
            delegate.on_create()
            self._combat_task = delegate
        return self._combat_task

    def _is_exploration(self, frame):
        try:
            normalized = normalize_story_frame(frame)
            result = self._story_vision.scan(story_gray(normalized), skip_enabled=False)
            return bool(result.exploration)
        except Exception as error:
            record_poll(
                self, "exploration_scan_failed",
                error=f"{type(error).__name__}: {error}",
            )
            return False

    def _combat_hud_present(self, frame):
        try:
            return find_combat_hud(frame) is not None
        except Exception:
            return False

    def _confirm_click(self):
        decision = self._input.guard()
        if not decision.ok:
            return False
        return not self._tracker.halted

    def _halt_message(self, reason):
        messages = {
            "focus_lost": "Prologue assist stopped: the game window lost the foreground.",
            "branch_or_choice": "Prologue assist stopped: a branch or choice needs a manual decision.",
            "payment_or_consumption": "Prologue assist stopped: the screen involves payment or consumption.",
            "gacha_or_draw": "Prologue assist stopped: the screen involves drawing.",
            "account_or_login": "Prologue assist stopped: the screen involves an account or login page.",
            "agreement_or_consent": "Prologue assist stopped: the screen asks for agreement or consent.",
            "destructive_or_irreversible": "Prologue assist stopped: the screen involves an irreversible or destructive action.",
            "tutorial_unconfirmed": "Prologue assist stopped: the tutorial page did not change after repeated clicks.",
            "prompt_unconfirmed": "Prologue assist stopped: the interaction prompt did not clear after repeated presses.",
            "multiple_tutorial_buttons": "Prologue assist stopped: more than one tutorial button was visible.",
        }
        return messages.get(reason, f"Prologue assist stopped: {reason}")

    def _halt(self, reason, message=None):
        self._tracker.halt(reason)
        self._input.release_all(reason)
        if self._logged_halt != reason:
            self._logged_halt = reason
            text = message or self._halt_message(reason)
            self.info_set("Prologue Assist", f"Stopped: {reason}")
            self.log_info(text, notify=True)

    def _note_halt(self, reason):
        self._halt(reason)

    def run(self):
        if self._tracker.halted:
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
            record_poll(self, guard.code, interval=1.0, detail=guard.detail)
            return False
        self._had_foreground = True

        frame = self._read_frame()
        if frame is None:
            record_poll(self, "no_frame", interval=1.0)
            return False
        now = self._now()
        cooldown = self._action_cooldown()

        # 1. Story handling reuses the existing Auto Advance Story task.
        mode = self._story_mode()
        if mode != STORY_HANDLING_OFF and not self._external_task_enabled("AutoSkipStoryTask"):
            if now - self._story_acted_at < max(1.0, cooldown + 0.3):
                record_poll(self, "story_recovery", interval=0.5)
                return False
            try:
                story = self._story_assist(mode)
                acted = bool(story.run())
            except Exception as error:
                if not self._story_error_logged:
                    self._story_error_logged = True
                    record_poll(self, "story_error", error=f"{type(error).__name__}: {error}")
                return False
            label = str(getattr(story, "last_decision_label", "") or "")
            if acted:
                self._story_acted_at = now
                self.info_set("Prologue Assist", f"Story: {label or 'handled'}")
                return True
            if label in _STORY_BRANCH_LABELS:
                self._halt("branch_or_choice")
                return False
            if label in _STORY_ACTIVE_LABELS:
                record_poll(self, "story_active", interval=1.0, label=label)
                return False

        try:
            normalized = normalize_quest_frame(frame)
        except (ValueError, TypeError) as error:
            record_poll(self, "invalid_frame", error=str(error))
            return False

        # 2. Page tutorials use a conservative OCR fallback.
        if bool(self.config.get("Turn Tutorial Pages", True)):
            try:
                words = read_ocr_region(self._ocr_call, normalized, TUTORIAL_OCR_REGION)
            except QuestOCRError as error:
                record_poll(self, "tutorial_ocr_failed", error=str(error))
                return False
            action = classify_tutorial(words)
            decision = self._tracker.observe_tutorial(action, now, cooldown=cooldown)
            if decision.action == "stop":
                self._note_halt(decision.reason)
                return False
            if decision.action == "click_tutorial":
                if not self._input.click_relative(
                    decision.x / float(QUEST_WIDTH),
                    decision.y / float(QUEST_HEIGHT),
                    recheck=self._confirm_click,
                ):
                    record_poll(self, "tutorial_click_refused", label=decision.label)
                    return False
                record_diagnostic(
                    self, "acted", action="tutorial_page",
                    label=decision.label, x=decision.x, y=decision.y,
                )
                self.info_set("Prologue Assist", f"Tutorial: {decision.label}")
                self.log_info(f"Prologue assist: clicked tutorial button '{decision.label}'.")
                return True
            if action is not None:
                record_poll(self, decision.reason or "tutorial_wait", interval=0.5,
                            label=decision.label)
                return False

        # 3. Combat assistance reuses the existing Auto Battle task policy.
        if bool(self.config.get("Combat Assist", True)):
            external_battle = self._external_task_enabled("AutoBattleTask")
            if external_battle:
                self._dispose_combat_assist()
                if self._combat_hud_present(frame):
                    record_poll(self, "combat_handled_externally", interval=1.0)
                    return False
            else:
                if combat_input.is_prompt_response_active():
                    record_poll(self, "prompt_response_active", interval=0.5)
                    return False
                try:
                    combat = self._combat_assist()
                    acted = bool(combat.run())
                except Exception as error:
                    if not self._combat_error_logged:
                        self._combat_error_logged = True
                        record_poll(self, "combat_error", error=f"{type(error).__name__}: {error}")
                    return False
                if acted:
                    self.info_set("Prologue Assist", "Combat")
                    return True
                if self._combat_hud_present(frame):
                    record_poll(self, "combat_active", interval=0.5)
                    return False

        # 4. Open-world grapple / interact prompts.
        allow_interact = bool(self.config.get("Interact Prompts", True))
        allow_grapple = bool(self.config.get("Auto Grapple", False))
        if not (allow_interact or allow_grapple):
            return False
        if combat_input.is_prompt_response_active():
            record_poll(self, "prompt_response_active", interval=0.5)
            return False
        if not self._is_exploration(frame):
            record_poll(self, "not_exploration", interval=1.0)
            return False
        if self._combat_hud_present(frame):
            record_poll(self, "combat_hud_blocks_prompt", interval=0.5)
            return False
        try:
            words = read_ocr_region(self._ocr_call, normalized, PROMPT_OCR_REGION)
        except QuestOCRError as error:
            record_poll(self, "prompt_ocr_failed", error=str(error))
            return False
        interact_key = key_for("interact")
        hint = classify_interaction_prompt(words, interact_key)
        allowed = bool(
            (hint.kind == "interact" and allow_interact)
            or (hint.kind == "grapple" and allow_grapple)
        )
        decision = self._tracker.observe_prompt(
            hint, now, allowed=allowed, cooldown=cooldown,
        )
        if decision.action == "stop":
            self._note_halt(decision.reason)
            return False
        if decision.action in ("press_interact", "press_grapple"):
            if not self._input.press_key(interact_key, down_time=0.06, after_sleep=0.05):
                record_poll(self, "prompt_press_refused", label=decision.label)
                return False
            record_diagnostic(
                self, "acted", action=decision.action, key=interact_key,
                label=decision.label,
            )
            self.info_set("Prologue Assist", f"Prompt: {decision.label}")
            self.log_info(
                f"Prologue assist: pressed {interact_key} for "
                f"{'grapple' if decision.action == 'press_grapple' else 'interact'} "
                f"prompt '{decision.label}'."
            )
            return True
        record_poll(self, decision.reason or "prompt_wait", interval=0.5,
                    label=decision.label)
        return False


__all__ = [
    "AutoPrologueAssistTask", "STORY_HANDLING_ADVANCE", "STORY_HANDLING_MODES",
    "STORY_HANDLING_OFF", "STORY_HANDLING_SKIP",
]
