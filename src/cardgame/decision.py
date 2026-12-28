"""Pure Silver v1.0.21 policy routing.

This module owns the choice between the upstream classic strategy, explicit
E_s experiments and the additional selectable play styles. It performs no
OCR, input, or I/O: callers in the existing pilot/shop adapters supply
already-read cards and state.
"""
from collections import Counter
import re

from . import es_play, highscore, planner, policies, strategy


CLASSIC = "classic"
ES = "es"
FLUSH = "flush"
SMART = "smart"
ORIGINAL = "original"
GROWTH = "growth"
HIGH_SCORE = "highscore"

ES_SHOP_ROUND = re.compile(r"(?:[1-9]|1[0-3])/14")

# Stable config values used by AutoCardGameTask's ``Card Strategy`` setting.
STRATEGY_CHOICES = {
    "Classic": CLASSIC,
    "E_s": ES,
    "Flush Priority": FLUSH,
    "Smart Speedrun": SMART,
    "Classic Value": ORIGINAL,
    "Orphan Growth": GROWTH,
    "High Score": HIGH_SCORE,
}
STRATEGY_LABELS = {
    CLASSIC: "Classic",
    ES: "E_s",
    FLUSH: "Flush Priority",
    SMART: "Smart Speedrun",
    ORIGINAL: "Classic Value",
    GROWTH: "Orphan Growth",
    HIGH_SCORE: "High Score",
}
_ALIASES = {
    **STRATEGY_CHOICES,
    **{value: key for key, value in STRATEGY_CHOICES.items()},
    "classic": CLASSIC,
    "原版估分": ORIGINAL,
    "Classic Value": ORIGINAL,
    "flush priority": FLUSH,
    "同色优先": FLUSH,
    "同花优先": FLUSH,
    "smart speedrun": SMART,
    "综合速通": SMART,
    "orphan growth": GROWTH,
    "孤行成长流": GROWTH,
    "孤行成长流（试验）": GROWTH,
    "high score": HIGH_SCORE,
    "高分稳过": HIGH_SCORE,
    "高分稳过（试验）": HIGH_SCORE,
}


def normalize_strategy(strategy=None, enhanced=False):
    """Resolve a strategy name, keeping the legacy ``enhanced`` switch."""
    if strategy is None or strategy == "":
        return ES if enhanced else CLASSIC
    if isinstance(strategy, bool):
        return ES if strategy else CLASSIC
    if strategy in STRATEGY_LABELS:
        resolved = strategy
    else:
        resolved = _ALIASES.get(str(strategy).strip())
        if resolved is None:
            resolved = _ALIASES.get(str(strategy).strip().lower())
    if resolved is None:
        raise ValueError(f"unknown card strategy: {strategy!r}")
    if resolved == CLASSIC and enhanced:
        return ES
    return resolved


def shop_mode(enhanced, cur_round, *, strategy=None):
    """Upstream ``pilot.shop``: E_s replaces the shop only on rounds 1..13/14."""
    if strategy is not None:
        resolved = normalize_strategy(strategy, enhanced)
        enhanced = resolved in (ES, HIGH_SCORE)
    return ES if enhanced and ES_SHOP_ROUND.fullmatch(str(cur_round or "")) else CLASSIC


def choose_play(cards, st, need, *, enhanced=False, strategy=None):
    """Single live-play entry; classic is the upstream default, not E_s."""
    resolved = normalize_strategy(strategy, enhanced)
    if resolved == CLASSIC:
        return _classic(cards, st, need)
    if resolved == ES:
        return es_play.choose(cards, st, need)
    if resolved == FLUSH:
        return policies.flush_choice(cards, st, need)
    if resolved == SMART:
        return policies.smart_choice(cards, st, need)
    if resolved == ORIGINAL:
        return policies.original_choice(cards, st, need)
    if resolved == GROWTH:
        return policies.growth_choice(cards, st, need)
    if resolved == HIGH_SCORE:
        return highscore.choose(cards, st, need)
    raise ValueError(f"unknown card strategy: {resolved!r}")


def _classic(cards, st, need):
    # Keep the classic call going through the module attribute so existing
    # tests can patch ``decision.strategy.plan``.
    return strategy.plan(cards, st, need)


def enhanced_reference(cards, st, need):
    """The enhanced planner used *inside* explicit E_s, never as the default."""
    return planner.plan(cards, dict(st, enhanced=True), need, Counter())
