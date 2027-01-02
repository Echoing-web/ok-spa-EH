"""Unicode-safe OpenCV image I/O helpers for Windows paths.

OpenCV's ``cv2.imread`` / ``cv2.imwrite`` pass paths through ANSI C APIs on
Windows and fail silently when a directory or filename contains non-ASCII
characters (for example Chinese folder or template names).  Using
``numpy.fromfile`` + ``cv2.imdecode`` and ``cv2.imencode`` + ``ndarray.tofile``
keeps arbitrary Unicode paths working without touching the working directory or
swallowing I/O errors.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import cv2
import numpy as np

__all__ = ["safe_imread", "safe_imwrite"]


def safe_imread(
    path: str | Path,
    flags: int = cv2.IMREAD_COLOR,
) -> np.ndarray | None:
    """Read an image from a ``str`` or ``Path``, including non-ASCII paths.

    Lets ``FileNotFoundError`` / ``PermissionError`` / ``OSError`` propagate so
    callers never mistake a missing or unreadable file for a silent failure.
    Returns ``None`` only when the file exists but cannot be decoded as an
    image (matching ``cv2.imdecode`` semantics).
    """
    file_path = Path(path)
    buffer = np.fromfile(str(file_path), dtype=np.uint8)
    if buffer.size == 0:
        return None
    return cv2.imdecode(buffer, flags)


def safe_imwrite(
    path: str | Path,
    img: np.ndarray,
    ext: str | None = None,
    params: Sequence[int] | None = None,
) -> bool:
    """Encode and write an image to a ``str`` or ``Path``, including non-ASCII paths.

    Raises ``ValueError`` when no image extension can be determined or encoding
    fails, and propagates ``OSError`` on filesystem write failures.
    """
    file_path = Path(path)
    suffix = ext if ext is not None else file_path.suffix
    suffix = str(suffix or "").strip()
    if not suffix:
        raise ValueError(f"cannot determine image extension for {file_path}")
    if not suffix.startswith("."):
        suffix = f".{suffix}"
    encode_params = list(params) if params is not None else []
    ok, encoded = cv2.imencode(suffix, img, encode_params)
    if not ok:
        raise ValueError(f"failed to encode image as {suffix}")
    file_path.parent.mkdir(parents=True, exist_ok=True)
    encoded.tofile(str(file_path))
    return True
