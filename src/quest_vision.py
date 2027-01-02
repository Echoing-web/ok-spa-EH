"""Text and visual helpers shared by the follow-quest and prologue assists.

The tracked-objective OCR layout follows the reference implementations for the
1280x720 game canvas, while the interaction-prompt and tutorial helpers are
conservative fallbacks because this project has no calibrated screenshots for
those overlays yet.  Nothing in this module sends input.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np

QUEST_WIDTH = 1280
QUEST_HEIGHT = 720
QUEST_SIZE = (QUEST_WIDTH, QUEST_HEIGHT)

# (left, top, right, bottom, resize_scale, ocr_threshold) on the 1280x720 canvas.
OBJECTIVE_TITLE_REGION = (54, 151, 472, 247, 2.0, 0.69)
OBJECTIVE_DISTANCE_REGION = (57, 206, 139, 229, 4.0, 0.67)
OBJECTIVE_NAME_FALLBACK_REGION = (55, 182, 465, 211, 3.0, 0.72)
PROMPT_OCR_REGION = (330, 80, 1050, 540, 1.0, 0.80)
TUTORIAL_OCR_REGION = (40, 20, 1240, 710, 0.55, 0.82)

_MARKER_REGION = (145, 62, 1140, 590)  # left, top, right, bottom
_MARKER_CENTER_X = 640
_MARKER_SUPPRESS_RADIUS = 18
_MARKER_COLOR_MIN_AREA = 24
_MARKER_COLOR_MAX_AREA = 1600


@dataclass(frozen=True)
class ScreenText:
    """One OCR word, with x/y at its center in 1280x720 canvas pixels."""

    text: str
    x: int
    y: int
    width: int = 0
    height: int = 0
    confidence: float = 1.0


@dataclass(frozen=True)
class Objective:
    title: str
    text: str
    distance: Optional[int]

    @property
    def name(self) -> str:
        return " · ".join(part for part in (self.title, self.text) if part)


@dataclass(frozen=True)
class Marker:
    x: int
    y: int
    confidence: float
    source: str = "color_fallback"


@dataclass(frozen=True)
class PromptHint:
    kind: str = ""  # "", "interact", "grapple", "unknown", "blocked"
    label: str = ""
    keycap: Optional[ScreenText] = None
    reason: str = ""


@dataclass(frozen=True)
class TutorialAction:
    kind: str  # "next", "finish", "waiting", "blocked"
    label: str = ""
    x: int = 0
    y: int = 0
    signature: str = ""
    reason: str = ""


class QuestOCRError(RuntimeError):
    """One OCR reading failed and cannot be trusted as an empty result."""


def normalize_quest_frame(frame: np.ndarray) -> np.ndarray:
    """Return a 3-channel BGR array resized to the 1280x720 quest canvas."""
    if not isinstance(frame, np.ndarray) or frame.size == 0 or frame.ndim not in (2, 3):
        raise ValueError("quest frame must be a non-empty 2D/3D image array")
    image = frame
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    elif image.shape[2] == 4:
        image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    elif image.shape[2] == 1:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    elif image.shape[2] != 3:
        raise ValueError(f"unsupported quest frame channel count: {image.shape[2]}")
    if image.shape[1] != QUEST_WIDTH or image.shape[0] != QUEST_HEIGHT:
        image = cv2.resize(image, QUEST_SIZE, interpolation=cv2.INTER_AREA)
    return image


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).strip()


def compact_text(text: str) -> str:
    return "".join(normalize_text(text).split()).casefold()


def _item_text(item) -> str:
    return str(getattr(item, "name", None) or getattr(item, "text", "") or "")


def read_ocr_region(
    ocr_callable,
    normalized_bgr: np.ndarray,
    region: Tuple[int, int, int, int, float, float],
    *,
    keep_uncertain: bool = False,
) -> List[ScreenText]:
    """Crop one calibrated canvas region, OCR it and return canvas coordinates."""
    left, top, right, bottom, scale, threshold = region
    crop = normalized_bgr[top:bottom, left:right]
    if crop.size == 0:
        return []
    if scale != 1.0:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    crop = np.ascontiguousarray(crop)
    try:
        boxes = ocr_callable(frame=crop, threshold=threshold) or []
    except Exception as error:
        raise QuestOCRError(
            f"quest OCR failed in region {region}: {type(error).__name__}: {error}"
        ) from error
    words: List[ScreenText] = []
    for item in boxes:
        confidence = float(getattr(item, "confidence", 1.0))
        if not keep_uncertain and confidence < threshold:
            continue
        raw_text = _item_text(item)
        if not normalize_text(raw_text):
            continue
        box_x = float(getattr(item, "x", 0.0))
        box_y = float(getattr(item, "y", 0.0))
        box_width = float(getattr(item, "width", 0.0))
        box_height = float(getattr(item, "height", 0.0))
        center_x = left + (box_x + box_width / 2.0) / scale
        center_y = top + (box_y + box_height / 2.0) / scale
        words.append(ScreenText(
            text=raw_text,
            x=int(round(center_x)),
            y=int(round(center_y)),
            width=max(0, int(round(box_width / scale))),
            height=max(0, int(round(box_height / scale))),
            confidence=confidence,
        ))
    return words


def group_rows(words: Sequence[ScreenText], tolerance: int = 10) -> List[List[ScreenText]]:
    ordered = sorted((word for word in words or () if normalize_text(word.text)), key=lambda w: (w.y, w.x))
    rows: List[List[ScreenText]] = []
    for word in ordered:
        if rows and abs(word.y - rows[-1][0].y) <= tolerance:
            rows[-1].append(word)
        else:
            rows.append([word])
    for row in rows:
        row.sort(key=lambda word: word.x)
    return rows


def join_row(row: Sequence[ScreenText]) -> str:
    parts: List[str] = []
    for word in sorted(row, key=lambda item: item.x):
        text = normalize_text(word.text)
        if not text:
            continue
        if parts:
            previous = parts[-1][-1]
            first = text[0]
            if previous.isascii() and previous.isalnum() and first.isascii() and first.isalnum():
                parts.append(" ")
        parts.append(text)
    return "".join(parts).strip()


def _row_near(words: Sequence[ScreenText], target_y: int, margin: int) -> str:
    row = [word for word in words or () if abs(word.y - target_y) < margin]
    return join_row(row).strip("·| ")


def parse_distance(text: str) -> Optional[int]:
    value = compact_text(text)
    if not value:
        return None
    if value in {"已到达", "已抵达", "到达", "arrived", "reached"}:
        return 0
    match = re.fullmatch(r"([0-9]{1,4})(?:m|米)", value)
    if match:
        return int(match[1])
    return None


def extract_progress(text: str) -> Tuple[Tuple[int, int], ...]:
    return tuple(
        (int(current), int(total))
        for current, total in re.findall(r"(\d{1,3})\s*/\s*(\d{1,3})", normalize_text(text))
    )


def objective_complete(text: str) -> bool:
    norm = normalize_text(text)
    if any(total > 0 and current >= total for current, total in extract_progress(norm)):
        return True
    if re.search(r"未完成|尚未完成|未达成", norm):
        return False
    if re.search(r"已完成|已达成|任务完成", norm):
        return True
    lowered = norm.casefold()
    if re.search(r"not\s+(?:completed?|finished|done)", lowered):
        return False
    return bool(re.search(r"(?<![a-z])(?:completed?|finished|done)(?![a-z])", lowered))


def _safe_text(text: str) -> str:
    return normalize_text(text).casefold()


_ACCOUNT_RE = re.compile(
    r"账号|帐号|账户|登录|登入|注销|注册|验证码|实名|切换角色|选择角色|绑定|"
    r"选择服务器|创建角色|输入名字|输入姓名|命名|进入游戏|"
    r"(?<![a-z])(?:account|login|sign\s*in|sign\s*up|reroll|register|password|verification|"
    r"username|guest\s*mode|switch\s*user|server\s*(?:select|list)|"
    r"create\s*(?:a|your)?\s*character|character\s*name|enter\s*(?:a|your)?\s*name|"
    r"verification\s*code|captcha)(?![a-z])",
    re.IGNORECASE,
)
_AGREEMENT_RE = re.compile(
    r"用户协议|服务协议|隐私政策|同意并|接受条款|授权|实名认证|防沉迷|"
    r"(?<![a-z])(?:user\s*agreement|terms\s*of\s*(?:service|use)|privacy\s*policy|"
    r"consent\s*required|accept\s*terms)(?![a-z])",
    re.IGNORECASE,
)
_PAYMENT_RE = re.compile(
    r"支付|购买|付费|消费|花费|消耗|扣费|扣除|充值|续费|订阅|订购|兑换|商店|商城|出售|售卖|"
    r"使用道具|使用金币|使用钻石|使用体力|"
    r"(?<![a-z])(?:purchase|buy|pay|payment|checkout|billing|subscribe|subscription|renew|"
    r"refill|recharge|top\s*up|spend|consume|consumption|deduct|charge|sell|shop|store|"
    r"exchange|redeem|unlock|premium)(?![a-z])|"
    r"use\s*(?:an?|the|your)?\s*(?:item|stamina|energy|ticket|currency|crystal|coin|gem|[0-9])|"
    r"[¥￥$€£]",
    re.IGNORECASE,
)
_GACHA_RE = re.compile(
    r"抽卡|抽取|单抽|十连|招募|寻访|祈愿|卡池|保底|概率公示|抽奖|"
    r"(?<![a-z])(?:gacha|summon|recruit|draw|pull|wish)(?![a-z])|"
    r"[0-9一十]\s*抽",
    re.IGNORECASE,
)
_DELETE_RE = re.compile(
    r"放弃|删除|重置|退出|离开|分解|提交|交付|交出|上交|拒绝|不可撤销|不可逆|无法撤销|"
    r"(?<![a-z])(?:abandon|discard|delete|reset|quit|exit|leave|submit|deliver|"
    r"hand\s*(?:in|over)|turn\s*in|decline|irreversible|cannot\s*be\s*undone|"
    r"give\s*up)(?![a-z])|"
    r"delete\s*(?:account|character)|reset\s*account",
    re.IGNORECASE,
)
_BRANCH_RE = re.compile(
    r"请选择|选择一个|选择对话|选择回答|选择选项|对话选项|分支|是否接受|不可更改|"
    r"(?<![a-z])(?:choose|choice|select|reply|branch|option|accept|agree)(?![a-z])",
    re.IGNORECASE,
)
_MANUAL_CONFIRM_RE = re.compile(
    r"确定|确认|接受委托|挑战|重试|传送|回到现实|开始战斗|"
    r"(?<![a-z])(?:confirm|accept\s*quest|challenge|retry|teleport)(?![a-z])",
    re.IGNORECASE,
)


def page_block_reason(text: str, *, include_branch: bool = False) -> str:
    """Return a safety category for UI text that must never be auto-confirmed."""
    value = _safe_text(text)
    if not value:
        return ""
    if _AGREEMENT_RE.search(value):
        return "agreement_or_consent"
    if _ACCOUNT_RE.search(value):
        return "account_or_login"
    if _PAYMENT_RE.search(value):
        return "payment_or_consumption"
    if _GACHA_RE.search(value):
        return "gacha_or_draw"
    if _DELETE_RE.search(value):
        return "destructive_or_irreversible"
    if include_branch and _BRANCH_RE.search(value):
        return "branch_or_choice"
    return ""


def objective_risk_reason(text: str) -> str:
    """Return why an objective text is unsafe or manual-only, or ``""``."""
    value = _safe_text(text)
    if not value:
        return ""
    reason = page_block_reason(value, include_branch=True)
    if reason:
        return reason
    if _MANUAL_CONFIRM_RE.search(value):
        return "manual_confirmation_or_action"
    return ""


_TALK_RE = re.compile(
    r"询问|交谈|对话|问问|打听|沟通|谈谈|搭话|聊聊|交涉|问候|找.{1,10}谈|找.{1,10}送上鼓励|"
    r"talk\s*to|speak\s*(?:to|with)|ask|chat\s*with|converse|greet|speak",
    re.IGNORECASE,
)
_WALK_RE = re.compile(
    r"前往|追上|到达|寻找|找到|走到|靠近|前去|返回|赶往|调查|查看|检查|跟随|追踪|搜寻|搜集|"
    r"收集|接近|追赶|赶到|探查|追逐|抵达|会合|汇合|取回|前进|去往|前来|赶去|听说|清除|"
    r"清理|开启|打开|翻找|拾取|探索|点亮|激活|触碰|阅读|"
    r"go\s*to|head\s*to|travel\s*to|reach|follow|approach|find|look\s*for|meet|"
    r"catch\s*up\s*with|investigate|examine|inspect|check|search|collect|gather|"
    r"pick\s*up|open|read|activate|touch|explore|return\s*to|walk\s*to|proceed|move\s*to",
    re.IGNORECASE,
)
_COMBAT_OBJECTIVE_RE = re.compile(
    r"击败|消灭|打败|击退|击倒|战斗|"
    r"(?<![a-z])(?:defeat|eliminate|attack|battle|fight)(?![a-z])",
    re.IGNORECASE,
)


def classify_objective(objective: Objective) -> Tuple[str, str]:
    """Return ``(kind, reason)`` for one parsed tracked objective."""
    combined = f"{objective.title} {objective.text}"
    risk = objective_risk_reason(combined)
    if risk:
        return "risk", risk
    if objective_complete(combined):
        return "complete", "objective_complete"
    if _COMBAT_OBJECTIVE_RE.search(normalize_text(objective.text)):
        return "combat", "manual_combat_objective"
    if _TALK_RE.search(normalize_text(objective.text)):
        return "talk", ""
    if _WALK_RE.search(normalize_text(objective.text)):
        return "walk", ""
    return "unknown", "unsupported_objective"


def is_talk_objective(objective: Objective) -> bool:
    return bool(_TALK_RE.search(normalize_text(objective.text)))


def is_walk_objective(objective: Objective) -> bool:
    return bool(_WALK_RE.search(normalize_text(objective.text)))


def parse_objective(
    title_words: Sequence[ScreenText],
    distance_words: Sequence[ScreenText] = (),
    fallback_words: Sequence[ScreenText] = (),
    *,
    strict: bool = False,
) -> Objective:
    """Parse OCR fragments already converted to 1280x720 canvas coordinates."""
    title = _row_near(title_words, 170, 10)
    text = _row_near(title_words, 198, 9)
    if len(compact_text(text)) < 3 and fallback_words:
        text = " ".join(
            join_row(row) for row in group_rows(fallback_words, tolerance=9)
        ).strip("·| ")
    distances: List[int] = []
    for word in distance_words:
        value = parse_distance(word.text)
        if value is not None:
            distances.append(value)
    for word in title_words:
        if word.x < 110 and abs(word.y - 216) < 6:
            value = parse_distance(word.text)
            if value is not None:
                distances.append(value)
    if strict and len(set(distances)) > 1:
        distance = None
    else:
        distance = next((value for value in distances if value is not None), None)
    return Objective(title=title, text=text, distance=distance)


def read_objective(
    ocr_callable,
    normalized_bgr: np.ndarray,
    *,
    strict: bool = False,
) -> Objective:
    """OCR the tracked objective title/text and distance on a 1280x720 frame."""
    title_words = read_ocr_region(ocr_callable, normalized_bgr, OBJECTIVE_TITLE_REGION)
    distance_words = read_ocr_region(ocr_callable, normalized_bgr, OBJECTIVE_DISTANCE_REGION)
    fallback_words = read_ocr_region(ocr_callable, normalized_bgr, OBJECTIVE_NAME_FALLBACK_REGION)
    return parse_objective(
        title_words, distance_words, fallback_words, strict=strict,
    )


def _is_keycap(text: str, key: str) -> bool:
    token = compact_text(text)
    key_token = compact_text(key)
    if not token or not key_token:
        return False
    return token in {
        key_token,
        f"[{key_token}]",
        f"【{key_token}】",
        f"{key_token}键",
    }


_GRAPPLE_PROMPT_RE = re.compile(
    r"钩索|钩锁|抓钩|钩爪|牵索|摆荡|"
    r"(?<![a-z])(?:grapple|hook|swing)(?![a-z])",
    re.IGNORECASE,
)
_INTERACT_PROMPT_RE = re.compile(
    r"对话|交谈|询问|搭话|交互|谈话|调查|查看|检查|探查|搜寻|开启|打开|翻找|拾取|收集|"
    r"搜集|激活|点亮|启动|阅读|触碰|"
    r"(?<![a-z])(?:talk|speak|ask|interact|investigate|inspect|examine|check|search|"
    r"open|pick\s*up|pickup|collect|gather|activate|light|read|touch)(?![a-z])",
    re.IGNORECASE,
)
_TUTORIAL_LABELS = frozenset({
    "下一页", "下一步", "继续", "开始", "完成", "我知道了", "知道了", "明白", "我明白了",
    "next", "nextpage", "continue", "start", "finish", "done", "gotit", "ok", "okay",
})
_TUTORIAL_FINISH_LABELS = frozenset({
    "完成", "我知道了", "知道了", "明白", "我明白了", "finish", "done", "gotit", "ok", "okay",
})
_TUTORIAL_CONTEXT_RE = re.compile(
    r"教程|教学|新手|引导|操作提示|训练提示|指引|"
    r"(?<![a-z])(?:tutorial|guide|lesson|how\s*to|tip)(?![a-z])",
    re.IGNORECASE,
)


def classify_interaction_prompt(
    words: Sequence[ScreenText],
    interact_key: str = "f",
) -> PromptHint:
    """Classify an OCR prompt keycap + label in the calibrated 1280x720 canvas."""
    usable = [word for word in words or () if normalize_text(word.text)]
    if not usable:
        return PromptHint(reason="empty")
    keycaps = [word for word in usable if _is_keycap(word.text, interact_key)]
    if not keycaps:
        return PromptHint(reason="no_keycap")
    if len(keycaps) != 1:
        return PromptHint(kind="unknown", reason="multiple_keycaps")
    keycap = keycaps[0]
    row = [
        word for word in usable
        if word is not keycap and abs(word.y - keycap.y) <= 45 and word.x >= keycap.x - 20
    ]
    if not row:
        row = [
            word for word in usable
            if word is not keycap and abs(word.y - keycap.y) <= 80
        ]
    label_words = sorted(row, key=lambda word: word.x)
    label = join_row(label_words).strip()
    context = join_row([word for word in usable if word is not keycap]).strip()
    if not label:
        return PromptHint(kind="", label="", keycap=keycap, reason="no_label")
    risk = objective_risk_reason(label) or objective_risk_reason(context)
    if risk:
        return PromptHint(kind="blocked", label=label, keycap=keycap, reason=risk)
    if _GRAPPLE_PROMPT_RE.search(label):
        return PromptHint(kind="grapple", label=label, keycap=keycap)
    if _INTERACT_PROMPT_RE.search(label):
        return PromptHint(kind="interact", label=label, keycap=keycap)
    return PromptHint(kind="unknown", label=label, keycap=keycap, reason="unrecognized_prompt")


_TALK_VERBS = frozenset({
    "对话", "交谈", "询问", "搭话", "交互", "谈话",
    "talk", "speak", "speakto", "speakwith", "ask", "chat", "chatwith",
})
_PROMPT_GROUPS = (
    {
        "调查", "查看", "检查", "探查", "搜寻",
        "investigate", "inspect", "examine", "check", "search",
    },
    {"开启", "打开", "翻找", "open"},
    {"拾取", "收集", "搜集", "pickup", "collect", "gather"},
    {"激活", "点亮", "启动", "activate", "light"},
    {"阅读", "read"},
)
_FORBIDDEN_PROMPT_NAMES = frozenset({
    "进入", "打开", "开启", "挑战", "使用", "清除", "交互", "翻找", "拾取",
    "搭乘", "骑乘", "离开", "完成", "选择", "兑换", "查看", "购买", "支付",
    "确认", "确定", "接受", "拒绝", "删除", "放弃", "提交", "交付",
})


def interaction_matches(
    objective: Objective,
    prompt_label: str,
    distance: Optional[int],
    max_distance: int = 4,
    *,
    require_name: bool = False,
) -> bool:
    """Whether an interact prompt belongs to the tracked objective."""
    prompt = compact_text(prompt_label)
    if not prompt or not isinstance(distance, (int, float)) or isinstance(distance, bool):
        return False
    if distance < 0 or distance > max_distance:
        return False
    combined = f"{objective.title} {objective.text}"
    if objective_risk_reason(combined) or objective_complete(combined):
        return False
    if objective_risk_reason(prompt_label):
        return False
    objective_compact = compact_text(objective.text)
    if not objective_compact:
        return False
    if prompt in _TALK_VERBS and _TALK_RE.search(normalize_text(objective.text)):
        return True
    if len(prompt) >= 2 and prompt in objective_compact:
        return True
    for group in _PROMPT_GROUPS:
        if prompt in group and any(token in objective_compact for token in group):
            return True
    if (
        not require_name
        and _TALK_RE.search(normalize_text(objective.text))
        and re.fullmatch(r"[\u4e00-\u9fff·]{2,10}", prompt)
        and prompt not in _FORBIDDEN_PROMPT_NAMES
    ):
        return True
    return False


def _marker_allowed(x: int, y: int) -> bool:
    return not ((x < 255 and (y < 233 or y > 485)) or y > 548)


def _find_marker_by_template(gray: np.ndarray, template: np.ndarray, threshold: float) -> Optional[Marker]:
    left, top, right, bottom = _MARKER_REGION
    roi = gray[top:bottom, left:right]
    if roi.size == 0 or template.size == 0:
        return None
    if (template.ndim != 2 or roi.shape[0] < template.shape[0]
            or roi.shape[1] < template.shape[1]):
        return None
    response = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    height, width = template.shape[:2]
    candidates: List[Marker] = []
    for _ in range(6):
        _, probability, _, location = cv2.minMaxLoc(response)
        if probability < threshold:
            break
        match_x, match_y = location
        response[
            max(0, match_y - _MARKER_SUPPRESS_RADIUS):match_y + _MARKER_SUPPRESS_RADIUS + 1,
            max(0, match_x - _MARKER_SUPPRESS_RADIUS):match_x + _MARKER_SUPPRESS_RADIUS + 1,
        ] = 0
        center_x = left + match_x + width // 2
        center_y = top + match_y + height // 2
        if not _marker_allowed(center_x, center_y):
            continue
        candidates.append(Marker(
            x=int(center_x), y=int(center_y), confidence=float(probability), source="template",
        ))
    if not candidates:
        return None
    return min(candidates, key=lambda marker: abs(marker.x - _MARKER_CENTER_X))


def _find_marker_by_color(image: np.ndarray) -> Optional[Marker]:
    left, top, right, bottom = _MARKER_REGION
    roi = image[top:bottom, left:right]
    if roi.size == 0:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([12, 90, 160]), np.array([42, 255, 255]))
    count, _, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    candidates: List[Marker] = []
    for label in range(1, count):
        x, y, width, height, area = (int(value) for value in stats[label])
        if area < _MARKER_COLOR_MIN_AREA or area > _MARKER_COLOR_MAX_AREA:
            continue
        if width < 3 or height < 3 or width > 80 or height > 80:
            continue
        aspect = width / float(height)
        if aspect < 0.4 or aspect > 2.5:
            continue
        fill = area / float(max(1, width * height))
        if fill < 0.22:
            continue
        center_x = int(round(float(centroids[label][0]) + left))
        center_y = int(round(float(centroids[label][1]) + top))
        if not _marker_allowed(center_x, center_y):
            continue
        confidence = round(min(0.99, 0.72 + 0.25 * fill), 3)
        candidates.append(Marker(
            x=center_x, y=center_y, confidence=confidence, source="color_fallback",
        ))
    if not candidates:
        return None
    return min(candidates, key=lambda marker: (abs(marker.x - _MARKER_CENTER_X), -marker.confidence))


def find_objective_marker(
    frame: np.ndarray,
    *,
    template: Optional[np.ndarray] = None,
    template_threshold: float = 0.72,
) -> Optional[Marker]:
    """Locate the tracked objective marker on a 1280x720 game frame.

    A supplied calibrated template is preferred.  Without one, the conservative
    warm-colour blob fallback is used; it is not calibrated against live game
    screenshots and is documented as experimental.
    """
    try:
        image = normalize_quest_frame(frame)
    except (ValueError, TypeError, cv2.error):
        return None
    if template is not None:
        if isinstance(template, (str, bytes)) or hasattr(template, "__fspath__"):
            from src.image_io import safe_imread

            template = safe_imread(template, cv2.IMREAD_GRAYSCALE)
        if isinstance(template, np.ndarray) and template.size:
            gray_template = template
            if gray_template.ndim == 3:
                gray_template = cv2.cvtColor(gray_template, cv2.COLOR_BGR2GRAY)
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            found = _find_marker_by_template(gray, gray_template, float(template_threshold))
            if found is not None:
                return found
    return _find_marker_by_color(image)


def classify_tutorial(words: Sequence[ScreenText]) -> Optional[TutorialAction]:
    """Recognize a page-tutorial Next/Finish button using OCR text context.

    Returns ``None`` when no tutorial context is visible.  The caller treats
    ``blocked`` and ``waiting`` as conservative stop/wait states.
    """
    usable = [word for word in words or () if normalize_text(word.text)]
    if not usable:
        return None
    all_text = " ".join(normalize_text(word.text) for word in usable)
    if not _TUTORIAL_CONTEXT_RE.search(all_text):
        return None
    block = page_block_reason(all_text, include_branch=False)
    if block:
        return TutorialAction(kind="blocked", label="", reason=block)
    candidates = []
    for row in group_rows(usable, tolerance=18):
        label = join_row(row).strip()
        raw_label = compact_text(label)
        cleaned_label = re.sub(r"[>〉→▶]+$", "", raw_label)
        if cleaned_label not in _TUTORIAL_LABELS:
            continue
        left = min(word.x - word.width / 2.0 for word in row)
        right = max(word.x + word.width / 2.0 for word in row)
        top = min(word.y - word.height / 2.0 for word in row)
        bottom = max(word.y + word.height / 2.0 for word in row)
        center_x = (left + right) / 2.0
        center_y = (top + bottom) / 2.0
        bottom_center = 0.20 * QUEST_WIDTH <= center_x <= 0.80 * QUEST_WIDTH and center_y >= 0.78 * QUEST_HEIGHT
        right_side = center_x >= 0.62 * QUEST_WIDTH and 0.20 * QUEST_HEIGHT <= center_y <= 0.90 * QUEST_HEIGHT
        if not (bottom_center or right_side):
            continue
        signature = f"{cleaned_label}:{int(center_x // 80)}:{int(center_y // 80)}"
        candidates.append((signature, cleaned_label, int(round(center_x)), int(round(center_y))))
    unique = {candidate[0]: candidate for candidate in candidates}
    if not unique:
        return TutorialAction(kind="waiting", reason="tutorial_without_button")
    if len(unique) > 1:
        return TutorialAction(kind="blocked", reason="multiple_tutorial_buttons")
    signature, label, x, y = next(iter(unique.values()))
    kind = "finish" if label in _TUTORIAL_FINISH_LABELS else "next"
    return TutorialAction(kind=kind, label=label, x=x, y=y, signature=signature)


__all__ = [
    "Marker", "Objective", "PromptHint", "QuestOCRError", "ScreenText",
    "TutorialAction", "OBJECTIVE_DISTANCE_REGION", "OBJECTIVE_NAME_FALLBACK_REGION",
    "OBJECTIVE_TITLE_REGION", "PROMPT_OCR_REGION", "QUEST_HEIGHT", "QUEST_SIZE",
    "QUEST_WIDTH", "TUTORIAL_OCR_REGION", "classify_interaction_prompt",
    "classify_objective", "classify_tutorial", "compact_text", "extract_progress",
    "find_objective_marker", "group_rows", "interaction_matches",
    "is_talk_objective", "is_walk_objective", "join_row", "normalize_quest_frame",
    "normalize_text", "objective_complete", "objective_risk_reason",
    "page_block_reason", "parse_distance", "parse_objective", "read_objective",
    "read_ocr_region",
]
