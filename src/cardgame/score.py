"""Recording-based hand solver.

The solver is pure Python and uses no screen-capture or desktop input APIs.
"""

from itertools import combinations, permutations


# Level 1. Two pair is inferred from lv2 minus upgrade. Names follow the recording.
BASE = dict(zip(
    "族中秘闻 四家族 三二互证 同族 连环 三方 双发 成对 散证".split(),
    [(100, 10), (80, 8), (60, 6), (50, 6), (40, 4), (40, 3), (40, 2), (30, 2), (10, 1)],
))
RANKS = "23456789TJQKA"
_RANK_IDX = {r: i for i, r in enumerate(RANKS)}
_RANK_VAL = {r: (11 if r == 'A' else min(10, i + 2)) for i, r in enumerate(RANKS)}
_RANK_SET = frozenset(RANKS)
_SUIT_SET = frozenset('MRSF')


def parse(hand):
    cards = hand.upper().replace('10', 'T').split()
    if not 1 <= len(cards) <= 12 or any(len(c) != 2 or c[0] not in _RANK_SET or c[1] not in _SUIT_SET for c in cards):
        raise ValueError("例 AM AR KM KR 10M 9R 8M 7R，M月 R玫瑰 S雪 F绿")
    return cards


def classify(cards):
    n = len(cards)
    if n == 1:
        return '散证'
    if n == 2:
        return '成对' if cards[0][0] == cards[1][0] else '散证'
    if n == 3:
        r0, r1, r2 = cards[0][0], cards[1][0], cards[2][0]
        if r0 == r1 == r2:
            return '三方'
        if r0 == r1 or r0 == r2 or r1 == r2:
            return '成对'
        return '散证'
    rank_idx = _RANK_IDX
    if n == 4:
        r0 = rank_idx[cards[0][0]]
        r1 = rank_idx[cards[1][0]]
        r2 = rank_idx[cards[2][0]]
        r3 = rank_idx[cards[3][0]]
        d = ((1 << r0) | (1 << r1) | (1 << r2) | (1 << r3)).bit_count()
        if d == 4:
            return '散证'
        if d == 3:
            return '成对'
        if d == 1:
            return '四家族'
        c0 = 1 + (r1 == r0) + (r2 == r0) + (r3 == r0)
        return '双发' if c0 == 2 else '三方'
    if n == 5:
        c0, c1, c2, c3, c4 = cards
        r0 = rank_idx[c0[0]]
        r1 = rank_idx[c1[0]]
        r2 = rank_idx[c2[0]]
        r3 = rank_idx[c3[0]]
        r4 = rank_idx[c4[0]]
        mask = (1 << r0) | (1 << r1) | (1 << r2) | (1 << r3) | (1 << r4)
        d = mask.bit_count()
        flush = c0[1] == c1[1] == c2[1] == c3[1] == c4[1]
        if d == 5:
            vmin = min(r0, r1, r2, r3, r4)
            vmax = max(r0, r1, r2, r3, r4)
            if vmax - vmin == 4:
                return '族中秘闻' if flush else '连环'
            return '同族' if flush else '散证'
        if d == 4:
            return '同族' if flush else '成对'
        if d == 3:
            if flush:
                return '同族'
            # With 5 cards and 3 distinct ranks, any triple must include one of the first 3 cards.
            cnt0 = 1 + (r1 == r0) + (r2 == r0) + (r3 == r0) + (r4 == r0)
            if cnt0 == 3:
                return '三方'
            cnt1 = 1 + (r0 == r1) + (r2 == r1) + (r3 == r1) + (r4 == r1)
            if cnt1 == 3:
                return '三方'
            cnt2 = 1 + (r0 == r2) + (r1 == r2) + (r3 == r2) + (r4 == r2)
            return '三方' if cnt2 == 3 else '双发'
        if d == 2:
            cnt0 = 1 + (r1 == r0) + (r2 == r0) + (r3 == r0) + (r4 == r0)
            return '四家族' if cnt0 == 4 or cnt0 == 1 else '三二互证'
        if flush:
            return '同族'
        raise ValueError('五张相同点数未验证')
    counts = [0] * 13
    for c in cards:
        counts[rank_idx[c[0]]] += 1
    kind = sorted((v for v in counts if v), reverse=True)
    if kind[0] == 4:
        return '四家族'
    if kind == [3, 2]:
        return '三二互证'
    if kind[0] == 3:
        return '三方'
    if kind[:2] == [2, 2]:
        return '双发'
    if kind[0] == 2:
        return '成对'
    if kind[0] == 5:
        raise ValueError('五张相同点数未验证')
    return '散证'


def classify_with_rules(cards, alliance=False, jump=False):
    """Fast hand classification supporting optional 同盟 / 跳跃 rules.

    Returns ``(hand_name, rank_count_list_or_None)`` with zero card-string
    rebuilding.
    """
    n = len(cards)
    if n == 1:
        return '散证'
    if n == 2:
        return '成对' if cards[0][0] == cards[1][0] else '散证'
    if n == 3:
        r0, r1, r2 = cards[0][0], cards[1][0], cards[2][0]
        if r0 == r1 == r2:
            return '三方'
        if r0 == r1 or r0 == r2 or r1 == r2:
            return '成对'
        return '散证'
    rank_idx = _RANK_IDX
    if n == 4:
        r0 = rank_idx[cards[0][0]]
        r1 = rank_idx[cards[1][0]]
        r2 = rank_idx[cards[2][0]]
        r3 = rank_idx[cards[3][0]]
        d = ((1 << r0) | (1 << r1) | (1 << r2) | (1 << r3)).bit_count()
        if d == 4:
            return '散证'
        if d == 3:
            return '成对'
        if d == 1:
            return '四家族'
        c0 = 1 + (r1 == r0) + (r2 == r0) + (r3 == r0)
        return '双发' if c0 == 2 else '三方'
    if n == 5:
        c0, c1, c2, c3, c4 = cards
        r0 = rank_idx[c0[0]]
        r1 = rank_idx[c1[0]]
        r2 = rank_idx[c2[0]]
        r3 = rank_idx[c3[0]]
        r4 = rank_idx[c4[0]]
        mask = (1 << r0) | (1 << r1) | (1 << r2) | (1 << r3) | (1 << r4)
        d = mask.bit_count()
        if alliance:
            mapped_suits = tuple({'R': 'M', 'F': 'S'}.get(c[1], c[1]) for c in cards)
            flush = mapped_suits[0] == mapped_suits[1] == mapped_suits[2] == mapped_suits[3] == mapped_suits[4]
        else:
            flush = c0[1] == c1[1] == c2[1] == c3[1] == c4[1]
        if d == 5:
            vmin = min(r0, r1, r2, r3, r4)
            vmax = max(r0, r1, r2, r3, r4)
            span = vmax - vmin
            if span == 4:
                return '族中秘闻' if flush else '连环'
            if jump and span <= 8:
                shifted = mask >> vmin
                # No two adjacent 0-bits inside (0 .. span) means every rank gap is 1 or 2.
                if ((~shifted) & ((~shifted) >> 1) & ((1 << span) - 1)) == 0:
                    return '族中秘闻' if flush else '连环'
            return '同族' if flush else '散证'
        if d == 4:
            return '同族' if flush else '成对'
        if d == 3:
            if flush:
                return '同族'
            cnt0 = 1 + (r1 == r0) + (r2 == r0) + (r3 == r0) + (r4 == r0)
            if cnt0 == 3:
                return '三方'
            cnt1 = 1 + (r0 == r1) + (r2 == r1) + (r3 == r1) + (r4 == r1)
            if cnt1 == 3:
                return '三方'
            cnt2 = 1 + (r0 == r2) + (r1 == r2) + (r3 == r2) + (r4 == r2)
            return '三方' if cnt2 == 3 else '双发'
        if d == 2:
            cnt0 = 1 + (r1 == r0) + (r2 == r0) + (r3 == r0) + (r4 == r0)
            return '四家族' if cnt0 == 4 or cnt0 == 1 else '三二互证'
        if flush:
            return '同族'
        raise ValueError('五张相同点数未验证')
    return classify(cards)


def evaluate(cards, crowns=(), base=None):
    name = classify(cards)
    blue, red = (base or {}).get(name, BASE[name])
    rank_idx = _RANK_IDX
    rank_val = _RANK_VAL
    if name == '散证':
        used = [max(cards, key=lambda c: rank_idx[c[0]])]
    elif name in ('四家族', '三方', '双发', '成对'):
        counts = [0] * 13
        for c in cards:
            counts[rank_idx[c[0]]] += 1
        used = [c for c in cards if counts[rank_idx[c[0]]] > 1]
    else:
        used = cards
    blue += sum(rank_val[c[0]] for c in used)
    if 'moon' in crowns:
        red += 3 * sum(c[1] == 'M' for c in used)
    for crown in crowns:
        if crown == 'moon':
            red += 10
        elif crown == 'pair':
            if name == '双发':
                blue += 60
            red *= 1.5
        else:
            raise ValueError(crown)
    return dict(牌型=name, 计分牌=list(used), 传闻=blue, 可信度=red, 分数=blue * red)


def solve(hand, crowns=(), base=None, reorder=True):
    cards = parse(hand)
    opts = list(permutations(crowns)) if reorder else [crowns]
    out = []
    for size in range(1, min(5, len(cards)) + 1):
        for ix in combinations(range(len(cards)), size):
            play = [cards[i] for i in ix]
            for order in opts:
                result = evaluate(play, order, base)
                out.append(dict(位置=[i + 1 for i in ix], 出牌=play, 从上到下=list(order), **result))
    return sorted(out, key=lambda r: (-r['分数'], len(r['位置'])))


def test():
    lv = {'双发': (60, 4)}
    for hand, order, expected in [
        ('AM KM QM JM 9M', (), 600),
        ('AR KR QR JR 10R', (), 1510),
        ('AM AR KM KR', ('pair', 'moon'), 4050),
        ('AM AR KM KR', ('moon', 'pair'), 4860),
        ('10M 3M JR KS 8S', ('moon', 'pair'), 330),
        ('JF 10F 9F 8R 7M', ('moon', 'pair'), 2142),
    ]:
        result = evaluate(parse(hand), order, lv)
        assert result['分数'] == expected, (hand, result)
    best = solve('AM KM QM JM 10M 9M 8M 7M')[0]
    assert best['分数'] == 1510
    print('OK: 6 recorded hands + best-hand search')
