"""Automatic street werewolf hunt (N1): a manual foreground one-time task."""
from __future__ import annotations

from ok import Logger

from src.diagnostic_log import record_diagnostic
from src.street_hunt.calibration import (
    CalibrationError,
    load_calibration,
    resolve_profile,
    unverified_attempts_allowed,
)
from src.street_hunt.claim import StreetClaim
from src.street_hunt.combat import StreetCombat
from src.street_hunt.flow import StreetHuntFlow
from src.street_hunt.model import HuntExit
from src.street_hunt.navigation import StreetNavigator, StreetSession
from src.street_hunt.settings import (
    PATROL_POINT_OPTIONS,
    canonical_patrol_selection,
    parse_hunt_settings,
    parse_patrol_points,
)
from src.street_hunt.vision import StreetVision
from src.task_control import is_task_cancel
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)

class AutoStreetHuntTask(ForegroundGuard, MyBaseTask):
    """Hunt disguised street werewolves and hand fights to automatic combat."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.support_schedule_task = True
        self.last_error = None
        self.name = "Auto Street Hunt"
        self.description = (
            "Foreground-only automatic street werewolf hunt for the Simplified Chinese "
            "game UI with a 16:9 client. Opens the map, travels to patrol points, finds "
            "disguised werewolf, wax corpse or banshee targets, approaches and reveals "
            "them, then hands the fight to the existing automatic combat input. Claims "
            "rewards only when explicitly enabled, within a bounded count, and only for "
            "a recognised cost of 10 or 20 idle-stamina that the remaining balance can "
            "pay; the default is to hunt without claiming. Never buys idle-stamina "
            "refills. Registered 16:9 resolution profiles that have no real native "
            "calibration samples yet stay unverified but may be trialled; unknown "
            "frames and unreadable state still stop the task."
        )
        self.default_config.update({
            "Hunts Per Run": 3,
            "Patrol Points": [],
            "Claim Rewards": False,
            "Claim Limit": 0,
            "Search Window (seconds)": 20.0,
            "Expose Timeout (seconds)": 8.0,
            "Combat Timeout (seconds)": 180.0,
            "Settlement Timeout (seconds)": 25.0,
            "Street Hunt Poll Interval (seconds)": 0.25,
        })
        self.config_description.update({
            "Hunts Per Run": (
                "Maximum targets to reveal this run (1-99; default 3). The task stops "
                "once that many targets have been revealed."
            ),
            "Patrol Points": (
                "Patrol points to visit (multi-select). Choose by area and target name "
                "as shown on the map; leave empty to visit all 16 points."
            ),
            "Claim Rewards": (
                "Claim the reward after a fight. Off by default (hunt only, never claim). "
                "When enabled, each claim must be a recognised claim offer costing 10 or "
                "20 idle-stamina that the readable remaining balance covers; anything "
                "uncertain stops without claiming."
            ),
            "Claim Limit": (
                "Maximum confirmed claims per run (0-99; default 0). Only used when Claim "
                "Rewards is enabled and then must be at least 1; stops when used up."
            ),
            "Search Window (seconds)": (
                "Seconds to watch for a disguised target after arriving at a patrol point."
            ),
            "Expose Timeout (seconds)": (
                "Seconds to wait for the reveal prompt or the battle screen after "
                "clicking a target."
            ),
            "Combat Timeout (seconds)": "Maximum seconds to fight before stopping.",
            "Settlement Timeout (seconds)": (
                "Seconds to wait for the result/claim page, the claim receipt and "
                "leaving the settlement screen."
            ),
            "Street Hunt Poll Interval (seconds)": (
                "Observation interval in seconds; the minimum is 0.05."
            ),
        })
        self.config_type.update({
            "Patrol Points": {
                "options": list(PATROL_POINT_OPTIONS),
            },
        })

    def load_config(self):
        super().load_config()
        selected = self.config.get("Patrol Points")
        migrated = canonical_patrol_selection(selected)
        if migrated != selected:
            self.config["Patrol Points"] = migrated

    def validate_config(self, key, value):
        try:
            if key == "Patrol Points":
                parse_patrol_points(value)
                return None
            if key == "Claim Rewards":
                if not isinstance(value, bool):
                    return "Claim Rewards 必须是开关（true/false）。"
                return None
            if key == "Claim Limit":
                parse_hunt_settings({"Claim Rewards": False, "Claim Limit": value})
                return None
            if key in (
                "Hunts Per Run",
                "Search Window (seconds)",
                "Expose Timeout (seconds)",
                "Combat Timeout (seconds)",
                "Settlement Timeout (seconds)",
                "Street Hunt Poll Interval (seconds)",
            ):
                parse_hunt_settings({key: value})
                return None
        except ValueError as exc:
            return str(exc)
        return None

    def _fail(self, message, code):
        self.last_error = message
        self.info_set("Task Result", message)
        self.log_warning(message, notify=True)
        record_diagnostic(self, "task_outcome", outcome=code, result=False, error=message)
        self.capture_failure(message, code=code)
        return False

    def run(self):
        self.last_error = None
        claim = None
        try:
            try:
                settings = parse_hunt_settings(self.config)
            except ValueError as exc:
                return self._fail(str(exc), "invalid_config")
            session = StreetSession(self)
            frame = session.screen()
            shape = getattr(frame, "shape", None)
            if shape is None or len(shape) < 2:
                raise HuntExit("未取得有效的游戏画面，未发送任何输入，已停止。")
            height, width = int(shape[0]), int(shape[1])
            unverified_trial = unverified_attempts_allowed()
            profile = resolve_profile(
                width, height, load_calibration(), allow_unverified=unverified_trial,
            )
            if unverified_trial and not profile.verified:
                logger.warning(
                    f"自动刷狼人正在尝试未验证的分辨率档 {profile.name}；"
                    "模板与流程可能不适配，遇到未知画面仍会停止，不代表已完成真机适配。"
                )
            vision = StreetVision(profile, task=self)
            if settings.claim_rewards:
                claim = StreetClaim(self, settings.claim_limit)
            navigator = StreetNavigator(
                session, vision, profile.actions, poll_seconds=settings.poll_seconds,
            )
            combat = StreetCombat(session, clock=session.now)
            flow = StreetHuntFlow(
                session, vision, navigator, combat, claim, settings, profile.actions,
                clock=session.now, task=self,
            )
            result = flow.run()
            if claim is not None:
                claim.check_complete()
            message = result.message()
            if claim is not None and claim.limit:
                message += f" 领奖次数：{claim.confirmed}/{claim.limit}。"
            self.info_set("Task Result", message)
            self.log_info(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome=result.reason, result=True, error="",
            )
            return True
        except HuntExit as exc:
            message = claim.with_pending(str(exc)) if claim is not None else str(exc)
            return self._fail(message, "street_hunt_exit")
        except (CalibrationError, FileNotFoundError, OSError) as exc:
            message = claim.with_pending(str(exc)) if claim is not None else str(exc)
            return self._fail(message, "calibration_unavailable")
        except SystemExit as exc:
            message = str(exc) or "自动刷狼人所需的模板或标定资源缺失。"
            if claim is not None:
                message = claim.with_pending(message)
            return self._fail(message, "missing_templates")
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            message = (
                f"自动刷狼人遇到未预期错误（{type(exc).__name__}），请检查游戏画面后重试。"
            )
            if claim is not None:
                message = claim.with_pending(message)
            self.last_error = message
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="unexpected_error", result=False,
                error_type=type(exc).__name__, error=str(exc),
            )
            self.capture_failure(
                message, code="unexpected_error", error=f"{type(exc).__name__}: {exc}",
            )
            return False
        finally:
            if claim is not None:
                self.record_settled(claim.confirmed, "activity_reward")


__all__ = ["AutoStreetHuntTask"]
