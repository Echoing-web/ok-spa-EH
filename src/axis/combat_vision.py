"""真实战斗视觉读取：目标图标、简化模式、E 技能 / Q 绝技亮暗与轮盘圆盘。

本地适配自上游 Xicheng（快照 ``cache/xicheng-ef105d9``，提交 ``ef105d9``）的
``src/daily_flow/modules/combat.py``（实测标定的像素读者 ``any_skill`` /
``any_ultimate`` 与经典布局模板阈值）、``src/daily_flow/modules/fight_icon.py``
（``visible`` / ``simple_mode``）和 ``src/daily_flow/modules/team_wheel.py``
（``charged``）。署名与许可见 ``assets/axis/README.md``（AGPL-3.0-or-later）。

所有坐标、阈值均直接沿用上游实测值，针对 1920×1080 基准画面（其他支持的 16:9
尺寸先由 :func:`src.axis.team_wheel.normalize_frame` 归一化到该尺寸），不捏造新阈值。
上游的两种 HUD 布局左右差 60 像素；本地真实截图是简化/紧凑布局，E 键锚点与上游经典
布局不同，因此这里不按 E 键位置推算整体偏移，任何读者读不出（既非亮也非暗）时返回
问题并让调用方停手，不猜测、不盲按。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from .team_wheel import TeamReading, charged, normalize_frame, read_normalized

logger = logging.getLogger(__name__)

# 素材与上游 assets/templates 同名，保持原始字节（见 assets/axis/README.md）。
ASSET_DIR = Path(__file__).resolve().parents[2] / 'assets' / 'axis'
FIGHT_ICON_FILE = 'sp_auto_fight_icon_1920x1080_38_258.png'
FIGHT_SIMPLE_FILE = 'sp_auto_fight_simple_1920x1080_1814_497.png'
E_LIT_FILE = 'sp_auto_combat_e_lit_1920x1080_1784_845.png'
Q_LIT_FILE = 'sp_auto_combat_q_lit_1920x1080_1665_935.png'
Q_KEY_FILE = 'sp_auto_combat_q_key_1920x1080_1649_969.png'
Q_ALT_FILE = 'sp_auto_combat_q_alt_1920x1080_1673_940.png'

# fight_icon.py（上游实测：4K/2K/1K 战斗中 0.73～1.00，其余约 2600 张最高 0.49）
FIGHT_BOX = (20, 235, 90, 308)
FIGHT_SCORE = .70
FIGHT_RED = 20
SIMPLE_SCORE = .60

# combat.py classic 模板读取的 1080p 搜索框与阈值（Player._read / right）。
E_LIT_BOX = (1775, 834, 1844, 909)
E_LIT_SCORE = .77
Q_LIT_BOX = (1656, 922, 1738, 1019)
Q_LIT_SCORE = .84
Q_KEY_BOX = (1639, 951, 1683, 1003)
Q_KEY_SCORE = .76
Q_ALT_BOX = (1656, 922, 1738, 1019)
Q_ALT_SCORE = .76

_ULT_Y, _ULT_X = np.ogrid[-45:46, -45:46]
_ULT_RADIUS = _ULT_X ** 2 + _ULT_Y ** 2
_ULT_RING = (_ULT_RADIUS > 35 ** 2) & (_ULT_RADIUS < 44 ** 2)

# combat.py any_ultimate / any_skill 的极坐标网格。
_FAR_Y, _FAR_X = np.ogrid[-68:69, -68:69]
_FAR = np.hypot(_FAR_X, _FAR_Y)
_SECTOR = ((np.arctan2(_FAR_Y, _FAR_X) + np.pi) * 8 / np.pi).astype(int) % 16
_EIGHTHS = [(_FAR[28:109, 28:109] < 27) & (_SECTOR[28:109, 28:109] // 2 == k)
            for k in range(8)]


class _AssetsUnavailable(Exception):
    pass


def _imread(path, flag):
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, flag)
    except (OSError, ValueError, cv2.error):
        return None


@lru_cache(maxsize=4)
def _load_assets(directory):
    base = Path(directory)
    specs = {
        'fight_icon': (FIGHT_ICON_FILE, cv2.IMREAD_COLOR, (29, 29, 3)),
        'fight_simple': (FIGHT_SIMPLE_FILE, cv2.IMREAD_GRAYSCALE, (25, 100)),
        'e_lit': (E_LIT_FILE, cv2.IMREAD_COLOR, (50, 50, 3)),
        'q_lit': (Q_LIT_FILE, cv2.IMREAD_COLOR, (60, 60, 3)),
        'q_key': (Q_KEY_FILE, cv2.IMREAD_COLOR, (20, 19, 3)),
        'q_alt': (Q_ALT_FILE, cv2.IMREAD_COLOR, (51, 50, 3)),
    }
    loaded = {}
    for key, (filename, flag, shape) in specs.items():
        image = _imread(base / filename, flag)
        if image is None or image.shape != shape:
            raise _AssetsUnavailable(filename)
        loaded[key] = image
    return loaded


def _patch(frame, x, y, r):
    """以 (x, y) 为中心、边长 2r+1 的小块；超出画面的部分用边缘像素补齐。"""
    rows, cols = np.clip(np.arange(y - r, y + r + 1), 0, 1079), np.clip(np.arange(x - r, x + r + 1), 0, 1919)
    return frame[np.ix_(rows, cols)][:, :, :3].astype(np.float32)


def any_ultimate(frame, dx=0, dy=0):
    """任何角色的 Q 是否可放：圆盘填满颜色、图案亮白，外面有一整圈更亮的彩色光环。

    返回 ``(可放, 确认不可放)``。上游实测六个以上角色 529 张：可放时光环比外侧亮
    22 以上，不可放最多 7；4K、2K、1K 相同。适配自 Xicheng ef105d9 combat.py。
    """
    icon = _patch(frame, 1694 + dx, 975 + dy, 68)
    high, low = icon.max(2), icon.min(2)
    color = high - low

    def ring(image, a, b):
        part = (_FAR >= a) & (_FAR < b)
        return np.bincount(_SECTOR[part], image[part], 16) / np.bincount(_SECTOR[part], minlength=16)

    glow = float(np.percentile(ring(high, 43, 50) - ring(high, 61, 67), 20))
    vivid = float(np.percentile(ring(color, 43, 50), 20))
    white = np.count_nonzero(low[_FAR < 30] > 180)
    return bool(glow >= 15 and vivid >= 40 and white >= 260), bool(glow < 10 and vivid < 60)


def any_skill(frame, dx=0, dy=0):
    """任何角色的 E 是否可放：图标亮白，圆盘边缘仍是暗的。

    返回 ``(可放, 确认不可放)``。上游实测：可取最亮 150 点均值 180 以上为可放；
    与旁边常亮 E 键帽比较，八块中最暗一块达到 1.29 倍以上、且比边缘亮 58 以上；
    灰图标最接近一张是 1.24 倍、亮 38。适配自 Xicheng ef105d9 combat.py。
    """
    low = _patch(frame, 1805 + dx, 882 + dy, 40).min(2)
    far, soft = _FAR[28:109, 28:109], cv2.blur(low, (3, 3))
    edge = float(np.percentile(low[(far > 30) & (far < 36)], 75))
    light = float(np.sort(soft[far < 27])[-150:].mean())
    key = np.sort(_patch(frame, 1768 + dx, 898 + dy, 8).min(2), axis=None)
    letter, cap = float(key[-40:].mean()), float(key[len(key) // 2])
    stroke = sorted(float(np.sort(soft[part])[-19:].mean()) for part in _EIGHTHS)[2]
    lit = light >= 180 or letter - cap >= 30 and stroke >= 1.15 * letter and stroke - edge >= 50
    return bool(lit and edge < 170), bool(not lit and light <= 175)


def _template_score(image, template, box):
    x, y, r, b = box
    area = image[y:b, x:r, :3]
    if area.ndim != 3 or area.shape[0] < template.shape[0] or area.shape[1] < template.shape[1]:
        return 0.0
    found = cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED)
    return float(np.where(np.isfinite(found), found, -1.0).max())


def _fight_icon_visible(image, icon):
    """目标行红底交叉剑是否还在（fight_icon.visible，坐标/阈值同上游）。"""
    x, y, r, b = FIGHT_BOX
    area = image[y:b, x:r, :3]
    _, score, _, at = cv2.minMaxLoc(cv2.matchTemplate(area, icon, cv2.TM_CCOEFF_NORMED))
    if score < FIGHT_SCORE:
        _, score, _, at = cv2.minMaxLoc(
            cv2.matchTemplate(area.min(2), icon.min(2), cv2.TM_CCOEFF_NORMED))
        part = area[at[1]:at[1] + icon.shape[0], at[0]:at[0] + icon.shape[1]]
        if part.size == 0:
            return False
        blue, green, red = part.mean((0, 1))
        if red - max(blue, green) < FIGHT_RED:
            return False
    return bool(score >= FIGHT_SCORE)


def _simple_mode(image, mark):
    """右侧「简化模式」字样（fight_icon.simple_mode，坐标/阈值同上游）。"""
    strokes = cv2.morphologyEx(
        image[483:541, 1730:1920, :3].min(2), cv2.MORPH_TOPHAT, np.ones((9, 9), np.uint8))
    found = cv2.matchTemplate(strokes, mark, cv2.TM_CCOEFF_NORMED)
    return bool(np.isfinite(found).any() and float(np.where(np.isfinite(found), found, -1.0).max()) >= SIMPLE_SCORE)


@dataclass(frozen=True)
class SkillObservation:
    """Only the E skill and Q ultimate lit/dark states from one frame.

    Unlike :class:`CombatObservation` this does not require the team wheel or
    training HUD, so the generic Auto Battle trigger can reuse the calibrated
    icon readers without changing its own HUD gating.
    """

    skill_lit: bool = False
    skill_dark: bool = False
    ultimate_lit: bool = False
    ultimate_dark: bool = False
    problem: str = ""
    warning: str = ""

    @property
    def skill_known(self):
        return bool(self.skill_lit or self.skill_dark)

    @property
    def ultimate_known(self):
        return bool(self.ultimate_lit or self.ultimate_dark)


@dataclass(frozen=True)
class CombatObservation:
    """One normalized frame's complete combat reading.

    ``problem`` is non-empty when the frame/wheel/materials cannot be read and
    the run must stop.  An individual E or Q state may still be unknown: then
    ``skill_known`` / ``ultimate_known`` is false, ``warning`` explains it, and
    the step engine treats that skill as not-lit (it never presses E/Q without
    confirmed lit state, only waits/attacks as upstream does).
    """

    team: TeamReading = field(default_factory=TeamReading)
    active: int | None = None
    skill_lit: bool = False
    skill_dark: bool = False
    ultimate_lit: bool = False
    ultimate_dark: bool = False
    charged: bool = False
    simple: bool = False
    fight_icon: bool = False
    problem: str = ''
    warning: str = ''
    readable: bool = False  # True once skill/ultimate/gauge reading completed

    @property
    def skill_known(self):
        return bool(self.skill_lit or self.skill_dark)

    @property
    def ultimate_known(self):
        return bool(self.ultimate_lit or self.ultimate_dark)


def _skill_state(image, assets):
    """E skill: calibrated pixel reader plus classic-layout template confirmation."""
    lit, dark = any_skill(image, 0, 0)
    if _template_score(image, assets['e_lit'], E_LIT_BOX) >= E_LIT_SCORE:
        lit, dark = True, False
    return bool(lit), bool(dark)


def _ultimate_state(image, assets):
    """Q ultimate: alternate art forces "not ready" (upstream semantics)."""
    alternate = _template_score(image, assets['q_alt'], Q_ALT_BOX) >= Q_ALT_SCORE
    if alternate:
        return False, True
    lit, dark = any_ultimate(image, 0, 0)
    if (_template_score(image, assets['q_lit'], Q_LIT_BOX) >= Q_LIT_SCORE
            and _template_score(image, assets['q_key'], Q_KEY_BOX) >= Q_KEY_SCORE):
        lit, dark = True, False
    return bool(lit), bool(dark)


def read_skill_state(frame):
    """Read only the calibrated E/Q icon states for one 16:9 frame.

    Never raises.  An unrecognisable frame, missing assets or an icon whose
    state is neither clearly lit nor clearly dark is reported as unknown and
    must never authorise a key press.
    """
    try:
        image = normalize_frame(frame)
    except Exception as error:
        message = str(error) or '看不清战斗画面（尺寸或比例不支持），先别自动打轴'
        return SkillObservation(problem=message)
    try:
        assets = _load_assets(str(ASSET_DIR))
    except _AssetsUnavailable as error:
        return SkillObservation(
            problem=f'缺少战斗视觉素材（{error}），确认不了技能和绝技亮暗，已停止自动打轴')
    except Exception:
        logger.warning('axis combat vision assets could not be loaded', exc_info=True)
        return SkillObservation(
            problem='缺少战斗视觉素材，确认不了技能和绝技亮暗，已停止自动打轴')
    try:
        skill_lit, skill_dark = _skill_state(image, assets)
        ultimate_lit, ultimate_dark = _ultimate_state(image, assets)
    except Exception:
        logger.warning('axis combat vision recognition failed', exc_info=True)
        return SkillObservation(problem='读取战斗画面里的技能和绝技状态出错，已停止自动打轴')
    warnings = []
    if not (skill_lit or skill_dark):
        warnings.append('E 技能亮暗看不清，不会按 E')
    if not (ultimate_lit or ultimate_dark):
        warnings.append('Q 绝技亮暗看不清，不会按 Q')
    return SkillObservation(
        skill_lit=bool(skill_lit), skill_dark=bool(skill_dark),
        ultimate_lit=bool(ultimate_lit), ultimate_dark=bool(ultimate_dark),
        warning='；'.join(warnings),
    )


def read_state(frame):
    """Read one live battle frame; never raise, explain unreadable states.

    Validation/normalization follows :mod:`src.axis.team_wheel`: only 16:9 client
    areas from 1280x720 to 3840x2160 are accepted and resized to 1920x1080.
    """
    try:
        image = normalize_frame(frame)
    except Exception as error:
        message = str(error) or '看不清战斗画面（尺寸或比例不支持），先别自动打轴'
        return CombatObservation(team=TeamReading(problem=message), problem=message)

    team = read_normalized(image)
    team_problem = team.problem
    # Even when the wheel is hidden/unreadable the skill icons may be clear.
    # Keep reading them so a single-character axis does not depend on the wheel;
    # multi-character axes still stop on the team problem carried in ``problem``.

    try:
        assets = _load_assets(str(ASSET_DIR))
    except _AssetsUnavailable as error:
        message = f'缺少战斗视觉素材（{error}），确认不了技能和绝技亮暗，已停止自动打轴'
        return CombatObservation(team=team, active=team.active, problem=message)
    except Exception:
        logger.warning('axis combat vision assets could not be loaded', exc_info=True)
        message = '缺少战斗视觉素材，确认不了技能和绝技亮暗，已停止自动打轴'
        return CombatObservation(team=team, active=team.active, problem=message)

    try:
        skill_lit, skill_dark = _skill_state(image, assets)
        ultimate_lit, ultimate_dark = _ultimate_state(image, assets)
        gauge_full = charged(image)
        simple = _simple_mode(image, assets['fight_simple'])
        fighting = _fight_icon_visible(image, assets['fight_icon'])
    except Exception:
        logger.warning('axis combat vision recognition failed', exc_info=True)
        message = '读取战斗画面里的技能和绝技状态出错，已停止自动打轴'
        return CombatObservation(team=team, active=team.active, problem=message)

    warnings = []
    if not (skill_lit or skill_dark):
        warnings.append('E 技能亮暗看不清，不会按 E')
    if not (ultimate_lit or ultimate_dark):
        warnings.append('Q 绝技亮暗看不清，不会按 Q')
    return CombatObservation(
        team=team, active=team.active, skill_lit=skill_lit, skill_dark=skill_dark,
        ultimate_lit=ultimate_lit, ultimate_dark=ultimate_dark, charged=gauge_full,
        simple=simple, fight_icon=fighting, problem=team_problem,
        warning='；'.join(warnings), readable=True)


__all__ = [
    'ASSET_DIR', 'FIGHT_ICON_FILE', 'FIGHT_SIMPLE_FILE', 'E_LIT_FILE', 'Q_LIT_FILE',
    'Q_KEY_FILE', 'Q_ALT_FILE', 'FIGHT_BOX', 'FIGHT_SCORE', 'FIGHT_RED',
    'SIMPLE_SCORE', 'E_LIT_BOX', 'E_LIT_SCORE', 'Q_LIT_BOX', 'Q_LIT_SCORE',
    'Q_KEY_BOX', 'Q_KEY_SCORE', 'Q_ALT_BOX', 'Q_ALT_SCORE', 'CombatObservation',
    'SkillObservation', 'any_skill', 'any_ultimate', 'read_skill_state', 'read_state',
]
