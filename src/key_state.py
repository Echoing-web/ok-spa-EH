"""Passive, read-only keyboard state probing.

ok-script 3.0.31 only exposes input *sending*, not a public query for the
keys the user is physically holding.  Features that must observe the player
without injecting input (the manual axis reminder and route recording) query
Win32 ``GetAsyncKeyState`` instead.  The state returned by that call is
read-only: it never consumes or injects input, and the probe is injectable so
offline tests stay fully synthetic.
"""
from __future__ import annotations

import sys

HELD = 0x8000


def _system_probe():
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        function = ctypes.windll.user32.GetAsyncKeyState
        function.argtypes = [ctypes.c_int]
        function.restype = ctypes.c_short
        return function
    except Exception:
        return None


def held_codes(codes, probe=None):
    """Return the subset of virtual-key ``codes`` currently held down.

    Raises ``OSError`` when no system probe is available; callers must treat
    that as "cannot observe" and stop instead of guessing.
    """
    function = probe if probe is not None else _system_probe()
    if function is None:
        raise OSError("keyboard state probe unavailable")
    return frozenset(
        int(code) for code in codes if function(int(code)) & HELD
    )
