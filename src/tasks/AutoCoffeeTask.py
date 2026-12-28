"""Coffee Workshop automation (ported from silverpalace-auto's coffee.py)."""
from __future__ import annotations

import uuid

from ok import Logger

from src.claim_budget import ClaimBudget, valid_limit
from src.activity_nav import NavigationError, ensure_ready
from src.coffee.adapter import CoffeeSession
from src.coffee.engine import CoffeeEngine, CoffeeExit
from src.coffee.navigation import leave_workshop
from src.coffee import options as coffee_options
from src.diagnostic_log import record_diagnostic
from src.tasks.MyBaseTask import MyBaseTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.task_control import is_task_cancel

logger = Logger.get_logger(__name__)

_LEVEL_HELP = (
    "Daily/Fast level selection: Auto = Daily unstarred progression and Fast "
    "理论与实践; Highest Unlocked or Level 1–7 selects a fixed level. Peak ignores it."
)
_MAX_RUNS_HELP = (
    "Maximum shifts/rounds to start in this run (0–99). Zero runs until the "
    "claim limit or stamina stops the task."
)
_RESERVE_HELP = (
    "Idle stamina kept unspent (0–300). Above zero, each claim verifies fresh "
    "OCR balance and cost and stops before claiming if the reserve would be "
    "crossed or readings are incomplete."
)
_REFILL_HELP = (
    "Explicit opt-in to use owned 行程计划表 items only when idle stamina is "
    "short. Default off. The built-in session checks the 空闲行程补充 modal text, "
    "buttons, owned count, stamina before/after and receipt; any unknown page, "
    "forbidden item (反应釜晶体/哲人石/paid), ambiguous quantity or missing "
    "receipt cancels and stops without spending. OCR regions and guard text "
    "are configurable and still need live calibration; stamina is never bought."
)
_NAV_HELP = (
    "Enter and Stay navigates to the workshop if needed and stops on the final "
    "screen; Enter and Exit also runs the safe exit adapter after a verified "
    "finish; Lobby Only never navigates and requires starting inside the workshop."
)
_TIMEOUT_HELP = (
    "Maximum total run time in seconds (60–86400); on expiry the task stops "
    "and releases held input."
)


class AutoCoffeeTask(ForegroundGuard, MyBaseTask):
    """One foreground-only Coffee Workshop session in the selected mode."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Opt in to the framework's opt-in Windows Task Scheduler integration.
        self.support_schedule_task = True
        self.icon = task_icon("coffee")
        self.name = "Coffee Workshop"
        self.description = (
            "Automatically serves customers in Coffee Workshop (Simplified Chinese UI, "
            "16:9 at 1920x1080 reference). Daily finishes every unstarred Daily Service "
            "level; Fast repeats the quick Daily clear; Peak repeats the full Peak "
            "Service shift. Supports automatic or fixed level selection, a round limit, "
            "a verified idle-stamina reserve, explicit opt-in travel-plan refill policy "
            "(conservative 空闲行程补充 modal adapter with configurable OCR regions, "
            "item/count/button/receipt checks and fail-closed cancel), "
            "auto navigation/exit modes and a total timeout. Never buys stamina; an "
            "insufficient-stamina prompt is cancelled and the task stops."
        )
        self.default_config.update({
            "Reward Claim Limit": 0,
            "Mode": "Daily",
            "Shop Level": coffee_options.LEVEL_AUTO,
            "Max Runs": 0,
            "Reserve Idle Stamina": 0,
            "Allow Travel Plan Refill": False,
            "Navigation": coffee_options.NAV_ENTER_STAY,
            "Total Timeout (s)": coffee_options.TOTAL_TIMEOUT_DEFAULT,
        })
        self.config_description.update({
            "Reward Claim Limit": "Maximum claims per run (0–99). Zero disables claims. Review uncertain claims in task settings.",
            "Mode": "Coffee Workshop mode: Daily = finish unstarred Daily Service levels; "
                    "Fast = quick clear of Daily Service; Peak = complete Peak Service shifts.",
            "Shop Level": _LEVEL_HELP,
            "Max Runs": _MAX_RUNS_HELP,
            "Reserve Idle Stamina": _RESERVE_HELP,
            "Allow Travel Plan Refill": _REFILL_HELP,
            "Navigation": _NAV_HELP,
            "Total Timeout (s)": _TIMEOUT_HELP,
        })
        self.config_type.update({
            "Mode": {
                "options": list(coffee_options.MODES),
            },
            "Shop Level": {
                "options": list(coffee_options.LEVEL_OPTIONS),
            },
            "Navigation": {
                "options": list(coffee_options.NAVIGATION_OPTIONS),
            },
        })

    def validate_config(self, key, value):
        if key == "Reward Claim Limit":
            if not valid_limit(value):
                return "Reward Claim Limit must be an integer from 0 to 99."
            return None
        if key == "Mode":
            return coffee_options.validate_mode(value)
        if key == "Shop Level":
            return coffee_options.validate_level(value)
        if key == "Max Runs":
            if not coffee_options.valid_int(
                value, coffee_options.MAX_RUNS_MIN, coffee_options.MAX_RUNS_MAX
            ):
                return "Max Runs must be an integer from 0 to 99."
            return None
        if key == "Reserve Idle Stamina":
            if not coffee_options.valid_int(
                value, coffee_options.RESERVE_MIN, coffee_options.RESERVE_MAX
            ):
                return "Reserve Idle Stamina must be an integer from 0 to 300."
            return None
        if key == "Allow Travel Plan Refill":
            if type(value) is not bool:
                return "Allow Travel Plan Refill must be true or false."
            return None
        if key == "Navigation":
            return coffee_options.validate_navigation(value)
        if key == "Total Timeout (s)":
            if not coffee_options.valid_int(
                value,
                coffee_options.TOTAL_TIMEOUT_MIN,
                coffee_options.TOTAL_TIMEOUT_MAX,
            ):
                return "Total Timeout (s) must be an integer from 60 to 86400."
            return None
        return None

    # ----------------------------------------------------- task extensions
    def _config_keys(self):
        return (
            "Mode",
            "Shop Level",
            "Max Runs",
            "Reserve Idle Stamina",
            "Allow Travel Plan Refill",
            "Navigation",
            "Total Timeout (s)",
        )

    def _claim_limit(self, config):
        limit = config.get("Reward Claim Limit", 0)
        if not valid_limit(limit):
            return None, "Reward Claim Limit must be an integer from 0 to 99."
        return limit, None

    def _mode(self, config):
        return config.get("Mode", "Daily")

    def _budget_source(self):
        return "coffee_manual"

    def _configure_engine(self, engine, config):
        engine.level = coffee_options.parse_level(
            config.get("Shop Level", coffee_options.LEVEL_AUTO)
        )
        engine.max_runs = config.get("Max Runs", 0)
        engine.reserve = config.get("Reserve Idle Stamina", 0)
        engine.allow_refill = bool(config.get("Allow Travel Plan Refill", False))
        engine.total_timeout = config.get(
            "Total Timeout (s)", coffee_options.TOTAL_TIMEOUT_DEFAULT
        )

    def _navigate(self, session, config):
        navigation = config.get("Navigation", coffee_options.NAV_ENTER_STAY)
        if navigation == coffee_options.NAV_LOBBY_ONLY:
            return
        ensure_ready("coffee", session)

    def _leave_after_run(self, config):
        return config.get("Navigation") == coffee_options.NAV_ENTER_EXIT

    def _continue_message(self, budget, mode):
        message = "Coffee Workshop run finished."
        if budget.limit:
            message += f"  Verified claims: {budget.confirmed}/{budget.limit}."
        return message

    def _prepare_run(self):
        config = self.config
        limit, limit_error = self._claim_limit(config)
        if limit_error:
            self.info_set("Task Result", limit_error)
            return None
        for key in self._config_keys():
            value = config.get(key, self.default_config.get(key))
            error = self.validate_config(key, value)
            if error:
                self.info_set("Task Result", error)
                self.log_warning(error, notify=True)
                record_diagnostic(
                    self, "task_outcome", outcome="invalid_config", result=False, error=error
                )
                self.capture_failure(error, code="invalid_config")
                return None
        return limit, self._mode(config)

    def run(self):
        prepared = self._prepare_run()
        if prepared is None:
            return False
        limit, mode = prepared
        session = CoffeeSession(self)
        budget = None
        try:
            budget = ClaimBudget(
                self.name, limit, CoffeeExit, group="coffee",
                detail={"source": self._budget_source(), "run_id": uuid.uuid4().hex},
            )
            budget.preflight()
            self._navigate(session, self.config)
            engine = CoffeeEngine(session)
            engine.claim_budget = budget
            self._configure_engine(engine, self.config)
            engine.run(mode)
            budget.check_complete()
            if self._leave_after_run(self.config):
                result = leave_workshop(self)
                if not getattr(result, "returned_home", False):
                    reason = getattr(result, "reason", "") or "未确认返回大世界或主菜单"
                    message = (
                        "Coffee Workshop finished, but automatic exit was not "
                        f"confirmed: {reason}"
                    )
                    self.info_set("Task Result", message)
                    self.log_warning(message, notify=True)
                    record_diagnostic(
                        self, "task_outcome", outcome="exit_unconfirmed",
                        result=False, error=message,
                    )
                    self.capture_failure(message, code="exit_unconfirmed")
                    return False
                self.log_info("Coffee Workshop: left the workshop after finishing.")
        except NavigationError as exc:
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="navigation_failed", result=False, error=message,
            )
            self.capture_failure(message, code="navigation_failed")
            return False
        except CoffeeExit as exc:
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="coffee_exit", result=False, error=message,
            )
            self.capture_failure(message, code="coffee_exit")
            return False
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            message = (f"Coffee Workshop stopped after {type(exc).__name__}; "
                       "check the game screen before retrying.")
            if budget is not None:
                message = budget.with_pending(message)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="unexpected_error", result=False,
                error_type=type(exc).__name__, error=str(exc),
            )
            self.capture_failure(
                message, code="unexpected_error", error=f"{type(exc).__name__}: {exc}"
            )
            return False
        finally:
            close_session = getattr(session, "close", None)
            if callable(close_session):
                close_session()
            # Claims confirmed before a failure or a stop still count.
            if budget is not None:
                self.record_settled(budget.confirmed, "activity_reward")
        message = self._continue_message(budget, mode)
        self.info_set("Task Result", message)
        self.log_info(message, notify=True)
        record_diagnostic(self, "task_outcome", outcome="finished", result=True, mode=mode)
        return True

    def run_scope(self):
        """Statistics group by the workshop mode this run targets."""

        return str(self.config.get("Mode", "Daily") or "")

    def run_mode(self):
        return self.run_scope()
