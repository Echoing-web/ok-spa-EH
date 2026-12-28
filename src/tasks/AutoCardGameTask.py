"""Redvine card-game automation, ported from silverpalace-auto (MIT)."""
from __future__ import annotations

from ok import Logger
from ok.util.config import read_json_file

from src.claim_budget import ClaimBudget, valid_limit
from src.activity_nav import NavigationError, ensure_ready
from src.cardgame.adapter import CardSession
from src.cardgame import decision as card_decision
from src.cardgame.runner import CardGameExit, CardGameRunner
from src.diagnostic_log import record_diagnostic
from src.tasks.MyBaseTask import MyBaseTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.task_control import is_task_cancel

logger = Logger.get_logger(__name__)

_CARD_CONFIG_VERSION = "_cardgame_config_version"
_CARD_LEGACY_DEFAULTS = {"Claim Rewards": False, "Reward Claim Limit": 0}
_CARD_LEGACY_NOTICE = (
    "Card Game update: your existing reward settings were kept unchanged. "
    "New installs enable automatic claiming: each claim costs 5 travel passes, "
    "up to 99 claims per run. To adopt the new default, enable Claim Rewards "
    "and set a positive Reward Claim Limit."
)


class AutoCardGameTask(ForegroundGuard, MyBaseTask):
    """Play/advance the Redvine card campaign with optional in-game rewards."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Opt in to the framework's opt-in Windows Task Scheduler integration.
        self.support_schedule_task = True
        self.icon = task_icon("cardgame")
        self.name = "Redvine Card Game"
        self.description = (
            "Automatically plays the Redvine card campaign: recognises your own hand, "
            "chooses plays and discards, shops, retries losses and advances characters "
            "and difficulties until all are cleared. Foreground only; Simplified Chinese "
            "UI with a 16:9 game client. Automatic claiming is enabled by default; each "
            "claim costs 5 travel passes. Stamina or travel-pass refill/supplement prompts are always "
            "cancelled and stop the task; End of Redvine is only entered when Finale Mode "
            "explicitly enables it. Advice Only never clicks, buys or closes popups."
        )
        self.default_config.update({
            "Reward Claim Limit": 99,
            "Claim Rewards": True,
            _CARD_CONFIG_VERSION: 1,
            "_first_run_alert": "",
            "Use E_s Strategy": False,
            "Allow Selling Knowers": False,
            "Kurati Flush Strategy": False,
            "Stop After One Character": False,
            "Card Strategy": "Classic",
            "Advice Only": False,
            "Difficulty": "Auto Max",
            "Character": "Auto",
            "Progression Mode": "Climb All Characters",
            "Skip Cleared": True,
            "Reorder Informants": False,
            "Runs": 1,
            "Retry On Defeat": 4,
            "Shop Enabled": True,
            "Refresh Shop": True,
            "Auto Switch Role": True,
            "Continue After Claim": True,
            "Speed Up": False,
            "Finale Mode": "Tally",
            "Total Timeout (s)": 7200,
        })
        self.config_type.update({
            "Card Strategy": {
                "options": ["Classic", "E_s", "Flush Priority", "Smart Speedrun",
                            "Classic Value", "Orphan Growth", "High Score"],
            },
            "Difficulty": {
                "options": ["Auto Max", "I", "II", "III", "IV", "V", "VI", "VII", "VIII"],
            },
            "Character": {
                "options": ["Auto", "Red Rose", "Alf", "Lorin", "Bentham", "Argos", "Gratia"],
            },
            "Progression Mode": {
                "options": ["Climb All Characters", "Climb Difficulties", "Single"],
            },
            "Finale Mode": {
                "options": ["Tally", "Finale", "Auto"],
            },
        })
        self.config_description.update({
            "Reward Claim Limit": "Maximum confirmed claims per run (0–99). Zero disables claims; the default is 99. Every claim costs 5 travel passes and uncertain claims remain pending for review.",
            "Claim Rewards": (
                "After a win, click 结算 → 继续 → 领取奖励 instead of 跳过. Each claim costs "
                "5 travel passes. Enabled by default with a 99-claim limit. If stamina is "
                "known to be below 5 or cannot be verified, no claim is made. Any stamina "
                "or travel-pass refill/supplement prompt, or purchase prompt, is always cancelled."
            ),
            "Use E_s Strategy": (
                "Opt in to the upstream E_s turn planner: paired rollouts over the full hand, "
                "higher shopping targets and optional knower selling. Off by default. Its shop "
                "rules apply only on rounds 1–13 of the 14-round model; round 14 uses classic shop rules."
            ),
            "Allow Selling Knowers": (
                "Only with Use E_s Strategy: let the shop sell a verified, non-core, non-fated "
                "knower when that funds a better offer. Every sale rechecks the popup name, "
                "description and refund, and stops on an unconfirmed balance or knower count. "
                "Disabled by default."
            ),
            "Kurati Flush Strategy": (
                "Only on Kurati's moon/feather deck: prefer same-family flush planning. "
                "Ignored on other characters; disabled by default."
            ),
            "Stop After One Character": (
                "When the current character is cleared, report success and stop instead "
                "of advancing to the next character. Disabled by default."
            ),
            "Card Strategy": (
                "Play and shop policy: Classic (default), E_s, Flush Priority, Smart Speedrun, "
                "Classic Value, Orphan Growth (experimental) or High Score (experimental). "
                "Use E_s Strategy still selects E_s when Card Strategy is Classic."
            ),
            "Advice Only": (
                "Read-only coaching mode. Reads the current hand and shop and logs the selected "
                "strategy's suggestions without clicking, buying, selling or closing any popup. "
                "Disabled by default."
            ),
            "Difficulty": (
                "Redvine difficulty for newly started runs: Auto Max picks the next unlocked "
                "difficulty from the character page progress; I through VIII selects that row. "
                "Default Auto Max."
            ),
            "Character": (
                "Character deck to play: Auto keeps the current lobby character; Red Rose, Alf, "
                "Lorin, Bentham, Argos or Gratia switches to that character. Default Auto."
            ),
            "Progression Mode": (
                "Climb All Characters (default) advances across unlocked characters; Climb "
                "Difficulties stays on one character; Single repeats the selected difficulty "
                "for Runs games."
            ),
            "Skip Cleared": (
                "When enabled (default), a character shown as fully cleared is skipped to the "
                "next character in Climb All Characters mode. Disable to replay cleared stages."
            ),
            "Reorder Informants": (
                "Before playing, drag held Knowers into the score-maximizing slot order using "
                "the foreground pointer gesture. Disabled by default; requires a session that "
                "supports dragging."
            ),
            "Runs": (
                "Number of completed games in Single progression mode (1–99, default 1). "
                "Ignored while climbing difficulties or characters."
            ),
            "Retry On Defeat": (
                "Automatic free retries after a lost round before stopping (0–99, default 4). "
                "Zero stops on the first defeat. Wins reset the consecutive-loss counter."
            ),
            "Shop Enabled": (
                "Allow in-game shop purchases, sales and upgrades. When disabled the task only "
                "leaves the shop via Next and never buys, sells or refreshes. Enabled by default."
            ),
            "Refresh Shop": (
                "Allow spending the run's secret clues to refresh shop offers. Disabled skips "
                "the refresh button in both classic and E_s shops. Enabled by default."
            ),
            "Auto Switch Role": (
                "When a character is cleared in Climb All Characters mode, switch to the next "
                "unlocked character. Disabled stops after the current character. Enabled by default."
            ),
            "Continue After Claim": (
                "After a won game reaches settlement and rewards are claimed or skipped, "
                "continue to the next stage instead of stopping. Enabled by default."
            ),
            "Speed Up": (
                "Click the table's 2x speed control when the current speed is readable as 1.0 "
                "and verify it changes to 2.0; unreadable speed is left unchanged. Disabled by default."
            ),
            "Finale Mode": (
                "Settlement choice at 红藤尽头: Tally (default) clicks 结算; Finale enters "
                "红藤之末; Auto enters it only when rewards are enabled."
            ),
            "Total Timeout (s)": (
                "Overall time limit in seconds for the whole run, including retries and shopping; "
                "default 7200, valid 30–7200. The task stops when the limit is reached."
            ),
        })

    def validate_config(self, key, value):
        if key == "Reward Claim Limit" and not valid_limit(value):
            return "Reward Claim Limit must be an integer from 0 to 99."
        if key == "Claim Rewards" and not isinstance(value, bool):
            return "Claim Rewards must be true or false."
        bool_keys = {
            "Use E_s Strategy", "Allow Selling Knowers", "Kurati Flush Strategy",
            "Stop After One Character", "Advice Only", "Skip Cleared",
            "Reorder Informants", "Shop Enabled", "Refresh Shop",
            "Auto Switch Role", "Continue After Claim", "Speed Up",
        }
        if key in bool_keys and not isinstance(value, bool):
            return f"{key} must be true or false."
        if key == "Card Strategy":
            if value not in card_decision.STRATEGY_CHOICES:
                return "Card Strategy must be a supported strategy option."
        elif key == "Difficulty":
            if value not in ("Auto Max", "I", "II", "III", "IV", "V", "VI", "VII", "VIII"):
                return "Difficulty must be Auto Max or I through VIII."
        elif key == "Character":
            if value not in ("Auto", "Red Rose", "Alf", "Lorin", "Bentham", "Argos", "Gratia"):
                return "Character must be Auto or a supported character."
        elif key == "Progression Mode":
            if value not in ("Climb All Characters", "Climb Difficulties", "Single"):
                return "Progression Mode must be Climb All Characters, Climb Difficulties or Single."
        elif key == "Finale Mode":
            if value not in ("Tally", "Finale", "Auto"):
                return "Finale Mode must be Tally, Finale or Auto."
        elif key == "Runs":
            if type(value) is not int or not 1 <= value <= 99:
                return "Runs must be an integer from 1 to 99."
        elif key == "Retry On Defeat":
            if type(value) is not int or not 0 <= value <= 99:
                return "Retry On Defeat must be an integer from 0 to 99."
        elif key == "Total Timeout (s)":
            if type(value) is not int or not 30 <= value <= 7200:
                return "Total Timeout (s) must be an integer from 30 to 7200."
        return None

    def load_config(self):
        """Keep saved pre-1.0.21 settings; new installs get the Silver GUI defaults.

        Config() normally fills a missing key from the new default. For an old
        file that would silently turn claiming on (or raise its limit), so the
        legacy defaults are restored before the file is first saved.
        """
        from ok import BaseTask

        raw = read_json_file(f"configs/{self.__class__.__name__}.json")
        legacy = isinstance(raw, dict) and raw.get(_CARD_CONFIG_VERSION) != 1
        BaseTask.load_config(self)
        if not legacy:
            return
        for key, old_default in _CARD_LEGACY_DEFAULTS.items():
            value = raw.get(key, old_default)
            valid_type = type(value) is type(old_default)
            valid = (valid_limit(value) if key == "Reward Claim Limit" else valid_type)
            if not valid_type or not valid:
                value = old_default
            if self.config.get(key) != value:
                self.config[key] = value
        self.first_run_alert = _CARD_LEGACY_NOTICE

    def _runner_options(self):
        config = self.config
        options = {}
        strategy_value = config.get("Card Strategy", "Classic")
        use_es = config.get("Use E_s Strategy") is True
        if strategy_value != "Classic":
            resolved = card_decision.normalize_strategy(strategy_value, False)
            if resolved == card_decision.ES:
                options["experimental_strategy"] = True
            else:
                options["strategy"] = resolved
        elif use_es:
            options["experimental_strategy"] = True
        for key, argument in (
            ("Allow Selling Knowers", "allow_sell"),
            ("Kurati Flush Strategy", "prefer_flush"),
            ("Stop After One Character", "stop_after_one"),
            ("Advice Only", "advice_only"),
            ("Reorder Informants", "reorder_informants"),
            ("Speed Up", "speed_up"),
        ):
            if config.get(key) is True:
                options[argument] = True
        for key, argument, default in (
            ("Skip Cleared", "skip_cleared", True),
            ("Shop Enabled", "shop_enabled", True),
            ("Refresh Shop", "refresh_shop", True),
            ("Auto Switch Role", "auto_switch_role", True),
            ("Continue After Claim", "continue_after_claim", True),
        ):
            if config.get(key, default) != default:
                options[argument] = config[key]
        if config.get("Difficulty", "Auto Max") != "Auto Max":
            options["difficulty"] = config["Difficulty"]
        if config.get("Character", "Auto") != "Auto":
            options["character"] = config["Character"]
        if config.get("Progression Mode", "Climb All Characters") != "Climb All Characters":
            options["progression_mode"] = config["Progression Mode"]
        if config.get("Runs", 1) != 1:
            options["runs"] = config["Runs"]
        retries = config.get("Retry On Defeat", 4)
        if retries != 4:
            options["max_losses"] = retries + 1
        if config.get("Finale Mode", "Tally") != "Tally":
            options["finale_mode"] = config["Finale Mode"]
        if config.get("Total Timeout (s)", 7200) != 7200:
            options["total_timeout"] = config["Total Timeout (s)"]
        return options

    def run(self):
        limit = self.config.get("Reward Claim Limit", 0)
        if not valid_limit(limit):
            self.info_set("Task Result", "Reward Claim Limit must be an integer from 0 to 99.")
            return False
        for key, value in self.config.items():
            if key.startswith("_"):
                continue
            error = self.validate_config(key, value)
            if error:
                self.info_set("Task Result", error)
                self.log_warning(error, notify=True)
                record_diagnostic(
                    self, "task_outcome", outcome="invalid_config", result=False, error=error,
                )
                return False
        advice_only = self.config.get("Advice Only") is True
        rewards = (not advice_only) and self.config.get("Claim Rewards") is True and limit > 0
        session = CardSession(self)
        budget = None
        try:
            if not advice_only:
                budget = ClaimBudget(self.name, limit if rewards else 0, CardGameExit,
                                     group="red_vine")
                budget.preflight()
                ensure_ready("vine", session)
            options = self._runner_options()
            runner = CardGameRunner(session, rewards=rewards, mode="campaign", **options)
            runner.claim_budget = budget
            status = runner.run()
            if budget is not None:
                budget.check_complete()
        except NavigationError as exc:
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="navigation_failed", result=False, error=message,
            )
            self.capture_failure(message, code="navigation_failed")
            return False
        except CardGameExit as exc:
            message = budget.with_pending(str(exc)) if budget is not None else str(exc)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="card_game_exit", result=False, error=message,
            )
            self.capture_failure(message, code="card_game_exit")
            return False
        except SystemExit as exc:
            # recog.templates() uses SystemExit for missing/unreadable card files.
            message = str(exc) or "Card Game template files are missing or unusable."
            if budget is not None:
                message = budget.with_pending(message)
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="missing_templates", result=False, error=message,
            )
            self.capture_failure(message, code="missing_templates")
            return False
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            message = (
                f"Card Game stopped after an unexpected {type(exc).__name__}; "
                "check the game screen before retrying."
            )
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
            # Claims confirmed before a failure or a stop still count, so the
            # statistics row keeps what the run really spent.
            if budget is not None:
                self.record_settled(budget.confirmed, "activity_reward")
                self.record_consumption("travel_pass", 5 * budget.confirmed)
        if status == "all_cleared":
            message = "Card Game campaign finished: all characters are cleared."
        elif status == "character_cleared":
            message = "Card Game run finished: the current character is cleared."
        else:
            message = f"Card Game run finished ({status})."
        if budget is not None and budget.limit:
            message += f"  Verified claims: {budget.confirmed}/{budget.limit}."
        self.info_set("Task Result", message)
        self.log_info(message, notify=True)
        record_diagnostic(
            self, "task_outcome", outcome=str(status), result=True, rewards=rewards,
        )
        return True

    def run_scope(self):
        """Statistics group the card campaign as one scope."""

        return "campaign"

    def run_mode(self):
        return "campaign"
