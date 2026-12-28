"""战斗资源条读取：反应釜、角色资源槽与子弹/势能。

坐标与阈值直接沿用上游 Els00Qan/ok-sp 的 ``combat_resources.py``（AGPL-3.0，
与本项目 AGPL-3.0-or-later 兼容），读取前由 :mod:`src.axis.team_wheel` 把受支持的
16:9 战斗帧归一化到 1920x1080，再缩到上游实测的 1280x720 基准；不新增未经标定的
坐标或阈值。资源条读不出时返回 ``None``，绝不把缺失当作 0。
"""
from __future__ import annotations

import cv2
import numpy as np

from .team_wheel import normalize_frame

# --------------------------------------------------------------------------
# 上游常量（1280x720 基准，原样保留）

PORTRAIT_CENTRES = ((130, 534), (78, 606), (149, 659), (196, 589))
REACTOR_CENTRE = (
    round(sum(x for x, _ in PORTRAIT_CENTRES) / 4),
    round(sum(y for _, y in PORTRAIT_CENTRES) / 4),
)
REACTOR_RADIUS = .039
REACTOR_SAT = 40
REACTOR_EMPTY = 18
REACTOR_FULL = 92

_R = REACTOR_RADIUS * 720
_DISTANCE = np.arange(-int(_R), int(_R) + 1)
_RY, _RX = np.nonzero(np.hypot(_DISTANCE[:, None], _DISTANCE) <= _R)
_RY += REACTOR_CENTRE[1] - int(_R)
_RX += REACTOR_CENTRE[0] - int(_R)

CHARGE_TRACK = (495, 720)
CHARGE_ROW = 655
CHARGE_PALE = 165
CHARGE_SAT = 95

LANCE_CARTRIDGES = ((520, 572), (574, 616), (618, 662))
LANCE_ROW = (639, 654)
LANCE_CORE_V = 215
LANCE_CORE_S = 150
LANCE_CORE_SHARE = .30

# 角色显示名/别名 -> 上游角色编号。未收录角色没有标定资源槽，读取返回 None。
ROLE_IDS = {
    '灰姑娘': '1501', '厄什栗': '1501', 'cinderella': '1501',
    '库拉蒂': '1502', 'gratia': '1502',
    '侦探': '1001', '雾宁': '1001', 'detective': '1001',
    '海基': '1002', 'haiji': '1002',
    '汀思黎': '1509', '汀思梨': '1509', 'tinsley': '1509',
}
ZERO = (1280, 720)


def role_id(name):
    return ROLE_IDS.get(str(name or '').strip().casefold(), ROLE_IDS.get(str(name or '').strip()))


def _small(frame):
    """Normalize a supported 16:9 frame to the upstream 1280x720 baseline."""
    try:
        image = normalize_frame(frame)
        small = cv2.resize(image, ZERO, interpolation=cv2.INTER_AREA)
    except Exception:
        return None
    if small is None or small.shape != (720, 1280, 3) or small.dtype != np.uint8:
        return None
    return small


def _reactor_reading(small):
    if not isinstance(small, np.ndarray) or small.shape != (720, 1280, 3):
        return None
    hsv = cv2.cvtColor(small[_RY, _RX].reshape(1, -1, 3), cv2.COLOR_BGR2HSV)
    if np.ptp(hsv[0, :, 2]) < 8:
        return None
    sat = hsv[0, :, 1]
    gold = float((sat >= REACTOR_SAT).mean())
    if gold <= REACTOR_EMPTY / 100:
        return 0, False
    percent = min(100, round(100 * gold))
    return percent, percent >= REACTOR_FULL


def reactor_level(frame):
    """Return ``'full'`` / ``'empty'`` / ``'partial'`` / ``None`` for a live frame."""
    small = frame if isinstance(frame, np.ndarray) and frame.shape == (720, 1280, 3) and frame.dtype == np.uint8 else _small(frame)
    reading = _reactor_reading(small)
    if reading is None:
        return None
    percent, full = reading
    if full:
        return 'full'
    return 'empty' if percent <= REACTOR_EMPTY else 'partial'


def reactor_from_small(small):
    """Same as :func:`reactor_level` for an already 1280x720 image."""
    reading = _reactor_reading(small)
    if reading is None:
        return None
    percent, full = reading
    if full:
        return 'full'
    return 'empty' if percent <= REACTOR_EMPTY else 'partial'


def _gauge(small, rid):
    if small is None or small.shape != (720, 1280, 3):
        return None
    sword = False
    if rid == '1501':
        b, g, r = small[650:654, 566:747].mean(axis=0).T
        if (small[648:650, 567:740, 2].max(axis=0) > 140).mean() < .65:
            return None
        lit = (g > 145) & (r > 190) & (r - b > 50)
        blade = small[619:637, 644:649]
        sword = bool(((blade[:, :, 1] > 170) & (blade[:, :, 2] > 210)
                      & (blade[:, :, 0] < 160)).mean() > .60)
    elif rid == '1502':
        b, g, r = small[654:658, 554:738].mean(axis=0).T
        if (small[659, 559:736].max(axis=1) > 100).mean() < .70:
            return None
        lit = (b > 137) & (g > 113) & (b - r > 13)
    else:
        return None
    fill = int(lit.sum())
    if (~lit[:fill]).sum() > 7 or ((b > 245) & (r > 245)).mean() > .95:
        return None
    return round(100 * fill / len(lit)), sword


def _bullets(small, rid):
    if small is None or small.shape != (720, 1280, 3):
        return None
    if rid in ('1001', '1509'):
        pips = small[639:650, 533:605].min(axis=2) > 185
        marks = pips.reshape(11, 6, 12).sum(axis=(0, 2)) > 13
        if np.any(marks[1:] & ~marks[:-1]) or pips.mean() > .61:
            return None
        count = int(marks.sum())
        if count == 0:
            return None
        return round(100 * count / 6)
    return None


def _charge(small, rid):
    if small is None or small.shape != (720, 1280, 3):
        return None
    if rid != '1001':
        return None
    row = small[CHARGE_ROW:CHARGE_ROW + 2, CHARGE_TRACK[0]:CHARGE_TRACK[1]]
    if row.size == 0:
        return None
    hsv = cv2.cvtColor(row, cv2.COLOR_BGR2HSV)
    pale = (hsv[..., 2] > CHARGE_PALE) & (hsv[..., 1] < CHARGE_SAT)
    filled = pale.any(axis=0)
    total = int(filled.size)
    if total < 20:
        return None
    ends = int(pale[:, :3].any()) + int(pale[:, -3:].any())
    if ends == 0:
        return None
    return round(100 * int(filled.sum()) / total)


def _lance(small, rid):
    if rid != '1509' or small is None or small.shape != (720, 1280, 3):
        return None
    band = small[LANCE_ROW[0]:LANCE_ROW[1], 520:662]
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    if (hsv[..., 2] < 130).mean() > .8:
        return None
    filled = 0
    for x0, x1 in LANCE_CARTRIDGES:
        patch = hsv[:, x0 - 520:x1 - 520]
        core = (patch[..., 2] > LANCE_CORE_V) & (patch[..., 1] < LANCE_CORE_S)
        filled += int(core.mean() >= LANCE_CORE_SHARE)
    return round(100 * filled / len(LANCE_CARTRIDGES))


SLOT_NAMES = {'ammo': _bullets, 'charge': _charge, 'gauge': _gauge, 'lance': _lance}
SLOT_READERS = {
    '1501': (_gauge,),
    '1502': (_gauge,),
    '1001': (_bullets, _charge),
    '1509': (_lance,),
}


def slot_names(role):
    """Names of the resource bars calibrated for a role, in upstream order."""
    rid = role_id(role)
    return tuple(name for fn in SLOT_READERS.get(rid, ())
                 for name, reader in SLOT_NAMES.items() if reader is fn)


def _slot_reading(small, rid, name=None):
    if small is None or small.shape != (720, 1280, 3):
        return None
    readers = SLOT_READERS.get(rid)
    if not readers:
        return None
    if name is None:
        reader = readers[0]
    else:
        reader = SLOT_NAMES.get(name)
        if reader is None or reader not in readers:
            return None
    reading = reader(small, rid)
    if reading is None:
        return None
    return reading[0] if isinstance(reading, tuple) else reading


def slot_meter(frame, role, name=None):
    """Percent fill of ``role``'s named (or primary) resource bar, or ``None``."""
    rid = role_id(role)
    if rid is None:
        return None
    small = frame if isinstance(frame, np.ndarray) and frame.shape == (720, 1280, 3) and frame.dtype == np.uint8 else _small(frame)
    return _slot_reading(small, rid, name)


def read_small(small, role):
    """Read reactor and every calibrated bar for ``role`` from a normalized 720p frame.

    Returns ``(reactor, ((bar_name, percent_or_None), ...))``.  Unsupported or
    unreadable inputs produce ``None`` values rather than defaults.
    """
    if small is None or not isinstance(small, np.ndarray) or small.shape != (720, 1280, 3):
        return None, ()
    reactor = reactor_from_small(small)
    rid = role_id(role)
    names = slot_names(role)
    bars = tuple((name, _slot_reading(small, rid, name) if rid else None) for name in names)
    return reactor, bars


def prepare(frame):
    """Public helper returning a normalized 1280x720 frame or ``None``."""
    return _small(frame)


__all__ = [
    'ROLE_IDS', 'SLOT_NAMES', 'ZERO', 'prepare', 'reactor_level', 'reactor_from_small',
    'read_small', 'role_id', 'slot_meter', 'slot_names',
]
