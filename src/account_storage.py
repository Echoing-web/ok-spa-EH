"""Per-account storage and the active-account marker.

When a verified switch (or an explicit selection) makes an account active, the
marker under ``<config_folder>/account_data/active.json`` names its opaque
storage key.  Task-profile checkpoints and resource ledgers are then written
under ``account_data/<key>/profiles`` instead of the legacy shared location, so
two accounts never share plan progress or a pending resource record.  A missing
marker keeps the old shared paths for existing single-account users.

Only masked identifiers are stored: the key is a SHA-256 prefix over the masked
phone pair and masked UID, never a full phone number or full UID.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Mapping

from src.config_guard import atomic_write_json, backup_corrupt_json

logger = logging.getLogger(__name__)

ACCOUNT_DATA_DIRNAME = "account_data"
ACTIVE_FILENAME = "active.json"
PROGRESS_FILENAME = "rotation_state.json"
PROFILES_DIRNAME = "profiles"
_KEY_RE = re.compile(r"^[0-9a-f]{16}$")


class AccountStorageError(ValueError):
    """The account storage marker is invalid or could not be written."""


def default_config_folder() -> Path:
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
    return Path(folder or "configs")


def default_account_root() -> Path:
    return default_config_folder() / ACCOUNT_DATA_DIRNAME


def storage_key(entry) -> str:
    """Stable 16-hex key derived from masked account identity only."""
    raw = f"{getattr(entry, 'phone', '')}|{getattr(entry, 'uid', '')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _validate_key(key: str) -> str:
    text = str(key or "").strip()
    if not _KEY_RE.match(text):
        raise AccountStorageError("账号存储标识无效")
    return text


def account_dir(key: str, *, root=None) -> Path:
    base = Path(root) if root is not None else default_account_root()
    return base / _validate_key(key)


def profile_dir_for_ledger(legacy_dir, *, root=None) -> Path:
    """Return the directory for plan progress/ledgers of the active account.

    ``root`` defaults to ``<config_folder>/account_data``.  ``legacy_dir`` is
    the old shared directory (normally ``<config_folder>/recovery``); when no
    active account is recorded the old directory is kept so existing progress
    and resource records stay reachable.
    """
    legacy = Path(legacy_dir)
    base = Path(root) if root is not None else (legacy.parent / ACCOUNT_DATA_DIRNAME)
    try:
        key = active_account_key(root=base)
    except AccountStorageError:
        raise
    if not key:
        return legacy
    target = base / key / PROFILES_DIRNAME
    target.mkdir(parents=True, exist_ok=True)
    return target


def active_account_path(*, root=None) -> Path:
    base = Path(root) if root is not None else default_account_root()
    return base / ACTIVE_FILENAME


def _read_marker(root=None) -> dict | None:
    path = active_account_path(root=root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, UnicodeDecodeError):
        backup_corrupt_json(path)
        raise AccountStorageError("当前账号记录已损坏；为避免串用进度，请先检查账号设置")
    except OSError as error:
        raise AccountStorageError(f"无法读取当前账号记录：{error}") from error
    if not isinstance(raw, dict) or not isinstance(raw.get("key"), str):
        raise AccountStorageError("当前账号记录格式无效；请重新选择账号")
    try:
        _validate_key(raw["key"])
    except AccountStorageError as error:
        raise AccountStorageError("当前账号记录格式无效；请重新选择账号") from error
    return raw


def active_account_key(*, root=None) -> str | None:
    marker = _read_marker(root=root)
    return marker["key"] if marker else None


def load_active_account(*, root=None) -> Mapping | None:
    return _read_marker(root=root)


def set_active_account(entry, *, root=None, now=None) -> dict:
    """Atomically record ``entry`` as the active account for data isolation."""
    key = storage_key(entry)
    timestamp = (
        datetime.fromtimestamp(float(now), timezone.utc)
        if now is not None else datetime.now(timezone.utc)
    ).isoformat(timespec="seconds")
    payload = {
        "key": key,
        "label": str(getattr(entry, "label", "") or ""),
        "uid": str(getattr(entry, "uid", "") or ""),
        "phone": str(getattr(entry, "phone", "") or ""),
        "profile": str(getattr(entry, "profile", "") or ""),
        "channel": str(getattr(entry, "channel", "") or ""),
        "server": str(getattr(entry, "server", "") or ""),
        "updated_at": timestamp,
    }
    try:
        atomic_write_json(active_account_path(root=root), payload)
    except OSError as error:
        raise AccountStorageError(f"无法写入当前账号记录：{error}") from error
    return payload


def clear_active_account(*, root=None) -> None:
    path = active_account_path(root=root)
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        raise AccountStorageError(f"无法清除当前账号记录：{error}") from error


@dataclass(frozen=True)
class RotationProgress:
    """Persistent schedule anchor and last rotated account key."""

    last_key: str = ""
    last_triggered_ts: float = 0.0
    armed_ts: float = 0.0
    last_result: str = ""

    @property
    def has_anchor(self) -> bool:
        return self.armed_ts > 0 or self.last_triggered_ts > 0

    @classmethod
    def from_payload(cls, payload: Mapping | None) -> "RotationProgress":
        if payload is None:
            return cls()
        if isinstance(payload, cls):
            return payload
        if not isinstance(payload, Mapping):
            return cls()
        last_key = str(payload.get("last_key") or "").strip()
        if last_key and not _KEY_RE.match(last_key):
            last_key = ""
        def _number(key):
            value = payload.get(key, 0.0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                return 0.0
            return float(value)
        return cls(
            last_key=last_key,
            last_triggered_ts=_number("last_triggered_ts"),
            armed_ts=_number("armed_ts"),
            last_result=str(payload.get("last_result") or "")[:120],
        )

    def payload(self) -> dict:
        return {
            "version": 1,
            "last_key": self.last_key,
            "last_triggered_ts": self.last_triggered_ts,
            "armed_ts": self.armed_ts,
            "last_result": self.last_result,
        }

    def with_triggered(self, key: str, now_ts: float, result: str = "ok") -> "RotationProgress":
        return RotationProgress(
            last_key=_validate_key(key) if key else self.last_key,
            last_triggered_ts=float(now_ts),
            armed_ts=0.0,
            last_result=result,
        )

    def with_result(self, key: str, result: str) -> "RotationProgress":
        return RotationProgress(
            last_key=_validate_key(key) if key else self.last_key,
            last_triggered_ts=self.last_triggered_ts,
            armed_ts=self.armed_ts,
            last_result=result,
        )

    def with_armed(self, now_ts: float) -> "RotationProgress":
        return RotationProgress(
            last_key=self.last_key,
            last_triggered_ts=self.last_triggered_ts,
            armed_ts=float(now_ts),
            last_result=self.last_result,
        )


class RotationProgressStore:
    """Crash-safe JSON persistence for :class:`RotationProgress`."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else (default_account_root() / PROGRESS_FILENAME)

    def load(self) -> RotationProgress:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return RotationProgress()
        except (json.JSONDecodeError, UnicodeDecodeError):
            backup_corrupt_json(self.path)
            logger.warning("unreadable rotation progress file %s; ignoring it", self.path)
            return RotationProgress()
        except OSError as error:
            logger.warning("could not read rotation progress file %s: %s", self.path, error)
            return RotationProgress()
        if not isinstance(raw, dict) or raw.get("version", 1) != 1:
            logger.warning("invalid rotation progress structure in %s; ignoring it", self.path)
            return RotationProgress()
        return RotationProgress.from_payload(raw)

    def save(self, progress: RotationProgress) -> None:
        if not isinstance(progress, RotationProgress):
            raise AccountStorageError("轮换运行状态无效")
        try:
            atomic_write_json(self.path, progress.payload())
        except OSError as error:
            raise AccountStorageError(f"无法写入轮换运行状态：{error}") from error
