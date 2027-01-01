"""Bounded free-flow driver for the Hilbert Hotel activity.

The driver enters, registers, walks through battle doors, fights simplified
combat, handles every recognised card-selection page (including talent-triggered
picks before the first room), declines the stamina offer, closes the
obtained-reward popup and exits through the settlement summary.
Anything that is not positively recognised stops with a screenshot.  Clicks,
key presses and walks are confirmed on two consecutive fresh frames, while a
reversible camera turn acts on one recognised frame and uses a proportional
relative-mouse count.  Every W hold polls frames until its target changes or
disappears.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from src.battle_vision import find_combat_hud
from src.camera_control import TURN_STEPS, turn_view
from src.hotel.combat import HotelCombat
from src.hotel.sweep import SweepTracker
from src.hotel import vision
from src.hotel.lobby_cleanup import LobbyCleanup
from src.hotel.reward_policy import REWARD_MODES, RewardBudget, VALID_BUDGETS
from src.hotel.vision import (
    FrameView,
    HotelAction,
    door_direction,
    door_target,
    entry_action,
    registration_action,
    room_evidence,
    room_level,
    room_prompt,
    special_stop,
    target_tier,
)

# The first room shows the door label only until the player gets close; the
# old 1.6 s hold stopped at the doorway before the interaction prompt could
# appear, so the loop turned away instead of entering.  Keep walking long
# enough to reach the prompt, but still stop on room changes or prompts.
ROOM_WALK_SECONDS = 4.0
WALK_POLL_SECONDS = 0.08
ACTION_POLL_SECONDS = 0.12
UNKNOWN_FRAME_LIMIT = 40
UNSTABLE_FRAME_LIMIT = 20
MAX_ACTIONS = 240
SEEK_TURN = "right"
# After visiting a shop room, a free heal point may sit beside the shop and the
# elite door.  Pass on their right before aligning to the fight; no F input.
SUPPLY_BYPASS_WALK_SECONDS = 1.0
SUPPLY_BYPASS_WALK_LIMIT = 3
CARD_SELECT_RETRY_SECONDS = 1.0
CARD_READ_GRACE_SECONDS = 2.0
CARD_SELECT_TIMEOUT_SECONDS = 30.0
CARD_CONFIRM_TIMEOUT_SECONDS = 6.0
CARD_TOOLTIP_RETRY_SECONDS = 1.0
MAX_CARD_TOOLTIP_CLICKS = 3
RESHAPE_CONFIRM_RETRY_SECONDS = 2.0
MAX_RESHAPE_CONFIRMS = 3
RETRY_SECONDS = 2.5
REGISTER_RETRY_SECONDS = 3.0
REGISTER_TRANSITION_TIMEOUT_SECONDS = 25.0
MAX_REGISTER_CLICKS = 3
# A fight lost in the hotel returns to the in-progress difficulty page where
# 「终止并结算」 ends the failed run; the engine then registers a fresh run.
MAX_COMBAT_RETRIES = 3
RETRY_CONFIRM_TIMEOUT_SECONDS = 20.0
# When blind turn-sweeps find no pathable target for this long, press Esc,
# choose 「保留进度」 on the pause menu and 「续订客房」 on the difficulty page
# to re-enter the same run before searching the room again.
SEARCH_RECOVERY_TIMEOUT_SECONDS = 45.0
# Once the picture proves the camera is moving, a low-sensitivity camera may
# need longer than the blind-sweep window to get all the way around.  The
# measured sweep still has to close the circle or hit this hard limit.
SEARCH_TRACKED_TIMEOUT_SECONDS = 180.0
# A blind sweep targets this many reference pixels of camera travel per
# action, split into full mouse steps.  One fixed 1800-count step only turns
# the view a few degrees at low sensitivity, so 30s could not complete one
# circle and a door slightly left of the starting view always timed out.
BLIND_SWEEP_TARGET_PIXELS = 1000.0
BLIND_SWEEP_MAX_COUNTS = 40000
# A readable picture lets the sweep follow actual scene travel.  Turn until
# enough displacement has been measured, then let OCR read the new view.
SWEEP_LOOK_PIXELS = 480.0
SWEEP_MAX_TURNS_PER_LOOK = 8
SWEEP_RETRY_SECONDS = 0.15
SHOP_BLIND_WALK_LIMIT = 5
RECOVERY_ESC_LABEL = "搜索超时：按Esc保留进度"
RECOVERY_ESC_RETRY_SECONDS = 2.0
MAX_RECOVERY_ESC_PRESSES = 3
MAX_KEEP_PROGRESS_CLICKS = 3
MAX_REBOOK_CLICKS = 3
RECOVERY_TIMEOUT_SECONDS = 30.0
MAX_SEARCH_RECOVERIES = 3
# Training-panel entry: F2 -> hotel tab -> hotel card -> interaction prompt.
# Latches consume the transition frames so one physical input cannot be sent
# again while the game is still animating; each stage has both a retry delay
# for a visibly unchanged page and a hard upper bound for an unrecognised one.
TRAINING_PANEL_RETRY_SECONDS = 1.5
TRAINING_PANEL_TIMEOUT_SECONDS = 5.0
MAX_TRAINING_PANEL_PRESSES = 3
TRAINING_TAB_RETRY_SECONDS = 1.5
TRAINING_TAB_TIMEOUT_SECONDS = 8.0
MAX_TRAINING_TAB_CLICKS = 3
TRAINING_CARD_RETRY_SECONDS = 2.0
TRAINING_CARD_TIMEOUT_SECONDS = 30.0
MAX_TRAINING_CARD_CLICKS = 3
TRAINING_ENTER_RETRY_SECONDS = 1.5
TRAINING_ENTER_TIMEOUT_SECONDS = 15.0
MAX_TRAINING_ENTER_PRESSES = 3
REWARD_COOLDOWN_SECONDS = 1.5
MAX_REWARD_POPUPS = 3
MAX_REWARD_CARD_CLICKS = 3
MAX_BONUS_CLICKS = 3
# H4 付费住宿激励（单倍 60 / 双倍 120 精力）：默认关闭（Decline），只有用户在
# 设置里显式选择 Single/Double 后才可能点付费按钮。点击前从住宿激励弹窗右上角
# 读取精力余额，同一余额连续出现在两次新帧且足够支付才按；按下后绝不重按。
# 连续两帧确认余额不足时不点付费按钮，改点「放弃」并继续寻路退房离店；
# 读不到、读数持续变化，或已发出付费点击后弹窗仍未关闭，仍停止并保留画面。
PAID_REWARD_COSTS = {"single": 60, "double": 120}
RUN_MODES = ("full", "first_room_weekly", "four_floor")
EARLY_EXIT_ESC_LABEL = "速刷目标完成：按Esc提前结算"
EARLY_EXIT_ESC_RETRY_SECONDS = 2.0
MAX_EARLY_EXIT_ESC_PRESSES = 3
EARLY_EXIT_RETRY_SECONDS = 2.0
MAX_EARLY_QUIT_CLICKS = 3
MAX_EARLY_CONFIRM_CLICKS = 3
MAX_EARLY_EXIT_CLICKS = 3
EARLY_EXIT_TIMEOUT_SECONDS = 30.0
CHEST_SEARCH_TIMEOUT_SECONDS = 20.0
CHEST_GET_MAX_PRESSES = 3
CHEST_INTERACT_COOLDOWN_SECONDS = 1.5
PAID_REWARD_BALANCE_POLLS = 2
PAID_REWARD_QUOTE_TIMEOUT_SECONDS = 5.0
PAID_REWARD_VERIFY_SECONDS = 8.0
MAX_SETTLEMENT_PRESSES = 3
MAX_EXIT_CLICKS = 3
MAX_SHOP_EXITS = 3
MAX_START_RETRIES = 3
START_RETRY_HUD_WAIT_SECONDS = 1.0
MAX_START_RETRY_SECONDS = 90.0
MAX_SHOP_ENTRY_PRESSES = 3
# H2 maximum-rooms quota: once the configured number of rooms has been
# cleared, never start another fight or pick another door; only save and leave
# through the pause menu's 「保留进度」 from a positively confirmed post-battle
# safe indoor room state (cards finished, no combat HUD/banner, next-room
# prompt visible).  0 disables the quota and keeps the previous full-run flow.
QUOTA_MAX_ROOMS = (0, 1, 3, 6, 12)
QUOTA_ESC_LABEL = "达到最大房间数：按Esc保留进度"
QUOTA_ESC_RETRY_SECONDS = 2.0
MAX_QUOTA_ESC_PRESSES = 3
MAX_QUOTA_KEEP_CLICKS = 3
QUOTA_TIMEOUT_SECONDS = 30.0
QUOTA_SAFE_TIMEOUT_SECONDS = 20.0
QUOTA_SAFE_FRAMES = 2
# H3 中止/客房寻珍收尾页白名单：仅在有界时间内处理 OCR 确认过的「确认」与
# 「退出」按钮，回到可继续状态或零点击诊断停止；「重新挑战」永不在白名单内。
ABORT_START_TIMEOUT_SECONDS = 15.0
ABORT_CONFIRM_TIMEOUT_SECONDS = 15.0
ABORT_SETTLEMENT_TIMEOUT_SECONDS = 15.0
ABORT_RETURN_TIMEOUT_SECONDS = 20.0
MAX_ABORT_CONFIRM_CLICKS = 3
MAX_ABORT_EXIT_CLICKS = 3
HOME_CONFIRM_FRAMES = 2
TEAM_SETUP_TIMEOUT_SECONDS = 4.0
LEVEL_SWITCH_TIMEOUT_SECONDS = 6.0
TIER_MISMATCH_FRAMES = 3
# A single OCR frame can misread or truncate the room HUD counter.  Only
# consecutive conflicting readings should stop the run; unreadable
# frames after a conflict wait a short bounded window instead of falling
# through to other actions or counting as unknown input.
ROOM_MISMATCH_FRAMES = 3
ROOM_MISMATCH_TIMEOUT_SECONDS = 2.0
# When the task is started in the middle of a run, give the small top-left HUD
# a short window to produce a clear level name and difficulty.  Never guess
# those values from the lobby settings when adopting an in-progress room.
RESUME_OCR_TIMEOUT_SECONDS = 6.0
DOOR_MEMORY_SECONDS = 1.5
# OCR can lose a shop label for a frame while the camera turns.  Remember a
# recently seen shop in the same room so the NPC's overhead icon cannot win a
# template-only battle match during that flicker.
SHOP_LABEL_MEMORY_SECONDS = 2.0
# Approaching a room objective uses short 460 ms forward steps and re-reads
# the interaction prompt after every step.  A merchant approach must not use
# the multi-second battle-door walk: momentum carried the character past the
# shop prompt and straight into the next room's fight.
SHOP_APPROACH_WALK_SECONDS = 0.46
# A shop sign visible from across the room is a doorway, not the merchant
# standing right in front of the player.  Walk longer while the sign is still
# readable; the prompt check in _hold_walk still releases W before overshoot.
SHOP_DOOR_WALK_SECONDS = 1.5
# While the shop sign stays readable the approach is still making progress,
# so its timeout restarts, bounded by this long window from the commitment.
SUPPLY_APPROACH_MAX_SECONDS = 90.0
# After leaving a shop the same room is searched for a battle door only; do
# not walk back into that shop in a loop.
SHOP_RETURN_SEARCH_TIMEOUT_SECONDS = 45.0
# Walking up to the hourglass can overshoot the interaction range, and both
# the floating door label and the F prompt can be outside the current view.
# Keep a bounded window for turn-scanning back onto the prompt.
APPROACH_TIMEOUT_SECONDS = 60.0
# A chosen battle door's floating badge fades as the player gets close.  If it
# stays missing, only continue straight for a couple more holds before backing
# up diagonally (S+A / S+D) to bring the door back into view.  Pure S can catch
# on a doorframe, while a diagonal sidestep clears it.  This avoids running
# against a wall for the rest of the approach timeout when the doorway was
# missed.
APPROACH_BLIND_WALK_LIMIT = 2
APPROACH_BACK_WALK_SECONDS = 2.0
APPROACH_BACK_SIDES = ("a", "d")
HOURGLASS_SEARCH_TIMEOUT_SECONDS = 45.0
# The next-room prompt is a separate OCR region and can vanish while the
# camera turns or a shop sign passes over it.  Keep searching for a bounded
# window instead of counting those frames as unrecognised input and stopping
# immediately; the room counter is still confirmed during this search.
ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS = 45.0
# A room can open with the hourglass hint already visible while the player is
# still a short walk outside its interaction range.  Move toward it for a few
# seconds first, then alternate a short turn and another walk so the search can
# still find an hourglass that started off-centre.  Both phases stay inside the
# bounded hourglass timeout above.
HOURGLASS_WALK_SECONDS = 3.0
# After the final boss dies the player must walk to two floating world labels:
# 住宿激励 (settlement) first, then 退房离店 (checkout).  Each target is steered
# onto with the same proportional camera gain as a battle door.
FINAL_TARGET_WALK_SECONDS = 3.0
FINAL_TARGET_SEARCH_TIMEOUT_SECONDS = 45.0
# Walking toward the final-room settlement/checkout point can press the
# character against the doorway.  After two full W holds without the matching
# interaction prompt, strafe sideways (A and D alternating) to clear the
# doorframe before steering onto the floating label again.
FINAL_BLOCKED_WALK_LIMIT = 2
FINAL_SIDESTEP_SECONDS = 1.0
FINAL_SIDESTEP_SIDES = ("a", "d")
MAX_FINAL_SIDESTEPS = 4
# Distant door labels can fade while a floating 住宿激励 label is still
# readable.  That label is only a temporary walking waypoint in any room: no F
# is pressed from it, and a readable battle door always wins.
BONUS_WAYPOINT_WALK_SECONDS = 1.5
# The tiny HUD difficulty can disappear from OCR for a moment while the camera
# turns.  Once the room counter and expected tier are known, keep acting for a
# bounded grace period instead of treating the empty OCR result as an unknown
# frame and stopping with a generic message.
TIER_OCR_GRACE_SECONDS = 10.0
TURN_POLL_SECONDS = 0.08
# A blind sweep turns with a full mouse step and the game camera keeps
# drifting after the input.  Give it time to settle before the next frame is
# captured; otherwise OCR keeps reading a moving view and can spin at the same
# heading forever until the search recovery fires.
SWEEP_SETTLE_SECONDS = 0.35
DOOR_GAIN_MIN = 0.03
# High-DPI mice can rotate far more than 0.8 reference pixels per count.  The
# old upper bound rejected that measurement, leaving the default first guess
# in place forever and throwing the badge off-screen on every attempt.
DOOR_GAIN_MAX = 100.0
DOOR_GAIN_SMOOTHING = 0.5
DOOR_TURN_SAMPLE_SECONDS = 6.0
# Initial short probes intentionally move only a little at low sensitivity;
# accumulate several of them until the displacement is large enough to read.
DOOR_PROBE_MIN_PIXELS = 2.0
# A known gain still has to accept small turns: near the aim point, or on a
# high-DPI mouse, a perfectly useful proportional turn can be only a few
# mouse counts.  Once a displacement is readable, compare it with what the
# current gain predicts.  OCR coordinates are integers, so a few pixels of
# shortfall are tolerated; gross disagreement is a dirty sample (residual
# sweep inertia, a misread badge, or a gain that has become unusable).
DOOR_GAIN_DIRTY_FACTOR = 4.0
DOOR_GAIN_DIRTY_RATIO = 0.75
DOOR_GAIN_DIRTY_PIXELS = 4.0
# Never write a dirty measurement as the gain.  If several consecutive
# samples cannot be explained by the current gain, discard the gain instead
# and fall back to the short probes so the camera can re-measure from scratch.
DOOR_GAIN_DIRTY_LIMIT = 3


@dataclass(frozen=True)
class HotelRoomDetail:
    """Confirmed timing and stamina facts for one hotel room progress row."""

    progress: tuple[int, int] | None
    seconds: float | None = None
    door_seconds: float | None = None
    renew_seconds: float | None = None
    stamina: int | None = None


@dataclass(frozen=True)
class HotelResult:
    ok: bool
    message: str
    rooms: tuple[tuple[int, int], ...] = ()
    actions: int = 0
    stamina_spent: int = 0
    next_run_allowed: bool = True
    room_details: tuple[HotelRoomDetail, ...] = ()
    unattributed_stamina: int = 0


def _same_action(left: HotelAction | None, right: HotelAction | None) -> bool:
    if left is None or right is None:
        return False
    if (left.kind, left.label, left.key) != (right.kind, right.label, right.key):
        return False
    if left.point is None or right.point is None:
        return left.point == right.point
    return (abs(left.point[0] - right.point[0]) <= 20
            and abs(left.point[1] - right.point[1]) <= 20)


def _debug_words(view) -> list:
    """Temporary: OCR candidates around the far door for diagnosing misses."""
    import cv2

    if not isinstance(view, vision.FrameView) or not view.valid():
        return []
    frame = view.frame
    out = []
    for box in (vision.DOOR_SEARCH, *vision.DOOR_SEARCH_TILES):
        l, t, r, b = (int(v) for v in box)
        crop = frame[t:b, l:r, :3]
        if crop.size == 0:
            continue
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        try:
            raw = view.task.ocr(
                frame=crop, threshold=.3, log=False, screenshot=False,
            ) or ()
        except Exception:
            raw = ()
        for word in raw:
            name = str(getattr(word, "name", "")).strip()
            if "战" not in name and "斗" not in name:
                continue
            out.append(
                f"{name} s={float(getattr(word, 'score', 0)):.2f} "
                f"x={l + float(word.x) / 2 + float(word.width) / 4:.0f} "
                f"y={t + float(word.y) / 2 + float(word.height) / 4:.0f} "
                f"w={float(word.width) / 2:.0f}x{float(word.height) / 2:.0f}"
            )
    return out


class HotelEngine:
    def __init__(
        self,
        session,
        *,
        mode: str = "lowest",
        offset: int = 1,
        level: str = "",
        team: int = 1,
        reader=None,
        hit_factory=None,
        clock=None,
        combat_factory=None,
        resume: bool = False,
        reward: str = "decline",
        max_rooms: int = 0,
        run_mode: str = "full",
        stamina_budget: int = 0,
        weekly_free: bool = False,
        perks: bool = False,
        ledger=None,
    ):
        if mode not in vision.TIER_MODES:
            raise ValueError("旅馆难度模式无效")
        if level not in ("", *vision.HOTEL_LEVELS):
            raise ValueError("旅馆关卡设置无效")
        if type(team) is not int or team not in (1, 2, 3, 4):
            raise ValueError("旅馆队伍设置无效")
        if not isinstance(resume, bool):
            raise ValueError("旅馆中途继续设置无效")
        if reward not in REWARD_MODES:
            raise ValueError("旅馆结算奖励设置无效")
        if type(max_rooms) is not int or max_rooms not in QUOTA_MAX_ROOMS:
            raise ValueError("旅馆最大房间数设置无效")
        if run_mode not in RUN_MODES:
            raise ValueError("旅馆运行模式设置无效")
        if type(stamina_budget) is not int or stamina_budget not in VALID_BUDGETS:
            raise ValueError("旅馆单局精力预算设置无效")
        if not isinstance(weekly_free, bool):
            raise ValueError("旅馆每周免费报酬设置无效")
        if not isinstance(perks, bool):
            raise ValueError("旅馆会员特权设置无效")
        self.session = session
        self.mode = mode
        self.offset = offset
        self.level = level
        self.team = team
        self.resume = resume
        self.reward = reward
        self.run_mode = run_mode
        self.max_rooms = max_rooms if run_mode == "full" else 0
        self.stamina_budget = stamina_budget
        self.weekly_free = weekly_free
        self.perks = perks
        self.ledger = ledger
        self._budget = RewardBudget(reward, stamina_budget)
        self._lobby = LobbyCleanup(self, weekly=weekly_free, perks=perks)
        self._charge_record_id: str | None = None
        self._charge_group: str | None = None
        self._reward_choice_used: str | None = None
        self._base_completion_message = ""
        self._new_run_registered = False
        self._won_rooms: set[tuple[int, int]] = set()
        self._won_orphan_victory = False
        self._room_elite: dict[tuple[int, int], bool] = {}
        self._early_exit_active = False
        self._early_room: tuple[int, int] | None = None
        self._early_started_at = None
        self._early_esc_at = None
        self._early_esc_presses = 0
        self._early_quit_at = None
        self._early_quit_clicks = 0
        self._early_confirm_at = None
        self._early_confirm_clicks = 0
        self._early_exit_at = None
        self._early_exit_clicks = 0
        self._early_exit_clicked = False
        self._speedrun_wait_room = None
        self._speedrun_wait_since = None
        self._mid_chest_room: tuple[int, int] | None = None
        self._mid_chest_active = False
        self._mid_chest_clicked = False
        self._chest_done_rooms: set[tuple[int, int]] = set()
        self._chest_search_since = None
        self._chest_presses = 0
        self._chest_pressed_at = None
        self._mid_chest_fallback_note: str | None = None
        self._rooms_cleared = 0
        self._quota_orphan_victory = False
        self._quota_exit_active = False
        self._quota_started_at = None
        self._quota_esc_at = None
        self._quota_esc_presses = 0
        self._quota_keep_at = None
        self._quota_keep_clicks = 0
        self._quota_keep_clicked = False
        self._quota_done_frames = 0
        self._quota_wait_room = None
        self._quota_wait_since = None
        self._quota_safe_frames = 0
        self.resumed = False
        self._resume_since = None
        self.task = session.task
        self.reader = reader or (lambda frame: FrameView(frame, self.task))
        self.hit_factory = hit_factory
        self.clock = clock or session.now
        self.combat_factory = combat_factory
        self.guard = getattr(session, "_ensure_running", lambda: None)
        self.expected_tier = (
            target_tier(mode, None)
            if mode in ("lowest", *vision.TIERS)
            else None
        )
        self.register_sent = False
        self._register_clicked_at = None
        self._register_clicks = 0
        self._search_since = None
        self._search_room = None
        self._sweep = None
        self._search_recoveries = 0
        self._recovery_active = False
        self._recovery_started_at = None
        self._recovery_reason = ""
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._combat_retries = 0
        self._start_retries = 0
        self._start_retry_room = None
        self._retry_started_mono = None
        self._retry_awaiting_press = False
        self._retry_pending = False
        self._retry_started_at = None
        self._abandon_clicked_at = None
        self._training_panel_at = None
        self._training_panel_presses = 0
        self._training_tab_at = None
        self._training_tab_clicks = 0
        self._training_card_at = None
        self._training_card_clicks = 0
        self._training_enter_at = None
        self._training_enter_presses = 0
        self.last_progress: tuple[int, int] | None = None
        self.rooms: list[tuple[int, int]] = []
        self._room_timing_history: list[dict] = []
        self._room_timing_active: dict | None = None
        self._timing_unattributed_stamina = 0
        self.actions = 0
        self._pending: HotelAction | None = None
        self._walk_stop_frame = None
        self._unknown = 0
        self._unstable = 0
        self._known_wait = False
        self._debug_grab = False
        self._card_page = None
        self._card_select_at = None
        self._card_select_started_at = None
        self._card_read_started_at = None
        self._card_pick_unreadable = False
        self._card_confirm_at = None
        self._pending_card_title = None
        self._card_tooltip_at = None
        self._card_tooltip_clicks = 0
        self._card_policy = None
        self._card_policy_error = None
        self._card_policy_last_note = None
        self._reshape_pressed_at = None
        self._reshape_presses = 0
        self._settlement_pressed_at = None
        self._bonus_clicked_at = None
        self._bonus_clicks = 0
        self._paid_quote_started_at = None
        self._paid_quote_value = None
        self._paid_quote_polls = 0
        self._paid_reward_fallback_note = None
        self._settlement_presses = 0
        self._final_walks_without_prompt = 0
        self._final_side_steps = 0
        self._reward_clicks = 0
        self._reward_clicked_at = None
        self._reward_card_clicks = 0
        self._reward_card_clicked_at = None
        self._exit_clicked_at = None
        self._exit_clicks = 0
        self._shop_exit_at = None
        self._shop_exits = 0
        self._shop_entry_at = None
        self._shop_entry_presses = 0
        self._shop_entry_frame = None
        self._home_frames = 0
        self._team_tab_at = None
        self._team_apply_at = None
        self._team_apply_clicks = 0
        self._level_back_at = None
        self._tier_mismatch = None
        self._tier_mismatch_frames = 0
        self._tier_mismatch_room = None
        self._room_mismatch = None
        self._room_mismatch_frames = 0
        self._room_mismatch_at = None
        # Once the difficulty has been chosen at registration or confirmed
        # from the in-room HUD at takeover, later room frames must not keep
        # OCRing the tiny tier glyph.  It is frequently covered by a door
        # label or misread while the camera turns, and is no longer needed to
        # play the run.
        self._tier_verified = False
        self._door_x = None
        self._door_seen_at = None
        self._approach_started_at = None
        self._approach_room = None
        self._approach_supply = False
        self._supply_since = None
        self._approach_blind_walks = 0
        self._approach_backing = False
        self._approach_back_side = APPROACH_BACK_SIDES[0]
        self._approach_walk_blind = False
        self._approach_realign = False
        self._supply_turned = False
        self._supply_blind_walks = 0
        self._supply_bypass_room = None
        self._supply_bypass_at = None
        self._supply_bypass_walks = 0
        self._supply_bypass_frame = None
        self._shop_visited_room = None
        self._shop_visited_at = None
        self._shop_seen_room = None
        self._shop_seen_at = None
        self._hourglass_room = None
        self._hourglass_since = None
        self._final_cleared_room = None
        self._final_stage = None
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._tier_missing_since = None
        self._door_gain = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._door_turn_sample_tainted = False
        self._door_gain_dirty_samples = 0
        self._bonus_waypoint_x = None
        self._bonus_waypoint_seen_at = None
        self._reset_abort_state()

    # ---- reporting -------------------------------------------------------
    def _info(self, label: str, message: str):
        setter = getattr(self.task, "info_set", None)
        if callable(setter):
            try:
                setter(label, message)
            except Exception:
                pass

    def _log(self, message: str):
        try:
            self.session.log(f"旅馆：{message}")
        except Exception:
            pass

    def _timing_now(self):
        try:
            return float(self.clock())
        except Exception:
            return None

    def _timing_pause_door(self, now):
        active = self._room_timing_active
        if active is not None and active["door_started"] is not None:
            active["door"] += max(0.0, now - active["door_started"])
            active["door_started"] = None

    def _timing_pause_renew(self, now):
        active = self._room_timing_active
        if active is not None and active["renew_started"] is not None:
            active["renew"] += max(0.0, now - active["renew_started"])
            active["renew_started"] = None

    def _timing_start_door(self, now=None):
        if now is None:
            now = self._timing_now()
        active = self._room_timing_active
        if active is None or now is None:
            return
        active["door_seen"] = True
        if active["door_started"] is None:
            active["door_started"] = now

    def _timing_start_renew(self, now=None):
        if now is None:
            now = self._timing_now()
        active = self._room_timing_active
        if active is None or now is None:
            return
        active["renew_seen"] = True
        if active["renew_started"] is None:
            active["renew_started"] = now

    def _timing_row(self, active, now):
        if now is None:
            now = active["started"]
        door = active["door"]
        if active["door_started"] is not None:
            door += max(0.0, now - active["door_started"])
        renew = active["renew"]
        if active["renew_started"] is not None:
            renew += max(0.0, now - active["renew_started"])
        return HotelRoomDetail(
            progress=active["progress"],
            seconds=round(max(0.0, now - active["started"]), 3),
            door_seconds=round(door, 3) if active["door_seen"] else None,
            renew_seconds=round(renew, 3) if active["renew_seen"] else None,
            stamina=active.get("stamina"),
        )

    def _timing_start_room(self, room):
        now = self._timing_now()
        active = self._room_timing_active
        if active is not None and tuple(active["progress"]) == tuple(room):
            return
        if active is not None:
            self._timing_pause_door(now)
            self._timing_pause_renew(now)
            self._room_timing_history.append(self._timing_row(active, now))
            self._room_timing_active = None
        if now is None:
            return
        self._room_timing_active = {
            "progress": tuple(room),
            "started": now,
            "door_started": None,
            "door": 0.0,
            "door_seen": False,
            "renew_started": None,
            "renew": 0.0,
            "renew_seen": False,
            "stamina": 0,
        }

    def _timing_details(self):
        now = self._timing_now()
        rows = [
            item if isinstance(item, HotelRoomDetail) else HotelRoomDetail(
                progress=item["progress"], seconds=item.get("seconds"),
                door_seconds=item.get("door_seconds"),
                renew_seconds=item.get("renew_seconds"),
                stamina=item.get("stamina"),
            )
            for item in self._room_timing_history
        ]
        if self._room_timing_active is not None:
            rows.append(self._timing_row(self._room_timing_active, now))
        return tuple(rows)

    def _stop(self, message: str, frame=None) -> HotelResult:
        self._info("旅馆停止", message)
        self._log(message)
        if frame is not None:
            save = getattr(self.session, "save", None)
            if callable(save):
                try:
                    save(frame, "stop")
                except Exception:
                    pass
        return HotelResult(
            False, message, tuple(self.rooms), self.actions,
            stamina_spent=self._budget.spent,
            room_details=self._timing_details(),
            unattributed_stamina=self._timing_unattributed_stamina,
        )

    # ---- pending-charge ledger -------------------------------------------
    def _ledger_blocked(self, group: str) -> bool:
        if self.ledger is None:
            return False
        try:
            return bool(self.ledger.blocked_for(group))
        except Exception:
            return True

    def _ledger_prepare(
        self, group: str, kind: str, detail: dict, expected: dict | None = None,
    ) -> tuple[str | None, str | None]:
        if self.ledger is None:
            return None, None
        try:
            if self.ledger.blocked_for(group):
                return None, (
                    f"旅馆扣费守卫：{group} 存在待核记录或待核记录文件损坏，"
                    "未发送点击，请先手动核对。"
                )
            record = self.ledger.begin(
                kind,
                task=str(getattr(self.task, "name", "") or ""),
                detail=detail,
                expected=expected or {},
                group=group,
            )
            record_id = record.get("id") if isinstance(record, dict) else None
            if not record_id or not self.ledger.mark_dispatched(record_id):
                return None, (
                    "旅馆扣费守卫：无法把待核记录标记为已发送，未发送点击，"
                    "请检查待核记录文件。"
                )
            return record_id, None
        except Exception as exc:
            return None, (
                f"旅馆扣费守卫：无法登记或保存待核记录（{type(exc).__name__}），"
                "未发送点击，请检查待核记录文件。"
            )

    def _ledger_settle(self, record_id: str | None) -> tuple[bool, str | None]:
        if not record_id or self.ledger is None:
            return True, None
        try:
            if not self.ledger.settle(record_id):
                return False, (
                    "旅馆扣费守卫：待核记录不存在或无法核销，请手动核对待核记录。"
                )
            return True, None
        except Exception as exc:
            return False, (
                f"旅馆扣费守卫：保存核销结果失败（{type(exc).__name__}），"
                "请手动核对待核记录。"
            )

    def _startup_ledger_error(self) -> str | None:
        groups = []
        if self.run_mode == "full" and self.reward != "decline":
            groups.append("hotel_reward")
        if self.weekly_free:
            groups.append("hotel_weekly")
        if self.perks:
            groups.append("hotel_perk")
        for group in groups:
            if self._ledger_blocked(group):
                return (
                    f"旅馆启动前发现 {group} 有待核验记录或待核记录文件损坏，"
                    "未操作游戏，请先核对后再运行。"
                )
        return None

    def _reset_early_exit_state(self):
        self._early_exit_active = False
        self._early_room = None
        self._early_started_at = None
        self._early_esc_at = None
        self._early_esc_presses = 0
        self._early_quit_at = None
        self._early_quit_clicks = 0
        self._early_confirm_at = None
        self._early_confirm_clicks = 0
        self._early_exit_at = None
        self._early_exit_clicks = 0
        self._early_exit_clicked = False
        self._speedrun_wait_room = None
        self._speedrun_wait_since = None

    def _reset_mid_chest_state(self):
        self._mid_chest_room = None
        self._mid_chest_active = False
        self._mid_chest_clicked = False
        self._chest_done_rooms.clear()
        self._chest_search_since = None
        self._chest_presses = 0
        self._chest_pressed_at = None
        self._mid_chest_fallback_note = None

    def _reset_abort_state(self):
        """Clear H3 abort/客房寻珍 whitelist-chain state."""
        self._abort_pending_at = None
        self._abort_stage: str | None = None
        self._abort_stage_at: float | None = None
        self._abort_confirm_at: float | None = None
        self._abort_confirm_clicks = 0
        self._abort_exit_at: float | None = None
        self._abort_exit_clicks = 0
        self._abort_settlement_title = ""
        self._abort_saw_confirm = False
        self._abort_saw_settlement = False

    def _reset_run_state(self):
        """Clear per-run state after a failed run is abandoned for a retry."""
        self._reset_start_retry()
        self.last_progress = None
        self.rooms = []
        self.register_sent = False
        self._register_clicked_at = None
        self._register_clicks = 0
        self._tier_verified = False
        self._tier_mismatch = None
        self._tier_mismatch_frames = 0
        self._tier_mismatch_room = None
        self._room_mismatch = None
        self._room_mismatch_frames = 0
        self._room_mismatch_at = None
        self._tier_missing_since = None
        self._resume_since = None
        self._home_frames = 0
        self._exit_clicked_at = None
        self._exit_clicks = 0
        self._level_back_at = None
        self._team_tab_at = None
        self._team_apply_at = None
        self._team_apply_clicks = 0
        self._training_panel_at = None
        self._training_panel_presses = 0
        self._training_tab_at = None
        self._training_tab_clicks = 0
        self._training_card_at = None
        self._training_card_clicks = 0
        self._training_enter_at = None
        self._training_enter_presses = 0
        self._shop_exit_at = None
        self._shop_exits = 0
        self._shop_entry_frame = None
        self._shop_visited_room = None
        self._shop_visited_at = None
        self._shop_seen_room = None
        self._shop_seen_at = None
        self._sweep = None
        self._settlement_pressed_at = None
        self._settlement_presses = 0
        self._bonus_clicked_at = None
        self._bonus_clicks = 0
        self._paid_quote_started_at = None
        self._paid_quote_value = None
        self._paid_quote_polls = 0
        self._paid_reward_fallback_note = None
        self._reward_clicks = 0
        self._reward_clicked_at = None
        self._reward_card_clicks = 0
        self._reward_card_clicked_at = None
        self._reshape_pressed_at = None
        self._reshape_presses = 0
        self._quota_reset_wait()
        self._quota_exit_active = False
        self._quota_started_at = None
        self._quota_esc_at = None
        self._quota_esc_presses = 0
        self._quota_keep_at = None
        self._quota_keep_clicks = 0
        self._quota_keep_clicked = False
        self._quota_done_frames = 0
        self._quota_orphan_victory = False
        self._pending = None
        self._unknown = 0
        self._unstable = 0
        self._reset_approach()
        self._reset_card()
        if self._card_policy is not None:
            self._card_policy.reset_stay()
        self._reset_abort_state()
        self._won_rooms.clear()
        self._won_orphan_victory = False
        self._room_elite.clear()
        self._new_run_registered = False
        self._reset_early_exit_state()
        self._reset_mid_chest_state()
        self._reward_choice_used = None

    def _abort_complete_message(self) -> str:
        pages = []
        if self._abort_saw_confirm:
            pages.append("客房寻珍确认页")
        if self._abort_saw_settlement:
            pages.append(f"结算页「{self._abort_settlement_title or '住宿中止'}」")
        where = "、".join(pages) or "住宿中止/客房寻珍"
        clicks = []
        if self._abort_confirm_clicks:
            clicks.append("确认")
        if self._abort_exit_clicks:
            clicks.append("退出")
        clicked = "、".join(clicks) or "无"
        return (
            f"识别到旅馆收尾页面（{where}）：仅按白名单点击「{clicked}」，"
            "已确认返回大世界/旅馆大厅，未点击「重新挑战」；"
            "本局以收尾页结束，已停止。"
        )

    def _complete_abort_chain(self, view, now: float) -> HotelAction | None:
        """Hand a finished whitelist chain back to retry/quota or stop."""
        if self._retry_pending:
            self._log(
                "旅馆收尾页已按白名单处理并返回可继续状态，继续执行战斗失败后的自动重试"
            )
            self._reset_abort_state()
            return None
        if self._quota_exit_active:
            self._log(
                "旅馆收尾页已按白名单处理并返回可继续状态，继续确认达到最大房间数后的保存退出"
            )
            self._reset_abort_state()
            return None
        message = self._abort_complete_message()
        if self._recovery_active:
            message += "寻路恢复因收尾页面中断，已停止并保留当前画面。"
        return HotelAction("stop", message)

    def _abort_recovery_action(
        self, view, frame, now: float,
    ) -> HotelAction | None:
        """Bounded H3 whitelist chain for 客房寻珍 / settlement pages.

        Only OCR-confirmed 「确认」 (客房寻珍) and 「退出」 (settlement) buttons
        may be clicked.  「重新挑战」 is never read or clicked, and any missing
        or ambiguous button leads to a zero-input diagnostic stop after a
        bounded timeout.
        """
        confirm_page = vision.abort_confirm_page(view)
        if confirm_page:
            self._abort_pending_at = None
            self._abort_saw_confirm = True
            if self._abort_stage != "confirm":
                self._abort_stage = "confirm"
                self._abort_stage_at = now
                self._log(
                    "识别到「客房寻珍」确认页：仅允许白名单「确认」按钮（不点重新挑战）"
                )
            action = vision.abort_confirm_action(view)
            if action is None:
                self._known_wait = True
                stage_at = (
                    self._abort_stage_at if self._abort_stage_at is not None else now
                )
                if now - stage_at >= ABORT_CONFIRM_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop",
                        "识别到「客房寻珍」确认页，但未识别到白名单「确认」按钮，"
                        "已停止并保留当前画面（未点击任何按钮，未点重新挑战）。",
                    )
                return None
            if self._abort_confirm_clicks >= MAX_ABORT_CONFIRM_CLICKS:
                return HotelAction(
                    "stop",
                    f"「客房寻珍」确认页点击「确认」{MAX_ABORT_CONFIRM_CLICKS} 次后仍未离开，"
                    "已停止并保留当前画面（未点击其他按钮）。",
                )
            if (
                self._abort_confirm_at is not None
                and now - self._abort_confirm_at < RETRY_SECONDS
            ):
                self._known_wait = True
                return None
            return action
        settlement_title = vision.abort_settlement_title(view)
        if settlement_title is not None:
            self._abort_pending_at = None
            self._abort_saw_settlement = True
            self._abort_settlement_title = settlement_title
            if self._abort_stage != "settlement":
                self._abort_stage = "settlement"
                self._abort_stage_at = now
                self._log(
                    f"识别到旅馆结算页「{settlement_title}」：仅允许白名单「退出」按钮（不点重新挑战）"
                )
            action = vision.abort_settlement_action(view)
            if action is None:
                self._known_wait = True
                stage_at = (
                    self._abort_stage_at if self._abort_stage_at is not None else now
                )
                if now - stage_at >= ABORT_SETTLEMENT_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop",
                        f"识别到结算页「{settlement_title}」，但未识别到白名单「退出」按钮，"
                        "已停止并保留当前画面（未点击「重新挑战」或其他按钮）。",
                    )
                return None
            if self._abort_exit_clicks >= MAX_ABORT_EXIT_CLICKS:
                return HotelAction(
                    "stop",
                    f"结算页「{settlement_title}」点击「退出」{MAX_ABORT_EXIT_CLICKS} 次后仍未离开，"
                    "已停止并保留当前画面（未点击「重新挑战」）。",
                )
            if (
                self._abort_exit_at is not None
                and now - self._abort_exit_at < RETRY_SECONDS
            ):
                self._known_wait = True
                return None
            return action
        if self._abort_stage == "confirm":
            if vision.returned_home(view) or vision.registration_level(view) is not None:
                return self._complete_abort_chain(view, now)
            if self._abort_confirm_at is None:
                # 页面在未点击任何按钮时离开：按误识别处理，回到普通流程。
                self._reset_abort_state()
                return None
            self._known_wait = True
            clicked_at = (
                self._abort_confirm_at if self._abort_confirm_at is not None else now
            )
            stage_at = (
                self._abort_stage_at if self._abort_stage_at is not None else now
            )
            if now - max(stage_at, clicked_at) >= ABORT_RETURN_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    "识别到「客房寻珍」确认页并点击「确认」后未能确认进入结算页或返回大世界，"
                    "已停止并保留当前画面（未点击「重新挑战」或其他按钮）。",
                )
            return None
        if self._abort_stage == "settlement":
            if vision.returned_home(view) or vision.registration_level(view) is not None:
                return self._complete_abort_chain(view, now)
            if vision.settlement_exit_action(view) is not None:
                # 收尾页已切到正常的「退房离店」结算页，交回普通结算退出流程。
                self._log("旅馆收尾页已切换到正常结算页，交回结算退出流程")
                self._reset_abort_state()
                return None
            self._known_wait = True
            stage_at = (
                self._abort_stage_at if self._abort_stage_at is not None else now
            )
            anchor = max(
                stage_at,
                self._abort_exit_at if self._abort_exit_at is not None else float("-inf"),
            )
            if now - anchor >= ABORT_RETURN_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    f"识别到结算页「{self._abort_settlement_title or '住宿中止'}」后未能确认返回大世界或旅馆大厅，"
                    "已停止并保留当前画面（未点击「重新挑战」）。",
                )
            return None
        if self._abort_pending_at is not None:
            self._known_wait = True
            if now - self._abort_pending_at >= ABORT_START_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    "战斗已中止，但未识别到「客房寻珍」确认页的白名单「确认」按钮或结算页的白名单「退出」按钮，"
                    "已停止并保留当前画面（未点击任何按钮，未点重新挑战）。",
                )
            return None
        return None

    def _search_turn_action(
        self, room: tuple[int, int], label: str, now: float,
    ) -> HotelAction:
        """Blind turn-sweep; recover the run when it finds nothing for too long."""
        self._timing_start_door(now)
        if self._search_since is None or self._search_room != room:
            self._search_since = now
            self._search_room = room
            self._sweep = None
        if (
            self._sweep is not None
            and self._sweep.complete
            and self._search_room == room
        ):
            return self._begin_recovery(
                now,
                f"在房间 {room[0]}/{room[1]} 已转满一圈仍未找到可寻路目标",
            )
        timeout = SEARCH_RECOVERY_TIMEOUT_SECONDS
        if (
            self._sweep is not None
            and self._sweep.readable
            and self._sweep.tracking
            and not self._sweep.complete
        ):
            timeout = max(timeout, SEARCH_TRACKED_TIMEOUT_SECONDS)
        if now - self._search_since >= timeout:
            return self._begin_recovery(
                now,
                f"在房间 {room[0]}/{room[1]} 转圈寻找可寻路目标超过 "
                f"{timeout:g} 秒，仍无法确认转满一圈",
            )
        return HotelAction("turn", label, key=SEEK_TURN)

    def _blind_sweep_steps(self, action: HotelAction) -> tuple[int | None, ...]:
        """Mouse steps for one blind turn action.

        A steered turn carries its own proportional count.  A blind sweep
        aims for ``BLIND_SWEEP_TARGET_PIXELS`` of camera travel split into
        full-width mouse steps, so a low-sensitivity camera still covers a
        full circle within the bounded search window instead of creeping a
        few degrees per OCR pass.
        """
        if action.step is not None:
            return (action.step,)
        default = TURN_STEPS.get(action.key)
        if action.key not in ("left", "right"):
            return (None,)
        gain = self._door_gain
        if gain is None or not isfinite(gain) or gain <= 0:
            return (None,)
        total = int(round(BLIND_SWEEP_TARGET_PIXELS / gain))
        total = max(1, min(BLIND_SWEEP_MAX_COUNTS, total))
        full = abs(int(default))
        sign = 1 if action.key == "right" else -1
        steps: list[int | None] = []
        while total > 0:
            chunk = min(full, total)
            step = sign * chunk
            if len(steps) == 0 and chunk == full:
                # Keep the default full-width step argument-free.
                steps.append(None)
            else:
                steps.append(step)
            total -= chunk
        return tuple(steps)

    def _sweep_turn(self, direction: str) -> bool:
        """Turn to the next view worth reading, following it in the picture.

        Returns False when the capture cannot be measured; the caller then
        falls back to the count-based blind sweep and its safety timeout.
        """
        if direction not in ("left", "right"):
            return False
        if self._sweep is None:
            self._sweep = SweepTracker()
        sweep = self._sweep
        sweep.observe(self.session.screen())
        if not sweep.readable:
            return False
        if not sweep.complete:
            start = sweep.travel
            for _ in range(SWEEP_MAX_TURNS_PER_LOOK):
                step = sweep.step
                signed = -step if direction == "left" else step
                turn_view(
                    self.task, self.session, self.guard, direction,
                    feature="旅馆", step=signed,
                )
                self.session.sleep(TURN_POLL_SECONDS)
                linked = sweep.observe(
                    self.session.screen(), turned=step, final=False)
                if not linked:
                    self.session.sleep(SWEEP_RETRY_SECONDS)
                    linked = sweep.observe(
                        self.session.screen(), turned=step)
                if (
                    not linked
                    or sweep.complete
                    or abs(sweep.travel - start) >= SWEEP_LOOK_PIXELS
                ):
                    break
        self.session.sleep(SWEEP_SETTLE_SECONDS)
        return True

    def _begin_recovery(self, now: float, reason: str) -> HotelAction:
        if self._search_recoveries >= MAX_SEARCH_RECOVERIES:
            return HotelAction(
                "stop",
                f"{reason}；已连续恢复 {MAX_SEARCH_RECOVERIES} 次仍未找到可寻路目标，"
                "已停止并保留当前画面。",
            )
        self._search_recoveries += 1
        self._recovery_active = True
        self._recovery_started_at = now
        self._timing_start_renew(now)
        self._recovery_reason = reason
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._search_since = None
        self._search_room = None
        self._sweep = None
        self._pending = None
        self._log(f"{reason}，按 Esc 选择「保留进度」并「续订客房」重新进入")
        return HotelAction("press", RECOVERY_ESC_LABEL, key="esc")

    def _recovery_action(self, view, frame, now: float) -> HotelAction | None:
        pause = vision.pause_menu_action(view)
        if pause is not None:
            if self._keep_progress_clicks >= MAX_KEEP_PROGRESS_CLICKS:
                return HotelAction(
                    "stop",
                    "点击「保留进度」后仍未返回难度选择界面，已停止并保留当前画面。",
                )
            if (
                self._keep_progress_at is None
                or now - self._keep_progress_at >= RETRY_SECONDS
            ):
                return pause
            self._known_wait = True
            return None
        if self._keep_progress_clicked:
            rebook = vision.rebook_run_action(view)
            if rebook is not None:
                if self._rebook_clicks >= MAX_REBOOK_CLICKS:
                    return HotelAction(
                        "stop",
                        "点击「续订客房」后仍未进入房间，已停止并保留当前画面。",
                    )
                if (
                    self._rebook_at is None
                    or now - self._rebook_at >= RETRY_SECONDS
                ):
                    return rebook
                self._known_wait = True
                return None
            room, _tier = room_evidence(
                view, expected=self.expected_tier, include_tier=False,
            )
            if room is not None:
                if self.last_progress is not None and room != self.last_progress:
                    return HotelAction(
                        "stop",
                        f"续订客房后进入的房间 {room[0]}/{room[1]} 与原进度不符，"
                        "已停止并保留当前画面。",
                    )
                self._finish_recovery(now, room)
                return None
        elif (
            self._recovery_esc_at is None
            or (
                now - self._recovery_esc_at >= RECOVERY_ESC_RETRY_SECONDS
                and self._recovery_esc_presses < MAX_RECOVERY_ESC_PRESSES
            )
        ):
            return HotelAction("press", RECOVERY_ESC_LABEL, key="esc")
        if (
            self._recovery_started_at is not None
            and now - self._recovery_started_at >= RECOVERY_TIMEOUT_SECONDS
        ):
            return HotelAction(
                "stop",
                "按 Esc 保留进度并续订客房后未能重新进入房间，已停止并保留当前画面。",
            )
        self._known_wait = True
        return None

    def _finish_recovery(self, now: float, room: tuple[int, int]):
        self._timing_pause_renew(now)
        self._recovery_active = False
        self._recovery_started_at = None
        self._recovery_reason = ""
        self._recovery_esc_at = None
        self._recovery_esc_presses = 0
        self._keep_progress_at = None
        self._keep_progress_clicks = 0
        self._keep_progress_clicked = False
        self._rebook_at = None
        self._rebook_clicks = 0
        self._search_since = None
        self._search_room = None
        self._sweep = None
        self._pending = None
        final_cleared_room = self._final_cleared_room
        final_stage = self._final_stage
        self._reset_approach()
        if final_cleared_room == room:
            # 最终房已击败首领后寻找结算点也会触发恢复；重进同一房间时
            # 必须保留领奖/退房阶段，避免重新寻找已经消失的「住宿激励」。
            self._final_cleared_room = final_cleared_room
            self._final_stage = final_stage
            self._final_walks_without_prompt = 0
            self._final_side_steps = 0
        if self._shop_visited_room == room:
            # 重新进入同一房间后给它一个新的战斗门搜索窗口；商店仍记为
            # 已离开，避免再次走进商店形成循环。
            self._shop_visited_at = now
        self._log(
            f"已通过「保留进度」→「续订客房」重新进入房间 "
            f"{room[0]}/{room[1]}，继续寻找目标"
        )

    def _begin_retry(self, outcome) -> HotelResult | None:
        if self.run_mode != "full":
            return self._stop(
                "速刷模式战斗失败，已停止并保留当前画面（不自动重试、不重新登记）。",
                outcome.frame,
            )
        if self._combat_retries >= MAX_COMBAT_RETRIES:
            return self._stop(
                f"旅馆战斗失败后已自动重试 {MAX_COMBAT_RETRIES} 次仍未通过，"
                "已停止并保留当前画面。",
                outcome.frame,
            )
        self._combat_retries += 1
        self._retry_pending = True
        self._retry_started_at = self.clock()
        self._abandon_clicked_at = None
        self._search_since = None
        self._search_room = None
        self._sweep = None
        self._pending = None
        self._reset_approach()
        self._log(
            f"战斗失败，准备点击「终止并结算」后自动重试"
            f"（第 {self._combat_retries} 次）"
        )
        return None

    def _retry_action(self, view, frame, now: float) -> HotelAction | None:
        if self._abandon_clicked_at is None:
            abandon = vision.abandon_run_action(view)
            if abandon is not None:
                return abandon
            if now - self._retry_started_at >= RETRY_CONFIRM_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    "战斗失败后未识别到「终止并结算」按钮，已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if (
            vision.abandon_run_action(view) is not None
            or vision.rebook_run_action(view) is not None
        ):
            if now - self._abandon_clicked_at >= RECOVERY_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    "点击「终止并结算」后仍停留在当前对局页面，已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if vision.settlement_exit_action(view) is not None:
            # 终止后若先出现结算摘要页，由正常的「退出」流程离开；离开大厅后
            # 这里再清空本轮状态并重新登记，不会把失败结算当成通关。
            return None
        if (
            vision.registration_level(view) is not None
            or vision.returned_home(view)
        ):
            self._finish_retry()
            return None
        if now - self._abandon_clicked_at >= RECOVERY_TIMEOUT_SECONDS:
            return HotelAction(
                "stop",
                "点击「终止并结算」后未能返回旅馆大厅，已停止并保留当前画面。",
            )
        self._known_wait = True
        return None

    def _finish_retry(self):
        self._retry_pending = False
        self._retry_started_at = None
        self._abandon_clicked_at = None
        self._search_recoveries = 0
        self._reset_run_state()
        self._log("已终止失败的住宿，重新登记入住")

    # ---- maximum-rooms quota (H2) ----------------------------------------
    def _quota_reset_wait(self):
        self._quota_wait_room = None
        self._quota_wait_since = None
        self._quota_safe_frames = 0

    def _quota_blocks_combat(self) -> bool:
        """Quota reached in a non-final room: never take over a new fight."""
        return (
            self.max_rooms > 0
            and self._rooms_cleared >= self.max_rooms
            and self.last_progress is not None
            and self.last_progress[0] < self.last_progress[1]
        )

    def _quota_early(self, view, frame, now: float):
        """Pages before room evidence: finish an active save-exit, or hold
        instead of taking over another fight once the quota is reached."""
        if self.max_rooms <= 0:
            return None, False
        if self._quota_exit_active:
            action = self._quota_exit_action(view, frame, now)
            return action, action is None
        progress = self.last_progress
        if (
            progress is not None
            and progress[0] == progress[1]
            and self._final_cleared_room == progress
        ):
            # Final boss already defeated: keep the original reward/checkout flow.
            return None, False
        if (
            self._rooms_cleared >= self.max_rooms
            and find_combat_hud(frame) is not None
        ):
            if (
                progress is None
                and not self.register_sent
                and self.resume
                and self._rooms_cleared == 0
            ):
                # Resuming inside a fight that was already running before the
                # task started: finish that one fight via the normal takeover.
                return None, False
            self._known_wait = True
            if self._quota_wait_since is None:
                self._quota_wait_since = now
            if now - self._quota_wait_since >= QUOTA_SAFE_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    f"已达最大房间数（{self.max_rooms} 间），但画面仍显示战斗状态，"
                    f"{QUOTA_SAFE_TIMEOUT_SECONDS:g} 秒内未确认脱战安全室内状态，"
                    "已停止并保留当前画面（未按 Esc 保存，也未开始新的战斗）。",
                ), False
            return None, True
        return None, False

    def _quota_room(self, view, frame, now: float, room: tuple[int, int]):
        """Quota gate inside a confirmed room.  Returns (action, hold)."""
        if self.max_rooms <= 0:
            return None, False
        if room[0] == room[1] and self._final_cleared_room == room:
            # Final boss already defeated: keep the original reward/checkout flow.
            return None, False
        if self._quota_exit_active:
            action = self._quota_exit_action(view, frame, now)
            return action, action is None
        if self._rooms_cleared < self.max_rooms:
            self._quota_reset_wait()
            return None, False
        # Quota reached: never start another battle, never choose another door.
        self._known_wait = True
        if self._quota_wait_room != room or self._quota_wait_since is None:
            self._quota_wait_room = room
            self._quota_wait_since = now
            self._quota_safe_frames = 0
        if self._quota_safe(view, frame, room):
            self._quota_safe_frames += 1
            if self._quota_safe_frames >= QUOTA_SAFE_FRAMES:
                return self._begin_quota_exit(now, room), False
            return None, True
        self._quota_safe_frames = 0
        if now - self._quota_wait_since >= QUOTA_SAFE_TIMEOUT_SECONDS:
            return HotelAction(
                "stop",
                f"已达最大房间数（{self.max_rooms} 间），但战后选卡结束后 "
                f"{QUOTA_SAFE_TIMEOUT_SECONDS:g} 秒内未能确认脱战安全室内状态，"
                "已停止并保留当前画面（未按 Esc 保存，也未继续战斗）。",
            ), False
        return None, True

    def _quota_safe(self, view, frame, room: tuple[int, int]) -> bool:
        """Positive evidence of a post-battle, card-completed safe indoor room:
        the same non-final room HUD, a readable next-room door prompt, no
        combat HUD or battle-result banner, no card page/title and no start
        prompt.  Anything else is treated as unknown and never saved from."""
        if self.last_progress != room or room[0] >= room[1]:
            return False
        if self._card_page is not None or self._pending_card_title is not None:
            return False
        if view.text(vision.ROOM_TITLE, scale=view.text_scale) in vision._CARD_TITLES:
            return False
        if vision.battle_result(view) is not None:
            return False
        if find_combat_hud(frame) is not None:
            return False
        if not room_prompt(view, room):
            return False
        hint = vision.room_start_hint(view)
        if self._room_start(view) or (
            "开启战斗" in hint and "选择一扇门" not in hint
        ):
            return False
        return True

    def _begin_quota_exit(self, now: float, room: tuple[int, int]) -> HotelAction:
        self._quota_exit_active = True
        self._quota_started_at = now
        self._quota_esc_at = None
        self._quota_esc_presses = 0
        self._quota_keep_at = None
        self._quota_keep_clicks = 0
        self._quota_keep_clicked = False
        self._quota_done_frames = 0
        self._quota_reset_wait()
        self._log(
            f"已达最大房间数 {self.max_rooms} 间（本轮已清 {self._rooms_cleared} 间），"
            f"战后选卡已完成并确认房间 {room[0]}/{room[1]} 为脱战安全室内状态，"
            "按 Esc 选择「保留进度」保存并退出"
        )
        return HotelAction("press", QUOTA_ESC_LABEL, key="esc")

    def _quota_exit_action(self, view, frame, now: float) -> HotelAction | None:
        pause = vision.pause_menu_action(view)
        if pause is not None:
            if self._quota_keep_clicks >= MAX_QUOTA_KEEP_CLICKS:
                return HotelAction(
                    "stop",
                    "已达最大房间数：点击「保留进度」后仍未返回难度选择界面，"
                    "已停止并保留当前画面。",
                )
            if (
                self._quota_keep_at is None
                or now - self._quota_keep_at >= RETRY_SECONDS
            ):
                return pause
            self._known_wait = True
            return None
        if self._quota_keep_clicked:
            if (
                vision.abandon_run_action(view) is not None
                or vision.rebook_run_action(view) is not None
                or vision.returned_home(view)
            ):
                self._quota_done_frames += 1
                if self._quota_done_frames >= HOME_CONFIRM_FRAMES:
                    return HotelAction("quota_done", "达到最大房间数并保存退出")
                self._known_wait = True
                return None
            self._quota_done_frames = 0
            if (
                self._quota_started_at is not None
                and now - self._quota_started_at >= QUOTA_TIMEOUT_SECONDS
            ):
                return HotelAction(
                    "stop",
                    "已达最大房间数：点击「保留进度」后未能确认已回到难度选择界面，"
                    "已停止并保留当前画面。",
                )
            self._known_wait = True
            return None
        if self._quota_esc_at is None or (
            now - self._quota_esc_at >= QUOTA_ESC_RETRY_SECONDS
            and self._quota_esc_presses < MAX_QUOTA_ESC_PRESSES
        ):
            return HotelAction("press", QUOTA_ESC_LABEL, key="esc")
        if (
            self._quota_started_at is not None
            and now - self._quota_started_at >= QUOTA_TIMEOUT_SECONDS
        ):
            return HotelAction(
                "stop",
                "已达最大房间数：按 Esc 后未识别到暂停菜单的「保留进度」按钮，"
                "已停止并保留当前画面（未继续战斗）。",
            )
        self._known_wait = True
        return None

    def _quota_complete_message(self) -> str:
        progress = (
            f"{self.last_progress[0]}/{self.last_progress[1]}"
            if self.last_progress else "未知"
        )
        return (
            f"已达最大房间数（{self.max_rooms} 间，本轮已清 {self._rooms_cleared} 间）："
            f"已通过暂停菜单「保留进度」保存进度并退出对局（当前停留 {progress}）。"
        )

    # ---- completion / speedrun / mid-run chest ---------------------------
    def _begin_lobby_cleanup(self, message: str) -> None:
        self._base_completion_message = message
        saved_rooms = list(self.rooms)
        self._reset_run_state()
        self.rooms = saved_rooms
        self._exit_clicked_at = None
        self._early_exit_clicked = False
        self._home_frames = 0
        self._known_wait = False
        self._lobby.start(self.clock())
        self._log("本轮完成，开始处理每周报酬/会员特权大厅收尾")
        self.session.sleep(ACTION_POLL_SECONDS)

    def _finish_result(self, message: str, *, next_run_allowed: bool = True) -> HotelResult:
        self._info("旅馆完成", message)
        self._log(message)
        return HotelResult(
            True, message, tuple(self.rooms), self.actions,
            stamina_spent=self._budget.spent,
            next_run_allowed=next_run_allowed,
            room_details=self._timing_details(),
            unattributed_stamina=self._timing_unattributed_stamina,
        )

    def _completion_message(self) -> str:
        progress = (
            f"{self.last_progress[0]}/{self.last_progress[1]}"
            if self.last_progress else "未知"
        )
        spent = self._budget.spent
        if self.reward == "decline":
            return f"已完成希尔伯特旅馆免费流程并退出（本轮 {progress}）。"
        if self._paid_reward_fallback_note is not None:
            if spent:
                return (
                    f"已完成希尔伯特旅馆流程并退出（本轮 {progress}，"
                    f"{self._paid_reward_fallback_note}，最终奖励已放弃，"
                    f"本轮已消耗精力 {spent}）。"
                )
            return (
                f"已完成希尔伯特旅馆流程并退出（本轮 {progress}，"
                f"{self._paid_reward_fallback_note}，已改为放弃并离店，"
                "未消耗精力）。"
            )
        choice = self._reward_choice_used
        if choice not in ("single", "double"):
            choice = self.reward if self.reward in ("single", "double") else "single"
        reward_name = "单倍" if choice == "single" else "双倍"
        spent_part = f"，本轮消耗精力 {spent}" if spent else ""
        return (
            f"已完成希尔伯特旅馆流程并退出（本轮 {progress}，"
            f"结算奖励：{reward_name}领取{spent_part}）。"
        )

    def _early_completion_message(self) -> str:
        room = self._early_room or self.last_progress
        progress = f"{room[0]}/{room[1]}" if room else "未知"
        mode_name = (
            "四层速刷" if self.run_mode == "four_floor" else "首房周常"
        )
        return (
            f"速刷完成（{mode_name}）：本轮 {progress}，已通过暂停菜单退出战斗、"
            "确认退出并退出住宿中止结算页。"
        )

    def _finish_mid_chest(self, now: float) -> None:
        room = self._mid_chest_room
        if room is not None:
            self._chest_done_rooms.add(room)
        note = self._paid_reward_fallback_note
        if note:
            self._log(f"房间 {room} 住宿激励已放弃：{note}")
        self._mid_chest_active = False
        self._mid_chest_room = None
        self._mid_chest_clicked = False
        self._final_cleared_room = None
        self._final_stage = None
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._settlement_pressed_at = None
        self._settlement_presses = 0
        self._door_x = None
        self._door_seen_at = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._bonus_waypoint_x = None
        self._bonus_waypoint_seen_at = None
        self._chest_search_since = None
        self._chest_presses = 0
        self._chest_pressed_at = None
        self._bonus_clicks = 0
        self._bonus_clicked_at = None
        self._paid_quote_started_at = None
        self._paid_quote_value = None
        self._paid_quote_polls = 0
        self._paid_reward_fallback_note = None
        self._reward_choice_used = None

    def _mid_chest_safe(self, view: FrameView, frame) -> bool:
        if view.text(vision.ROOM_TITLE, scale=view.text_scale) in vision._CARD_TITLES:
            return False
        if self._card_page is not None or self._pending_card_title is not None:
            return False
        if vision.battle_result(view) is not None:
            return False
        if find_combat_hud(frame) is not None:
            return False
        if self._room_start(view):
            return False
        return True

    def _begin_mid_chest(self, room: tuple[int, int]) -> None:
        self._mid_chest_active = True
        self._mid_chest_room = room
        self._mid_chest_clicked = False
        self._final_cleared_room = room
        self._set_final_stage("reward")
        self._chest_search_since = None
        self._chest_presses = 0
        self._chest_pressed_at = None
        self._log(
            f"房间 {room[0]}/{room[1]} 战斗胜利：开始寻找「住宿激励」宝箱，"
            f"本轮预算剩余 {self._budget.remaining if not self._budget.unlimited else '不限'}"
        )

    def _mid_chest_step(
        self, view: FrameView, frame, now: float, room: tuple[int, int],
    ) -> tuple[HotelAction | None, bool]:
        if not self._mid_chest_active or self._mid_chest_room != room:
            return None, False
        if self._mid_chest_clicked or not self._mid_chest_safe(view, frame):
            return None, True
        prompt = vision.chest_interact_action(view)
        if prompt is not None:
            if self._chest_presses >= CHEST_GET_MAX_PRESSES:
                return HotelAction(
                    "stop",
                    f"5/12 住宿激励宝箱已按 F {CHEST_GET_MAX_PRESSES} 次仍未打开弹窗，"
                    "已停止并保留当前画面。",
                ), False
            if (
                self._chest_pressed_at is None
                or now - self._chest_pressed_at >= CHEST_INTERACT_COOLDOWN_SECONDS
            ):
                self._chest_search_since = None
                return prompt, False
            return None, True
        target = vision.final_room_target(view, "reward")
        if target is not None:
            self._settlement_search_since = None
            self._chest_search_since = None
            x = target[0]
            self._learn_door_gain(x, now)
            self._door_x = x
            self._door_seen_at = now
            return self._final_target_action(x, "reward"), False
        recent = (
            self._door_x is not None
            and self._door_seen_at is not None
            and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
        )
        if recent:
            self._chest_search_since = None
            if self._door_turn_sample is None:
                return self._final_target_action(self._door_x, "reward"), False
            return None, True
        if self._chest_search_since is None:
            self._chest_search_since = now
        if now - self._chest_search_since >= CHEST_SEARCH_TIMEOUT_SECONDS:
            self._log(
                f"房间 {room[0]}/{room[1]} 在 {CHEST_SEARCH_TIMEOUT_SECONDS:g} 秒内"
                "未找到住宿激励宝箱，跳过并继续前进"
            )
            self._finish_mid_chest(now)
            return None, False
        return HotelAction(
            "turn", "寻找住宿激励宝箱", key=SEEK_TURN,
        ), False

    def _speedrun_step(
        self, view: FrameView, frame, now: float, room: tuple[int, int],
    ) -> tuple[HotelAction | None, bool]:
        if self.run_mode == "full" or not self._new_run_registered:
            return None, False
        if self.run_mode == "four_floor":
            if room[1] != 12:
                return HotelAction(
                    "stop",
                    f"四层速刷仅适用于 12 间路线，当前为 {room[0]}/{room[1]}，"
                    "已停止并保留当前画面。",
                ), False
            if room[0] > 5:
                return HotelAction(
                    "stop",
                    f"四层速刷已超过目标房间 5/12（当前 {room[0]}/{room[1]}），"
                    "已停止并保留当前画面。",
                ), False
            target = (5, 12)
        else:
            target = (1, room[1])
        if room != target or room not in self._won_rooms:
            return None, False
        if not self._quota_safe(view, frame, room):
            if self._speedrun_wait_room != room or self._speedrun_wait_since is None:
                self._speedrun_wait_room = room
                self._speedrun_wait_since = now
            if now - self._speedrun_wait_since >= QUOTA_SAFE_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    f"速刷目标房间 {room[0]}/{room[1]} 战斗已结束，但 "
                    f"{QUOTA_SAFE_TIMEOUT_SECONDS:g} 秒内未确认选卡完成、脱战且"
                    "选门提示稳定的安全状态，已停止并保留当前画面。",
                ), False
            return None, True
        self._speedrun_wait_room = None
        self._speedrun_wait_since = None
        return self._begin_early_exit(now, room), False

    def _begin_early_exit(self, now: float, room: tuple[int, int]) -> HotelAction:
        self._early_exit_active = True
        self._early_room = room
        self._early_started_at = now
        self._early_esc_at = None
        self._early_esc_presses = 0
        self._early_quit_at = None
        self._early_quit_clicks = 0
        self._early_confirm_at = None
        self._early_confirm_clicks = 0
        self._early_exit_at = None
        self._early_exit_clicks = 0
        self._early_exit_clicked = False
        mode_name = "四层速刷" if self.run_mode == "four_floor" else "首房周常"
        self._log(
            f"{mode_name}：目标房间 {room[0]}/{room[1]} 战斗胜利、选卡完成并确认"
            "选门提示，按 Esc 提前结算"
        )
        return HotelAction("press", EARLY_EXIT_ESC_LABEL, key="esc")

    def _early_exit_step(self, view: FrameView, frame, now: float) -> HotelAction | None:
        quit_action = vision.pause_quit_action(view)
        if quit_action is not None:
            if self._early_quit_clicks >= MAX_EARLY_QUIT_CLICKS:
                return HotelAction(
                    "stop",
                    "速刷提前结算：点击暂停菜单「退出战斗」后页面未切换，"
                    "已停止并保留当前画面。",
                )
            if (
                self._early_quit_at is None
                or now - self._early_quit_at >= EARLY_EXIT_RETRY_SECONDS
            ):
                return quit_action
            return None
        confirm = vision.early_settle_confirm_action(view)
        if confirm is not None:
            if self._early_confirm_clicks >= MAX_EARLY_CONFIRM_CLICKS:
                return HotelAction(
                    "stop",
                    "速刷提前结算：点击退出战斗确认按钮后页面未切换，"
                    "已停止并保留当前画面。",
                )
            if (
                self._early_confirm_at is None
                or now - self._early_confirm_at >= EARLY_EXIT_RETRY_SECONDS
            ):
                return confirm
            return None
        summary = vision.early_settlement_exit_action(view)
        if summary is not None:
            if self._early_exit_clicks >= MAX_EARLY_EXIT_CLICKS:
                return HotelAction(
                    "stop",
                    "速刷提前结算：点击「住宿中止」结算页「退出」后页面未关闭，"
                    "已停止并保留当前画面（未点击重新挑战）。",
                )
            if (
                self._early_exit_at is None
                or now - self._early_exit_at >= EARLY_EXIT_RETRY_SECONDS
            ):
                return summary
            return None
        if vision.returned_home(view):
            return None
        if (
            self._early_quit_clicks == 0
            and self._early_confirm_clicks == 0
            and self._early_exit_clicks == 0
            and (
                self._early_esc_at is None
                or (
                    now - self._early_esc_at >= EARLY_EXIT_ESC_RETRY_SECONDS
                    and self._early_esc_presses < MAX_EARLY_EXIT_ESC_PRESSES
                )
            )
        ):
            return HotelAction("press", EARLY_EXIT_ESC_LABEL, key="esc")
        if (
            self._early_started_at is not None
            and now - self._early_started_at >= EARLY_EXIT_TIMEOUT_SECONDS
        ):
            return HotelAction(
                "stop",
                "速刷提前结算：等待暂停菜单「退出战斗」、退出确认或"
                "「住宿中止」结算页超时，已停止并保留当前画面。",
            )
        return None

    # ---- input -----------------------------------------------------------
    def _before_click(self, action: HotelAction) -> str | None:
        now = self.clock()
        if self._lobby.handles(action):
            return self._lobby.before_execute(action, now)
        if action.label.startswith("住宿激励：") and "领取" in action.label and "放弃" not in action.label:
            choice = (
                "double" if "双倍领取" in action.label
                else "single" if "单倍领取" in action.label
                else None
            )
            if choice in PAID_REWARD_COSTS:
                cost = PAID_REWARD_COSTS[choice]
                if (
                    self._budget.limit
                    and self._budget.spent + cost > self._budget.limit
                ):
                    return (
                        f"住宿激励：本轮剩余精力预算不足（剩余 "
                        f"{self._budget.remaining}，需要 {cost}），未发送点击。"
                    )
                record_id, error = self._ledger_prepare(
                    "hotel_reward", "hotel_lodging_reward",
                    {
                        "room": list(self.last_progress) if self.last_progress else None,
                        "choice": choice,
                        "cost": cost,
                        "budget": self.stamina_budget,
                        "spent_before": self._budget.spent,
                    },
                    expected={"choice": choice, "cost": cost},
                )
                if error:
                    return error
                self._charge_record_id = record_id
                self._charge_group = "hotel_reward"
                try:
                    self._budget.record(cost)
                except ValueError as exc:
                    return f"住宿激励：无法记录本轮精力预算（{exc}），已停止。"
                if self._room_timing_active is not None:
                    self._room_timing_active["stamina"] = int(
                        self._room_timing_active.get("stamina") or 0
                    ) + cost
                else:
                    self._timing_unattributed_stamina += cost
                self._reward_choice_used = choice
        return None

    def _execute(self, action: HotelAction) -> HotelResult | None:
        """Perform a confirmed action.  Returns a result only when stopping."""
        kind = action.kind
        swept = False
        if not (kind == "turn" and action.step is None):
            # Only blind sweeps count toward the no-target search timer.  Any
            # steered turn, walk, press or click means a target was found.
            self._search_since = None
            self._search_room = None
            self._sweep = None
        if kind != "turn":
            # Walking or interacting invalidates a pending camera-gain sample.
            # It must only combine consecutive turns from one observed badge.
            self._door_turn_sample = None
            self._door_turn_sample_source = None
        if kind == "stop":
            return self._stop(action.label)
        if kind == "shop":
            self._perform_shop()
        if action.label not in (
            "打开待办事项",
            "选择希尔伯特旅馆页签",
            "打开希尔伯特旅馆",
            "进入希尔伯特旅馆",
        ):
            # Another confirmed action means the entry stage has handed over
            # to the lobby/registration flow; its latches must not leak into
            # the rest of the run.
            self._training_panel_at = None
            self._training_panel_presses = 0
            self._training_tab_at = None
            self._training_tab_clicks = 0
            self._training_card_at = None
            self._training_card_clicks = 0
            self._training_enter_at = None
            self._training_enter_presses = 0
        if action.label != vision.RESHAPE_CONFIRM_LABEL:
            self._reshape_pressed_at = None
            self._reshape_presses = 0
        if kind in ("battle", "combat"):
            self._timing_pause_door(self.clock())
            self._reset_approach()
            pending_press = self._retry_awaiting_press
            self._retry_awaiting_press = False
            if kind == "battle":
                if not action.key:
                    return self._stop("旅馆开战按键缺失，已停止")
                if pending_press:
                    wait = min(
                        START_RETRY_HUD_WAIT_SECONDS,
                        MAX_START_RETRY_SECONDS - self._retry_elapsed(),
                    )
                    if wait > 0:
                        self.session.sleep(wait)
                    if self._retry_elapsed() >= MAX_START_RETRY_SECONDS:
                        return self._stop(
                            "未确认简化战斗界面，重新寻路超过重试时间上限，已停止并保留当前画面。",
                            frame,
                        )
                self.session.press(action.key)
            result = self._run_combat()
            if result is not None:
                return result
        elif kind == "click":
            if action.point is None:
                return self._stop("旅馆点击目标缺失，已停止")
            click_error = self._before_click(action)
            if click_error:
                return self._stop(click_error)
            self.session.click(*action.point)
        elif kind == "press":
            if not action.key:
                return self._stop("旅馆按键目标缺失，已停止")
            self.session.press(action.key)
        elif kind == "shop":
            # _perform_shop already sent the complete purchase sequence.
            pass
        elif kind == "turn":
            if not action.key:
                return self._stop("旅馆转向方向缺失，已停止")
            if action.step is None:
                # A blind sweep changes the view without a known start/end
                # position, so it cannot be used as a gain sample.  Its
                # camera inertia also outlives the action, so the first
                # steered turn observed afterwards must not calibrate gain.
                self._door_turn_sample = None
                self._door_turn_sample_source = None
                self._door_turn_sample_tainted = True
                self._door_gain_dirty_samples = 0
                swept = self._sweep_turn(action.key)
            if not swept:
                for step in self._blind_sweep_steps(action):
                    turn_view(
                        self.task, self.session, self.guard, action.key,
                        feature="旅馆", step=step,
                    )
            if action.step is not None and not getattr(self, "_debug_grab", False):
                self._debug_grab = True
        else:
            return self._stop("旅馆动作无法识别，已停止")
        now = self.clock()
        anchor_x = (
            action.anchor_x if action.anchor_x is not None else self._door_x
        )
        if kind == "turn" and action.step is not None and anchor_x is not None:
            source = "bonus" if action.anchor_x is not None else "door"
            if self._door_turn_sample_tainted:
                # The frame after a blind sweep still carries the sweep's
                # residual motion, so its tiny displacement says nothing
                # about sensitivity (it used to produce gains near 40).
                # Throw this first steered sample away; later turns are
                # measured from their own observed anchor.
                self._door_turn_sample_tainted = False
                self._door_turn_sample = None
                self._door_turn_sample_source = None
                self._log(
                    f"DEBUG盲扫后首个转向样本丢弃 计数={action.step} "
                    f"锚点x={anchor_x}"
                )
            elif (
                self._door_turn_sample is not None
                and self._door_turn_sample_source == source
            ):
                pending = self._door_turn_sample
                # The badge can blink out for a frame after a turn.  If the
                # memory fallback sends another turn before it reappears, keep
                # accumulating counts from the last observed badge position.
                self._door_turn_sample = (pending[0], pending[1] + action.step, now)
            else:
                self._door_turn_sample = (anchor_x, action.step, now)
                self._door_turn_sample_source = source
        if kind == "click":
            if self._pending_card_title is not None:
                # Kept for a stray click action; card selection normally arrives
                # as a press of the number key below.
                if self._card_select_started_at is None:
                    self._card_select_started_at = now
                self._card_select_at = now
            elif action.label == "打开推荐搭档":
                self._team_tab_at = now
            elif action.label == "选择希尔伯特旅馆页签":
                self._training_tab_at = now
                self._training_tab_clicks += 1
            elif action.label == "打开希尔伯特旅馆":
                self._training_card_at = now
                self._training_card_clicks += 1
            elif action.label.startswith("应用推荐搭档"):
                self._team_apply_at = now
                self._team_apply_clicks += 1
            elif action.label.startswith("登记入住"):
                # A click can be lost during a game frame hitch or an input
                # focus transition.  Record the attempt so the engine can
                # verify that the page changed and retry a bounded number of
                # times instead of treating the first click as final.
                self._register_clicked_at = now
                self._register_clicks += 1
            elif action.label.startswith("住宿激励："):
                self._bonus_clicked_at = now
                self._bonus_clicks += 1
                if (
                    self._mid_chest_active
                    and self._mid_chest_room == self.last_progress
                ):
                    self._mid_chest_clicked = True
                elif (
                    self._final_cleared_room is not None
                    and self._final_cleared_room == self.last_progress
                ):
                    # Choosing or declining the lodging reward completes the
                    # first post-boss point.  The next target is 退房离店.
                    self._set_final_stage("exit")
            elif action.label == "关闭已获得奖励弹窗":
                self._reward_clicks += 1
                self._reward_clicked_at = now
            elif action.label == vision.REWARD_CARD_CLOSE_LABEL:
                self._reward_card_clicks += 1
                self._reward_card_clicked_at = now
            elif action.label == vision.CARD_TOOLTIP_CLOSE_LABEL:
                # The hint opened over the card controls and may have eaten
                # the preceding F press.  Re-evaluate the card page from a
                # clean state instead of inheriting the old confirm timer.
                self._card_tooltip_at = now
                self._card_tooltip_clicks += 1
                self._card_confirm_at = None
                self._card_select_at = None
                self._card_select_started_at = None
            elif action.label.startswith("结算页：退出"):
                self._exit_clicked_at = now
                self._exit_clicks += 1
            elif action.label in ("暂停菜单：退出战斗", "暂停菜单：退出旅馆"):
                self._early_quit_at = now
                self._early_quit_clicks += 1
            elif action.label == vision.EARLY_CONFIRM_LABEL:
                self._early_confirm_at = now
                self._early_confirm_clicks += 1
            elif action.label == vision.EARLY_SETTLEMENT_EXIT_LABEL:
                self._early_exit_at = now
                self._early_exit_clicks += 1
                self._early_exit_clicked = True
            elif action.label == "暂停菜单：保留进度":
                self._keep_progress_at = now
                self._keep_progress_clicks += 1
                self._keep_progress_clicked = True
                if self._recovery_active:
                    # Each recovery stage gets its own bounded window; the
                    # difficulty page can take ~20s to load, and the hotel
                    # loading screen after rebooking another ~5-10s.
                    self._recovery_started_at = now
                if self._quota_exit_active:
                    self._quota_keep_at = now
                    self._quota_keep_clicks += 1
                    self._quota_keep_clicked = True
            elif action.label == "续订客房":
                self._rebook_at = now
                self._rebook_clicks += 1
                self._timing_start_renew(now)
                if self._recovery_active:
                    self._recovery_started_at = now
            elif action.label == "终止并结算":
                # 只点一次：结算过程可能仍有过渡帧，重复点击可能误触其它按钮。
                self._abandon_clicked_at = now
            elif action.label == vision.ABORT_CONFIRM_LABEL:
                self._abort_confirm_at = now
                self._abort_confirm_clicks += 1
            elif action.label == vision.ABORT_EXIT_LABEL:
                self._abort_exit_at = now
                self._abort_exit_clicks += 1
        elif kind == "press":
            if action.label.startswith(vision.SHOP_ENTRY_LABEL):
                self._shop_entry_at = now
                self._shop_entry_presses += 1
            if self._pending_card_title is not None:
                if action.key == "f":
                    self._card_confirm_at = now
                    if self._card_policy is not None:
                        self._card_policy.confirm()
                else:
                    if self._card_select_started_at is None:
                        self._card_select_started_at = now
                    self._card_select_at = now
            elif action.label == vision.RESHAPE_CONFIRM_LABEL:
                self._reshape_pressed_at = now
                self._reshape_presses += 1
            elif action.label in (
                vision.SETTLEMENT_REWARD_PRESS,
                vision.SETTLEMENT_EXIT_PRESS,
            ):
                self._settlement_pressed_at = now
                self._settlement_presses += 1
            elif action.label == vision.CHEST_INTERACT_LABEL:
                self._chest_pressed_at = now
                self._chest_presses += 1
            elif action.label == "打开待办事项":

                self._training_panel_at = now
                self._training_panel_presses += 1
            elif action.label == "进入希尔伯特旅馆":
                self._training_enter_at = now
                self._training_enter_presses += 1
            elif action.label == RECOVERY_ESC_LABEL:
                self._recovery_esc_at = now
                self._recovery_esc_presses += 1
            elif action.label == QUOTA_ESC_LABEL:
                self._quota_esc_at = now
                self._quota_esc_presses += 1
            elif action.label == EARLY_EXIT_ESC_LABEL:
                self._early_esc_at = now
                self._early_esc_presses += 1
        if kind == "shop" or (
            kind == "press" and action.label == vision.SHOP_EXIT_LABEL
        ):
            self._shop_exit_at = now
            self._shop_exits += 1
            self._shop_visited_room = self.last_progress
            self._shop_visited_at = now
        if self._lobby.handles(action):
            self._lobby.after_execute(action, now)
        self._pending_card_title = None
        # Searching for a door must not consume the action budget: rooms may
        # need more than a few full-width sweeps before a door label is seen.
        if kind != "turn":
            self.actions += 1
        self._pending = None
        self._info("旅馆阶段", action.label)
        self._log(action.label)
        if kind == "turn":
            # Blind sweeps need the camera to stop before the next frame is read;
            # steered turns already wait for their following OCR sample instead
            # of issuing another turn.
            if action.step is not None or not swept:
                settle = TURN_POLL_SECONDS
                if action.step is None:
                    settle += SWEEP_SETTLE_SECONDS
                self.session.sleep(settle)
        else:
            self.session.sleep(ACTION_POLL_SECONDS)
        return None

    def _perform_shop(self):
        """Run the shop-open modal purchase sequence, including its error path.

        The entry frame is the shop-open capture used to detect the carry.  Courtesy slots are selected and bought in order with
        no other condition.  Each catalyst is selected, then a new frame is
        captured and its description scored; only score >= 32 is bought.  A
        capture failure skips the remaining catalysts and still sends Esc.
        Task stop/focus/user guards from the public session wrappers propagate.
        """
        from src.hotel import shop

        frame = self._shop_entry_frame
        self._shop_entry_frame = None
        self._shop_entry_at = None
        self._shop_entry_presses = 0
        _slot, carry = shop.resolve_carry(frame)
        for point in shop.COURTESY_SLOTS:
            self.session.click(*point)
            self.session.sleep(shop.AFTER_SLOT_SECONDS)
            self.session.click(*shop.BUY_BUTTON)
            self.session.sleep(shop.AFTER_BUY_SECONDS)
        for point in shop.CATALYST_SLOTS:
            self.session.click(*point)
            self.session.sleep(shop.AFTER_SLOT_SECONDS)
            try:
                current_frame = self.session.screen()
            except Exception:
                # Distinguish a real stop/focus guard failure (must propagate)
                # from a missing/bad capture while the task may keep running.
                self.guard()
                self._log("商店：催化剂选中后重新抓图失败，跳过剩余催化剂并离店")
                break
            current_view = self.reader(current_frame)
            description = current_view.text(
                shop.SHOP_DESC_BOX, scale=current_view.text_scale,
            )
            if shop.score_card_text(0, description, "blue", carry, True).score >= shop.BUY_THRESHOLD:
                self.session.click(*shop.BUY_BUTTON)
                self.session.sleep(shop.AFTER_BUY_SECONDS)
        self.session.press("esc")
        self.session.sleep(shop.AFTER_EXIT_SECONDS)

    def _run_combat(self) -> HotelResult | None:
        if self.combat_factory is None:
            combat = HotelCombat(self.session, reader=self.reader, clock=self.clock)
        else:
            combat = self.combat_factory(self.session)
        self._info("旅馆阶段", "旅馆简化战斗")
        self._log("开始旅馆简化战斗")
        outcome = combat.run()
        if outcome.ok:
            self._reset_start_retry()
            if self.last_progress is not None:
                self._won_rooms.add(self.last_progress)
            else:
                self._won_orphan_victory = True
            if self.max_rooms > 0:
                self._rooms_cleared += 1
                if self.last_progress is None:
                    # The fight was taken over without reading a room HUD;
                    # the next confirmed room HUD attributes this victory.
                    self._quota_orphan_victory = True
            if (
                self.last_progress is not None
                and self.last_progress[0] == self.last_progress[1]
            ):
                # The final room keeps showing 12/12 after the boss dies.  Do
                # not let a stale pre-battle hourglass hint walk the player
                # back toward the target and start another fight.
                self._final_cleared_room = self.last_progress
                self._set_final_stage("reward")
                self._log("首领已击败，开始寻找「住宿激励」结算点")
            elif (
                self.run_mode == "full"
                and self.last_progress == (5, 12)
                and self.reward != "decline"
                and self._budget.allows_claim()
                and self.last_progress not in self._chest_done_rooms
            ):
                self._begin_mid_chest(self.last_progress)
            elif self._quota_blocks_combat():
                self._log(
                    f"已达最大房间数 {self.max_rooms} 间（本轮已清 "
                    f"{self._rooms_cleared} 间），战后先完成选卡与奖励弹窗，"
                    "再确认脱战安全室内状态后保存退出"
                )
            return None
        if getattr(outcome, "result", None) == "defeat":
            self._reset_start_retry()
            return self._begin_retry(outcome)
        if (
            getattr(outcome, "result", None) == "aborted"
            and "住宿中止" in (getattr(outcome, "message", "") or "")
        ):
            self._reset_start_retry()
            # H3：住宿中止不视为通关、不计房间胜利、不按失败重试；进入有界
            # 白名单收尾链（只点 OCR 确认过的「确认」/「退出」）。
            self._abort_pending_at = self.clock()
            self._log(
                "识别到住宿中止：不视为通关，不计房间胜利；仅按白名单处理「确认」/「退出」收尾按钮"
            )
            return None
        if (getattr(outcome, "result", None) is None
                and outcome.message == "开战后未确认简化战斗界面，已停止并松开鼠标。"):
            return self._retry_combat_start(outcome)
        return self._stop(outcome.message, outcome.frame)

    def _reset_start_retry(self):
        self._retry_started_mono = None
        self._start_retries = 0
        self._start_retry_room = None
        self._retry_awaiting_press = False

    def _retry_elapsed(self) -> float:
        if self._retry_started_mono is None:
            return 0.0
        return max(0.0, self.clock() - self._retry_started_mono)

    def _retry_combat_start(self, outcome) -> HotelResult | None:
        """Re-approach only when no combat HUD was confirmed, never after a result page."""
        if self._start_retries >= MAX_START_RETRIES:
            return self._stop(
                "重新寻路后仍未确认简化战斗界面，已达到重试上限，已停止并保留当前画面。",
                outcome.frame,
            )
        if self._retry_elapsed() >= MAX_START_RETRY_SECONDS:
            return self._stop(
                "未确认简化战斗界面，重新寻路超过重试时间上限，已停止并保留当前画面。",
                outcome.frame,
            )
        self._start_retries += 1
        if self._retry_started_mono is None:
            self._retry_started_mono = self.clock()
        self._start_retry_room = self.last_progress
        self._retry_awaiting_press = True
        self._reset_approach()
        self._pending = None
        self._unstable = 0
        self._info("旅馆阶段", "未确认战斗，重新寻找沙漏")
        self._log(f"第 {self._start_retries} 次重新寻路，稍后再尝试开启战斗")
        return None

    def _hold_walk(
        self, seconds: float, *, final: bool = False, bonus: bool = False,
        hourglass: bool = False,
        back: bool = False, back_side: str | None = None, bypass: bool = False,
        strafe: str | None = None,
    ):
        """Hold W (optionally with D), S, a strafe key, or A/D alone while polling frames."""
        session = self.session
        if strafe in FINAL_SIDESTEP_SIDES:
            keys = [strafe]
        elif back:
            side = back_side if back_side in APPROACH_BACK_SIDES else None
            keys = ["s", side] if side is not None else ["s"]
        else:
            keys = ["w", "d"] if bypass else ["w"]
        for key in keys:
            session.key_down(key)
        try:
            end = self.clock() + float(seconds)
            while True:
                self.guard()
                remaining = end - self.clock()
                if remaining <= 0:
                    return None
                session.sleep(min(WALK_POLL_SECONDS, remaining))
                self.guard()
                frame = session.screen()
                view = self.reader(frame)
                if (
                    not final and not bonus and not hourglass and not bypass
                    and not back and strafe is None and self._approach_supply
                ):
                    # Merchant approach: only the interaction prompt and room
                    # change matter here.  Running the door/tile and reshape
                    # scans on every poll kept W held ~1.7s instead of the
                    # intended 0.46s step and carried the character past the
                    # merchant into the wall.
                    entry = vision.shop_entry_prompt(view)
                    if entry is not None:
                        self._walk_stop_frame = frame
                        return ("shop_prompt", entry)
                    target = vision.supply_walk_target(view)
                    if (
                        target is not None
                        and vision.door_direction(target[0])[0] != "w"
                    ):
                        return ("lost", None)
                    room, _tier = room_evidence(view, include_tier=False)
                    if room is None:
                        self._walk_stop_frame = frame
                        return ("lost", None)
                    if self.last_progress and room != self.last_progress:
                        return ("room", room)
                    if self.clock() >= end:
                        return None
                    continue
                if hourglass and self._room_start(view):
                    # The hourglass F prompt only stays while the character is
                    # inside the interaction range.  Notice it on this frame,
                    # before the popup/HUD OCR runs, so W is released before
                    # momentum carries the character past the glass.
                    self._walk_stop_frame = frame
                    return ("start", None)
                stop = special_stop(view)
                if stop:
                    self._walk_stop_frame = frame
                    return ("stop", stop)
                if vision.reshape_page(view):
                    if bypass:
                        self._walk_stop_frame = frame
                    return ("lost", None)
                # In the cleared final room the central F prompt can appear
                # while W is still held.  Check it before HUD OCR and stop
                # immediately: waiting for another stable main-loop frame
                # lets the player's momentum carry them past the reward or
                # checkout point before F is pressed.
                if (
                    final
                    and self._final_cleared_room is not None
                    and self._final_cleared_room == self.last_progress
                ):
                    if self._mid_chest_active:
                        prompt = vision.chest_interact_action(view)
                    else:
                        prompt = vision.settlement_action(
                            view, self._final_stage or "reward",
                        )
                    if prompt is not None:
                        self._walk_stop_frame = frame
                        return ("settlement", prompt)
                room, _tier = room_evidence(view, include_tier=False)
                if room is None:
                    if bypass:
                        self._walk_stop_frame = frame
                    return ("lost", None)
                if self.last_progress and room != self.last_progress:
                    return ("room", room)
                final_cleared = (
                    final and self._final_cleared_room == room
                )
                if self._room_start(view) or (
                    final
                    and not final_cleared
                    and vision.final_boss_action(view) is not None
                ):
                    self._walk_stop_frame = frame
                    return ("start", None)
                if bypass:
                    # Any heal or shop F within the bypass must not swallow W+D.
                    if (
                        self._supply_room_heal(view)
                        or vision.shop_exit_action(view) is not None
                    ):
                        self._walk_stop_frame = frame
                        return ("bypass", None)
                if back:
                    # Stop reversing as soon as the chosen battle door's badge
                    # or icon is back in view; the next action resumes walking.
                    if self._visible_battle_target(
                        view, room, self.clock(),
                    ) is not None:
                        return ("lost", None)
                elif hourglass:
                    # Reaching the hourglass returns to the normal door-choice
                    # prompt.  Stop moving as soon as that prompt is back so
                    # the next action can pick a door without overshooting.
                    if room_prompt(view, room):
                        return ("lost", None)
                    # The hourglass badge can drift off the centre line while
                    # walking.  Stop early and let the main loop steer again
                    # instead of holding W past the hourglass for the whole
                    # hold window.
                    target = vision.hourglass_target(view)
                    if (
                        target is not None
                        and abs(target[0] - vision.HOURGLASS_AIM_X)
                        > vision.HOURGLASS_ALIGN_PX
                    ):
                        return ("lost", None)
                elif bonus:
                    # A battle door may become readable again while walking to
                    # the temporary 住宿激励 waypoint.  Release W at once so the
                    # next action steers onto the door instead.
                    if self._visible_battle_target(
                        view, room, self.clock(),
                    ) is not None:
                        return ("lost", None)
                elif (
                    not final
                    and self._approach_started_at is not None
                    and not self._approach_supply
                ):
                    # The chosen battle door can drift left of the aim point
                    # while walking.  Stop holding W as soon as that happens so
                    # the next action can turn back onto it.  A target to the
                    # right of the aim point may be another battle door left
                    # over after the chosen badge faded; never chase it.
                    target = self._visible_battle_target(
                        view, room, self.clock(),
                    )
                    if (
                        target is not None
                        and target[0]
                        < vision.DOOR_AIM_X - vision.DOOR_ALIGN_PX
                    ):
                        return ("lost", None)
                elif not final and (
                    self._approach_started_at is None or self._approach_supply
                ):
                    if self._approach_supply:
                        # Once a shop label has been chosen, only that shop
                        # steers the walk.  A battle door visible on the same
                        # frames must not release W or pull the camera away.
                        _battle, target = vision.door_choices(view)
                    else:
                        target = door_target(view, allow_supply=False)
                    # Near the door the floating label disappears before the
                    # interaction prompt does.  That is expected: keep holding
                    # W until the room changes or the walk timeout expires.
                    if target is not None and door_direction(target[0])[0] != "w":
                        return ("lost", None)
                if self.clock() >= end:
                    return None
        finally:
            for key in reversed(keys):
                session.key_up(key)

    @staticmethod
    def _room_start(view: FrameView) -> bool:
        hint = vision.room_start_hint(view)
        return (
            view.text(vision.INTERACTION, scale=view.text_scale) == "开启战斗"
            and view.text(vision.INTERACTION_KEY, scale=view.text_scale) == "F"
            and "开启战斗" in hint
            and "选择一扇门" not in hint
        )

    @staticmethod
    def _supply_room_heal(view: FrameView) -> bool:
        return (
            view.text(vision.INTERACTION, scale=view.text_scale) == "恢复生命值"
            and view.text(vision.INTERACTION_KEY, scale=view.text_scale) == "F"
        )

    def _perform_supply_bypass(self) -> HotelResult | None:
        """Go forward-right around the heal point/NPC, then resume normal targeting."""
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._info("旅馆阶段", "右前绕行补给点")
        self._log("补给点：按住 W+D 右前绕开回血点和商店 NPC，不按 F")
        outcome = self._hold_walk(
            SUPPLY_BYPASS_WALK_SECONDS, bypass=True,
        )
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(ACTION_POLL_SECONDS)
                return None
            if kind == "corridor":
                return self._stop("右前绕行后未确认当前房间，已停止并保留当前画面。",
                                  self._walk_stop_frame)
            if kind == "bypass":
                self._log("右前绕行途中出现交互提示，松开 W+D 后回到补给的绕行步骤")
            if kind == "lost":
                return self._stop(
                    "右前绕行后未确认当前房间，已停止并保留当前画面。",
                    self._walk_stop_frame,
                )
            if kind == "room":
                self._observe_room(value)
        self._supply_bypass_frame = self.session.screen()
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    def _perform_hourglass_walk(self) -> HotelResult | None:
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._info("旅馆阶段", "靠近沙漏")
        self._log("按住前进靠近沙漏并监听开战提示")
        outcome = self._hold_walk(HOURGLASS_WALK_SECONDS, hourglass=True)
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                # _hold_walk already confirmed the same three-field F prompt
                # the main loop checks.  Press F right away instead of waiting
                # for a second stable main-loop frame: W has just been
                # released and the extra OCR round-trip can carry the
                # character out of interaction range.
                final_room = (
                    self.last_progress is not None
                    and self.last_progress[0] == self.last_progress[1]
                )
                return self._execute(HotelAction(
                    "battle",
                    "开始旅馆首领战斗" if final_room else "开始旅馆简化战斗",
                    key="f",
                ))
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    def _perform_walk(
        self, *, final: bool = False, bonus: bool = False,
        hourglass: bool = False,
        back: bool = False, back_key: str | None = None, bypass: bool = False,
        strafe: str | None = None,
    ) -> HotelResult | None:
        if hourglass:
            return self._perform_hourglass_walk()
        if bypass:
            return self._perform_supply_bypass()
        if back:
            return self._perform_back_walk(back_key)
        strafe = strafe if strafe in FINAL_SIDESTEP_SIDES else None
        if not final and not bonus and self._approach_started_at is None:
            self._approach_started_at = self.clock()
            self._approach_room = self.last_progress
            self._timing_start_door(self._approach_started_at)
        if not final and not bonus and self._approach_walk_blind:
            self._approach_blind_walks += 1
            self._approach_walk_blind = False
        if strafe is not None:
            self._final_walks_without_prompt = 0
            self._final_side_steps += 1
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        side_name = "左" if strafe == "a" else "右"
        phase = (
            f"最终房卡门：向{side_name}平移纠正路线" if strafe
            else "靠近最终房交互点" if final
            else "靠近住宿激励路标" if bonus
            else "靠近补给商店" if self._approach_supply
            else "靠近战斗门"
        )
        self._info("旅馆阶段", phase)
        self._log(
            f"最终房卡门：按住 {strafe.upper()} 向{side_name}平移纠正路线"
            if strafe
            else "按住前进前往最终房交互点并监听中央交互提示"
            if final
            else "按住前进前往住宿激励临时路标，发现门牌后切换"
            if bonus else "按住前进并监听新帧"
        )
        if strafe is not None:
            seconds = FINAL_SIDESTEP_SECONDS
        elif final:
            seconds = FINAL_TARGET_WALK_SECONDS
        elif bonus:
            seconds = BONUS_WAYPOINT_WALK_SECONDS
        else:
            if self._approach_supply:
                seen = (
                    self._door_seen_at is not None
                    and self.clock() - self._door_seen_at
                    <= DOOR_MEMORY_SECONDS
                )
                seconds = (
                    SHOP_DOOR_WALK_SECONDS
                    if seen else SHOP_APPROACH_WALK_SECONDS
                )
            else:
                seconds = ROOM_WALK_SECONDS
        outcome = self._hold_walk(
            seconds, final=final, bonus=bonus, strafe=strafe,
        )
        if final and strafe is None:
            self._final_walks_without_prompt += 1
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(ACTION_POLL_SECONDS)
                return None
            if kind == "settlement":
                self._final_walks_without_prompt = 0
                self._final_side_steps = 0
                return self._press_settlement_from_walk(value)
            if kind == "shop_prompt":
                return self._press_shop_entry_from_walk(value)
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    def _press_settlement_from_walk(
        self, action: HotelAction,
    ) -> HotelResult | None:
        """Press F immediately after spotting a final-room prompt mid-walk."""
        stage = self._final_stage or "reward"
        if self._mid_chest_active:
            if self._chest_presses >= CHEST_GET_MAX_PRESSES:
                return self._stop(
                    f"5/12 住宿激励宝箱已按 F {CHEST_GET_MAX_PRESSES} 次仍未打开弹窗，"
                    "已停止并保留当前画面。",
                    self._walk_stop_frame,
                )
            now = self.clock()
            if (
                self._chest_pressed_at is not None
                and now - self._chest_pressed_at < CHEST_INTERACT_COOLDOWN_SECONDS
            ):
                self._known_wait = True
                self.session.sleep(ACTION_POLL_SECONDS)
                return None
            self._log(
                "奔跑途中识别到「5/12 住宿激励宝箱」F 交互提示，"
                "立即松开前进并按 F"
            )
            return self._execute(action)
        if self._settlement_presses >= MAX_SETTLEMENT_PRESSES:
            return self._stop(
                self._final_press_failure_message(stage),
                self._walk_stop_frame,
            )
        now = self.clock()
        if (
            self._settlement_pressed_at is not None
            and now - self._settlement_pressed_at < RETRY_SECONDS
        ):
            self._known_wait = True
            self.session.sleep(ACTION_POLL_SECONDS)
            return None
        self._log(
            f"奔跑途中识别到「{self._final_target_name(stage)}」交互提示，"
            "立即松开前进并按 F"
        )
        return self._execute(action)

    def _press_shop_entry_from_walk(self, action: HotelAction) -> HotelResult | None:
        """Press F once the in-world merchant prompt is seen during approach."""
        now = self.clock()
        if self._shop_entry_at is not None and now - self._shop_entry_at < RETRY_SECONDS:
            self._known_wait = True
            self.session.sleep(ACTION_POLL_SECONDS)
            return None
        if self._shop_entry_presses >= MAX_SHOP_ENTRY_PRESSES:
            return self._stop(
                f"补给商店 NPC 的 F 交互提示已按 {MAX_SHOP_ENTRY_PRESSES} 次仍未打开商店，"
                "已停止并保留当前画面。",
                self._walk_stop_frame,
            )
        self._log("靠近补给商店途中读到 NPC「F 交互提示」，已松开前进并立即按 F 打开商店")
        return self._execute(action)

    def _perform_back_walk(self, back_key: str | None = None) -> HotelResult | None:
        side = (
            back_key[-1]
            if back_key and back_key[-1] in APPROACH_BACK_SIDES
            else self._approach_back_side
        )
        self._approach_back_side = "d" if side == "a" else "a"
        self.actions += 1
        self._pending = None
        self._walk_stop_frame = None
        self._timing_start_door(self._timing_now())
        self._info("旅馆阶段", "斜向后撤寻找战斗门图标")
        self._log(f"按住 S+{side.upper()} 斜向后撤寻找战斗门图标")
        outcome = self._hold_walk(
            APPROACH_BACK_WALK_SECONDS, back=True, back_side=side,
        )
        if outcome is not None:
            kind, value = outcome
            if kind == "stop":
                return self._stop(value, self._walk_stop_frame)
            if kind == "start":
                self.session.sleep(ACTION_POLL_SECONDS)
                return None
            if kind == "bypass":
                self._walk_stop_frame = None
            if kind == "room":
                self._observe_room(value)
        self.session.sleep(ACTION_POLL_SECONDS)
        return None

    # ---- state -----------------------------------------------------------
    def _set_final_stage(self, stage: str | None):
        """Switch the post-boss target and clear the previous steering memory."""
        self._final_stage = stage
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._settlement_pressed_at = None
        self._settlement_presses = 0
        self._final_walks_without_prompt = 0
        self._final_side_steps = 0
        self._door_x = None
        self._door_seen_at = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._bonus_waypoint_x = None
        self._bonus_waypoint_seen_at = None

    def _reset_approach(self):
        self._door_x = None
        self._door_seen_at = None
        self._approach_started_at = None
        self._approach_room = None
        self._approach_supply = False
        self._supply_since = None
        self._approach_blind_walks = 0
        self._approach_backing = False
        self._approach_back_side = APPROACH_BACK_SIDES[0]
        self._approach_walk_blind = False
        self._approach_realign = False
        self._supply_turned = False
        self._supply_blind_walks = 0
        self._supply_bypass_room = None
        self._supply_bypass_at = None
        self._supply_bypass_walks = 0
        self._supply_bypass_frame = None
        self._shop_entry_at = None
        self._shop_entry_presses = 0
        self._hourglass_room = None
        self._hourglass_since = None
        self._final_cleared_room = None
        self._final_stage = None
        self._prompt_missing_since = None
        self._settlement_search_since = None
        self._tier_missing_since = None
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        self._bonus_waypoint_x = None
        self._bonus_waypoint_seen_at = None

    def _observe_room(self, room: tuple[int, int]) -> bool:
        """Track room progress; return False on a conflicting counter."""
        if self._start_retry_room is None:
            if self._start_retries:
                # The failed attempt may have ended before any room HUD was
                # readable.  Bind the retry budget to the first room we can
                # confirm instead of resetting it on that same observation.
                self._start_retry_room = room
        elif room != self._start_retry_room:
            self._reset_start_retry()
        previous = self.last_progress
        if previous is not None:
            if previous[1] != room[1] or room[0] < previous[0]:
                self._info("旅馆进度", f"{previous[0]}/{previous[1]} → {room[0]}/{room[1]}")
                return False
            if room[0] == previous[0]:
                return True
        if previous is not None and room[0] != previous[0]:
            self._reset_approach()
            self._shop_visited_room = None
            self._shop_visited_at = None
            # Remembering that this room had a supply shop must survive
            # leaving the shop with Esc (otherwise its NPC icon can look like
            # a battle door again), but not a move to the next room.
            self._shop_seen_room = None
            self._shop_seen_at = None
            # The recovery limit is per room: reaching the next room is real
            # progress, so earlier rooms must not use up its re-entries.
            self._search_recoveries = 0
        if previous is None:
            # The first confirmed room proves registration completed.  Keep
            # the pre-room click retry timeout from firing after a fight or
            # during a post-victory transition.
            self._register_clicked_at = None
            self._register_clicks = 0
        if self._won_orphan_victory:
            self._won_rooms.add(room)
            self._won_orphan_victory = False
        if self.max_rooms > 0:
            if self._quota_orphan_victory:
                # The fight won before the HUD was readable belongs to this room.
                self._rooms_cleared = max(self._rooms_cleared, room[0])
                self._quota_orphan_victory = False
            else:
                # Rooms before the current one are already cleared.  This
                # gives a resumed run its baseline and never lowers a count
                # already earned through victories in this task.
                self._rooms_cleared = max(self._rooms_cleared, room[0] - 1)
        self.last_progress = room
        if not self.rooms or self.rooms[-1] != room:
            self.rooms.append(room)
        self._timing_start_room(room)
        self._info("旅馆房间", f"{room[0]}/{room[1]}")
        self._log(f"已确认房间 {room[0]}/{room[1]}")
        return True

    def _clear_room_conflict(self):
        self._room_mismatch = None
        self._room_mismatch_frames = 0
        self._room_mismatch_at = None

    def _confirm_room_conflict(
        self, room: tuple[int, int], now: float,
    ) -> HotelAction | None:
        """Wait for repeated conflicting room HUD readings before stopping."""
        if self._room_mismatch_at is None:
            self._room_mismatch_at = now
        self._room_mismatch = room
        self._room_mismatch_frames += 1
        if self._room_mismatch_frames < ROOM_MISMATCH_FRAMES:
            self._known_wait = True
            return None
        previous = self.last_progress
        if previous is None:
            return HotelAction("stop", "房号或总数与已确认进度不符，未继续输入。")
        return HotelAction(
            "stop",
            f"房号或总数连续 {self._room_mismatch_frames} 帧与已确认进度不符"
            f"（已确认 {previous[0]}/{previous[1]}，当前读到 {room[0]}/{room[1]}），"
            "未继续输入。",
        )

    def _reset_card(self, *, verified_change: bool = False):
        self._card_page = None
        self._card_select_at = None
        self._card_select_started_at = None
        self._card_read_started_at = None
        self._card_pick_unreadable = False
        self._card_confirm_at = None
        self._pending_card_title = None
        self._card_tooltip_at = None
        self._card_tooltip_clicks = 0
        self._card_policy_last_note = None
        if getattr(self, "_card_policy", None) is not None:
            # 确认键之后必须先看到另一张已识别页面，才把这次选择记为本局词条。
            # 空标题的过渡帧只清页面状态，保留待验证的选择，不把按键当到账。
            self._card_policy.leave_selection_page(verified_change=verified_change)

    def _card_policy_or_none(self):
        if self._card_policy_error is not None:
            return None
        if self._card_policy is None:
            try:
                from .card_policy import CardPolicy
                self._card_policy = CardPolicy()
            except Exception as exc:
                self._card_policy_error = f"{type(exc).__name__}: {exc}"
                self._log(f"礼宾卡/催化剂自动评分不可用，沿用原默认按键：{self._card_policy_error}")
                return None
        return self._card_policy

    def _observe_card_team(self, frame, now: float):
        policy = self._card_policy_or_none()
        if policy is None or policy.team_signature is not None:
            return
        had_team = policy.team_signature is not None
        try:
            policy.observe_party_frame(frame, now)
        except Exception as exc:
            self._log(f"礼宾卡评分队伍读取异常，忽略本帧：{type(exc).__name__}: {exc}")
            return
        if not had_team and policy.team_signature is not None:
            self._log(f"礼宾卡评分：轮盘队伍已连续两帧确认 {policy.team_signature}")

    def _card_pick_action(self, title: str, view: FrameView, now: float) -> HotelAction | None:
        """用数据驱动评分决定 1/2/3；读不全或没有正分时沿用中间键。

        原始点击时序、输入所有权与确认键仍全部由既有选卡状态机处理。
        """
        from .card_policy import CARD_STAGE_BY_TITLE, offers_for_view

        stage = CARD_STAGE_BY_TITLE.get(title)
        policy = self._card_policy_or_none()
        self._card_pick_unreadable = False
        if stage is None or policy is None:
            return None
        note = None
        choice = None
        retry_wait = False
        try:
            offers = offers_for_view(stage, view, policy.data)
            if offers is None:
                self._card_pick_unreadable = True
                if self._card_read_started_at is None:
                    self._card_read_started_at = now
                retry_wait = now - self._card_read_started_at < CARD_READ_GRACE_SECONDS
                note = f"{title}：三张牌的名称/等级/徽章未全部可靠识别，沿用中间卡，不记录词条"
            else:
                choice = policy.choose(stage, offers)
                if choice is None:
                    note = f"{title}：三张牌均未达到正分阈值，沿用中间卡，不记录词条"
        except Exception as exc:
            note = f"{title}：自动评分异常，沿用中间卡：{type(exc).__name__}: {exc}"
        if note is not None and not retry_wait and note != self._card_policy_last_note:
            self._log(note)
            self._card_policy_last_note = note
        if choice is None:
            return None
        return HotelAction(
            "press",
            f"{title}：按 {choice.index + 1} 选择 {choice.offer.name}（{choice.reason}）",
            key=str(choice.index + 1),
        )

    def _reshape_step(self, view: FrameView, now: float) -> HotelAction | None:
        action = vision.reshape_action(view)
        if action is None:
            return None
        if (self._reshape_pressed_at is not None
                and now - self._reshape_pressed_at < RESHAPE_CONFIRM_RETRY_SECONDS):
            self._known_wait = True
            return None
        if self._reshape_presses >= MAX_RESHAPE_CONFIRMS:
            return HotelAction(
                "stop", "催化剂重塑：按F确认后页面仍未切换，已停止。",
            )
        return action

    def _card_step(self, view: FrameView, now: float) -> HotelAction | None:
        action = vision.card_action(view)
        title = view.text(vision.ROOM_TITLE, scale=view.text_scale)
        if action is None:
            if title not in vision._CARD_TITLES and self._card_page is not None:
                # 房间/结算等页面有可读标题才算换页；瞬时空帧不能确认选卡到账。
                self._reset_card(verified_change=bool(title.strip()))
            return None
        if title != self._card_page:
            if self._card_confirm_at is not None and self._card_policy is not None:
                # 两张不同类型的选卡页直接相接时，标题变化就是上一张已离开的证据。
                self._card_policy.leave_selection_page(verified_change=True)
                self._card_policy_last_note = None
            self._card_page = title
            self._card_select_at = None
            self._card_select_started_at = None
            self._card_read_started_at = None
            self._card_pick_unreadable = False
            self._card_confirm_at = None
            self._card_tooltip_at = None
            self._card_tooltip_clicks = 0
        if action.label == vision.CARD_TOOLTIP_CLOSE_LABEL:
            if self._card_tooltip_clicks >= MAX_CARD_TOOLTIP_CLICKS:
                return HotelAction(
                    "stop", f"{title}：关闭词条提示后仍未回到选卡页，已停止。",
                )
            if (self._card_tooltip_at is not None
                    and now - self._card_tooltip_at < CARD_TOOLTIP_RETRY_SECONDS):
                self._known_wait = True
                return None
            return action
        if action.key != "f":
            new_page_after_confirm = self._card_confirm_at is not None
            if self._card_confirm_at is not None:
                # Confirming a card can reveal another card with the same title
                # (for example a talent that grants several picks).  The new
                # page starts unlit again, so it needs its own selection
                # timers instead of inheriting the previous card's deadlines.
                self._card_confirm_at = None
                self._card_select_at = None
                self._card_select_started_at = None
                self._card_read_started_at = None
                self._card_pick_unreadable = False
                self._card_tooltip_at = None
                self._card_tooltip_clicks = 0
                # 同一个标题可能连续出现（一张天赋给多次选牌）。确认键
                # 生效后新页的棋子初始均未点亮，不能沿用上一页的评分。
                policy = self._card_policy
                if policy is not None:
                    self._card_policy_last_note = None
                    policy.leave_selection_page(verified_change=new_page_after_confirm)
            if self._card_select_started_at is not None:
                if now - self._card_select_started_at >= CARD_SELECT_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop", f"{title}：按数字键选卡后确认按钮未点亮，已停止。",
                    )
                if (self._card_select_at is not None
                        and now - self._card_select_at < CARD_SELECT_RETRY_SECONDS):
                    self._known_wait = True
                    return None
            self._pending_card_title = title
            pick = self._card_pick_action(title, view, now)
            if pick is not None:
                return pick
            if (self._card_pick_unreadable
                    and self._card_read_started_at is not None
                    and now - self._card_read_started_at < CARD_READ_GRACE_SECONDS):
                # 选卡页刚入场时卡牌仍在滑入/淡入，先等画面稳定再读；
                # 不在第一两帧读不全时立刻退回中间键。
                self._known_wait = True
                return None
            return action
        if self._card_confirm_at is not None:
            if now - self._card_confirm_at >= CARD_CONFIRM_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop", f"{title}：确认后选卡页面未切换，已停止。",
                )
            self._known_wait = True
            return None
        self._pending_card_title = title
        return action

    def _learn_door_gain(self, x: int, now: float, *, source: str = "door"):
        """Measure pixels-per-count from the last door turn(s).

        With no gain yet, the vision layer sends short probes.  Their motion
        can be only a pixel or two at low sensitivity, so keep the original
        badge position and let ``_execute`` add the next probe's counts until
        the displacement is measurable.  Once the gain is known, small-count
        turns are valid samples too and are accumulated in the same way.
        Each readable sample is checked against the current gain's
        prediction before it may refine the gain.
        """
        sample = self._door_turn_sample
        if sample is None:
            return
        if (self._door_turn_sample_source or "door") != source:
            # A turn toward a temporary bonus waypoint and a turn toward
            # a battle door have different anchors; never mix them.
            self._door_turn_sample = None
            self._door_turn_sample_source = None
            return
        before_x, step, at = sample
        if now - at > DOOR_TURN_SAMPLE_SECONDS:
            self._door_turn_sample = None
            return
        if step == 0:
            self._door_turn_sample = None
            return
        delta = x - before_x
        if delta * step > 0:
            self._door_turn_sample = None
            return
        known_gain = self._door_gain is not None
        min_pixels = DOOR_PROBE_MIN_PIXELS
        if abs(delta) < min_pixels:
            # Keep the reference x and accumulated counts for the next probe.
            return
        measured = abs(delta) / abs(step)
        self._door_turn_sample = None
        self._door_turn_sample_source = None
        if not known_gain:
            if measured > DOOR_GAIN_MAX:
                return
            if measured < DOOR_GAIN_MIN:
                # At very low sensitivity the first accumulated probe
                # crossing two pixels can still understate the true gain.
                # Keep the sample so more probes produce a more precise
                # ratio.
                self._door_turn_sample = sample
                self._door_turn_sample_source = source
                return
            self._door_gain = measured
            self._door_gain_dirty_samples = 0
            return
        gain = self._door_gain
        predicted = abs(step) * gain
        observed = abs(delta)
        dirty = (
            measured > DOOR_GAIN_MAX
            or observed > predicted * DOOR_GAIN_DIRTY_FACTOR
            or predicted - observed > max(
                DOOR_GAIN_DIRTY_PIXELS,
                predicted * DOOR_GAIN_DIRTY_RATIO,
            )
        )
        if dirty:
            self._door_gain_dirty_samples += 1
            self._log(
                f"DEBUG门牌增益脏样本 锚点x={before_x} x={x} 计数={step} "
                f"位移={delta} 预测={predicted:.2f} "
                f"增益={gain:.4f} 测量={measured:.4f} "
                f"连续={self._door_gain_dirty_samples}"
            )
            if self._door_gain_dirty_samples >= DOOR_GAIN_DIRTY_LIMIT:
                self._door_gain = None
                self._door_gain_dirty_samples = 0
                self._door_turn_sample = None
                self._door_turn_sample_source = None
                self._log(
                    f"DEBUG门牌增益连续 {DOOR_GAIN_DIRTY_LIMIT} 次与预测"
                    "不符，作废增益并重新探针"
                )
            return
        # A readable sample that agrees with the prediction breaks any run of
        # consecutive contradictions, even if it is too small to refine gain.
        self._door_gain_dirty_samples = 0
        if measured < DOOR_GAIN_MIN:
            return
        self._door_gain = (
            gain * (1.0 - DOOR_GAIN_SMOOTHING)
            + measured * DOOR_GAIN_SMOOTHING
        )

    def _door_action(
        self, x: int, *, approaching: bool, supply: bool = False,
    ) -> HotelAction:
        key, label, step = vision.door_turn(x, self._door_gain)
        self._log(
            f"DEBUG门牌 x={x} 偏移={x - vision.DOOR_AIM_X} 步长={step} "
            f"增益={self._door_gain} 样本={self._door_turn_sample}"
        )
        if key == "w":
            if supply:
                label = "继续靠近补给商店"
            elif approaching:
                label = "继续靠近战斗门"
            return HotelAction("walk", label, key="w")
        if supply:
            label = "对准补给商店"
        return HotelAction("turn", label, key=key, step=step)

    def _hourglass_action(self, x: int) -> HotelAction:
        """Steer onto the hourglass badge or walk once it is centred."""
        key, _label, step = vision.hourglass_turn(x, self._door_gain)
        self._log(
            f"DEBUG沙漏牌 x={x} 偏移={x - vision.HOURGLASS_AIM_X} 步长={step} "
            f"增益={self._door_gain} 样本={self._door_turn_sample}"
        )
        if key == "w":
            return HotelAction("walk_hourglass", "靠近沙漏", key="w")
        return HotelAction("turn", "转向对准沙漏", key=key, step=step)

    @staticmethod
    def _final_target_name(stage: str) -> str:
        return vision.FINAL_TARGET_LABELS.get(
            stage, vision.FINAL_REWARD_LABEL,
        )

    def _final_target_action(self, x: int, stage: str) -> HotelAction:
        name = self._final_target_name(stage)
        key, _label, step = vision.final_target_turn(x, self._door_gain)
        if key == "w":
            return HotelAction("walk_final", f"继续靠近{name}", key="w")
        return HotelAction(
            "turn", f"转向对准{name}", key=key, step=step,
        )

    def _bonus_waypoint_action(self, x: int) -> HotelAction:
        """Steer onto the temporary 住宿激励 waypoint."""
        key, _label, step = vision.final_target_turn(x, self._door_gain)
        self._log(
            f"DEBUG住宿激励路标 x={x} 偏移={x - vision.FINAL_AIM_X} 步长={step} "
            f"增益={self._door_gain} 样本={self._door_turn_sample}"
        )
        if key == "w":
            return HotelAction("walk_bonus", "靠近住宿激励路标", key="w")
        return HotelAction(
            "turn", "转向对准住宿激励路标", key=key, step=step, anchor_x=x,
        )

    def _final_press_failure_message(self, stage: str) -> str:
        name = self._final_target_name(stage)
        if stage == "reward":
            return (
                f"「{name}」结算点：按下交互键后仍未打开住宿激励弹窗，"
                "已停止。"
            )
        return (
            f"「{name}」退出点：按下交互键后仍未进入结算页，已停止。"
        )

    def _visible_battle_target(
        self, view: FrameView, room: tuple[int, int], now: float,
    ) -> tuple[int, int] | None:
        """Return a battle-door target, ignoring a flickering shop icon."""
        battle_target, _supply, battle_labeled = (
            vision.door_choice_details(view)
        )
        if (
            battle_target is not None
            and not battle_labeled
            and self._shop_seen_room == room
            and self._shop_seen_at is not None
            and now - self._shop_seen_at <= SHOP_LABEL_MEMORY_SECONDS
        ):
            return None
        return battle_target

    def _bonus_waypoint_step(
        self, view: FrameView, now: float,
    ) -> HotelAction | None:
        """Steer onto a temporary 住宿激励 walking waypoint.

        Only called when no door or shop target was returned above.  A recent
        label position bridges a one-frame OCR flicker; without one the caller
        keeps sweeping.  This never presses F.
        """
        target = vision.bonus_waypoint(view)
        if target is not None:
            x = target[0]
            self._learn_door_gain(x, now, source="bonus")
            self._bonus_waypoint_x = x
            self._bonus_waypoint_seen_at = now
            return self._bonus_waypoint_action(x)
        recent = (
            self._bonus_waypoint_x is not None
            and self._bonus_waypoint_seen_at is not None
            and now - self._bonus_waypoint_seen_at <= DOOR_MEMORY_SECONDS
        )
        if recent and self._door_turn_sample is None:
            return self._bonus_waypoint_action(self._bonus_waypoint_x)
        if recent:
            self._known_wait = True
            return None
        return None

    def _roster_page_guard(self, view: FrameView) -> HotelAction | None:
        """Never register from a party-editing page opened outside this run."""
        if not vision.custom_party_page(view):
            return None
        return HotelAction(
            "stop",
            "当前停留在角色选择页；自动编队已下线，已停止且未登记入住。"
            "请先手动完成编队或返回大世界后再运行。",
        )

    def _next_action(self, view: FrameView, frame) -> HotelAction | None:
        self._known_wait = False
        self._pending_card_title = None
        self._approach_walk_blind = False
        now = self.clock()

        if self._lobby.active:
            step = self._lobby.propose(view, frame, now)
            if step.status == "action" and step.action is not None:
                return step.action
            if step.status == "wait":
                self._known_wait = True
                return None
            if step.status == "done":
                return HotelAction(
                    "cleanup_done", step.message or self._lobby.summary(),
                )
            if step.status == "stop" and step.action is not None:
                return step.action
        if self._early_exit_active:
            early = self._early_exit_step(view, frame, now)
            if early is not None:
                return early
            self._known_wait = True
            return None
        if (
            self.run_mode != "full"
            and not self._new_run_registered
            and not self._lobby.active
        ):
            if find_combat_hud(view.frame) is not None:
                return HotelAction(
                    "stop",
                    "速刷模式检测到进行中的战斗，未接管已有存档，已停止并保留当前画面。",
                )
            existing_room = room_evidence(view, include_tier=False)[0]
            if existing_room is not None:
                return HotelAction(
                    "stop",
                    f"速刷模式检测到已有对局存档（当前 {existing_room[0]}/{existing_room[1]}），"
                    "未接管或续订，已停止并保留当前画面。",
                )
            if vision.existing_save(view):
                return HotelAction(
                    "stop",
                    "速刷模式检测到已有存档按钮（终止并结算/续订客房），"
                    "已停止并保留当前画面。",
                )

        # H3 中止/客房寻珍收尾链优先于失败重试与寻路恢复；处理完成回到
        # 可继续状态后再交回原有重试/配额/恢复流程。
        abort_action = self._abort_recovery_action(view, frame, now)
        if abort_action is not None:
            return abort_action
        if self._abort_stage is not None or self._abort_pending_at is not None:
            return None

        if self._retry_pending:
            retry = self._retry_action(view, frame, now)
            if retry is not None:
                return retry
            if self._known_wait:
                return None
        if self._recovery_active:
            recovered = self._recovery_action(view, frame, now)
            if recovered is not None:
                return recovered
            if self._known_wait:
                return None

        # Card selection is a standalone page, not a post-battle phase.  A
        # talent can open it before registration or the first room, and a
        # single reward can show several cards in a row; always handle it
        # before room/registration/battle logic.
        roster_guard = self._roster_page_guard(view)
        if roster_guard is not None:
            return roster_guard

        card = self._card_step(view, now)
        if card is not None:
            return card
        if self._card_page is None:
            self._observe_card_team(frame, now)

        reshape = self._reshape_step(view, now)
        if reshape is not None:
            return reshape
        if vision.reshape_page(view):
            # The reshape title is readable but its confirm button is not.
            # Keep this modal page from falling through to lobby shortcuts.
            return None

        shop_action = vision.shop_action(view)
        if shop_action is not None:
            if self._shop_exit_at is None:
                # Entering a supply shop interrupts the room approach.  Start
                # a fresh search after Esc instead of carrying over the old
                # door memory or an already-running approach timer.
                self._reset_approach()
            if self._shop_exits >= MAX_SHOP_EXITS:
                return HotelAction(
                    "stop", "商店购买流程结束并按 Esc 后仍未离开，已停止。",
                )
            if self._shop_exit_at is None:
                self._shop_entry_frame = frame
                return shop_action
            if now - self._shop_exit_at >= RETRY_SECONDS:
                # The purchase sequence ran exactly once on entry.  If the
                # shop remains open, repeat only Esc: there is no second
                # purchase retry, and reselecting slots could buy again.
                return HotelAction("press", vision.SHOP_EXIT_LABEL, key="esc")
            self._known_wait = True
            return None
        if (self._shop_exit_at is not None
                and now - self._shop_exit_at >= RETRY_SECONDS):
            self._shop_exit_at = None
            self._shop_exits = 0
        if self._approach_supply and self._shop_entry_presses:
            if (self._shop_entry_at is not None
                    and now - self._shop_entry_at < RETRY_SECONDS):
                # After pressing F, leave the modal time to paint.  Waiting here
                # also stops the approach from pressing F again too early.
                self._known_wait = True
                return None
            self._shop_entry_at = None
        if self._approach_supply:
            entry = vision.shop_entry_prompt(view)
            if entry is not None:
                if self._shop_entry_presses >= MAX_SHOP_ENTRY_PRESSES:
                    return HotelAction(
                        "stop",
                        f"补给商店 NPC 的 F 交互提示已按 {MAX_SHOP_ENTRY_PRESSES} 次仍未打开商店，"
                        "已停止并保留当前画面。",
                    )
                return entry
        if self._supply_bypass_frame is not None:
            frame_after_bypass = view.frame is self._supply_bypass_frame
            self._supply_bypass_frame = None
            if frame_after_bypass:
                return None

        modal_gone = (
            view.text(vision.MODAL_TITLE, scale=view.text_scale) != "住宿激励"
        )
        if modal_gone and self._charge_record_id is not None:
            ok, error = self._ledger_settle(self._charge_record_id)
            self._charge_record_id = None
            self._charge_group = None
            if not ok:
                return HotelAction("stop", error)
        if modal_gone and self._mid_chest_active and self._mid_chest_clicked:
            self._finish_mid_chest(now)
        effective_reward = (
            "decline" if self.run_mode != "full" else self.reward
        )
        if self._paid_reward_fallback_note is not None:
            effective_reward = "decline"
        if effective_reward == "decline":
            bonus = vision.lodging_bonus_action(view, "decline")
            if bonus is not None:
                if self._bonus_clicks >= MAX_BONUS_CLICKS:
                    return HotelAction("stop", self._bonus_failure_message())
                if (self._bonus_clicked_at is None
                        or now - self._bonus_clicked_at >= RETRY_SECONDS):
                    return bonus
                self._known_wait = True
                return None
        else:
            if effective_reward == "prefer_double":
                configured_present = (
                    vision.lodging_bonus_action(view, "double") is not None
                    or vision.lodging_bonus_action(view, "single") is not None
                )
            else:
                configured_present = (
                    vision.lodging_bonus_action(view, effective_reward) is not None
                )
            if configured_present:
                return self._paid_bonus_action(view, now)
        if (
            self._paid_quote_started_at is not None
            and modal_gone
        ):
            # 弹窗已关闭（或离开该页）：清掉报价确认状态。付费点击次数
            # `_bonus_clicks` 不清零，因此本局即使弹窗再次出现也不会再点。
            self._paid_quote_started_at = None
            self._paid_quote_value = None
            self._paid_quote_polls = 0

        reward = vision.reward_popup_action(view)
        if reward is not None:
            if self._reward_clicks >= MAX_REWARD_POPUPS:
                return HotelAction("stop", "奖励弹窗关闭后仍未消失，已停止。")
            if (self._reward_clicked_at is None
                    or now - self._reward_clicked_at >= REWARD_COOLDOWN_SECONDS):
                return reward
            self._known_wait = True
            return None

        # 「获得礼宾卡」奖励卡大图：顶部读到「获得礼宾卡」、卡面下方提示
        # 「点击空白处关闭」时点空白处关闭。它是独立的奖励展示页，没有确认
        # 键，因此不能走选卡流程（按 F / 数字键都不合适）。
        reward_card = vision.reward_card_action(view)
        if reward_card is not None:
            if self._reward_card_clicks >= MAX_REWARD_CARD_CLICKS:
                return HotelAction(
                    "stop", "获得礼宾卡奖励卡点击空白后仍未关闭，已停止。",
                )
            if (self._reward_card_clicked_at is None
                    or now - self._reward_card_clicked_at >= REWARD_COOLDOWN_SECONDS):
                return reward_card
            self._known_wait = True
            return None
        if (self._reward_card_clicked_at is not None
                and now - self._reward_card_clicked_at >= REWARD_COOLDOWN_SECONDS):
            # 页面消失并稳定一段时间后清零，下一张奖励卡仍有完整的重试次数。
            self._reward_card_clicked_at = None
            self._reward_card_clicks = 0

        exit_action = vision.settlement_exit_action(view)
        if exit_action is not None:
            if self._exit_clicks >= MAX_EXIT_CLICKS:
                return HotelAction(
                    "stop", "结算页：点击退出后仍未离开，已停止（不会重新挑战）。",
                )
            if (self._exit_clicked_at is None
                    or now - self._exit_clicked_at >= RETRY_SECONDS):
                return exit_action
            self._known_wait = True
            return None

        # A later room can begin its encounter without the original
        # "与目标交互后开启战斗" hint (the HUD prompt is shorter) and, if that
        # short-lived prompt is missed, the fight may already be running.
        # Only take over after registration and once a room has been seen, so
        # lobby or registration UI can never be mistaken for combat.
        quota_action, quota_hold = self._quota_early(view, frame, now)
        if quota_action is not None:
            return quota_action
        if quota_hold:
            return None
        if (
            self.register_sent
            and self.last_progress is not None
            and self._exit_clicked_at is None
            and find_combat_hud(view.frame) is not None
            and not self._quota_blocks_combat()
        ):
            return HotelAction("combat", "接管已开始的简化战斗")

        # Starting the task during a fight is also a valid mid-run start.  The
        # fight can finish before a room counter is readable; the room HUD is
        # adopted afterwards, before any room/door decision is made.
        if (
            self.resume
            and not self.register_sent
            and self.last_progress is None
            and self._exit_clicked_at is None
            and find_combat_hud(view.frame) is not None
            and self._rooms_cleared == 0
        ):
            return HotelAction("combat", "接管当前对局中已开始的简化战斗")

        # Only verify the difficulty while it is still unknown: either at the
        # very start of an already-running room, or while adopting a resumed
        # run.  A new run has already chosen its tier on the registration page.
        needs_tier = (
            (self.resume and not self.resumed)
            or (not self.register_sent and not self._tier_verified)
        )
        room, tier = room_evidence(
            view, expected=self.expected_tier, include_tier=needs_tier,
        )
        if (
            room is None
            and self._exit_clicked_at is None
            and self._room_mismatch is not None
        ):
            # After one conflicting read, keep the pending confirmation alive
            # across unreadable frames instead of sliding into unknown-frame
            # counting or sending other input.  Bound the unreadable window.
            if (
                self._room_mismatch_at is not None
                and now - self._room_mismatch_at >= ROOM_MISMATCH_TIMEOUT_SECONDS
            ):
                previous = self.last_progress
                if previous is not None:
                    message = (
                        "房间进度读数与已确认进度不符后 "
                        f"{ROOM_MISMATCH_TIMEOUT_SECONDS:g} 秒内未能再次确认"
                        f"（已确认 {previous[0]}/{previous[1]}，最近读到 "
                        f"{self._room_mismatch[0]}/{self._room_mismatch[1]}），"
                        "未继续输入。"
                    )
                else:
                    message = "房号或总数与已确认进度不符，未继续输入。"
                return HotelAction("stop", message)
            self._known_wait = True
            return None
        if room is not None:
            # After clicking Exit the settlement animation can still expose a
            # stale room HUD for a frame.  It must not be mistaken for a new
            # (or conflicting) room while we wait for the lobby.
            if self._exit_clicked_at is not None:
                return None
            if not self._observe_room(room):
                conflict = self._confirm_room_conflict(room, now)
                if conflict is not None:
                    return conflict
                return None
            self._clear_room_conflict()
            if self.resume and not self.resumed and not self.register_sent:
                if self._resume_since is None:
                    self._resume_since = now
                observed_level = (
                    room_level(view) if tier is not None else None
                )
                if tier is None or observed_level is None:
                    if now - self._resume_since >= RESUME_OCR_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "当前在房间内，但未能从左上角确认关卡与难度；"
                            "请保持房间信息清晰后重试。",
                        )
                    self._known_wait = True
                    return None
                # The HUD is the source of truth for an already-started run:
                # configured difficulty/level describe a new registration, not
                # the room the player is standing in right now.
                self.expected_tier = tier
                self.level = observed_level
                self.register_sent = True
                self.resumed = True
                self._tier_verified = True
                self._register_clicked_at = None
                self._register_clicks = 0
                self._resume_since = None
                message = (
                    f"检测到进行中的对局：{observed_level}，难度{tier}，"
                    f"进度{room[0]}/{room[1]}；从当前房间继续。"
                )
                self._info("旅馆中途继续", message)
                self._log(message)
            if needs_tier and self.expected_tier is None:
                return HotelAction(
                    "stop",
                    "当前在房间内，无法核实最高已解锁难度；请从旅馆大厅或登记页启动。",
                )
            if needs_tier and not self._tier_verified:
                if self._tier_mismatch_room != room:
                    self._tier_mismatch = None
                    self._tier_mismatch_frames = 0
                    self._tier_mismatch_room = room
                if tier is None:
                    # The room counter is still positive evidence that we are
                    # in the same confirmed room.  Difficulty OCR can drop out
                    # while the camera turns; do not turn that into an unknown
                    # frame that blocks the hourglass approach.  Stop only
                    # after the bounded grace period if the tier remains
                    # unreadable during this initial check.
                    if self._tier_missing_since is None:
                        self._tier_missing_since = now
                    if now - self._tier_missing_since >= TIER_OCR_GRACE_SECONDS:
                        return HotelAction(
                            "stop",
                            "当前房间进度已确认，但连续多帧无法从左上角确认难度"
                            f"（目标难度 {self.expected_tier}），已停止并保留当前画面。",
                        )
                    self._known_wait = True
                    self._tier_mismatch = None
                    self._tier_mismatch_frames = 0
                else:
                    self._tier_missing_since = None
                    if tier != self.expected_tier:
                        if tier == self._tier_mismatch:
                            self._tier_mismatch_frames += 1
                        else:
                            self._tier_mismatch = tier
                            self._tier_mismatch_frames = 1
                        if self._tier_mismatch_frames < TIER_MISMATCH_FRAMES:
                            self._known_wait = True
                            return None
                        return HotelAction(
                            "stop",
                            f"当前显示难度 {tier}，与目标难度 {self.expected_tier} 不符，已停止。",
                        )
                    self._tier_mismatch = None
                    self._tier_mismatch_frames = 0
                    self._tier_verified = True
            final_room = room[0] == room[1]
            if (
                final_room
                and self._final_cleared_room != room
                and "交互后结算本局" in view.text(
                    vision.ROOM_START_HINT, scale=view.text_scale,
                )
            ):
                # This persistent hint appears as soon as the boss dies, so
                # it proves the fight is over but is not an interaction prompt.
                self._final_cleared_room = room
                self._set_final_stage("reward")
                self._log("通过最终房提示确认首领已击败，开始寻找「住宿激励」结算点")
            if final_room and self._final_cleared_room == room:
                # After the boss dies, walk to the floating 住宿激励 label and
                # press F only when the central interaction prompt appears.
                # Declining or claiming that reward moves to the second stage,
                # 退房离店; only then may the checkout prompt be pressed.
                stage = self._final_stage or "reward"
                target_name = self._final_target_name(stage)
                prompt = vision.settlement_action(view, stage)
                if prompt is not None:
                    self._settlement_search_since = None
                    self._final_walks_without_prompt = 0
                    self._final_side_steps = 0
                    if self._settlement_presses >= MAX_SETTLEMENT_PRESSES:
                        return HotelAction(
                            "stop", self._final_press_failure_message(stage),
                        )
                    if (self._settlement_pressed_at is None
                            or now - self._settlement_pressed_at
                            >= RETRY_SECONDS):
                        return prompt
                    self._known_wait = True
                    return None
                if (
                    self._final_walks_without_prompt
                    >= FINAL_BLOCKED_WALK_LIMIT
                ):
                    if self._final_side_steps >= MAX_FINAL_SIDESTEPS:
                        return HotelAction(
                            "stop",
                            f"最终房向「{target_name}」前进时连续被挡住，"
                            f"左右平移 {MAX_FINAL_SIDESTEPS} 次后仍未到达，"
                            "已停止并保留当前画面。",
                        )
                    side = FINAL_SIDESTEP_SIDES[
                        self._final_side_steps % len(FINAL_SIDESTEP_SIDES)
                    ]
                    side_name = "左" if side == "a" else "右"
                    return HotelAction(
                        "walk_final_side",
                        f"最终房卡门：向{side_name}平移纠正路线",
                        key=side,
                    )
                target = vision.final_room_target(view, stage)
                if target is not None:
                    self._settlement_search_since = None
                    x = target[0]
                    self._learn_door_gain(x, now)
                    self._door_x = x
                    self._door_seen_at = now
                    return self._final_target_action(x, stage)
                recent = (
                    self._door_x is not None
                    and self._door_seen_at is not None
                    and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
                )
                if recent:
                    self._settlement_search_since = None
                    aligned = (
                        abs(self._door_x - vision.FINAL_AIM_X)
                        <= vision.FINAL_ALIGN_PX
                    )
                    if self._door_turn_sample is None or aligned:
                        # Label lost after it was already lined up: keep
                        # holding W toward the point instead of waiting for
                        # the turn sample and sweeping away.  The floating
                        # label can drop out over the bright doorway right
                        # before the interaction prompt appears.
                        self._door_turn_sample = None
                        self._door_turn_sample_source = None
                        return self._final_target_action(self._door_x, stage)
                    self._known_wait = True
                    return None
                if self._settlement_search_since is None:
                    self._settlement_search_since = now
                if (
                    now - self._settlement_search_since
                    >= FINAL_TARGET_SEARCH_TIMEOUT_SECONDS
                ):
                    return self._begin_recovery(
                        now,
                        f"最终房寻找「{target_name}」交互点超过 "
                        f"{FINAL_TARGET_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                    )
                return self._search_turn_action(room, f"寻找{target_name}", now)
            speedrun_action, speedrun_hold = self._speedrun_step(
                view, frame, now, room,
            )
            if speedrun_action is not None:
                return speedrun_action
            if speedrun_hold:
                self._known_wait = True
                return None
            chest_action, chest_hold = self._mid_chest_step(
                view, frame, now, room,
            )
            if chest_action is not None:
                return chest_action
            if chest_hold:
                self._known_wait = True
                return None
            quota_action, quota_hold = self._quota_room(view, frame, now, room)
            if quota_action is not None:
                return quota_action
            if quota_hold:
                return None
            if self._room_start(view):
                return HotelAction(
                    "battle",
                    "开始旅馆首领战斗" if final_room else "开始旅馆简化战斗",
                    key="f",
                )
            approaching = (
                self._approach_started_at is not None
                and self._approach_room == room
            )
            # Later rooms ask the player to interact with the hourglass before
            # the door-selection prompt returns.  Entering while the camera is
            # still turning can leave the hourglass off-screen, so steer onto
            # the hourglass' floating battle badge and walk once it is centred
            # instead of waiting for a door label.
            hint = vision.room_start_hint(view)
            hourglass_hint = "开启战斗" in hint and "选择一扇门" not in hint
            prompt_visible = room_prompt(view, room)
            # Once the hourglass prompt has been seen, its OCR can drop for a
            # frame while turning.  Keep steering with the remembered badge
            # position until the next-room prompt comes back, bounded by the
            # same hourglass timeout.  Without this, a missing prompt used to
            # stop the run while the player was still outside the interaction
            # range.
            hourglass_active = hourglass_hint or (
                self._hourglass_room == room
                and self._hourglass_since is not None
                and not prompt_visible
            )
            if hourglass_active and not approaching:
                if self._hourglass_room != room:
                    self._hourglass_room = room
                    self._hourglass_since = now
                    self._approach_started_at = None
                    self._approach_room = None
                    self._approach_supply = False
                    self._approach_blind_walks = 0
                    self._approach_backing = False
                    self._approach_back_side = APPROACH_BACK_SIDES[0]
                    self._approach_walk_blind = False
                    self._approach_realign = False
                    self._supply_bypass_room = None
                    self._supply_bypass_at = None
                    self._supply_bypass_walks = 0
                    self._door_x = None
                    self._door_seen_at = None
                    self._door_turn_sample = None
                    self._door_turn_sample_source = None
                elif (
                    self._hourglass_since is not None
                    and now - self._hourglass_since >= HOURGLASS_SEARCH_TIMEOUT_SECONDS
                ):
                    return self._begin_recovery(
                        now,
                        "靠近沙漏后仍未出现开战提示，"
                        f"超过 {HOURGLASS_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                    )
                # The hourglass carries the same floating battle badge as a
                # door (for example 精英战斗) directly above the glass.  Steer
                # onto that badge like the final-room target: the old blind
                # walk/turn alternation never aimed at the glass, so it only
                # passed by instead of bringing up the F battle prompt.
                target = vision.hourglass_target(view)
                if target is not None:
                    x = target[0]
                    self._learn_door_gain(x, now)
                    self._door_x = x
                    self._door_seen_at = now
                    return self._hourglass_action(x)
                recent = (
                    self._door_x is not None
                    and self._door_seen_at is not None
                    and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
                )
                if recent and self._door_turn_sample is None:
                    # The badge blinked out for a frame while turning: keep
                    # steering with the last seen x instead of sweeping away.
                    return self._hourglass_action(self._door_x)
                if recent:
                    self._known_wait = True
                    return None
                return self._search_turn_action(room, "寻找沙漏", now)
            if self._hourglass_room == room and prompt_visible:
                # Reaching the hourglass brought the door-selection prompt
                # back; the next action can choose a battle door normally.
                self._hourglass_room = None
                self._hourglass_since = None
            if (
                self._shop_visited_room == room
                and not self._approach_supply
                and self._supply_room_heal(view)
            ):
                # Only bypass the supply room after its shop was visited.  The
                # first visit targets the merchant directly; bypassing its
                # heal prompt beforehand skipped the shop and went straight
                # into the next room's fight.  Normal fight rooms stay intact.
                if self._supply_bypass_room != room:
                    self._supply_bypass_room = room
                    self._supply_bypass_at = now
                    self._supply_bypass_walks = 0
                elif now - self._supply_bypass_at >= APPROACH_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop", "补给房右前绕行后仍未找到战斗门，已停止并保留当前画面。",
                    )
                if self._supply_bypass_walks >= SUPPLY_BYPASS_WALK_LIMIT:
                    return HotelAction(
                        "stop", "补给房右前绕行次数已达上限，未再靠近回血点，已停止并保留当前画面。",
                    )
                return HotelAction("walk_bypass", "右前绕开回血点和商店 NPC", key="wd")
            if (approaching
                    and now - self._approach_started_at >= APPROACH_TIMEOUT_SECONDS):
                if self._approach_supply:
                    return HotelAction(
                        "stop",
                        "接近补给商店后仍未打开商店页面，已停止并保留当前画面。",
                    )
                return HotelAction(
                    "stop",
                    "接近战斗门后仍未出现开战提示，已停止并保留当前画面。",
                )
            # The room counter is already confirmed on this frame.  The
            # next-room prompt is a separate OCR region and often disappears
            # for a few frames while the camera turns, while a shop label is
            # being swept, or after cards close.  Returning None here made
            # those frames count as unknown input and stopped the run before
            # the bounded search below could find the door/shop again.
            # Keep sweeping from the confirmed room instead; the existing
            # shop/approach/hourglass timeouts still bound the search.
            if not approaching and not prompt_visible:
                if self._prompt_missing_since is None:
                    self._prompt_missing_since = now
                elif (
                    now - self._prompt_missing_since
                    >= ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS
                ):
                    return self._begin_recovery(
                        now,
                        (
                            "最终房提示消失后仍未找到沙漏"
                            if final_room
                            else "房间提示消失后仍未找到下一扇门"
                        )
                        + f"超过 {ROOM_PROMPT_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                    )
            else:
                self._prompt_missing_since = None
            supply_only = self._approach_supply
            quick = supply_only or self._shop_visited_room != room
            battle_target, supply_target, battle_labeled = (
                vision.door_choice_details(
                    view, quick=quick, supply_only=supply_only,
                )
            )
            if supply_target is not None:
                self._shop_seen_room = room
                self._shop_seen_at = now
            if (
                battle_target is not None
                and not battle_labeled
                and self._shop_seen_room == room
            ):
                # A shop NPC's overhead icon may also match the battle
                # template.  Only a labelled battle door or a previously
                # visited shop's exit path may use that template.
                battle_target = None
            if (
                supply_target is not None
                and self._shop_visited_room != room
                and not self._approach_supply
            ):
                # Seeing a shop label selects it immediately, even if a battle
                # door is also visible.  Keep approaching the shop until its
                # page opens or the existing bounded timeout fires.
                self._approach_supply = True
                self._approach_started_at = now
                self._supply_since = now
                self._approach_room = room
                self._approach_blind_walks = 0
                self._approach_backing = False
                self._approach_walk_blind = False
                self._approach_realign = False
                self._supply_turned = False
                self._supply_blind_walks = 0
                approaching = True
                self._log("识别到补给商店门牌，直接寻路前往，不再继续扫门")
                entry = vision.shop_entry_prompt(view)
                if entry is not None:
                    # Check the interact prompt before taking another step.
                    # If it is already readable on the choosing frame, press F
                    # now instead of walking first and risking overshooting.
                    return entry
            if self._approach_supply:
                if supply_target is not None:
                    if (
                        self._supply_since is not None
                        and now - self._supply_since
                        < SUPPLY_APPROACH_MAX_SECONDS
                    ):
                        self._approach_started_at = now
                    self._supply_blind_walks = 0
                    x = supply_target[0]
                    self._learn_door_gain(x, now)
                    self._door_x = x
                    self._door_seen_at = now
                    action = self._door_action(x, approaching=True, supply=True)
                    self._supply_turned = action.kind == "turn"
                    return action
                recent = (
                    self._door_x is not None
                    and self._door_seen_at is not None
                    and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
                )
                if not self._supply_turned and recent:
                    action = self._door_action(
                        self._door_x, approaching=True, supply=True,
                    )
                    if action.kind == "turn":
                        self._supply_turned = True
                    return action
                if self._supply_blind_walks >= SHOP_BLIND_WALK_LIMIT:
                    # The shop sign stayed missing and no F prompt appeared:
                    # keep pushing into walls no longer, turn to find it again.
                    return HotelAction(
                        "turn", "重新寻找补给商店门牌", key=SEEK_TURN,
                    )
                # A battle door appearing while committed to the shop must not
                # divert the approach.  The short step and prompt guard above
                # bound how far this walk can go.
                self._supply_blind_walks += 1
                return HotelAction("walk", "继续靠近补给商店", key="w")
            if approaching and not self._approach_supply:
                # A battle door has been chosen and approached.  Do not turn
                # after another door while walking: a drifting badge used to
                # make the camera oscillate.  If the chosen icon drifts left
                # of the aim point, however, stop walking and turn back onto
                # it: the chosen door is always the leftmost battle door, so
                # a left-offset target cannot be another door to its right.
                # A right-offset target is ignored because it may be another
                # battle door left over after the chosen badge faded.
                battle_target = self._visible_battle_target(view, room, now)
                if battle_target is not None and (
                    # The chosen door's badge can sit right of the aim point
                    # and still be inside the alignment band (for example
                    # x=920): it still belongs to the chosen door, and
                    # ignoring it used to count blind walks until the
                    # engine backed off.
                    battle_target[0]
                    <= vision.DOOR_AIM_X + vision.DOOR_ALIGN_PX
                    # While backing off, any recognised battle door is the
                    # landmark the back-off is looking for.  Stop reversing
                    # and steer back onto it, even when it is right of aim.
                    or self._approach_backing
                    # Steering back onto a door recovered right of the aim
                    # point keeps accepting it while its badge moves across
                    # the screen: a large turn can leave it still right of
                    # the alignment band for the next frame.
                    or self._approach_realign
                ):
                    x = battle_target[0]
                    self._learn_door_gain(x, now)
                    self._door_x = x
                    self._door_seen_at = now
                    if self._approach_backing:
                        # The 30s approach deadline kept counting down while
                        # the badge was lost.  A recovered door starts a
                        # fresh approach window; otherwise the run would
                        # stop on the very next frame after backing off.
                        self._approach_started_at = now
                        self._approach_realign = True
                    self._approach_blind_walks = 0
                    self._approach_backing = False
                    if abs(x - vision.DOOR_AIM_X) > vision.DOOR_ALIGN_PX:
                        return self._door_action(x, approaching=True)
                    self._approach_realign = False
                    return HotelAction("walk", "继续靠近战斗门", key="w")
                if self._approach_backing:
                    return HotelAction(
                        "walk_back", "后退寻找战斗门图标",
                        key=f"s{self._approach_back_side}",
                    )
                if self._approach_blind_walks >= APPROACH_BLIND_WALK_LIMIT:
                    self._approach_backing = True
                    self._log(
                        f"门牌消失后已前进 {self._approach_blind_walks} 次，"
                        "改为斜向后撤寻找图标"
                    )
                    return HotelAction(
                        "walk_back", "后退寻找战斗门图标",
                        key=f"s{self._approach_back_side}",
                    )
                self._approach_walk_blind = True
                return HotelAction("walk", "继续靠近战斗门", key="w")
            if battle_target is not None:
                target = battle_target
                self._approach_supply = False
                # A readable battle door always wins over the temporary
                # 住宿激励 waypoint.
                self._bonus_waypoint_x = None
                self._bonus_waypoint_seen_at = None
            elif (
                not approaching
                and self._shop_visited_room == room
                and self._shop_visited_at is not None
                and now - self._shop_visited_at
                >= SHOP_RETURN_SEARCH_TIMEOUT_SECONDS
            ):
                return self._begin_recovery(
                    now,
                    "离开补给商店后仍未找到战斗门，"
                    f"超过 {SHOP_RETURN_SEARCH_TIMEOUT_SECONDS:g} 秒未找到可寻路目标",
                )
            elif self._shop_visited_room == room:
                # This room's shop was already left with Esc.  Searching for
                # a battle door must not walk straight back into it.
                target = None
            else:
                target = None
            if target is not None:
                x = target[0]
                self._learn_door_gain(x, now)
                self._door_x = x
                self._door_seen_at = now
                action = self._door_action(
                    x, approaching=approaching, supply=self._approach_supply,
                )
                return action
            recent = (
                self._door_x is not None
                and self._door_seen_at is not None
                and now - self._door_seen_at <= DOOR_MEMORY_SECONDS
            )
            if recent and self._door_turn_sample is None:
                return self._door_action(self._door_x, approaching=approaching)
            if recent:
                # Wait for the post-turn frame to expose the badge before
                # issuing another turn from stale coordinates.
                self._log(
                    f"DEBUG门牌未重现 记忆x={self._door_x} 增益={self._door_gain} "
                    f"样本={self._door_turn_sample} 距上次={now - self._door_seen_at:.2f}s"
                )
                self._log("DEBUG候选 " + " | ".join(_debug_words(view)[:20]))
                self._known_wait = True
                return None
            if approaching:
                # The floating door label and the left-hand hint can both
                # disappear while the player is still walking toward the
                # hourglass.  Once a battle door has been chosen, keep moving
                # in the aligned direction instead of turning away to hunt for
                # a hint or a badge; turning here made the player circle in
                # front of the first door without ever reaching the prompt.
                # The approach timeout and the prompt/room checks in
                # _hold_walk still bound this walk.
                return HotelAction("walk", "继续靠近战斗门", key="w")
            # Use the full-width sweep for a blind search.  Turns do not
            # consume the action budget and there is no turn-count cap.
            if not final_room and not self._approach_supply:
                waypoint_action = self._bonus_waypoint_step(view, now)
                if waypoint_action is not None or self._known_wait:
                    return waypoint_action
            if self._shop_visited_room == room:
                return self._search_turn_action(
                    room, "离开商店后继续寻找战斗门", now,
                )
            return self._search_turn_action(
                room, "寻找沙漏" if final_room else "寻找战斗门", now,
            )

        if self.register_sent:
            if self._register_clicked_at is None:
                return None
            elapsed = now - self._register_clicked_at
            if elapsed >= REGISTER_RETRY_SECONDS:
                registration = registration_action(
                    view, mode=self.mode, offset=self.offset,
                    level=self.level or None, team=self.team,
                )
                if (registration is not None
                        and registration.label.startswith("登记入住")):
                    if self._register_clicks >= MAX_REGISTER_CLICKS:
                        return HotelAction(
                            "stop",
                            "登记入住连续点击后页面仍未切换，已停止（未重复入住）。",
                        )
                    # The registration page is still actionable after the
                    # grace period, so the click was not accepted.  Clear the
                    # latch and let the normal two-frame confirmation send one
                    # more click; a loading screen or first room is still
                    # waited for normally.
                    self.register_sent = False
                    self._new_run_registered = False
                elif elapsed >= REGISTER_TRANSITION_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop",
                        "登记入住后页面未进入房间，已停止并保留当前画面。",
                    )
                else:
                    self._known_wait = True
                    return None
            else:
                self._known_wait = True
                return None
        current_level = vision.registration_level(view)
        if current_level is not None:
            if self.level and current_level != self.level:
                if self._level_back_at is not None:
                    if now - self._level_back_at >= LEVEL_SWITCH_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "切换旅馆关卡后页面未返回大厅，已停止。",
                        )
                    self._known_wait = True
                    return None
                return HotelAction(
                    "click", "返回旅馆大厅", vision.LEVEL_BACK_POINT,
                )
            self._level_back_at = None
        recommended = None
        if self._team_tab_at is not None or self._team_apply_at is not None:
            recommended = vision.recommended_team_action(view, team=self.team)
        if recommended is not None:
            if self._team_apply_at is not None:
                if now - self._team_apply_at >= TEAM_SETUP_TIMEOUT_SECONDS:
                    return HotelAction(
                        "stop",
                        "应用推荐搭档后列表仍未关闭，已停止（未重复点击）。",
                    )
                self._known_wait = True
                return None
            if self._team_apply_clicks:
                return None
            return recommended
        registration = registration_action(
            view, mode=self.mode, offset=self.offset,
            level=self.level or None, team=self.team,
        )
        if registration is not None:
            if registration.label == "打开推荐搭档":
                if self._team_apply_at is not None:
                    if now - self._team_apply_at >= TEAM_SETUP_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "应用推荐搭档后阵容仍未就绪，已停止（未重复输入）。",
                        )
                    self._known_wait = True
                    return None
                if self._team_tab_at is not None:
                    if now - self._team_tab_at >= TEAM_SETUP_TIMEOUT_SECONDS:
                        return HotelAction(
                            "stop",
                            "打开推荐搭档后页面未切换，已停止（未重复点击）。",
                        )
                    self._known_wait = True
                    return None
            return registration
        if (self._team_apply_at is not None
                and now - self._team_apply_at < TEAM_SETUP_TIMEOUT_SECONDS):
            self._known_wait = True
            return None
        if (self._team_tab_at is not None
                and now - self._team_tab_at < TEAM_SETUP_TIMEOUT_SECONDS):
            self._known_wait = True
            return None
        hit = None
        if self.hit_factory is not None:
            try:
                hit = self.hit_factory(frame)
            except Exception:
                hit = None
        return self._training_entry_action(view, hit, now)

    def _training_entry_action(self, view, hit, now):
        """Drive the training-panel entry without acting on transition frames."""
        action = entry_action(view, hit, level=self.level)
        label = action.label if action is not None else None

        # Once the card has been clicked, the menu closes, the screen loads
        # and the player lands in the open world.  That arrival still shows
        # the HUD hit used to open F2, so it must wait for the hotel prompt
        # instead of toggling the training panel again.
        if (self._training_card_at is not None
                and self._training_enter_at is None
                and label != "打开希尔伯特旅馆"):
            # Still seeing the card page falls through to the bounded click
            # retry below.  Any other recognized follow-up (entrance prompt,
            # lobby, registration or a stop rule) means the entry menu has
            # handed over and must not be hidden behind the arrival wait.
            if label not in (
                None,
                "打开待办事项",
                "选择希尔伯特旅馆页签",
            ):
                return action
            if now - self._training_card_at < TRAINING_CARD_TIMEOUT_SECONDS:
                self._known_wait = True
                return None
            return HotelAction(
                "stop",
                "打开希尔伯特旅馆后未到达旅馆入口，已停止（未发送猜测输入）。",
            )

        if label == "打开待办事项" and self._training_panel_at is not None:
            elapsed = now - self._training_panel_at
            if elapsed < TRAINING_PANEL_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_panel_presses >= MAX_TRAINING_PANEL_PRESSES:
                return HotelAction(
                    "stop",
                    "打开待办事项后页面未切换，已停止（未继续重复按键）。",
                )
            return action

        if label == "选择希尔伯特旅馆页签" and self._training_tab_at is not None:
            elapsed = now - self._training_tab_at
            if elapsed < TRAINING_TAB_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_tab_clicks >= MAX_TRAINING_TAB_CLICKS:
                return HotelAction(
                    "stop",
                    "点击希尔伯特旅馆页签后页面未切换，已停止（未继续重复点击）。",
                )
            return action

        if label == "打开希尔伯特旅馆" and self._training_card_at is not None:
            elapsed = now - self._training_card_at
            if elapsed < TRAINING_CARD_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_card_clicks >= MAX_TRAINING_CARD_CLICKS:
                return HotelAction(
                    "stop",
                    "点击希尔伯特旅馆卡片后页面未切换，已停止（未继续重复点击）。",
                )
            return action

        if label == "进入希尔伯特旅馆" and self._training_enter_at is not None:
            elapsed = now - self._training_enter_at
            if elapsed < TRAINING_ENTER_RETRY_SECONDS:
                self._known_wait = True
                return None
            if self._training_enter_presses >= MAX_TRAINING_ENTER_PRESSES:
                return HotelAction(
                    "stop",
                    "进入希尔伯特旅馆后页面未切换，已停止（未继续重复按键）。",
                )
            return action

        if action is None:
            if self._training_panel_at is not None and self._training_tab_at is None:
                if now - self._training_panel_at < TRAINING_PANEL_TIMEOUT_SECONDS:
                    self._known_wait = True
                    return None
                return HotelAction(
                    "stop",
                    "打开待办事项后未识别到待办事项页面，已停止（未发送猜测输入）。",
                )
            if self._training_tab_at is not None and self._training_card_at is None:
                if now - self._training_tab_at < TRAINING_TAB_TIMEOUT_SECONDS:
                    self._known_wait = True
                    return None
                return HotelAction(
                    "stop",
                    "切换到希尔伯特旅馆页签后未识别到旅馆页面，已停止（未发送猜测输入）。",
                )
            if self._training_enter_at is not None:
                if now - self._training_enter_at < TRAINING_ENTER_TIMEOUT_SECONDS:
                    self._known_wait = True
                    return None
                return HotelAction(
                    "stop",
                    "进入希尔伯特旅馆后未识别到旅馆大厅，已停止（未发送猜测输入）。",
                )
        return action

    def _bonus_failure_message(self) -> str:
        if self._paid_reward_fallback_note is not None:
            return (
                f"住宿激励：{self._paid_reward_fallback_note}，已改为放弃，"
                "但点击放弃后仍未关闭，已停止（未消耗精力）。"
            )
        if self.reward == "decline":
            return "住宿激励：点击放弃后仍未关闭，已停止（未消耗精力）。"
        choice = self._reward_choice_used
        if choice not in ("single", "double") and self.reward in ("single", "double"):
            choice = self.reward
        if choice == "single":
            return "住宿激励：点击单倍领取后仍未关闭，已停止（请确认精力充足）。"
        if choice == "double":
            return "住宿激励：点击双倍领取后仍未关闭，已停止（请确认精力充足）。"
        return "住宿激励：点击领取后仍未关闭，已停止（请确认精力与奖励）。"

    def _fallback_decline(self, view: FrameView, note: str):
        """Stop paid selection when needed and click the free Decline button."""
        self._paid_reward_fallback_note = note
        decline = vision.lodging_bonus_action(view, "decline")
        if decline is None:
            return HotelAction(
                "stop",
                f"住宿激励：{note}，已改为放弃，但未识别到放弃按钮；"
                "未点击、未消耗精力，已停止。",
            )
        self._log(
            f"住宿激励：{note}，改为放弃并继续寻路离店（不消耗精力）。"
        )
        return decline

    def _paid_bonus_action(
        self, view: FrameView, now: float,
    ) -> HotelAction | None:
        """Confirm budget and stamina, or fall back to abandoning the reward."""
        maximum = vision.LODGING_STAMINA_MAX
        fallback_label = (
            "双倍领取" if self.reward == "double"
            else "单倍领取" if self.reward == "single"
            else "住宿激励"
        )
        need_text = (
            "60 或 120" if self.reward == "prefer_double"
            else str(PAID_REWARD_COSTS[self.reward])
        )
        if self._bonus_clicks > 0:
            # Paid claims send at most one click.  After it is sent, wait for
            # the modal to close; if it stays open stop and never re-click.
            if (
                self._bonus_clicked_at is not None
                and now - self._bonus_clicked_at < PAID_REWARD_VERIFY_SECONDS
            ):
                self._known_wait = True
                return None
            choice = self._reward_choice_used
            if choice not in ("single", "double"):
                choice = self.reward if self.reward in ("single", "double") else None
            label = (
                "单倍领取" if choice == "single"
                else "双倍领取" if choice == "double"
                else "住宿激励"
            )
            return HotelAction(
                "stop",
                f"住宿激励：已发送一次{label}点击但弹窗仍未关闭，结果未知；"
                f"已停止且不会重复点击{label}（请手动核对精力与奖励，"
                "不会改选其他选项或重新挑战）。",
            )
        precheck = self._budget.choose(None)
        if precheck.choice == "decline" and precheck.note:
            return self._fallback_decline(view, precheck.note)
        if self._paid_quote_started_at is None:
            self._paid_quote_started_at = now
            self._paid_quote_value = None
            self._paid_quote_polls = 0
        elapsed = now - self._paid_quote_started_at
        balance = vision.lodging_stamina(view)
        if balance is None:
            self._paid_quote_value = None
            self._paid_quote_polls = 0
            if elapsed >= PAID_REWARD_QUOTE_TIMEOUT_SECONDS:
                return HotelAction(
                    "stop",
                    f"住宿激励：无法确认当前精力余额（需要 {need_text} 精力，"
                    f"上限 {maximum}），未领取、未点击{fallback_label}，"
                    "已停止（不消耗精力，请手动核对）。",
                )
            self._known_wait = True
            return None
        if balance == self._paid_quote_value:
            self._paid_quote_polls += 1
        else:
            self._paid_quote_value = balance
            self._paid_quote_polls = 1
        if self._paid_quote_polls >= PAID_REWARD_BALANCE_POLLS:
            decision = self._budget.choose(balance)
            if decision.choice == "decline":
                note = decision.note or (
                    f"本轮剩余精力预算或当前精力不足（当前 {balance}/{maximum}）"
                )
                return self._fallback_decline(view, note)
            chosen = vision.lodging_bonus_action(view, decision.choice)
            if chosen is None:
                label = "单倍领取" if decision.choice == "single" else "双倍领取"
                return HotelAction(
                    "stop",
                    f"住宿激励：未能识别到所选{label}按钮，未点击、未领取，"
                    "已停止（不会改选其它档位）。",
                )
            return chosen
        if elapsed >= PAID_REWARD_QUOTE_TIMEOUT_SECONDS:
            return HotelAction(
                "stop",
                f"住宿激励：精力余额读数未能连续两次确认"
                f"（最近读到 {balance}/{maximum}，需要 {need_text}），"
                f"未领取、未点击{fallback_label}，已停止（不消耗精力，请手动核对）。",
            )
        self._known_wait = True
        return None

    def run(self) -> HotelResult:
        self._log("开始识别旅馆流程")
        startup_error = self._startup_ledger_error()
        if startup_error is not None:
            return self._stop(startup_error)
        while True:
            self.guard()
            frame = self.session.screen()
            view = self.reader(frame)
            if getattr(self, "_debug_grab", False):
                self._debug_grab = False
                self.session.save(frame, "after_turn")
            if (
                (self._exit_clicked_at is not None or self._early_exit_clicked)
                and not self._retry_pending
                and not self._recovery_active
                and vision.returned_home(view)
            ):
                self._home_frames += 1
                if self._home_frames >= HOME_CONFIRM_FRAMES:
                    message = (
                        self._early_completion_message()
                        if self._early_exit_clicked
                        else self._completion_message()
                    )
                    if self._lobby.weekly_enabled or self._lobby.perks_enabled:
                        self._begin_lobby_cleanup(message)
                        continue
                    return self._finish_result(message)
            else:
                self._home_frames = 0
            stop = special_stop(view)
            if stop:
                return self._stop(stop, frame)
            action = self._next_action(view, frame)
            if self._retry_elapsed() >= MAX_START_RETRY_SECONDS:
                return self._stop(
                    "未确认简化战斗界面，重新寻路超过重试时间上限，已停止并保留当前画面。", frame,
                )
            if action is None:
                if self._known_wait:
                    self._unstable = 0
                    self._unknown = 0
                    self.session.sleep(ACTION_POLL_SECONDS)
                    continue
                self._unstable = 0
                self._unknown += 1
                if self._unknown >= UNKNOWN_FRAME_LIMIT:
                    return self._stop("未识别到可执行的旅馆操作，已停止（未发送猜测输入）。", frame)
                self.session.sleep(ACTION_POLL_SECONDS)
                continue
            self._unknown = 0
            if action.kind == "stop":
                return self._stop(action.label, frame)
            if action.kind == "quota_done":
                return self._finish_result(
                    self._quota_complete_message(), next_run_allowed=False,
                )
            if action.kind == "cleanup_done":
                base = self._base_completion_message.rstrip("。")
                summary = (action.label or "").strip().rstrip("。")
                message = f"{base}；{summary}。" if summary else f"{base}。"
                return self._finish_result(message)
            if action.kind in (
                "walk", "walk_final", "walk_final_side", "walk_bonus",
                "walk_hourglass", "walk_back", "walk_bypass",
            ):
                if not _same_action(self._pending, action):
                    self._pending = action
                    self._unstable += 1
                    if self._unstable >= UNSTABLE_FRAME_LIMIT:
                        return self._stop("连续多帧未确认同一旅馆操作，已停止（未发送猜测输入）。", frame)
                    self.session.sleep(ACTION_POLL_SECONDS)
                    continue
                self._unstable = 0
                if action.kind == "walk_bypass":
                    self._supply_bypass_walks += 1
                result = self._perform_walk(
                    final=action.kind in ("walk_final", "walk_final_side"),
                    bonus=action.kind == "walk_bonus",
                    hourglass=action.kind == "walk_hourglass",
                    back=action.kind == "walk_back",
                    back_key=action.key,
                    bypass=action.kind == "walk_bypass",
                    strafe=(
                        action.key if action.kind == "walk_final_side" else None
                    ),
                )
                if result is not None:
                    return result
                continue
            if action.kind != "turn":
                if not _same_action(self._pending, action):
                    self._pending = action
                    self._unstable += 1
                    if self._unstable >= UNSTABLE_FRAME_LIMIT:
                        return self._stop("连续多帧未确认同一旅馆操作，已停止（未发送猜测输入）。", frame)
                    self.session.sleep(ACTION_POLL_SECONDS)
                    continue
                self._unstable = 0
                if self._retry_awaiting_press:
                    if action.kind == "battle":
                        self._pending = None
                    else:
                        self.session.sleep(ACTION_POLL_SECONDS)
                        continue
            # A registration click is the commitment boundary.  Record its
            # target before the click so a duplicate frame cannot click again.
            if action.label.startswith("登记入住"):
                self.expected_tier = action.tier
                self._tier_missing_since = None
                self._tier_verified = True
                self.register_sent = True
                self._new_run_registered = True
            elif action.label.startswith("选择难度"):
                self.expected_tier = action.tier
                self._tier_missing_since = None
                self._tier_verified = False
            elif action.label == "返回旅馆大厅":
                self._level_back_at = self.clock()
            if action.kind != "turn" and self.actions >= MAX_ACTIONS:
                return self._stop("旅馆操作次数达到上限，已停止。", frame)
            result = self._execute(action)
            if result is not None:
                return result
