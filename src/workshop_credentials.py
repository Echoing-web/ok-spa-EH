"""Local credential storage for the workshop client.

A bearer token is kept in memory unless the user explicitly logs in with
``remember=True``.  When persisted it is encrypted with Windows DPAPI for the
current user (bound to the workshop origin); on other platforms the file is
created with mode 0600.  Files are named from a hash of the origin, never from
user input, and never contain the origin's token in exceptions or logs.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import tempfile
from pathlib import Path

from src.workshop_client import normalize_origin


class TokenStoreError(ValueError):
    """Credential storage could not be read or written safely."""


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, entropy: bytes, *, protect: bool) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32_func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    crypt32_func.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.c_wchar_p, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_DataBlob),
    ]
    crypt32_func.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buffer = ctypes.create_string_buffer(data, len(data))
    incoming = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    entropy_buffer = ctypes.create_string_buffer(entropy, len(entropy))
    entropy_blob = _DataBlob(
        len(entropy), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_char)),
    )
    outgoing = _DataBlob()
    description = "ok-spa workshop token" if protect else None
    if not crypt32_func(
        ctypes.byref(incoming), description, ctypes.byref(entropy_blob),
        None, None, 0, ctypes.byref(outgoing),
    ):
        error = ctypes.get_last_error()
        raise OSError(error, "Windows DPAPI operation failed")
    try:
        return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        kernel32.LocalFree(outgoing.pbData)


def _default_protect(data: bytes, entropy: bytes) -> bytes:
    return _dpapi(data, entropy, protect=True)


def _default_unprotect(data: bytes, entropy: bytes) -> bytes:
    return _dpapi(data, entropy, protect=False)


class TokenStore:
    """Persist one workshop session token per origin in a dedicated folder."""

    def __init__(self, folder, origin: str, *, protect=None, unprotect=None):
        self.folder = Path(folder)
        self.origin = normalize_origin(origin)
        self.entropy = self.origin.encode("utf-8")
        if os.name == "nt":
            self._protect = protect or _default_protect
            self._unprotect = unprotect or _default_unprotect
            self._sealed = True
        else:
            self._protect = protect
            self._unprotect = unprotect
            self._sealed = callable(self._protect) and callable(self._unprotect)

    @property
    def filename(self) -> str:
        return hashlib.sha256(self.origin.encode("utf-8")).hexdigest()[:20] + ".bin"

    @property
    def path(self) -> Path:
        return self.folder / self.filename

    def save(self, token: str) -> None:
        if not isinstance(token, str) or not token or len(token) > 512:
            raise TokenStoreError("工坊会话令牌无效")
        raw = token.encode("ascii", errors="strict")
        if self._sealed:
            try:
                payload = self._protect(raw, self.entropy)
            except Exception as error:
                raise TokenStoreError("无法安全保存工坊登录状态") from error
        else:
            payload = raw
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{self.filename}.", suffix=".tmp", dir=str(self.folder),
            )
            temp_path = Path(temp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                if os.name != "nt":
                    try:
                        os.chmod(temp_path, 0o600)
                    except OSError:
                        pass
                os.replace(temp_path, self.path)
            except BaseException:
                try:
                    temp_path.unlink()
                except OSError:
                    pass
                raise
        except TokenStoreError:
            raise
        except OSError as error:
            raise TokenStoreError("无法保存工坊登录状态") from error

    def load(self) -> str:
        try:
            if self.path.stat().st_size > 4096:
                return ""
            payload = self.path.read_bytes()
        except OSError:
            return ""
        if not payload:
            return ""
        if self._sealed:
            try:
                raw = self._unprotect(payload, self.entropy)
            except Exception:
                return ""
        else:
            raw = payload
        try:
            token = raw.decode("ascii")
        except (UnicodeDecodeError, AttributeError):
            return ""
        if len(token) > 512 or not token.isprintable():
            return ""
        return token

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            return
