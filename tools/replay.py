"""Offline replay CLI (issue #22).

Usage:
    .venv\\Scripts\\python.exe tools\\replay.py --help
    .venv\\Scripts\\python.exe tools\\replay.py FRAMES_OR_VIDEO --flow estate --text

Feeds an image directory or video file through the existing readers/runners with fake
sessions.  It never sends real mouse/keyboard input, never launches the game and never
writes configs/.  See ``src/replay.py`` for input formats, output schema, privacy rules
and how to create/update regression baselines.  Replay is not live-game verification.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.replay import main  # noqa: E402  (path bootstrap must run first)

if __name__ == "__main__":
    raise SystemExit(main())
