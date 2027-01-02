import ctypes
import logging
import os

import ok
import pyappify
from src.compat.ok_script import install as install_ok_compat
from src.config import config

_E_ACCESSDENIED = -2147024891  # 0x80070005: DPI awareness already set or denied
_PROCESS_PER_MONITOR_DPI_AWARE = 2


def configure_dpi_awareness() -> str:
    """Enable Per-Monitor V1 DPI awareness before Qt/ok-script reads metrics.

    Calls ``shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE)`` via
    an isolated ``ctypes.WinDLL`` instance so process-global ``ctypes.windll``
    prototypes are left untouched.  Returns ``'access-denied'`` on
    ``E_ACCESSDENIED`` (indicating awareness was already configured or the call
    was denied) without assuming which mode is active, falls back to
    ``user32.SetProcessDPIAware()`` when ``shcore`` is unavailable, and emits
    no log records before ``ok.OK`` configures logging.
    """
    if os.name != 'nt':
        return 'non-windows'
    try:
        shcore = ctypes.WinDLL('shcore')
        setter = shcore.SetProcessDpiAwareness
        setter.argtypes = [ctypes.c_int]
        setter.restype = ctypes.c_long
        hr = int(setter(_PROCESS_PER_MONITOR_DPI_AWARE))
        if hr == 0:
            return 'set'
        if hr == _E_ACCESSDENIED:
            return 'access-denied'
        return f'hresult:0x{hr & 0xFFFFFFFF:08X}'
    except Exception:
        try:
            user32 = ctypes.WinDLL('user32')
            fallback = user32.SetProcessDPIAware
            fallback.argtypes = []
            fallback.restype = ctypes.c_int
            return 'fallback' if fallback() else 'failed'
        except Exception:
            return 'failed'


def prepare_portable_runtime():
    """Promote the bundled launcher after updating an older portable install.

    Older pyappify updaters only replace files inside data/apps/<name>/.  The
    launcher shipped by pyappify 1.0.30 is copied up to the app directory on
    the next start.  Never pass guessed hashes for launchers from other apps.
    """
    if not pyappify.is_package_install():
        return
    try:
        pyappify.install_portable_launcher()
    except (OSError, RuntimeError, ValueError) as error:
        logging.warning('Could not add the portable launcher; the CMD still works. %s', error)


if __name__ == '__main__':
    configure_dpi_awareness()
    config = config
    prepare_portable_runtime()
    from src.butler_cli import is_extended_cli, main as butler_cli_main

    if is_extended_cli():
        raise SystemExit(butler_cli_main())
    # Must run before OK(config) reads windows_graphics_available() to choose
    # the default capture methods.  This only widens the probe on Win10 2004+.
    install_ok_compat()
    ok = ok.OK(config)
    # Mask saved/outgoing image copies by default; recognition still uses the
    # untouched live frames.  The facade preserves the startup order for
    # privacy, policies, MCP, update adapters and UI replacements.
    install_ok_compat(ok, rid=config.get('mirrorchyan_rid'))
    ok.start()
