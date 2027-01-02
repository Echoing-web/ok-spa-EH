"""Shared tuning constants and result dataclasses for the Hilbert Hotel driver."""
from __future__ import annotations

from dataclasses import dataclass
import sys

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



def cfg(name: str):
    """Read a HotelEngine tuning constant, honoring overrides on src.hotel.engine."""
    eng = sys.modules.get("src.hotel.engine")
    if eng is not None and hasattr(eng, name):
        return getattr(eng, name)
    return globals()[name]


def engine_attr(name: str, default):
    """Read a patchable helper from src.hotel.engine if loaded, else default."""
    eng = sys.modules.get("src.hotel.engine")
    if eng is not None and hasattr(eng, name):
        return getattr(eng, name)
    return default
