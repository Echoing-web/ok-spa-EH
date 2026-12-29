"""Session-scoped background mute and observation-only game sound controls.

The background mute toggle defaults off and is saved to
``configs/sound/settings.json``.  It mutes only the game process's CoreAudio
sessions while another window is in the foreground and restores each
session's original state when the game comes back, the toggle is disabled, or
the page/app closes.  It never touches other applications' audio.

Prompt observation also defaults off.  It captures only the game process's
loopback audio (no recordings, no uploads, no process IDs or timestamps in the
saved sample file), stores spectral features/statistics locally and never
sends keyboard or mouse input or feeds back into any task decision.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from src.config_guard import atomic_write_json, backup_corrupt_json
from src.game_mute import GameMute
from src.sound_observer import SoundObserver, clear_active_observer, set_active_observer

logger = logging.getLogger(__name__)

SETTINGS_VERSION = 1
SETTINGS_FILENAME = "settings.json"
SAMPLES_FILENAME = "combat_audio.json"


def default_sound_folder() -> Path:
    """Sound preferences/samples live beside the app's runtime configs."""
    folder = ""
    try:
        from ok import og

        config = getattr(getattr(og, "app", None), "config", None)
        if isinstance(config, dict):
            folder = str(config.get("config_folder") or "")
    except Exception:
        folder = ""
    if not folder:
        try:
            from ok.util.config import Config

            folder = str(getattr(Config, "config_folder", "") or "")
        except Exception:
            folder = ""
    return Path(folder or "configs") / "sound"


class SoundPreferences:
    """Failure-isolated persistence for the two opt-in sound switches."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else default_sound_folder() / SETTINGS_FILENAME
        self._background_mute = False
        self._observe_prompts = False
        self.warning = ""
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (json.JSONDecodeError, UnicodeDecodeError):
            backup_corrupt_json(self.path)
            self.warning = "corrupt"
            logger.warning("unreadable sound settings; using defaults")
            return
        except OSError:
            self.warning = "unreadable"
            return
        if not isinstance(raw, dict):
            self.warning = "invalid"
            return
        self._background_mute = raw.get("background_mute") is True
        self._observe_prompts = raw.get("observe_prompts") is True

    def _save(self) -> None:
        try:
            atomic_write_json(self.path, {
                "version": SETTINGS_VERSION,
                "background_mute": bool(self._background_mute),
                "observe_prompts": bool(self._observe_prompts),
            })
            self.warning = ""
        except OSError:
            self.warning = "unwritable"
            logger.warning("could not save sound settings; keeping in memory")

    @property
    def background_mute(self) -> bool:
        return self._background_mute

    @property
    def observe_prompts(self) -> bool:
        return self._observe_prompts

    def set_background_mute(self, enabled: bool) -> None:
        self._background_mute = bool(enabled)
        self._save()

    def set_observe_prompts(self, enabled: bool) -> None:
        self._observe_prompts = bool(enabled)
        self._save()


def _window_pid(hwnd: int) -> int:
    try:
        import win32process

        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        return int(pid or 0)
    except Exception:
        pass
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
        user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
        user32.GetWindowThreadProcessId(ctypes.c_void_p(int(hwnd)), ctypes.byref(pid))
        return int(pid.value or 0)
    except Exception:
        return 0


def _is_foreground(hwnd: int, window=None) -> bool:
    try:
        if window is not None and callable(getattr(window, "is_foreground", None)):
            return bool(window.is_foreground())
    except Exception:
        return False
    try:
        import win32gui

        foreground = int(win32gui.GetForegroundWindow() or 0)
        if not foreground:
            return False
        if foreground == hwnd:
            return True
        try:
            root = int(win32gui.GetAncestor(foreground, 2) or 0)
        except Exception:
            root = 0
        return root == hwnd
    except Exception:
        return False


def game_window_state(window=None) -> tuple[int, bool, bool]:
    """Return ``(pid, foreground, available)`` for the bound game window.

    Any unavailable or uncertain state returns ``(0, False, False)`` so the
    mute controller stays conservative and never mutes while the user plays.
    """
    if window is None:
        try:
            from ok import og

            executor = getattr(og, "executor", None)
            device = getattr(executor, "device_manager", None) or getattr(og, "device_manager", None)
            window = getattr(device, "hwnd_window", None)
        except Exception:
            window = None
    if window is None:
        return 0, False, False
    try:
        hwnd = int(getattr(window, "hwnd", 0) or 0)
    except (TypeError, ValueError):
        hwnd = 0
    if hwnd <= 0:
        return 0, False, False
    try:
        visible = bool(getattr(window, "visible", True))
        exists = getattr(window, "exists", True)
        if exists is False or not visible:
            return 0, False, False
    except Exception:
        return 0, False, False
    try:
        pid = _window_pid(hwnd)
    except Exception:
        return 0, False, False
    if pid <= 0:
        return 0, False, False
    try:
        foreground = _is_foreground(hwnd, window)
    except Exception:
        return 0, False, False
    return pid, foreground, True


class SoundController:
    """Owns the mute service, optional loopback capture and observer lifecycle."""

    def __init__(
        self,
        folder: Path | str | None = None,
        settings: SoundPreferences | None = None,
        *,
        mute=None,
        observer=None,
        capture=None,
        thread_factory=None,
    ):
        self.folder = Path(folder) if folder is not None else default_sound_folder()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.settings = settings if settings is not None else SoundPreferences(self.folder / SETTINGS_FILENAME)
        self.mute = mute if mute is not None else GameMute()
        self.observer = observer if observer is not None else SoundObserver(folder=self.folder)
        self._capture_fn = capture
        self._thread_factory = thread_factory or (lambda target, name: threading.Thread(target=target, name=name, daemon=True))
        self._thread = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._observing_pid = 0
        self._failed_pid = 0
        self.error = ""
        self.hint = ""
        self.mute_error = ""
        self._closed = False

    # -- settings ------------------------------------------------------------
    def set_background_mute(self, enabled: bool) -> None:
        self.settings.set_background_mute(bool(enabled))
        if not enabled:
            self._safe_tick_mute(0, False)

    def set_observe_prompts(self, enabled: bool) -> None:
        self.settings.set_observe_prompts(bool(enabled))
        if not enabled:
            self._stop_observation(clear_error=True)

    def clear_samples(self) -> None:
        self._stop_observation(clear_error=True)
        with self._lock:
            self.observer.clear_samples()
        self.settings.set_observe_prompts(False)

    # -- mute ----------------------------------------------------------------
    def _safe_tick_mute(self, pid: int, mute: bool) -> None:
        try:
            self.mute.tick(pid, mute)
        except Exception as exc:
            self.mute_error = f"后台静音不可用：{type(exc).__name__}"
            return
        self.mute_error = str(getattr(self.mute, "last_error", "") or "")

    # -- observation ---------------------------------------------------------
    def _load_capture(self):
        if self._capture_fn is not None:
            return self._capture_fn
        try:
            from src.game_loopback import capture

            return capture
        except Exception as exc:
            self.error = f"游戏音频不可用：{type(exc).__name__}"
            return None

    def _listen(self, pid: int, capture_fn) -> None:
        error = ""
        try:
            capture_fn(pid, self._stop_event, self._feed)
            if not self._stop_event.is_set():
                error = "游戏音频流提前结束"
        except Exception as exc:
            if not self._stop_event.is_set():
                error = f"游戏音频不可用：{type(exc).__name__}"
                if str(exc):
                    error += f"（{str(exc)[:120]}）"
        finally:
            try:
                self.observer.stop()
            except Exception:
                pass
            clear_active_observer(self.observer)
            with self._lock:
                if error:
                    self.error = error
                    self._failed_pid = pid
                self._observing_pid = 0

    def _feed(self, pcm, rate) -> None:
        if self._stop_event.is_set():
            return
        try:
            self.observer.feed(pcm, rate)
        except Exception as exc:
            with self._lock:
                self.error = f"声音样本处理失败：{type(exc).__name__}"

    def _stop_observation(self, *, clear_error: bool = False) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(0.5)
            except Exception:
                pass
        self._thread = None
        with self._lock:
            if self.observer.running:
                try:
                    self.observer.stop()
                except Exception:
                    pass
            self._observing_pid = 0
            if clear_error:
                self.error = ""
                self._failed_pid = 0
        clear_active_observer(self.observer)

    def _start_observation(self, pid: int) -> bool:
        capture_fn = self._load_capture()
        if capture_fn is None:
            with self._lock:
                self._failed_pid = pid
            return False
        self._stop_event = threading.Event()
        try:
            self.observer.start(pid)
        except Exception as exc:
            self.error = f"无法启动声音观察：{type(exc).__name__}"
            with self._lock:
                self._failed_pid = pid
            return False
        with self._lock:
            self._observing_pid = pid
            self.error = ""
            self._failed_pid = 0
        set_active_observer(self.observer)
        thread = self._thread_factory(
            target=lambda: self._listen(pid, capture_fn),
            name="SoundObserverCapture",
        )
        self._thread = thread
        thread.start()
        return True

    def tick(self, pid: int = 0, foreground: bool = True, window_available: bool = True) -> str:
        """Advance mute/observation state from the current window snapshot."""
        if self._closed:
            return self.status_text()
        try:
            pid = int(pid) if not isinstance(pid, bool) else 0
        except (TypeError, ValueError):
            pid = 0
        if not (0 < pid <= 0xFFFFFFFF):
            pid = 0
        mute_enabled = bool(self.settings.background_mute)
        want_mute = bool(mute_enabled and window_available and pid and not foreground)
        self._safe_tick_mute(pid if mute_enabled and window_available else 0, want_mute)

        observe_enabled = bool(self.settings.observe_prompts)
        self.hint = ""
        if observe_enabled and mute_enabled:
            self.hint = "请先关闭后台静音再观察声音"
        if not observe_enabled or mute_enabled or not window_available or not pid:
            self._stop_observation(clear_error=not observe_enabled or mute_enabled)
            if observe_enabled and mute_enabled:
                pass
            elif observe_enabled and not window_available:
                self.hint = "等待游戏窗口"
        else:
            with self._lock:
                failed = self._failed_pid == pid
                alive = self._thread is not None and self._thread.is_alive()
                current_pid = self._observing_pid
                running = bool(getattr(self.observer, "running", False))
            if not failed:
                if (not running or current_pid != pid or not alive) and not (
                    current_pid == pid and alive
                ):
                    self._start_observation(pid)
        return self.status_text()

    def status_text(self) -> str:
        if self.hint:
            return self.hint
        if self.mute_error and self.settings.background_mute and not self.settings.observe_prompts:
            return self.mute_error
        if self.error and self.settings.observe_prompts:
            return self.error + "\n" + self.observer.summary()
        return self.observer.summary()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._stop_observation(clear_error=True)
        self._safe_tick_mute(0, False)
        try:
            self.mute.close()
        except Exception:
            logger.debug("closing sound mute failed", exc_info=True)
        self._closed = True


__all__ = [
    "SETTINGS_FILENAME",
    "SoundController",
    "SoundPreferences",
    "default_sound_folder",
    "game_window_state",
]
