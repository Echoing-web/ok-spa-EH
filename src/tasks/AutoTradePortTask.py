"""Opt-in Silver-Coin whitelist exchange task for Trade Port / Insider Exchange."""
from __future__ import annotations

from ok import Logger

from src.daily_rewards import TaskRewardsSession
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask
from src.tradeport import TradePortRunner
from src.tradeport_rules import (
    min_reserve_value,
    normalize_preset,
)

logger = Logger.get_logger(__name__)


class AutoTradePortTask(ForegroundGuard, MyBaseTask):
    """Read-only preview by default; opt in to buy whitelisted Silver items."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.support_schedule_task = True
        self.icon = task_icon("tradeport")
        self.name = "Trade Port Exchange (Silver)"
        self.description = (
            "Opt-in Silver Coin shopping helper for the 银河商港 / 内幕交换 page "
            "in the Simplified Chinese game UI. By default it is read-only: it "
            "navigates to the Trade Port, checks the selected whitelist preset "
            "and reports prices, stock and Silver balance without clicking "
            "Confirm. Enable Allow Silver Purchases to buy one unit of each "
            "eligible whitelisted item per run, up to Max Purchases Per Run, "
            "only when the modal is 道具详情, the item is whitelisted, stock "
            "remains and the post-purchase Silver balance stays at or above "
            "Minimum Silver Reserve. Paid currency, top-up and paid-shop "
            "keywords abort immediately. Every purchase click is recorded in "
            "the pending-charge ledger first and only a verified Silver balance "
            "decrease settles it; an unconfirmed result stops the task and "
            "blocks further Trade Port purchases until manually reviewed. "
            "Requires a 16:9 foreground game window and manual start."
        )
        self.default_config.update({
            "Allow Silver Purchases": False,
            "Trade Port Items": "recommended",
            "Minimum Silver Reserve": "100000",
            "Max Purchases Per Run": 12,
        })
        self.config_description.update({
            "Allow Silver Purchases": (
                "Explicit opt-in for actual purchases. While off, the task only "
                "opens item details, reports price, stock and balance, and "
                "cancels every modal; it never clicks Confirm."
            ),
            "Trade Port Items": (
                "Whitelist preset: recommended checks Reactor Crystals and Keys; "
                "all_mats adds EXP books and bookmarks; all_with_gifts adds all "
                "whitelisted materials and gifts; gifts_only checks gifts only. "
                "Paid items and paid currency are never included."
            ),
            "Minimum Silver Reserve": (
                "Minimum Silver Coins that must remain after a purchase: 0 "
                "(no reserve), 100000 (default) or 250000. Purchases that would "
                "drop the balance below this floor are skipped."
            ),
            "Max Purchases Per Run": (
                "Maximum verified purchases in one run, from 1 to 12. Each "
                "distinct visible item is attempted at most once per run and "
                "one unit is bought per purchase."
            ),
        })
        self.config_type.update({
            "Trade Port Items": {
                "options": ["recommended", "all_mats", "all_with_gifts", "gifts_only"],
            },
            "Minimum Silver Reserve": {"options": ["0", "100000", "250000"]},
            "Max Purchases Per Run": {"min": 1, "max": 12},
        })
        self.last_report = None

    def validate_config(self, key, value):
        if key == "Allow Silver Purchases":
            if not isinstance(value, bool):
                return "Allow Silver Purchases must be true or false."
            return None
        if key == "Trade Port Items":
            if normalize_preset(value) is None:
                return (
                    "Unknown Trade Port item preset. Choose recommended, "
                    "all_mats, all_with_gifts or gifts_only."
                )
            return None
        if key == "Minimum Silver Reserve":
            if min_reserve_value(value) is None:
                return "Minimum Silver Reserve must be 0, 100000 or 250000."
            return None
        if key == "Max Purchases Per Run":
            if (isinstance(value, bool) or not isinstance(value, int)
                    or not 1 <= value <= 12):
                return "Max Purchases Per Run must be an integer from 1 to 12."
            return None
        return None

    @staticmethod
    def _summary(result):
        outcome = result.get("outcome", "failed")
        purchased = len(result.get("purchased") or ())
        previewed = len(result.get("previewed") or ())
        skipped = len(result.get("skipped") or ())
        spent = result.get("spent", 0)
        if outcome == "preview":
            base = (
                f"Trade Port preview finished: checked {previewed} item(s), "
                "purchases are disabled; no Confirm click was sent."
            )
        elif outcome == "completed":
            base = (
                f"Trade Port purchase finished: verified {purchased} purchase(s), "
                f"spent {spent} Silver, skipped {skipped} item(s)."
            )
        elif outcome == "blocked_paid":
            base = "Trade Port stopped: a paid-currency or top-up keyword was detected."
        elif outcome == "unconfirmed":
            base = (
                "Trade Port stopped: purchase receipt was not confirmed; pending "
                "record kept, no retry was sent."
            )
        elif outcome == "blocked":
            base = "Trade Port was blocked; no unconfirmed input was sent."
        elif outcome == "stopped":
            base = "Trade Port stopped."
        else:
            base = "Trade Port failed."
        reason = str(result.get("reason") or "").strip()
        return f"{base} {reason}" if reason else base

    def run(self):
        try:
            runner = TradePortRunner(
                TaskRewardsSession(self),
                allow_purchases=self.config.get("Allow Silver Purchases", False),
                items=self.config.get("Trade Port Items", "recommended"),
                min_reserve=self.config.get("Minimum Silver Reserve", "100000"),
                max_purchases=self.config.get("Max Purchases Per Run", 12),
            )
            result = runner.run()
            self.last_report = result
            summary = self._summary(result)
            ok = (
                result.get("outcome") in ("completed", "preview")
                and bool(result.get("returned_home"))
            )
            self.info_set("Task Result", summary)
            if ok:
                self.log_info(summary, notify=True)
            else:
                self.log_warning(summary)
                self.capture_failure(
                    summary,
                    code=f"tradeport_{result.get('outcome', 'failed')}",
                    error=result.get("reason") or summary,
                    details={
                        "outcome": result.get("outcome"),
                        "returned_home": result.get("returned_home"),
                        "allow_purchases": result.get("allow_purchases"),
                        "purchased": list(result.get("purchased") or ()),
                        "previewed": list(result.get("previewed") or ()),
                        "skipped": list(result.get("skipped") or ()),
                        "notes": list(result.get("notes") or ()),
                    },
                )
            return ok
        except Exception as error:
            logger.exception(error)
            summary = f"Trade Port stopped after {type(error).__name__}: {error}"
            self.info_set("Task Result", summary)
            self.log_warning(summary)
            self.capture_failure(
                summary, code="tradeport_error", error=str(error),
                details={"exception": type(error).__name__},
            )
            return False


__all__ = ["AutoTradePortTask"]
