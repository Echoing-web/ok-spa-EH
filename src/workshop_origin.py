"""Shared validation helpers for explicitly configured workshop origins."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_HTTPS_ORIGIN = re.compile(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?")
_LOOPBACK_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?")


def normalize_origin(origin: str) -> str:
    """Validate an explicitly configured origin and return it without a slash.

    Only HTTPS origins and loopback HTTP origins are accepted.  URL userinfo,
    paths, queries and fragments are rejected so a stored origin cannot smuggle
    credentials or arbitrary endpoints.
    """
    if not isinstance(origin, str):
        raise ValueError("workshop origin must be a string")
    value = origin.strip().rstrip("/")
    if not (_HTTPS_ORIGIN.fullmatch(value) or _LOOPBACK_ORIGIN.fullmatch(value)):
        raise ValueError("workshop origin must be HTTPS or loopback HTTP")
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("workshop origin has an invalid port") from error
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("workshop origin has an invalid port")
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        raise ValueError("workshop origin must not contain credentials or a path")
    return value


def is_loopback_origin(origin: str) -> bool:
    host = urlsplit(origin).hostname
    return host in {"127.0.0.1", "localhost", "::1"}
