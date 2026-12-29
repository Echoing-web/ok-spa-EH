"""Hilbert Hotel automation: enter, register, clear rooms, and settle."""
from __future__ import annotations

from ok import Logger
from ok.util.config import read_json_file

from src.activity_nav import make_hit
from src.diagnostic_log import record_diagnostic
from src.hotel.adapter import HotelSession
from src.hotel.engine import HotelEngine
from src.hotel.vision import HOTEL_LEVELS
from src.pending_charges import default_ledger
from src.task_control import is_task_cancel
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)

_DIFFICULTY_MODES = {
    "Follow Current": "current",
    "Lowest": "lowest",
    "Highest": "highest",
    "One Below Highest": "highest_minus_1",
    "Difficulty I": "I",
    "Difficulty II": "II",
    "Difficulty III": "III",
    "Difficulty IV": "IV",
    "Difficulty V": "V",
}
_LEVEL_MODES = {
    "Current Level": "",
    "Glory Years": HOTEL_LEVELS[0],
    "Whispers and Secrets": HOTEL_LEVELS[1],
    "Modern Times": HOTEL_LEVELS[2],
}
_TEAM_MODES = {
    "Recommended 1": 1,
    "Recommended 2": 2,
    "Recommended 3": 3,
    "Manual": 4,
}
_REWARD_MODES = {
    "Double (x120)": "double",
    "Single (x60)": "single",
    "Prefer Double (x120/x60)": "prefer_double",
    "Decline (Free)": "decline",
}
_RUN_MODES = {
    "Full Run": "full",
    "First Room Weekly": "first_room_weekly",
    "Four-Floor Speedrun": "four_floor",
}
_STAMINA_BUDGET_MODES = {
    "60": 60,
    "120": 120,
    "240": 240,
}
_MAX_ROOMS_MODES = {
    "Off (Full Run)": 0,
    "1 Room": 1,
    "3 Rooms": 3,
    "6 Rooms": 6,
    "12 Rooms": 12,
}
# H4：旧版本默认 Final Reward=Double (x120) 且没有付费余额预检。私有版本标记
# 用来区分“旧配置里的付费选项（当时只是默认值）”和“用户在新版本里显式选择
# 付费领取”。面板只展示不以 "_" 开头的键，因此内部标记不会出现在设置界面。
_REWARD_OPT_IN_KEY = "_RewardOptInVersion"
_REWARD_OPT_IN_VERSION = 2
_PAID_REWARD_CHOICES = (
    "Double (x120)", "Single (x60)", "Prefer Double (x120/x60)",
)


def record_hotel_details(task, result):
    """Record confirmed hotel room, door, renewal and stamina rows best-effort."""

    recorder = getattr(task, "record_detail", None)
    if not callable(recorder) or result is None:
        return
    try:
        details = tuple(getattr(result, "room_details", ()) or ())
        if details:
            for detail in details:
                progress = getattr(detail, "progress", None)
                if isinstance(progress, (tuple, list)) and len(progress) == 2:
                    name = f"{progress[0]}/{progress[1]}"
                else:
                    name = "unknown"
                recorder(
                    "hotel_room", name, count=1, unit="rooms",
                    seconds=getattr(detail, "seconds", None),
                )
                door = getattr(detail, "door_seconds", None)
                if door is not None:
                    recorder(
                        "hotel_door", name, count=1, unit="times", seconds=door,
                    )
                renew = getattr(detail, "renew_seconds", None)
                if renew is not None:
                    recorder(
                        "hotel_renew", name, count=1, unit="times", seconds=renew,
                    )
                stamina = getattr(detail, "stamina", None)
                if stamina is not None:
                    recorder(
                        "hotel_stamina", name, count=stamina, unit="points",
                    )
            unattributed = getattr(result, "unattributed_stamina", 0) or 0
            if unattributed:
                recorder(
                    "hotel_stamina", "unattributed", count=unattributed,
                    unit="points",
                )
            return
        for room in getattr(result, "rooms", ()) or ():
            if isinstance(room, (tuple, list)) and len(room) >= 2:
                name = f"{room[0]}/{room[1]}"
            else:
                name = str(room)
            recorder("hotel_room", name, count=1, unit="rooms", seconds=None)
    except Exception:
        pass


class AutoHotelTask(ForegroundGuard, MyBaseTask):
    """One foreground-only Hilbert Hotel run."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.support_schedule_task = True
        self.icon = task_icon("hotel")
        self.name = "Hilbert Hotel"
        self.description = (
            "Automates the Hilbert Hotel run (Simplified Chinese UI, "
            "16:9 at 1920x1080 reference): from the open-world HUD open 待办事项 "
            "with F2, switch to the 希尔伯特旅馆 tab, wait for the 每周积分 "
            "summary, click the hotel card, then press F at the entrance. It can "
            "also start from an already-open 待办事项 page, the entrance prompt, "
            "lobby, or registration page. Choose the requested difficulty, register, find "
            "battle doors, walk through rooms, fight simplified battles, confirm "
            "the middle post-battle card, choose the configured final lodging reward "
            "(Decline for free by default; Single x60 or Double x120 only when "
            "explicitly opted in), close reward "
            "popups, and exit from the settlement summary. When Resume "
            "Current Run is enabled, starting inside a room or fight reads the "
            "current level, difficulty and progress from the top-left HUD and "
            "continues that run instead of registering again. Stops and saves a "
            "screenshot on unclear difficulty or progress, untrusted pages, "
            "combat failure, lost focus, or timeout. It never buys items or "
            "stamina, and never retries a failed battle. Paid lodging rewards "
            "are gated on the stamina balance shown on the offer dialog: it must "
            "read as N/240 on two consecutive fresh frames and cover 60 (Single) "
            "or 120 (Double); an unreadable, changing or insufficient balance stops "
            "without clicking, and a paid claim is clicked at most once (if the "
            "dialog stays open it stops for manual checking). Old saved paid "
            "choices from the previous default are migrated to Decline until the "
            "player opts in again. "
            "When Max Rooms is set to 1, 3, 6 or 12 rooms, the task stops "
            "starting new rooms once that many rooms have been cleared: after "
            "the post-battle card selection is finished and the room is "
            "confirmed safe and out of combat, it presses Esc, clicks Keep "
            "Progress in the pause menu to save and leave, and ends. It never "
            "saves or leaves from an unknown page or during a battle. "
            "Runs repeats completed hotel runs up to 99 times, returning to the "
            "lobby and stopping on any failure or quota save-exit. Run Mode can "
            "finish after room 1's card selection (First Room Weekly) or after "
            "the 5/12 elite battle, card selection and next-room prompt "
            "(Four-Floor Speedrun, 12-room route only) through the pause-menu "
            "exit and settlement summary; speedrun modes disable paid lodging "
            "rewards, stop on an existing save, and stop on an 8-room route. "
            "Stamina Budget is shared per run across the 5/12 chest and final "
            "reward, deducted when a claim click is sent and never refilled. "
            "Weekly Free Rewards claims six weekly tiers after verifying each "
            "green check; Auto Membership Perks conservatively activates at "
            "most one affordable node per lobby visit using only in-game stamps."
        )
        self.default_config.update({
            "Difficulty": "Lowest",
            "Tier Offset": 1,
            "Level": "Current Level",
            "Team": "Recommended 1",
            "Final Reward": "Decline (Free)",
            "Resume Current Run": True,
            "Max Rooms": "Off (Full Run)",
            "Runs": 1,
            "Run Mode": "Full Run",
            "Stamina Budget": "60",
            "Weekly Free Rewards": False,
            "Auto Membership Perks": False,
            _REWARD_OPT_IN_KEY: _REWARD_OPT_IN_VERSION,
        })
        self.config_description.update({
            "Difficulty": (
                "Requested difficulty tier: Follow Current keeps the tier selected "
                "on the registration page; Lowest = first unlocked tier; Highest = "
                "highest unlocked tier; One Below Highest = highest unlocked tier "
                "minus Tier Offset; Difficulty I to Difficulty V requests that fixed tier."
            ),
            "Tier Offset": (
                "How many tiers below the highest unlocked tier to choose when "
                "Difficulty is One Below Highest (1-4). Ignored for other modes."
            ),
            "Level": (
                "Hotel level to enter: Current Level uses whichever level the lobby "
                "opens; Glory Years, Whispers and Secrets, and Modern Times select "
                "that level instead. Switching levels returns to the lobby first; "
                "the task stops if the level cannot be confirmed."
            ),
            "Team": (
                "What to do when all four party slots are empty. The game builds "
                "its recommended party rows from the characters currently available "
                "to the player; they are not fixed presets. Recommended 1-3 apply "
                "the 1st, 2nd or 3rd enabled row. Manual stops and asks you to set "
                "the party yourself. Existing party members are never replaced."
            ),
            "Final Reward": (
                "Lodging reward to claim in Full Run after the 12/12 final room and "
                "the 5/12 mid-run chest when available: Decline (Free) is the "
                "default and spends no stamina. Single (x60), Double (x120), or "
                "Prefer Double (x120/x60) is a paid opt-in gated by the per-run "
                "Stamina Budget and the offer dialog's N/240 balance confirmed on "
                "two consecutive frames. Prefer Double chooses x120 when budget "
                "and current stamina allow, otherwise x60, otherwise declines. "
                "Speedrun modes disable paid lodging rewards. An unreadable, "
                "changing or insufficient balance falls back to Decline without a "
                "paid click, and a paid claim is clicked at most once. The task "
                "never buys stamina."
            ),
            "Resume Current Run": (
                "When enabled and the task starts inside an active room or battle, "
                "read the current level, difficulty and room progress from the "
                "top-left HUD and continue that run. The observed level and "
                "difficulty take priority over the Level and Difficulty settings "
                "for that in-progress run; new runs still use those settings."
            ),
            "Max Rooms": (
                "Off (Full Run) keeps the original behaviour and plays the whole "
                "run to the final settlement. 1 Room, 3 Rooms, 6 Rooms or 12 Rooms "
                "sets a maximum number of cleared rooms for this task: once the "
                "quota is reached, no new room or battle is started; only after "
                "the post-battle card selection is complete and the room is "
                "confirmed safe and out of combat does the task press Esc and "
                "click Keep Progress in the pause menu to save and leave. "
                "Unknown pages, an unfinished battle or an unreadable room never "
                "trigger the save-exit. Ignored in speedrun modes, which stop "
                "multi-run repeats after a quota save-exit."
            ),
            "Runs": (
                "Number of hotel runs to complete consecutively (1-99). Each run "
                "creates a fresh engine and per-run stamina budget; after a "
                "completed run the task waits briefly and returns to the lobby "
                "before starting the next one. Any failure stops the remaining "
                "runs, and a Max Rooms save-exit also stops before the next run."
            ),
            "Run Mode": (
                "Full Run plays the complete run and allows paid rewards and the "
                "full 5/12 chest. First Room Weekly only starts a new run, clears "
                "room 1, finishes card selection, confirms the next-room prompt, "
                "then exits through Esc -> Exit Battle -> confirm -> settlement "
                "Exit. Four-Floor Speedrun only accepts the 12-room route, clears "
                "through 5/12 elite battle, handles cards and confirms the "
                "next-room prompt, then exits the same way; an 8-room route stops "
                "and preserves the scene. Speedrun modes stop on an existing save "
                "or active battle without taking over, disable paid lodging "
                "rewards, and do not auto-retry defeat."
            ),
            "Stamina Budget": (
                "Per-run stamina spending budget (60, 120, or 240) shared by the "
                "5/12 mid-run chest and the final lodging reward in Full Run. A "
                "charge is deducted when its claim click is sent, is never "
                "refilled within the run, and is not retried when the receipt is "
                "unconfirmed; pending-charge records fail closed before any new "
                "stamina charge."
            ),
            "Weekly Free Rewards": (
                "After a completed hotel run returns to the lobby, open the "
                "Weekly Rewards page and claim up to six ready tiers (3000 weekly "
                "points) one at a time, confirming each green check before "
                "clicking the next; an unconfirmed tier stops without clicking it "
                "again. Default off."
            ),
            "Auto Membership Perks": (
                "After a completed hotel run returns to the lobby, open Membership "
                "Perks, select a visible node, and conservatively activate at most "
                "one clearly affordable node per visit using only the displayed "
                "in-game membership stamps; never resets or buys stamps, and "
                "stops without clicking if the node, price, or result is unclear. "
                "Default off."
            ),
        })
        self.config_type.update({
            "Difficulty": {
                "options": list(_DIFFICULTY_MODES),
            },
            "Level": {
                "options": list(_LEVEL_MODES),
            },
            "Team": {
                "options": list(_TEAM_MODES),
            },
            "Final Reward": {
                "options": list(_REWARD_MODES),
            },
            "Max Rooms": {
                "options": list(_MAX_ROOMS_MODES),
            },
            "Runs": {
                "min": 1,
                "max": 99,
            },
            "Run Mode": {
                "options": list(_RUN_MODES),
            },
            "Stamina Budget": {
                "options": list(_STAMINA_BUDGET_MODES),
            },
        })

    def load_config(self):
        """Migrate retired team choices without enabling automatic party setup."""
        from ok import BaseTask

        raw = read_json_file(f"configs/{self.__class__.__name__}.json")
        BaseTask.load_config(self)
        if not isinstance(raw, dict):
            return
        # The retired party picker stored its ordered names separately.  They
        # are intentionally not migrated: a custom party now has to be set by
        # the player, and keeping orphaned names in the live config could make
        # a later reload look as if that setup still applied.
        self.config.pop("Custom Team", None)
        saved = raw.get("Team")
        if saved == "First Available":
            target = "Recommended 1"
        elif saved == "Custom":
            target = "Manual"
        else:
            target = None
        if target is not None and self.config.get("Team") != target:
            self.config["Team"] = target
        if raw.get(_REWARD_OPT_IN_KEY) != _REWARD_OPT_IN_VERSION:
            # 旧版本（或未知版本标记）里的付费选项不是显式 opt-in：旧版默认
            # 就是 Double (x120)，而且当时没有余额预检。先修好内部版本标记，
            # 再把旧的付费值迁回免费默认；玩家需在新版设置中重新选择付费选项。
            if self.config.get(_REWARD_OPT_IN_KEY) != _REWARD_OPT_IN_VERSION:
                self.config[_REWARD_OPT_IN_KEY] = _REWARD_OPT_IN_VERSION
            if raw.get("Final Reward") in _PAID_REWARD_CHOICES:
                self.config["Final Reward"] = "Decline (Free)"
        if (
            raw.get(_REWARD_OPT_IN_KEY) == _REWARD_OPT_IN_VERSION
            and "Stamina Budget" not in raw
            and self.config.get("Final Reward") in _PAID_REWARD_CHOICES
        ):
            # 旧版显式付费配置没有单局预算：保留旧的付费行为，双倍档
            # 默认 120，单倍档 60；玩家之后可在新面板调整。
            self.config["Stamina Budget"] = (
                "120"
                if self.config.get("Final Reward") in (
                    "Double (x120)", "Prefer Double (x120/x60)",
                )
                else "60"
            )

    def validate_config(self, key, value):
        if key == "Difficulty":
            if value not in _DIFFICULTY_MODES:
                return (
                    "Difficulty must be Lowest, Highest, One Below Highest, "
                    "Follow Current, or Difficulty I to Difficulty V."
                )
        elif key == "Tier Offset":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 4:
                return "Tier Offset must be an integer from 1 to 4."
        elif key == "Level":
            if value not in _LEVEL_MODES:
                return (
                    "Level must be Current Level, Glory Years, "
                    "Whispers and Secrets, or Modern Times."
                )
        elif key == "Team":
            if value not in _TEAM_MODES:
                return (
                    "Team must be Recommended 1, Recommended 2, "
                    "Recommended 3, or Manual."
                )
        elif key == "Final Reward":
            if value not in _REWARD_MODES:
                return (
                    "Final Reward must be Double (x120), Single (x60), "
                    "Prefer Double (x120/x60), or Decline (Free)."
                )
        elif key == "Resume Current Run":
            if not isinstance(value, bool):
                return "Resume Current Run must be true or false."
        elif key == "Max Rooms":
            if value not in _MAX_ROOMS_MODES:
                return (
                    "Max Rooms must be Off (Full Run), 1 Room, 3 Rooms, "
                    "6 Rooms, or 12 Rooms."
                )
        elif key == "Runs":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 99:
                return "Runs must be an integer from 1 to 99."
        elif key == "Run Mode":
            if value not in _RUN_MODES:
                return (
                    "Run Mode must be Full Run, First Room Weekly, "
                    "or Four-Floor Speedrun."
                )
        elif key == "Stamina Budget":
            if value not in _STAMINA_BUDGET_MODES:
                return "Stamina Budget must be 60, 120, or 240."
        elif key in ("Weekly Free Rewards", "Auto Membership Perks"):
            if not isinstance(value, bool):
                return f"{key} must be true or false."
        elif key == _REWARD_OPT_IN_KEY:
            if type(value) is not int or value != _REWARD_OPT_IN_VERSION:
                return "Reward opt-in version must be the integer 2."
        return None

    def run(self):
        difficulty = self.config.get("Difficulty", "Lowest")
        offset = self.config.get("Tier Offset", 1)
        level_choice = self.config.get("Level", "Current Level")
        team_choice = self.config.get("Team", "Recommended 1")
        reward_choice = self.config.get("Final Reward", "Decline (Free)")
        resume = self.config.get("Resume Current Run", True)
        max_rooms_choice = self.config.get("Max Rooms", "Off (Full Run)")
        runs = self.config.get("Runs", 1)
        run_mode_choice = self.config.get("Run Mode", "Full Run")
        budget_choice = self.config.get("Stamina Budget", "60")
        weekly_free = self.config.get("Weekly Free Rewards", False)
        perks = self.config.get("Auto Membership Perks", False)
        opt_in_version = self.config.get(
            _REWARD_OPT_IN_KEY, _REWARD_OPT_IN_VERSION,
        )
        error = None
        for key, value in (
            ("Difficulty", difficulty),
            ("Tier Offset", offset),
            ("Level", level_choice),
            ("Team", team_choice),
            ("Final Reward", reward_choice),
            ("Resume Current Run", resume),
            ("Max Rooms", max_rooms_choice),
            ("Runs", runs),
            ("Run Mode", run_mode_choice),
            ("Stamina Budget", budget_choice),
            ("Weekly Free Rewards", weekly_free),
            ("Auto Membership Perks", perks),
            (_REWARD_OPT_IN_KEY, opt_in_version),
        ):
            error = self.validate_config(key, value)
            if error is not None:
                break
        if error:
            self.info_set("Task Result", error)
            self.log_warning(error, notify=True)
            record_diagnostic(self, "task_outcome", outcome="invalid_config", result=False, error=error)
            self.capture_failure(error, code="invalid_config")
            return False
        mode = _DIFFICULTY_MODES[difficulty]
        level = _LEVEL_MODES[level_choice]
        team = _TEAM_MODES[team_choice]
        reward = _REWARD_MODES[reward_choice]
        max_rooms = _MAX_ROOMS_MODES[max_rooms_choice]
        run_mode = _RUN_MODES[run_mode_choice]
        stamina_budget = _STAMINA_BUDGET_MODES[budget_choice]
        session = HotelSession(self)
        total_rooms: list[tuple[int, int]] = []
        total_actions = 0
        total_spent = 0
        completed_runs = 0
        last_message = ""
        try:
            ledger = default_ledger()
            for index in range(1, runs + 1):
                if runs > 1:
                    self.info_set("旅馆轮次", f"{index}/{runs}")
                result = HotelEngine(
                    session, mode=mode, offset=offset, level=level, team=team,
                    hit_factory=make_hit, resume=resume, reward=reward,
                    max_rooms=max_rooms, run_mode=run_mode,
                    stamina_budget=stamina_budget, weekly_free=weekly_free,
                    perks=perks, ledger=ledger,
                ).run()
                record_hotel_details(self, result)
                total_rooms.extend(result.rooms)
                total_actions += result.actions
                total_spent += int(getattr(result, "stamina_spent", 0) or 0)
                last_message = result.message
                if not result.ok:
                    if runs > 1:
                        message = f"第 {index}/{runs} 轮中止：{result.message}"
                    else:
                        message = result.message
                    self.record_income("rooms", len(total_rooms))
                    self.info_set("Task Result", message)
                    self.log_warning(message, notify=True)
                    record_diagnostic(
                        self, "task_outcome", outcome="stopped", result=False,
                        mode=mode, offset=offset, level=level, team=team,
                        resume=resume, reward=reward, max_rooms=max_rooms,
                        rooms=list(total_rooms), actions=total_actions,
                        runs=runs, completed_runs=completed_runs,
                        run_mode=run_mode, stamina_budget=stamina_budget,
                        stamina_spent=total_spent, weekly_free=weekly_free,
                        perks=perks,
                    )
                    self.capture_failure(message, code="hotel_stopped")
                    return False
                completed_runs = index
                allow_next = bool(getattr(result, "next_run_allowed", True))
                if not allow_next or index >= runs:
                    break
                self.sleep(2.5)
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            logger.exception(exc)
            message = (
                f"Hilbert Hotel stopped after {type(exc).__name__}; "
                "check the game screen before retrying."
            )
            self.record_income("rooms", len(total_rooms))
            self.info_set("Task Result", message)
            self.log_warning(message, notify=True)
            record_diagnostic(
                self, "task_outcome", outcome="unexpected_error", result=False,
                mode=mode, offset=offset, level=level, team=team,
                resume=resume, reward=reward, max_rooms=max_rooms,
                error_type=type(exc).__name__, error=str(exc),
                runs=runs, completed_runs=completed_runs,
                run_mode=run_mode, stamina_budget=stamina_budget,
                stamina_spent=total_spent, weekly_free=weekly_free,
                perks=perks,
            )
            self.capture_failure(
                message, code="unexpected_error", error=f"{type(exc).__name__}: {exc}"
            )
            return False
        finally:
            close_session = getattr(session, "close", None)
            if callable(close_session):
                close_session()
        if runs > 1:
            message = (
                f"已完成 {completed_runs}/{runs} 轮旅馆"
                f"（末轮：{last_message}）"
            )
        else:
            message = last_message
        self.record_income("rooms", len(total_rooms))
        self.info_set("Task Result", message)
        self.log_info(message, notify=True)
        record_diagnostic(
            self, "task_outcome", outcome="finished", result=True,
            mode=mode, offset=offset, level=level, team=team,
            resume=resume, reward=reward, max_rooms=max_rooms,
            rooms=list(total_rooms), actions=total_actions,
            runs=runs, completed_runs=completed_runs,
            run_mode=run_mode, stamina_budget=stamina_budget,
            stamina_spent=total_spent, weekly_free=weekly_free,
            perks=perks,
        )
        return True

    def run_scope(self):
        """Statistics group by the difficulty this run is registered at."""

        difficulty = self.config.get("Difficulty", "Lowest")
        return _DIFFICULTY_MODES.get(difficulty, str(difficulty))

    def run_mode(self):
        return self.run_scope()
