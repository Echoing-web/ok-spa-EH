"""Read-only observation of the keys the player is holding for the manual reminder.

Why this small adapter exists: ok-script 3.0.31 has no public API to observe
player keyboard/mouse state (its input layer only sends input; the project's
``src.qte.pressed_user_keys`` reads through the framework listener but covers
only keys the QTE task needs and not the mouse button).  The reminder must not
send input, so it only calls ``GetAsyncKeyState`` (a passive query) and never
touches the input backend.  The probe is injectable so tests stay synthetic.

The passive Win32 probe itself lives in :mod:`src.key_state` so route
recording can reuse it without importing the reminder.
"""
from __future__ import annotations

import threading

from src import key_state

# Keys the manual reminder follows, in the order a wrong press is reported.
KEY_CODES = {
    '1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34,
    'e': 0x45, 'q': 0x51, 'shift': 0x10, 'lmb': 0x01,
}
_HELD = key_state.HELD


def _system_probe():
    return key_state._system_probe()


def held_keys(probe=None):
    """Return the reminder keys currently held down as a frozenset.

    Raises ``OSError`` when no system probe is available; callers must treat
    that as "cannot observe" and stop guiding instead of guessing.
    """
    function = probe if probe is not None else _system_probe()
    if function is None:
        raise OSError('keyboard state probe unavailable')
    held = key_state.held_codes(KEY_CODES.values(), probe=function)
    return frozenset(name for name, code in KEY_CODES.items() if code in held)


class KeyMonitor:
    """Background key sampler that does not miss quick taps between task ticks.

    The reminder task refreshes its frame and team vision once per tick, which
    takes tens to over a hundred milliseconds; polling the keys only once at
    the end of each tick loses normal short key taps completely.  This small
    read-only thread samples ``GetAsyncKeyState`` every few milliseconds,
    remembers rising edges (presses) in order and exposes both the currently
    held keys and the presses since the previous call.  It never sends input.
    """

    def __init__(self, probe=None, interval=0.005):
        self._probe = probe if probe is not None else _system_probe()
        if self._probe is None:
            raise OSError('keyboard state probe unavailable')
        self._interval = max(0.001, float(interval))
        self._lock = threading.Lock()
        self._held = frozenset()
        self._pressed = []
        self._error = None
        self._stop = threading.Event()
        self._thread = None

    def poll(self):
        """Sample one frame of key state; public so tests can drive it directly."""
        try:
            held = frozenset(
                name for name, code in KEY_CODES.items()
                if int(self._probe(code)) & _HELD
            )
        except Exception as error:  # keep the task failing closed on probe errors
            with self._lock:
                self._error = error if isinstance(error, OSError) else OSError(str(error))
            raise self._error
        with self._lock:
            fresh = [name for name in KEY_CODES if name in held and name not in self._held]
            self._pressed.extend(fresh)
            self._held = held

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                try:
                    self.poll()
                except Exception:
                    return
                self._stop.wait(self._interval)

        self._thread = threading.Thread(target=loop, name='axis-key-monitor', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)

    def take(self):
        """Return ``(held, newly_pressed)`` and clear the pending presses."""
        with self._lock:
            if self._error is not None:
                raise OSError(str(self._error))
            pressed, self._pressed = self._pressed, []
            return self._held, pressed
