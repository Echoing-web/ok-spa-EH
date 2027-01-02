"""Best play for the current hand with the knowers held. Extends score.py.

Knower effect ids (top-to-bottom order in state['knowers']):
  even4   偶合之冠: each scored even card (10,8,6,4,2) +4 可信度 (per-card, applied first)
  moon    金月之冠: each scored 月牙 +3 可信度 (per-card), then +10 可信度
  pair    默契之冠: 双发 +60 传闻, 可信度 x1.5
  kuxiu   苦修: 传闻 +blue (恐惧版 +50), 可信度 x mult
Seal 'joy' (取悦) on a card: that card scoring -> 可信度 x1.5 (applied per-card, after additions).

State I/O is explicit: load_state()/save_state() never use an implicit file.
"""

import copy
import json
import os
from collections import Counter
from itertools import combinations

from .score import BASE, RANKS, _RANK_IDX, _RANK_VAL, classify, classify_with_rules, parse


DEFAULT_STATE = dict(
    levels={},
    knowers=[],
    seals=[],
    last_discards=3,
    max_disc=3,
    max_plays=3,
    slots=6,
    targets={},
)


_EVEN_RANKS = frozenset('T8642')
_ODD_RANKS = frozenset('A9753')
_FACE_RANKS = frozenset('JQK')
_KQ_RANKS = frozenset('KQ')
_PAIR_NAMES = frozenset(('成对', '双发', '三方', '三二互证', '四家族'))
_TWO_PAIR_NAMES = frozenset(('双发', '三二互证'))
_THREE_NAMES = frozenset(('三方', '三二互证', '四家族'))
_FLUSH_NAMES = frozenset(('同族', '族中秘闻'))
_STRAIGHT_NAMES = frozenset(('连环', '族中秘闻'))
_GROUP_USED_NAMES = frozenset(('四家族', '三方', '双发', '成对'))

# Per-card modifier opcodes
_COP_JUN = 1
_COP_EVEN4 = 2
_COP_ODD31 = 3
_COP_DEBUT = 4
_COP_ELITE = 5
_COP_CROWN = 6
_COP_SUIT = 7

# End-of-hand modifier opcodes
_HOP_QIONGTU = 1
_HOP_THRIFT = 2
_HOP_CONSPIRE = 3
_HOP_TRUST = 4
_HOP_LONE = 5
_HOP_STABLE = 6
_HOP_CROWD = 7
_HOP_PAIR_RED = 8
_HOP_TWIN_BLUE = 9
_HOP_TACIT_BLUE = 10
_HOP_BINARY = 11
_HOP_TOGETHER = 12
_HOP_MIRROR = 13
_HOP_KIN_BLUE = 14
_HOP_KIN_MULT = 15
_HOP_FLOW_MULT = 16
_HOP_FLOW_RED = 17
_HOP_INHERIT_BLUE = 18
_HOP_LAST = 19
_HOP_SATURATED = 20
_HOP_ABANDON = 21
_HOP_DISJOINT = 22
_HOP_ADD_BLUE = 23
_HOP_ADD_RED = 24
_HOP_MUL_RED = 25
_HOP_TWIN_GROW = 26

_STATE_CACHE_MAX = 256
_STATE_CACHE = {}


class _CompiledState:
    __slots__ = (
        'alliance', 'radiate', 'jump', 'all_face',
        'odd_encore', 'even_encore', 'face_encore',
        'offline', 'moon_feather', 'last_play',
        'base_scores', 'card_ops', 'hand_ops', 'names', 'total_levels',
        'has_disc_eff', 'has_last_eff', 'has_growth_eff',
        'fast_sum_only', 'no_hand_ops', 'has_distinct_eff',
    )

    def __init__(
        self, alliance, radiate, jump, all_face,
        odd_encore, even_encore, face_encore,
        offline, moon_feather, last_play,
        base_scores, card_ops, hand_ops, names, total_levels,
    ):
        self.alliance = alliance
        self.radiate = radiate
        self.jump = jump
        self.all_face = all_face
        self.odd_encore = odd_encore
        self.even_encore = even_encore
        self.face_encore = face_encore
        self.offline = offline
        self.moon_feather = moon_feather
        self.last_play = last_play
        self.base_scores = base_scores
        self.card_ops = card_ops
        self.hand_ops = hand_ops
        self.names = names
        self.total_levels = total_levels
        self.has_disc_eff = any(op in (_HOP_QIONGTU, _HOP_THRIFT) for op, *_ in hand_ops)
        self.has_last_eff = any(op == _HOP_LAST for op, *_ in hand_ops)
        self.has_growth_eff = any(op in (_HOP_KIN_MULT, _HOP_FLOW_MULT, _HOP_LAST) for op, *_ in hand_ops)
        self.fast_sum_only = not (card_ops or odd_encore or even_encore or face_encore)
        self.no_hand_ops = not hand_ops
        self.has_distinct_eff = any(op in (_HOP_TWIN_BLUE, _HOP_DISJOINT) for op, *_ in hand_ops)


_UNSAFE_KEY = object()


def _freeze(value):
    if isinstance(value, dict):
        out = []
        for key, item in value.items():
            frozen_key = _freeze(key)
            frozen_item = _freeze(item)
            if frozen_key is _UNSAFE_KEY or frozen_item is _UNSAFE_KEY:
                return _UNSAFE_KEY
            out.append((frozen_key, frozen_item))
        return tuple(out)
    elif isinstance(value, (list, tuple)):
        out = tuple(_freeze(item) for item in value)
        if any(item is _UNSAFE_KEY for item in out):
            return _UNSAFE_KEY
        return out
    elif isinstance(value, set):
        out = [_freeze(item) for item in value]
        if any(item is _UNSAFE_KEY for item in out):
            return _UNSAFE_KEY
        return frozenset(out)
    else:
        try:
            hash(value)
        except TypeError:
            return _UNSAFE_KEY
        return value


def _compile_state(st):
    knowers = st['knowers']
    levels = st['levels']
    key = (
        tuple(tuple((name, _freeze(value)) for name, value in sorted(k.items())) for k in knowers),
        tuple((name, _freeze(value)) for name, value in sorted(levels.items())),
        _freeze(st.get('last_play')),
        _freeze(st.get('enhanced')),
        _freeze(st.get('offline_eval', False)),
        _freeze(st.get('moon_feather')),
    )
    unsafe = any(value is _UNSAFE_KEY for row in key[0] for _, value in row)
    unsafe = unsafe or any(value is _UNSAFE_KEY for _, value in key[1]) or any(
        value is _UNSAFE_KEY for value in key[2:]
    )
    if not unsafe:
        compiled = _STATE_CACHE.pop(key, None)
        if compiled is not None:
            _STATE_CACHE[key] = compiled
            return compiled

    ids = tuple(k['id'] for k in knowers)
    names = tuple(k.get('name') for k in knowers)
    hand_names = tuple(k.get('name', '') for k in knowers)
    copied_levels = {
        name: tuple(value) if isinstance(value, (list, tuple)) else value
        for name, value in levels.items()
    }
    total_levels = 9 + sum(
        (value[0] - BASE[name][0]) // LAGER_STEP[name]
        for name, value in copied_levels.items()
        if name in LAGER_STEP and isinstance(value, (list, tuple)) and value and name in BASE
    )
    card_code = {
        '储君之冠': _COP_JUN,
        '偶合之冠': _COP_EVEN4,
        '奇巧之冠': _COP_ODD31,
        '首秀': _COP_DEBUT,
        '上流阶层': _COP_ELITE,
        '加冕': _COP_CROWN,
    }
    card_ops = []
    for name in names:
        op = card_code.get(name)
        if op is not None:
            card_ops.append((op, None))
        elif name in suit_bonus:
            card_ops.append((_COP_SUIT, suit_bonus[name]))
    hand_code = {
        '穷途之冠': _HOP_QIONGTU,
        '节俭': _HOP_THRIFT,
        '同谋': _HOP_CONSPIRE,
        '公信之冠': _HOP_TRUST,
        '孤行之冠': _HOP_LONE,
        '稳定结构': _HOP_STABLE,
        '众者之冠': _HOP_CROWD,
        '双子之冠': _HOP_PAIR_RED,
        '双射之冠': _HOP_TWIN_GROW,
        '孪生之冠': _HOP_TWIN_BLUE,
        '默契之冠': _HOP_TACIT_BLUE,
        '二进之冠': _HOP_BINARY,
        '同乐之冠': _HOP_TOGETHER,
        '镜中之冠': _HOP_MIRROR,
        '血亲之冠': _HOP_KIN_BLUE,
        '亲与爱': _HOP_KIN_MULT,
        '顺与从': _HOP_FLOW_MULT,
        '流淌之冠': _HOP_FLOW_RED,
        '承继之冠': _HOP_INHERIT_BLUE,
        '最后一战': _HOP_LAST,
        '饱和集': _HOP_SATURATED,
        '弃子之冠': _HOP_ABANDON,
        '互斥集': _HOP_DISJOINT,
    }
    hand_ops = tuple(
        (hand_code.get(name, 0), k.get('blue', 0), k.get('red', 0),
         k.get('mult', 1), k.get('joy', 1))
        for k, name in zip(knowers, hand_names)
    )
    compiled = _CompiledState(
        'alliance' in ids, 'radiate' in ids, '跳跃' in names, '群像' in names,
        '奇数至上' in names, '偶数至上' in names, '安可' in names,
        st.get('enhanced') or st.get('offline_eval', False), st.get('moon_feather'),
        st.get('last_play'), copied_levels, tuple(card_ops), hand_ops, names, total_levels,
    )
    if not unsafe:
        _STATE_CACHE[key] = compiled
        if len(_STATE_CACHE) > _STATE_CACHE_MAX:
            _STATE_CACHE.pop(next(iter(_STATE_CACHE)))
    return compiled


compile_state = _compile_state


def load_state(path=None):
    """Return state defaults, optionally merging an explicitly supplied file.

    No file is consulted when ``path`` is None.  A missing path also starts a
    fresh state.  Files are read as JSON with optional UTF-8 BOM.
    """
    st = {}
    if path is not None:
        path = os.fspath(path)
        if os.path.exists(path):
            with open(path, encoding='utf-8-sig') as f:
                st = json.load(f)
    for k, v in DEFAULT_STATE.items():  # a first run that starts mid-match has no state file yet
        st.setdefault(k, copy.deepcopy(v))
    return st


def save_state(st, path):
    """Persist state to an explicit path using stable JSON formatting."""
    if path is None:
        raise ValueError('path is required to save state')
    with open(os.fspath(path), 'w', encoding='utf-8') as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


def val(c):
    return _RANK_VAL[c[0]]


suit_bonus = {'金月之冠': 'M', '霜雪之冠': 'S', '血蔷之冠': 'R', '长风之冠': 'F'}
LAGER_STEP = {
    '散证': 10, '成对': 15, '双发': 20, '三方': 20, '连环': 30,
    '同族': 15, '三二互证': 25, '四家族': 40, '族中秘闻': 40,
}


def five_alike(cards):
    """五张同点数无官方计分证据，不作为候选动作。"""
    return len(cards) == 5 and all(c[0] == cards[0][0] for c in cards)


def scoring_slots(choice):
    """Return the 1-based hand positions of the cards that actually score."""
    left = Counter(choice['计分牌'])
    slots = []
    for i, c in zip(choice['位置'], choice['出牌']):
        if left[c] > 0:
            left[c] -= 1
            slots.append(i)
    return slots


def _evaluate_reference(cards, st, joy=(), discards=4):
    # 强化评估（离线模拟 / 多步搜索）时启用模拟器校准过的卡牌与取整规则。
    offline = st.get("enhanced") or st.get("offline_eval", False)
    ks = [k['id'] for k in st['knowers']]
    if 'alliance' in ks:  # 同盟: 月牙=蔷薇, 雪花=羽毛 for suit checks
        name = classify([c[0] + {'R': 'M', 'F': 'S'}.get(c[1], c[1]) for c in cards])
    else:
        name = classify(cards)
    names = [k.get('name') for k in st['knowers']]
    if '跳跃' in names and name in ('三方', '双发', '成对', '散证', '同族') and len(cards) == 5:
        v = sorted(RANKS.index(c[0]) for c in cards)  # 跳跃: straight may skip one rank between cards
        if len(set(v)) == 5 and all(1 <= b - a <= 2 for a, b in zip(v, v[1:])):
            name = '族中秘闻' if name == '同族' else '连环'
    blue, red = st['levels'].get(name, BASE[name])
    cnt = Counter(c[0] for c in cards)
    if 'radiate' in ks:  # 辐射: every played card scores
        used = list(cards)
    elif name == '散证':
        used = [max(cards, key=lambda c: RANKS.index(c[0]))]
    elif name in ('四家族', '三方', '双发', '成对'):
        used = [c for c in cards if cnt[c[0]] > 1]
    else:
        used = list(cards)
    pair = name in ('成对', '双发', '三方', '三二互证', '四家族')
    two_pair = name in ('双发', '三二互证')
    three = name in ('三方', '三二互证', '四家族')
    flush = name in ('同族', '族中秘闻')
    straight = name in ('连环', '族中秘闻')
    all_face = '群像' in names
    for c in used:
        face = all_face or c[0] in 'JQK'
        even = c[0] in 'T8642'
        odd = c[0] in 'A9753'
        triggers = 1 + int('奇数至上' in names and odd) + int('偶数至上' in names and even) + int('安可' in names and face)
        for _ in range(triggers):
            blue += val(c)
            # Per-card modifiers resolve in slot order. An earlier multiplier
            # must not double a later flat bonus.
            for effect in names:
                if effect == '储君之冠':
                    blue += 3
                    red += 2
                elif effect == '偶合之冠' and even:
                    red += 4
                elif effect == '奇巧之冠' and odd:
                    blue += 31
                elif effect == '首秀' and face:
                    red += 6
                elif effect == '上流阶层' and face:
                    blue += 30
                elif effect == '加冕' and c[0] in 'KQ':
                    red *= 2
                elif effect in suit_bonus and suit_bonus[effect] == c[1]:
                    red += 3
            if c in joy:
                red *= 1.5
    unused = len(cards) - len(used)
    for k in st['knowers']:
        n = k.get('name', '')
        if n == '穷途之冠' and discards >= 2:
            red += 15
        if n == '节俭':
            blue += 25 * discards
        if n == '同谋':
            red += 3 * len(names)
        if n == '公信之冠':
            levels = st.get('levels', {})
            total_levels = 9 + sum(
                (v[0] - BASE[h][0]) // LAGER_STEP[h]
                for h, v in levels.items()
                if h in LAGER_STEP and isinstance(v, (list, tuple)) and v
                and h in BASE
            )
            red += 2 * total_levels
        if n == '孤行之冠':
            red += 5 + 4 * unused
        if n == '稳定结构' and unused == 2:
            red += 10
        if n == '众者之冠' and three:
            red += 12
        if n == '双子之冠' and pair:
            red += 8
        if n == '双射之冠' and pair:
            red += 8
        # 同盟同族也可能含对子，孪生之冠只加一次。强化模式或库拉蒂
        # （月亮/羽毛牌组）下也奖励带杂牌的近成同族，保留同花听牌。
        if n == '孪生之冠' and (pair or ((offline or st.get('moon_feather')) and flush and len(cnt) < len(used))):
            blue += 50
        if n == '默契之冠' and two_pair:
            blue += 60
        if n == '二进之冠' and len(used) == 2:
            red += 15
        if offline and n == '同乐之冠' and flush:
            red += 10
        if offline and n == '镜中之冠' and two_pair:
            red += 10
        if n == '血亲之冠' and flush:
            blue += 60
        if n == '亲与爱' and flush:
            red *= 2
        if n == '顺与从' and straight:
            red *= 3
        if n == '流淌之冠' and straight:
            red += 12
        if n == '承继之冠' and straight:
            blue += 60
        if n == '最后一战' and st.get('last_play'):
            red *= 3
        if n == '饱和集' and len(used) == 5:
            red += 4
        if n == '弃子之冠':
            blue += 20 * (len(cards) - len(used))
        if n == '互斥集' and len(used) >= 2 and len(cnt) == len(cards):
            blue += 60
        blue += k.get('blue', 0)
        red += k.get('red', 0)
        red *= k.get('mult', 1)
        red *= k.get('joy', 1)
    score = int(blue * red) if offline else round(blue * red)
    return dict(牌型=name, 计分牌=used, 传闻=blue, 可信度=round(red, 2), 分数=score)


_KEEP_LAST_PLAY = object()


def _evaluate_compiled(cards, cs, joy=(), discards=4, *, last_play=_KEEP_LAST_PLAY, pairs=0, fives=0):
    """Evaluate one hand against a decision-local compiled state."""
    name = classify_with_rules(cards, alliance=cs.alliance, jump=cs.jump)
    if cs.radiate:
        used = list(cards)
    elif name == '散证':
        used = [max(cards, key=lambda card: _RANK_IDX[card[0]])]
    elif name in _GROUP_USED_NAMES:
        counts = [0] * 13
        for card in cards:
            counts[_RANK_IDX[card[0]]] += 1
        used = [card for card in cards if counts[_RANK_IDX[card[0]]] > 1]
    else:
        used = list(cards)

    blue, red = cs.base_scores.get(name, BASE[name])
    pair = name in _PAIR_NAMES
    two_pair = name in _TWO_PAIR_NAMES
    three = name in _THREE_NAMES
    flush = name in _FLUSH_NAMES
    straight = name in _STRAIGHT_NAMES
    distinct = 0
    if cs.has_distinct_eff:
        rank_mask = 0
        for card in cards:
            rank_mask |= 1 << _RANK_IDX[card[0]]
        distinct = rank_mask.bit_count()
    all_face = cs.all_face
    if cs.fast_sum_only and type(blue) is int:
        blue += sum(val(card) for card in used)
        for card in used:
            if card in joy:
                red *= 1.5
    else:
        for card in used:
            rank = card[0]
            face = all_face or rank in _FACE_RANKS
            even = rank in _EVEN_RANKS
            odd = rank in _ODD_RANKS
            triggers = 1 + int(cs.odd_encore and odd) + int(cs.even_encore and even) + int(cs.face_encore and face)
            for _ in range(triggers):
                blue += val(card)
                for op, suit in cs.card_ops:
                    if op == _COP_JUN:
                        blue += 3
                        red += 2
                    elif op == _COP_EVEN4 and even:
                        red += 4
                    elif op == _COP_ODD31 and odd:
                        blue += 31
                    elif op == _COP_DEBUT and face:
                        red += 6
                    elif op == _COP_ELITE and face:
                        blue += 30
                    elif op == _COP_CROWN and rank in _KQ_RANKS:
                        red *= 2
                    elif op == _COP_SUIT and card[1] == suit:
                        red += 3
                if card in joy:
                    red *= 1.5

    unused = len(cards) - len(used)
    last = cs.last_play if last_play is _KEEP_LAST_PLAY else last_play
    for op, kblue, kred, kmult, kjoy in cs.hand_ops:
        if op == _HOP_QIONGTU and discards >= 2:
            red += 15
        elif op == _HOP_THRIFT:
            blue += 25 * discards
        elif op == _HOP_CONSPIRE:
            red += 3 * len(cs.names)
        elif op == _HOP_TRUST:
            red += 2 * cs.total_levels
        elif op == _HOP_LONE:
            red += 5 + 4 * unused
        elif op == _HOP_STABLE and unused == 2:
            red += 10
        elif op == _HOP_CROWD and three:
            red += 12
        elif op == _HOP_PAIR_RED and pair:
            red += 8
        elif op == _HOP_TWIN_GROW:
            if pair:
                red += 8
            red += 8 * pairs
        elif op == _HOP_TWIN_BLUE and (pair or ((cs.offline or cs.moon_feather) and flush and distinct < len(used))):
            blue += 50
        elif op == _HOP_TACIT_BLUE and two_pair:
            blue += 60
        elif op == _HOP_BINARY and len(used) == 2:
            red += 15
        elif op == _HOP_TOGETHER and cs.offline and flush:
            red += 10
        elif op == _HOP_MIRROR and cs.offline and two_pair:
            red += 10
        elif op == _HOP_KIN_BLUE and flush:
            blue += 60
        elif op == _HOP_KIN_MULT and flush:
            red *= 2
        elif op == _HOP_FLOW_MULT and straight:
            red *= 3
        elif op == _HOP_FLOW_RED and straight:
            red += 12
        elif op == _HOP_INHERIT_BLUE and straight:
            blue += 60
        elif op == _HOP_LAST and last:
            red *= 3
        elif op == _HOP_SATURATED:
            if len(used) == 5:
                red += 4
            red += 4 * fives
        elif op == _HOP_ABANDON:
            blue += 20 * unused
        elif op == _HOP_DISJOINT and len(used) >= 2 and distinct == len(cards):
            blue += 60
        blue += kblue
        red += kred
        red *= kmult
        red *= kjoy
    score = int(blue * red) if cs.offline else round(blue * red)
    return dict(牌型=name, 计分牌=used, 传闻=blue, 可信度=round(red, 2), 分数=score)


def evaluate(cards, st, joy=(), discards=4):
    return _evaluate_compiled(cards, compile_state(st), joy, discards)


def _solve_compiled(cards, cs, joy=(), discards=4):
    out = []
    for n in range(1, min(5, len(cards)) + 1):
        for ix in combinations(range(len(cards)), n):
            play = [cards[i] for i in ix]
            if five_alike(play):
                continue
            out.append(dict(位置=[i + 1 for i in ix], 出牌=play,
                            **_evaluate_compiled(play, cs, joy, discards)))
    return sorted(out, key=lambda row: (-row['分数'], len(row['位置'])))


def solve(hand, st=None, joy=(), discards=4):
    st = st or load_state()
    cards = parse(hand) if isinstance(hand, str) else hand
    return _solve_compiled(cards, compile_state(st), joy, discards)
