"""Read-only observation of the keys the player is holding for the manual reminder.

Why this small adapter exists: ok-script 3.0.31 has no public API to observe
player keyboard/mouse state (its input layer only sends input; the project's
``src.qte.pressed_user_keys`` reads through the framework listener but covers
only keys the QTE task needs and not the mouse button).  The reminder must not
send input, so it only calls ``GetAsyncKeyState`` (a passive query) and never
touches the input backend.  The probe is injectable so tests stay synthetic.
"""
from __future__ import annotations

import sys

# Keys the manual reminder follows, in the order a wrong press is reported.
KEY_CODES = {
    '1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34,
    'e': 0x45, 'q': 0x51, 'shift': 0x10, 'lmb': 0x01,
}
_HELD = 0x8000


def _system_probe():
    if sys.platform != 'win32':
        return None
    try:
        import ctypes
        function = ctypes.windll.user32.GetAsyncKeyState
        function.argtypes = [ctypes.c_int]
        function.restype = ctypes.c_short
        return function
    except Exception:
        return None


def held_keys(probe=None):
    """Return the reminder keys currently held down as a frozenset.

    Raises ``OSError`` when no system probe is available; callers must treat
    that as "cannot observe" and stop guiding instead of guessing.
    """
    function = probe if probe is not None else _system_probe()
    if function is None:
        raise OSError('keyboard state probe unavailable')
    return frozenset(name for name, code in KEY_CODES.items() if function(code) & _HELD)
