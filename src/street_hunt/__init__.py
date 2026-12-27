"""Automatic street werewolf hunt (N1).

The package is a single foreground task domain: it locates a patrol point on
the city map, finds one of the disguised werewolf / wax corpse / banshee
targets, reveals it, hands the fight to the existing automatic combat input
and optionally claims a bounded number of rewards.  Every action is
fail-closed: unknown frames, unverified resolutions or unreadable claim
costs never lead to an input.
"""

from .model import HuntExit

__all__ = ["HuntExit"]
