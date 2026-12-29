"""Standalone manual bounty investigation for the Simplified Chinese UI."""
from __future__ import annotations

from ok import Logger

from src.bounty.navigation import BountyNavigator, BountySession
from src.bounty.runner import BountyRunner
from src.bounty.rules import SCOPE_ALL, SCOPE_SMALL_ONLY, SCOPES
from src.bounty.vision import BountyVision
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)


class AutoBountyTask(ForegroundGuard, MyBaseTask):
    """Manually start a foreground-only loop over the in-game bounty case file."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.support_schedule_task = True
        self.icon = task_icon("bounty")
        self.name = "Auto Bounty"
        self.description = (
            "Manual, foreground-only bounty assistant for the Simplified Chinese "
            "game UI. From a bounty case file with no held target, it tracks and "
            "clears accepted targets by teleporting, walking to the objective, "
            "fighting simplified combat or finding observation clues and finishing "
            "the dialogue, then picks another bounty from the board. The Bounty "
            "Scope setting can limit a run to prerequisite small nodes only. It "
            "does not consume the daily training allowance or touch training settings. "
            "Keep the game visible and unobstructed; pause or stop the task to "
            "interrupt it safely."
        )
        self.default_config.update({
            "Max Bounties": 0,
            "Wait for Board Refresh": True,
            "Skip Bounties": "",
            "Bounty Scope": SCOPE_ALL,
            "Combat Timeout (seconds)": 600,
        })
        self.config_description.update({
            "Max Bounties": (
                "How many bounties to complete in this run. 0 means keep going "
                "until the bounty board has no acceptable poster."
            ),
            "Wait for Board Refresh": (
                "When the bounty case file has no held target and the board is "
                "empty or only has skipped posters, wait for the board to refresh "
                "(up to 360 seconds) instead of ending the run."
            ),
            "Skip Bounties": (
                "Comma-, semicolon- or space-separated words in bounty names to "
                "skip when choosing a poster. Leave empty to accept any bounty."
            ),
            "Bounty Scope": (
                "All clears prerequisite nodes and then the central big bounty. "
                "Small Only clears prerequisite small nodes only, never tracks "
                "the central big target, and safely skips posters or nodes whose "
                "scope cannot be determined."
            ),
            "Combat Timeout (seconds)": (
                "Maximum time for one simplified combat, from 10 to 900 seconds. "
                "When it expires the task stops fighting and releases attack keys."
            ),
        })
        self.config_type.update({
            "Bounty Scope": {"options": [SCOPE_ALL, SCOPE_SMALL_ONLY]},
        })
        self.last_result = None
        self.last_error = None

    def _publish_result(self, message):
        setter = getattr(self, "info_set", None)
        if callable(setter):
            try:
                setter("Task Result", message)
            except Exception:
                pass
    def validate_config(self, key, value):
        if key == "Bounty Scope" and value not in SCOPES:
            return "Bounty Scope must be All or Small Only."
        return None

    def run(self):
        self.last_result = None
        self.last_error = None
        try:
            session = BountySession(self)
            navigator = BountyNavigator(session, BountyVision(self))
            runner = BountyRunner(navigator)
            result = runner.run()
            self.last_result = result
            message = f"Auto Bounty: {result.reason}; completed {len(result.completed)}."
            self.log_info(message)
            for title in result.completed:
                self.log_info(f"Completed bounty: {title}")
            self._publish_result(message)
            return True
        except Exception as error:
            self.last_error = str(error)
            if "停止" in str(error):
                message = f"Auto Bounty stopped: {error}"
                self.log_info(message)
                self._publish_result(message)
            else:
                message = f"Auto Bounty failed: {error}"
                logger.warning(message)
                self.log_error(message)
                self._publish_result(message)
            return False


__all__ = ["AutoBountyTask"]
