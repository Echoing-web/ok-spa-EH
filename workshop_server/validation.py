"""Strict validation for workshop metadata and uploaded content.

Validation reuses the desktop client's public archive checker (ok-script's
``inspect_script_archive`` via :func:`src.workshop_client.verify_plugin_archive`)
and the local axis model via :mod:`src.workshop_axis`, so a production server
accepts exactly what the desktop client can safely consume.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import tempfile
from pathlib import Path

from workshop_server.errors import ValidationFailed

# Shared limits keep client and server in sync.
from src.workshop_client import (
    MAX_DATA_BYTES as _CLIENT_MAX_DATA_BYTES,
    MAX_PLUGIN_BYTES as _CLIENT_MAX_PLUGIN_BYTES,
    IntegrityError as _ClientIntegrityError,
    version_tuple,
    verify_plugin_archive,
)

MAX_PLUGIN_BYTES = _CLIENT_MAX_PLUGIN_BYTES
MAX_DATA_BYTES = _CLIENT_MAX_DATA_BYTES
MAX_COVER_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_REQUEST_BYTES = 16 * 1024 * 1024
MAX_COMMENT_BYTES = 500
MAX_REPORT_REASON = 200

SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
RESERVED = re.compile(r"con|prn|aux|nul|com[1-9]|lpt[1-9]")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,23}")
HEX64 = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
KINDS = {("plugin", 1), ("axis", 1)}
ALLOWED_LICENSES = frozenset({
    "AGPL-3.0-or-later", "GPL-3.0-or-later", "LGPL-3.0-or-later",
    "Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause", "MPL-2.0",
    "ISC", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0",
})
DEFAULT_LICENSE = "AGPL-3.0-or-later"


def load_json_strict(data: bytes):
    """Decode UTF-8 JSON rejecting duplicate keys, NaN/Infinity and bad UTF-8."""

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValidationFailed("JSON 含有重复字段")
            result[key] = value
        return result

    def invalid(_value):
        raise ValidationFailed("JSON 含有无效数字")

    try:
        return json.loads(
            data.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=invalid,
        )
    except ValidationFailed:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError, TypeError) as error:
        raise ValidationFailed("JSON 格式无效") from error


def _has_forbidden_chars(value: str, *, multiline: bool) -> bool:
    for char in value:
        code = ord(char)
        if char in "<>" or code == 0 or code == 127:
            return True
        if code < 32 and not (multiline and char in "\n\r\t"):
            return True
    return False


def text_field(value, name: str, maximum: int, *, required: bool = True,
               multiline: bool = False, default: str | None = None) -> str:
    if value is None and default is not None:
        value = default
    if not isinstance(value, str):
        raise ValidationFailed(f"{name}必须是文本")
    if len(value) > maximum:
        raise ValidationFailed(f"{name}最多 {maximum} 个字符")
    if required and not value.strip():
        raise ValidationFailed(f"{name}不能为空")
    if _has_forbidden_chars(value, multiline=multiline):
        raise ValidationFailed(f"{name}含有不允许的字符")
    return value.strip() if not multiline else value.strip()


def slug_field(value, *, required: bool = True) -> str:
    if not required and (value is None or value == ""):
        return ""
    value = text_field(value, "作品 ID", 64)
    lowered = value.lower()
    if (not SLUG.fullmatch(lowered) or lowered.startswith("oksp-")
            or RESERVED.fullmatch(lowered)):
        raise ValidationFailed("作品 ID 只能用小写字母、数字、下划线和连字符，且不能使用保留名")
    return lowered


def login_field(value) -> str:
    value = text_field(value, "用户名", 24)
    if not LOGIN.fullmatch(value):
        raise ValidationFailed("用户名需为 3–24 位字母、数字、点、下划线或连字符")
    return value


def version_field(value, name: str = "版本") -> str:
    value = text_field(value, name, 22)
    match = VERSION.fullmatch(value)
    if match is None:
        raise ValidationFailed(f"{name}格式应为 1.2.3")
    version_tuple(value)
    return value


def tags_field(value) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 8:
        raise ValidationFailed("标签最多 8 个")
    seen: list[str] = []
    for tag in value:
        if not isinstance(tag, str):
            raise ValidationFailed("标签必须是文本")
        cleaned = tag.strip()
        if not cleaned or len(cleaned) > 16 or _has_forbidden_chars(cleaned, multiline=False):
            raise ValidationFailed("标签无效")
        if not cleaned.isprintable():
            raise ValidationFailed("标签无效")
        if cleaned not in seen:
            seen.append(cleaned)
    return seen


def license_field(value) -> str:
    if value is None or value == "":
        return DEFAULT_LICENSE
    value = text_field(value, "许可证", 40)
    if value not in ALLOWED_LICENSES:
        raise ValidationFailed("许可证不在支持的 SPDX 列表内")
    return value


def password_field(value) -> str:
    if not isinstance(value, str) or not 8 <= len(value) <= 128:
        raise ValidationFailed("密码长度需为 8–128 个字符")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValidationFailed("密码不能包含控制字符")
    return value


def comment_body(value) -> str:
    body = text_field(value, "评论", MAX_COMMENT_BYTES, multiline=True)
    if len(body.splitlines()) > 12:
        raise ValidationFailed("评论最多 12 行")
    return body


def report_reason(value) -> str:
    return text_field(value, "举报原因", MAX_REPORT_REASON)


def decode_base64(value, name: str, *, maximum: int) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValidationFailed(f"{name}不能为空")
    # Reject whitespace and non-base64 characters before decoding; a valid
    # base64 string for ``maximum`` bytes is at most 4*ceil(max/3) chars.
    if len(value) > 4 * ((maximum + 2) // 3) + 4:
        raise ValidationFailed(f"{name}超过大小限制")
    try:
        data = base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError, binascii.Error) as error:
        raise ValidationFailed(f"{name}不是有效的 Base64") from error
    if not data:
        raise ValidationFailed(f"{name}不能为空")
    if len(data) > maximum:
        raise ValidationFailed(f"{name}超过大小限制")
    return data


def cover_content(content_b64, content_type: str | None) -> tuple[bytes, str] | None:
    if content_b64 in (None, ""):
        return None
    data = decode_base64(content_b64, "封面", maximum=MAX_COVER_BYTES)
    detected = _detect_image_type(data)
    if detected is None:
        raise ValidationFailed("封面仅支持 PNG、JPEG 或 WebP 图片")
    if content_type and content_type not in ("image/png", "image/jpeg", "image/webp"):
        raise ValidationFailed("封面类型无效")
    return data, detected


def _detect_image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _manifest_slug(content: bytes) -> str:
    """Cheaply read manifest.json from a plugin zip to derive/check its id."""
    import io
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            candidates = [
                name for name in archive.namelist()
                if name == "manifest.json"
                or (name.count("/") == 1 and name.endswith("/manifest.json"))
            ]
            if len(candidates) != 1:
                raise ValidationFailed("插件包必须包含唯一 manifest.json")
            info = archive.getinfo(candidates[0])
            if info.file_size > 64 * 1024:
                raise ValidationFailed("插件清单过大")
            manifest = load_json_strict(archive.read(info))
            file_name = manifest.get("file_name") if isinstance(manifest, dict) else None
            if not isinstance(file_name, str):
                raise ValidationFailed("插件清单缺少作品 ID")
            return slug_field(file_name)
    except ValidationFailed:
        raise
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError) as error:
        raise ValidationFailed("插件包不是有效的 ZIP") from error


def validate_content(kind: str, schema: int, slug: str, version: str,
                     content: bytes) -> tuple[str, str]:
    """Validate raw uploaded content; return ``(resolved_slug, sha256)``.

    For plugins the archive is checked against ok-script's public archive rules
    (paths, symlinks, duplicate case-folded names, manifest, entries).  For
    axis data the JSON shape and the local Axis model are checked.
    """
    if (kind, schema) not in KINDS:
        raise ValidationFailed("不支持的作品类型或格式")
    if kind == "plugin":
        if len(content) > MAX_PLUGIN_BYTES:
            raise ValidationFailed("插件包超过 8 MiB 限制")
        manifest_slug = _manifest_slug(content)
        if not slug:
            slug = manifest_slug
        if slug != manifest_slug:
            raise ValidationFailed("作品 ID 必须与插件清单 file_name 一致")
        with tempfile.TemporaryDirectory(prefix="oksp-ws-upload-") as folder:
            path = Path(folder) / "plugin.zip"
            path.write_bytes(content)
            try:
                verify_plugin_archive(
                    str(path), expected_id=slug, expected_version=version,
                )
            except (_ClientIntegrityError, ValueError) as error:
                raise ValidationFailed(str(error) or "插件包校验失败") from error
    else:
        if len(content) > MAX_DATA_BYTES:
            raise ValidationFailed("战斗轴数据超过 256 KiB 限制")
        document = load_json_strict(content)
        if (
            not isinstance(document, dict)
            or set(document) != {"kind", "schema", "data"}
            or document.get("kind") != kind
            or type(document.get("schema")) is not int
            or document.get("schema") != schema
            or not isinstance(document.get("data"), dict)
        ):
            raise ValidationFailed("数据作品格式与条目不一致")
        try:
            from src import workshop_axis
            workshop_axis.read(document["data"])
        except ValueError as error:
            raise ValidationFailed(str(error) or "战斗轴内容无效") from error
        if not slug:
            slug = "axis-" + hashlib.sha256(content).hexdigest()[:10]
        slug = slug_field(slug)
    return slug, hashlib.sha256(content).hexdigest()


def validate_metadata(payload) -> dict:
    if not isinstance(payload, dict):
        raise ValidationFailed("请求体必须是 JSON 对象")
    kind = payload.get("kind", "plugin")
    schema = payload.get("schema", 1)
    if not isinstance(kind, str) or type(schema) is not int or (kind, schema) not in KINDS:
        raise ValidationFailed("不支持的作品类型或格式")
    metadata = {
        "kind": kind,
        "schema": schema,
        "slug": slug_field(payload.get("slug", ""), required=False),
        "title": text_field(payload.get("title"), "标题", 48),
        "description": text_field(payload.get("description"), "说明", 1600, multiline=True),
        "category": text_field(payload.get("category"), "分类", 12),
        "version": version_field(payload.get("version"), "版本"),
        "minimum": version_field(payload.get("minimum", "1.0.0"), "最低助手版本"),
        "notes": text_field(payload.get("notes", ""), "更新说明", 500,
                            required=False, multiline=True, default=""),
        "tags": tags_field(payload.get("tags")),
        "license": license_field(payload.get("license")),
    }
    return metadata
