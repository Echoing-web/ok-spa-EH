"""Manual daily newspaper publishing task for the Simplified Chinese UI."""
from __future__ import annotations

from ok import Logger

from src.daily_rewards import TaskRewardsSession
from src.newspaper import NewspaperRunner
from src.newspaper_rules import normalize_strategy
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)


class AutoNewspaperTask(ForegroundGuard, MyBaseTask):
    """Fill the four newspaper layout slots and publish the daily issue."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.support_schedule_task = True
        self.icon = task_icon("newspaper")
        self.name = "Daily Newspaper"
        self.description = (
            "Open the Newspaper (发报) page from the Esc menu, drag up to four "
            "candidate news cards into the four blank layout slots, deliver the "
            "plate, confirm publication and return to the world after receiving "
            "the free daily reward. Auto Synergy Fill reads explicit candidate "
            "synergy score markers and selects the highest-scoring candidate "
            "only when its drag origin is calibrated; when the best candidate "
            "has no calibrated origin it stops without dragging, and when no "
            "clear score difference is visible it falls back to the verified "
            "four-slot main-first top-candidate order and records the basis in "
            "the log and pending record. Quick Top Fill ignores candidate "
            "scores and always drags the verified top candidate through the "
            "four-slot order. Requires the Simplified Chinese UI, a 16:9 "
            "foreground game window and manual start. The task stops without "
            "further input on unrecognized pages, when no news is available, "
            "when the publish button is not uniquely recognized, or when a "
            "result is unconfirmed. The publish click is recorded in the "
            "pending-charge ledger first with the strategy, layout source and "
            "selected steps, and an unconfirmed publication is never retried "
            "automatically."
        )
        self.default_config.update({
            "Newspaper Strategy": "auto_synergy",
        })
        self.config_description.update({
            "Newspaper Strategy": (
                "auto_synergy (Auto Synergy Fill) is the default: it picks the "
                "highest-scoring visible candidate when explicit distinct "
                "synergy score markers exist and every chosen drag origin is "
                "calibrated; it stops without dragging if the highest-scoring "
                "candidate has no calibrated origin, and falls back to the "
                "verified four-slot main-first top-candidate order with a "
                "logged reason when no clear score difference is visible. "
                "quick_fill (Quick Top Fill) ignores candidate scores and "
                "always drags the verified top candidate through the four-slot "
                "order. Both stop immediately when the candidate panel shows "
                "no more news and never click an unconfirmed publish button."
            ),
        })
        self.config_type.update({
            "Newspaper Strategy": {"options": ["auto_synergy", "quick_fill"]},
        })
        self.last_report = None

    def validate_config(self, key, value):
        if key == "Newspaper Strategy":
            if normalize_strategy(value) is None:
                return (
                    "Unknown newspaper strategy. Choose auto_synergy or quick_fill."
                )
            return None
        return None

    @staticmethod
    def _summary(result):
        outcome = result.get("outcome", "failed")
        base = {
            "published": "Daily Newspaper finished: issue published and receipt verified.",
            "already_published": "Daily Newspaper: today's issue is already published.",
            "incomplete": "Daily Newspaper stopped: the layout could not be completed without more news.",
            "unconfirmed": "Daily Newspaper stopped: publication result was not confirmed; pending record kept, not retried.",
            "blocked": "Daily Newspaper was blocked; no unconfirmed input was sent.",
            "stopped": "Daily Newspaper stopped.",
            "failed": "Daily Newspaper failed.",
        }.get(outcome, "Daily Newspaper failed.")
        reason = str(result.get("reason") or "").strip()
        if reason and outcome not in ("published", "already_published"):
            return f"{base} {reason}"
        if reason and outcome in ("published", "already_published"):
            return f"{base} {reason}"
        return base

    def run(self):
        result = None
        try:
            runner = NewspaperRunner(
                TaskRewardsSession(self),
                strategy=self.config.get("Newspaper Strategy", "auto_synergy"),
            )
            result = runner.run()
            self.last_report = result
            summary = self._summary(result)
            ok = (
                result.get("outcome") in ("published", "already_published")
                and bool(result.get("returned_home"))
            )
            self.info_set("Task Result", summary)
            if ok:
                self.log_info(summary, notify=True)
            else:
                self.log_warning(summary)
                self.capture_failure(
                    summary,
                    code=f"newspaper_{result.get('outcome', 'failed')}",
                    error=result.get("reason") or summary,
                    details={
                        "outcome": result.get("outcome"),
                        "returned_home": result.get("returned_home"),
                        "published": result.get("published"),
                        "notes": list(result.get("notes") or ()),
                    },
                )
            return ok
        except Exception as error:
            logger.exception(error)
            summary = f"Daily Newspaper stopped after {type(error).__name__}: {error}"
            self.info_set("Task Result", summary)
            self.log_warning(summary)
            self.capture_failure(
                summary, code="newspaper_error", error=str(error),
                details={"exception": type(error).__name__},
            )
            return False


__all__ = ["AutoNewspaperTask"]
