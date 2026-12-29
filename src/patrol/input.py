"""Passive WASD observation for route recording."""
from __future__ import annotations

from src.key_state import held_codes

# Virtual-key codes (Win32) for the game's movement keys.
MOVEMENT_CODES = (
    ("W", 0x57),
    ("A", 0x41),
    ("S", 0x53),
    ("D", 0x44),
)


def held_movement(probe=None):
    """Return held movement directions in canonical W, A, S, D order."""
    held = held_codes((code for _, code in MOVEMENT_CODES), probe=probe)
    return tuple(key for key, code in MOVEMENT_CODES if code in held)
