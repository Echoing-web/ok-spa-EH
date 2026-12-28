"""Additional selectable card policies and informant ordering.

All functions are pure decisions over already-read cards/state: no OCR,
input or persistence.  The five upstream-inspired play styles share the same
``(action, positions, evaluation)`` return shape as ``strategy.plan`` and are
routed by :mod:`src.cardgame.decision`.
"""
from collections import Counter
from functools import lru_cache
from itertools import permutations

try:
    from . import advise, planner, strategy
except ImportError:  # pragma: no cover - direct script-style import
    import advise  # type: ignore
    import planner  # type: ignore
    import strategy  # type: ignore


def _state(st):
    s = dict(st or {})
    s.setdefault('levels', {})
    s.setdefault('knowers', [])
    s.setdefault('seen', [])
    s.setdefault('plays', s.get('max_plays', 3))
    s.setdefault('disc', s.get('max_disc', 3))
    return s


def _name_set(st):
    return {k.get('name') for k in st.get('knowers', [])}


def _family(card, alliance):
    if not alliance:
        return card[1]
    return 'YR' if card[1] in 'MR' else 'BG'


def _flush_groups(cards, alliance=False):
    groups = {}
    for i, card in enumerate(cards):
        groups.setdefault(_family(card, alliance), []).append(i)
    return groups


def _discard_low(cards, keep, limit=5):
    toss = [i for i in range(len(cards)) if i not in keep]
    toss.sort(key=lambda i: (advise.val(cards[i]), cards[i][1]))
    return sorted(i + 1 for i in toss[:limit])


def original_choice(cards, st, need):
    """Classic value estimate: best current scoring hand, else a simple redraw.

    Keeps a four-card same-family draw, three of a kind, two pairs or a
    four-card run before shedding the lowest remaining cards.
    """
    s = _state(st)
    disc = s['disc']
    plays = s['plays']
    choices = advise.solve(cards, s, discards=disc)
    best = choices[0]
    score = best['分数']
    if score >= need or (plays == 1 and not disc):
        return 'play', list(best['位置']), best
    threshold = max(180, min(240, (need // max(plays, 1)) + 1))
    if not disc or (score >= threshold and plays > 1):
        return 'play', list(best['位置']), best
    alliance = '同盟' in _name_set(s)
    counts = Counter(c[0] for c in cards)
    keep = {i - 1 for i in best['位置']}
    groups = _flush_groups(cards, alliance)
    suit = max(groups.values(), key=len)
    if len(suit) >= 4:
        keep = set(suit)
    else:
        triple = next((rank for rank, count in counts.items() if count >= 3), None)
        if triple is not None:
            keep = {i for i, c in enumerate(cards) if c[0] == triple}
        else:
            pairs = sorted(
                (rank for rank, count in counts.items() if count >= 2),
                key=lambda r: advise.RANKS.index(r), reverse=True)
            if len(pairs) >= 2:
                keep = {i for i, c in enumerate(cards) if c[0] in pairs[:2]}
            else:
                keep = {i - 1 for i in best['位置']}
                for run in tuple(advise.RANKS[i:i + 5] for i in range(9)) + ('A2345',):
                    found = {i for i, c in enumerate(cards) if c[0] in run}
                    if len(found) == 4:
                        keep = found
                        break
    drop = _discard_low(cards, keep)
    if drop:
        return 'discard', drop, best
    return 'play', list(best['位置']), best


def flush_choice(cards, st, need):
    """Flush priority: keep and complete a same-family hand before scoring."""
    s = _state(st)
    disc = s['disc']
    plays = s['plays']
    if s.get('moon_feather') and disc:
        # Kurati's two-suit deck uses the existing calibrated flush planner.
        move = strategy.plan(cards, dict(s, prefer_flush=True), need)
        if move[0] == 'discard':
            return move
    choices = advise.solve(cards, s, discards=disc)
    best = choices[0]
    score = best['分数']
    if score >= need:
        return 'play', list(best['位置']), best
    if best['牌型'] in ('同族', '族中秘闻'):
        return 'play', list(best['位置']), best
    alliance = '同盟' in _name_set(s)
    groups = _flush_groups(cards, alliance)
    group = max(groups.values(), key=len)
    if len(group) >= 5 and len(group) == 5:
        played = [cards[i] for i in group]
        result = advise.evaluate(played, s, discards=disc)
        if result['分数'] >= score:
            return 'play', [i + 1 for i in group], result
    if disc and len(group) == 4:
        drop = _discard_low(cards, set(group))
        if drop:
            return 'discard', drop, best
    if plays == 1 and not disc:
        return 'play', list(best['位置']), best
    return strategy.plan(cards, s, need)


def smart_choice(cards, st, need):
    """Balanced speedrun: enhanced paired rollouts with coin/growth saving."""
    s = dict(_state(st), enhanced=True, offline_eval=True)
    return planner.plan(cards, s, need, Counter())


def growth_choice(cards, st, need):
    """Lone-crown growth: seek a five-card 散证 with 孤行之冠, else smart play."""
    s = dict(_state(st), enhanced=True, offline_eval=True)
    if '孤行之冠' not in _name_set(s):
        return smart_choice(cards, st, need)
    plays, disc = s['plays'], s['disc']
    choices = advise.solve(cards, s, discards=disc)
    growth = None
    for choice in choices:
        if len(choice['位置']) != 5:
            continue
        played = choice['出牌']
        if len({c[0] for c in played}) != 5 or choice['牌型'] != '散证':
            continue
        if growth is None or choice['分数'] > growth['分数']:
            growth = choice
    normal = smart_choice(cards, st, need)
    if normal[0] == 'play' and normal[2]['分数'] >= need:
        return normal
    if growth is None:
        return normal
    if growth['分数'] >= need:
        return 'play', growth['位置'], growth
    if plays == 1 and disc:
        return normal
    if growth['分数'] * max(plays, 1) >= need or growth['分数'] > normal[2]['分数']:
        return 'play', growth['位置'], growth
    return normal


def _probe_hands():
    return (
        ('AM', 'KM', 'QM', 'JM', '9M'),
        ('AS', 'KS', 'QS', 'JS', '9S'),
        ('AM', 'AR', 'KM', 'KR', '8M'),
        ('AS', '9S', '7S', '5S', '3S'),
    )


@lru_cache(maxsize=64)
def _best_order(key, levels_key):
    levels = dict(levels_key)
    knowers = [{'id': kid or 'named', 'name': name} for name, kid in key]
    st = dict(levels=levels, knowers=knowers, enhanced=True, offline_eval=True,
              plays=3, disc=3, seen=[])
    best_order = tuple(range(len(knowers)))
    best_value = -1
    for order in permutations(range(len(knowers))):
        arranged = [knowers[i] for i in order]
        state = dict(st, knowers=arranged)
        value = sum(advise.evaluate(list(hand), state)['分数'] for hand in _probe_hands())
        if value > best_value:
            best_value = value
            best_order = order
    return best_order


def reorder_order(knowers, st=None):
    """Return the desired 0-based order of held Knowers (top to bottom).

    Order matters because per-card effects resolve in slot order.  The best
    permutation over a few representative probe hands is cached by names.
    """
    names = tuple((k.get('name', ''), k.get('id', '')) for k in (knowers or []))
    if len(names) <= 1:
        return tuple(range(len(names)))
    levels = (st or {}).get('levels', {}) if isinstance(st, dict) else {}
    levels_key = tuple(sorted(
        (k, tuple(v) if isinstance(v, (list, tuple)) else v)
        for k, v in levels.items() if isinstance(v, (list, tuple))
    ))
    return tuple(_best_order(names, levels_key))


def reorder_plan(knowers, st=None):
    """Return drag moves ``(from_slot, to_slot)`` to reach :func:`reorder_order`."""
    order = list(reorder_order(knowers, st))
    current = list(range(len(order)))
    steps = []
    for target, wanted in enumerate(order):
        at = current.index(wanted)
        if at != target:
            steps.append((at, target))
            current.insert(target, current.pop(at))
    return steps
