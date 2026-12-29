"""Local, per-account storage for Silver Palace gacha history."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from src import gacha_analysis
from src.config_guard import atomic_write_json

STORE_VERSION = 1
GAP_FIELDS = ("page", "total", "reason", "missing_min", "missing_max", "cut")


class GachaStoreError(RuntimeError):
    pass


def default_directory() -> Path:
    return Path(__file__).resolve().parent.parent / "reports" / "gacha"


def _normalise_gap(gap, *, prefix: str = "") -> dict:
    if not isinstance(gap, dict):
        raise GachaStoreError(f"{prefix}暂存进度格式无效。")
    raw_values = [gap.get(key, default) for key, default in (
        ("page", 1), ("total", 0), ("missing_min", 0), ("missing_max", 0),
    )]
    if any(isinstance(value, bool) for value in raw_values):
        raise GachaStoreError(f"{prefix}暂存进度格式无效。")
    try:
        page, total, missing_min, missing_max = (int(value) for value in raw_values)
    except (TypeError, ValueError) as exc:
        raise GachaStoreError(f"{prefix}暂存进度格式无效。") from exc
    if page < 1 or total < 0 or missing_min < 0 or missing_max < missing_min:
        raise GachaStoreError(f"{prefix}暂存进度格式无效。")
    reason = str(gap.get("reason") or "").strip()[:200]
    return {
        "page": page, "total": total, "reason": reason,
        "missing_min": missing_min, "missing_max": missing_max,
        "cut": bool(gap.get("cut", True)),
    }


class GachaStore:
    """One JSON file per UID under ``reports/gacha``.

    The UID is part of the file name but the file itself is only a local
    record. Nothing here reads game credentials or contacts the network.
    Incomplete in-game imports are kept under a separate ``partial`` map so a
    half-read pool is marked ``没读全`` until a later import completes it.
    """

    def __init__(self, directory: Path | str | None = None):
        self.directory = Path(directory) if directory else default_directory()

    def _path(self, uid: str) -> Path:
        text = str(uid).strip()
        if not re.fullmatch(rf"[0-9A-Za-z_-]{{1,{gacha_analysis.MAX_UID_LENGTH}}}", text):
            raise GachaStoreError("UID 格式无效。")
        return self.directory / f"records_{text}.json"

    def _validated(self, uid: str, records, *, prefix: str = "") -> list[dict]:
        try:
            return gacha_analysis.normalise_records(str(uid).strip(), records)
        except gacha_analysis.GachaFormatError as exc:
            raise GachaStoreError(f"{prefix}{exc}") from exc

    def accounts(self) -> list[str]:
        rows: list[tuple[str, str]] = []
        if not self.directory.exists():
            return []
        for path in self.directory.glob("records_*.json"):
            uid = path.stem.removeprefix("records_")
            try:
                self._path(uid)
            except GachaStoreError:
                continue
            updated_at = ""
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and str(data.get("uid") or "") == uid:
                    updated_at = str(data.get("updated_at") or "")
            except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
                pass
            # Keep unreadable or malformed files visible as accounts so the
            # page can explain the problem and let the user remove the file.
            # load(uid) performs the authoritative validation.
            rows.append((updated_at, uid))
        rows.sort(reverse=True)
        return [uid for _, uid in rows]

    def _read_document(self, uid: str) -> tuple[list[dict], dict[str, dict]]:
        path = self._path(uid)
        if not path.exists():
            return [], {}
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeError as exc:
            raise GachaStoreError("本机抽卡记录文件已损坏，未覆盖原文件。") from exc
        except OSError as exc:
            raise GachaStoreError(
                "读取本机抽卡记录失败，原文件未改动。请检查文件权限或是否被占用。"
            ) from exc
        try:
            data = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise GachaStoreError("本机抽卡记录文件已损坏，未覆盖原文件。") from exc
        if not isinstance(data, dict):
            raise GachaStoreError("本机抽卡记录内容异常，未覆盖原文件。")
        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int) or version != STORE_VERSION:
            raise GachaStoreError("本机抽卡记录版本无法识别，未覆盖原文件。")
        if str(data.get("uid")) != str(uid).strip() or not isinstance(data.get("records"), list):
            raise GachaStoreError("本机抽卡记录内容与账号不匹配。")
        prefix = "本机抽卡记录内容异常，未覆盖原文件："
        records = self._validated(uid, data["records"], prefix=prefix)
        partial = self._validated_partial(uid, data.get("partial"), prefix=prefix)
        return records, partial

    def _validated_partial(self, uid: str, raw, *, prefix: str = "") -> dict[str, dict]:
        if raw in (None, {}):
            return {}
        if not isinstance(raw, dict):
            raise GachaStoreError(f"{prefix}暂存进度格式无效。")
        partial: dict[str, dict] = {}
        for pool_id, entry in raw.items():
            pool_id = str(pool_id or "").strip()
            if not pool_id or len(pool_id) > gacha_analysis.MAX_POOL_ID_LENGTH:
                raise GachaStoreError(f"{prefix}暂存卡池无效。")
            if not isinstance(entry, dict) or not isinstance(entry.get("records"), list):
                raise GachaStoreError(f"{prefix}暂存进度格式无效。")
            records = self._validated(uid, entry["records"], prefix=prefix)
            if any(str(record.get("pool_id")) != pool_id for record in records):
                raise GachaStoreError(f"{prefix}暂存卡池与记录不一致。")
            partial[pool_id] = {
                "records": records,
                "gap": _normalise_gap(entry.get("gap"), prefix=prefix),
            }
        return partial

    def load(self, uid: str) -> list[dict]:
        return self._read_document(uid)[0]

    def partial(self, uid: str) -> dict[str, dict]:
        """Incomplete pools kept separate from complete records: ``{pool_id: {records, gap}}``."""
        return self._read_document(uid)[1]

    def partial_records(self, uid: str) -> list[dict]:
        partial = self.partial(uid)
        return [record for entry in partial.values() for record in entry["records"]]

    def load_with_partial(self, uid: str) -> tuple[list[dict], dict[str, dict]]:
        """Complete records merged with staged partial rows, plus the gap map."""
        records, partial = self._read_document(uid)
        staged = [record for entry in partial.values() for record in entry["records"]]
        if not staged:
            return records, partial
        merged, _inserted = gacha_analysis.merge_records(records, staged)
        return merged, partial

    def _write_document(self, uid: str, records: list[dict], partial: dict[str, dict]) -> None:
        path = self._path(uid)
        ordered = self._validated(uid, records)
        validated_partial = self._validated_partial(uid, partial)
        document = {
            "version": STORE_VERSION, "uid": str(uid).strip(),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "records": ordered,
        }
        if validated_partial:
            document["partial"] = validated_partial
        try:
            atomic_write_json(path, document)
        except OSError as exc:
            raise GachaStoreError("保存本机抽卡记录失败，请检查写入权限。") from exc

    def save(self, uid: str, records: list[dict], *, partial: dict[str, dict] | None = None) -> None:
        if partial is None:
            path = self._path(uid)
            partial = self._read_document(uid)[1] if path.exists() else {}
        self._write_document(uid, records, partial)

    def merge(self, uid: str, incoming: list[dict]) -> tuple[int, int]:
        incoming = self._validated(uid, incoming)
        existing, partial = self._read_document(uid)
        merged, inserted = gacha_analysis.merge_records(existing, incoming)
        if inserted or not self._path(uid).exists():
            self._write_document(uid, merged, partial)
        return inserted, len(merged)

    def set_partial(self, uid: str, pool_id: str, records: list[dict], gap: dict) -> tuple[int, int]:
        """Persist an incomplete pool's staged rows and gap marker.

        Staged rows from an earlier incomplete import are merged deterministically
        so the next import can fill in missing pages without losing what was read.
        Returns ``(new_rows, total_staged_rows_for_pool)``.
        """
        pool_id = str(pool_id or "").strip()
        if not pool_id:
            raise GachaStoreError("暂存卡池无效。")
        incoming = self._validated(uid, records)
        if any(str(record.get("pool_id")) != pool_id for record in incoming):
            raise GachaStoreError("暂存卡池与记录不一致。")
        clean_gap = _normalise_gap(gap)
        existing_records, partial = self._read_document(uid)
        previous = partial.get(pool_id, {}).get("records", [])
        merged, inserted = gacha_analysis.merge_records(previous, incoming)
        partial[pool_id] = {"records": merged, "gap": clean_gap}
        self._write_document(uid, existing_records, partial)
        return inserted, len(merged)

    def clear_partial(self, uid: str, pool_id: str | None = None) -> bool:
        path = self._path(uid)
        if not path.exists():
            return False
        existing, partial = self._read_document(uid)
        if pool_id is None:
            changed = bool(partial)
            partial = {}
        else:
            changed = str(pool_id) in partial
            partial.pop(str(pool_id), None)
        if changed:
            self._write_document(uid, existing, partial)
        return changed

    def export(self, uid: str, target: Path | str, records: list[dict] | None = None) -> Path:
        target = Path(target)
        records = self.load(uid) if records is None else records
        payload = gacha_analysis.build_export_payload(uid, records)
        try:
            atomic_write_json(target, payload)
        except OSError as exc:
            raise GachaStoreError("导出抽卡记录失败，请检查写入权限。") from exc
        return target

    def delete(self, uid: str) -> bool:
        path = self._path(uid)
        if not path.exists():
            return False
        try:
            path.unlink()
        except OSError as exc:
            raise GachaStoreError("删除本机抽卡记录失败，请检查文件占用与权限。") from exc
        return True
