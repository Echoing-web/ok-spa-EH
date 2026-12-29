"""Password hashing, bearer tokens and thread-safe rate limiting.

The service stores only PBKDF2 password hashes and SHA-256 token digests.
Plain passwords and bearer tokens never appear in the database or logs.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque


PBKDF2_ITERATIONS = 210_000
TOKEN_BYTES = 32


def hash_password(password: str, *, salt: bytes | None = None,
                  iterations: int = PBKDF2_ITERATIONS) -> tuple[str, str]:
    if not isinstance(password, str):
        raise TypeError("password must be text")
    salt = secrets.token_bytes(16) if salt is None else bytes(salt)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return digest.hex(), salt.hex()


def verify_password(password: str, digest_hex: str, salt_hex: str,
                   *, iterations: int = PBKDF2_ITERATIONS) -> bool:
    if not isinstance(password, str):
        return False
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (TypeError, ValueError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def new_token() -> str:
    return secrets.token_hex(TOKEN_BYTES)


def token_hash(token: str) -> str:
    if not isinstance(token, str):
        raise ValueError("token must be text")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def valid_token_shape(token: str) -> bool:
    if not isinstance(token, str) or len(token) != TOKEN_BYTES * 2:
        return False
    return all(char in "0123456789abcdef" for char in token)


class RateLimiter:
    """In-process fixed-window limiter keyed by caller-supplied identity.

    A production deployment runs one service process per database; tests can
    inject ``clock`` and narrow windows to exercise the limit without sleeping.
    """

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._events: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, bucket: str, identity: str, *, limit: int, window: float) -> tuple[bool, int]:
        """Record one event if under ``limit``; return ``(allowed, retry_after)``."""
        now = float(self._clock())
        key = (str(bucket), str(identity))
        with self._lock:
            events = self._events[key]
            cutoff = now - window
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= max(1, int(limit)):
                retry = max(1, int(window - (now - events[0])) + (0 if now >= events[0] + window else 0))
                return False, retry
            events.append(now)
            # Drop empty buckets occasionally so a long-running process does
            # not keep identities that stopped calling the service.
            if len(self._events) > 4096:
                stale = [name for name, items in self._events.items() if not items]
                for name in stale:
                    self._events.pop(name, None)
            return True, 0
