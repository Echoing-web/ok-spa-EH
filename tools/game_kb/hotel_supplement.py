"""导入《希尔伯特旅馆》本地补充资料库。

资料来自用户整理的 ``希尔伯特旅馆_完整资料库_*.zip``，解压在本机版本目录的
``supplements/`` 下，仓库里只保留导入代码，不包含资料原文或原始素材。
每张策划 CSV 的每一行整理为一个 ``hotel`` 类别的知识分块；原始素材只建立
路径索引，不复制、不内嵌。
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .textutil import clean_rich_text, normalize_newlines

HOTEL_DIR_PREFIX = "希尔伯特旅馆_完整资料库"


@dataclass(frozen=True)
class _Dataset:
    rel_path: str
    id_prefix: str
    topic: str
    key_fields: tuple[str, ...]
    title_fields: tuple[str, ...]
    decode_field: str | None = None


# 顺序即文档与分块的组织顺序。主键字段均已在 2026-12-24 的资料中核对；分步奖励
# 的入口 ID 不唯一，必须与步数组合。
_DATASETS: tuple[_Dataset, ...] = (
    _Dataset("00_素材索引.csv", "asset", "素材索引", ("_row",),
             ("_row", "类型", "原资料相对路径")),
    _Dataset("01_催化剂/01_全部催化剂_269条.csv", "catalyst", "催化剂", ("卡片ID",),
             ("名称", "卡片ID")),
    _Dataset("01_催化剂/02_卡池直接引用_78条.csv", "catalyst-pool", "催化剂卡池引用", ("卡片ID",),
             ("名称", "卡片ID")),
    _Dataset("01_催化剂/03_等级参数原始表.csv", "catalyst-level", "催化剂等级参数", ("Key",),
             ("Key", "ID", "GemID", "Index")),
    _Dataset("01_催化剂/04_重塑熔铸来源关系.csv", "catalyst-source", "催化剂重塑来源", ("卡片ID",),
             ("名称", "卡片ID")),
    _Dataset("01_催化剂/05_卡池原始映射.csv", "catalyst-map", "催化剂卡池映射", ("Key",),
             ("Key", "ID", "GroupID", "GemID")),
    _Dataset("02_随机事件及对白/01_事件目录.csv", "event", "事件目录", ("事件ID",),
             ("名称", "事件ID")),
    _Dataset("02_随机事件及对白/02_事件选项与结果对白.csv", "event-option", "事件选项", ("选项ID",),
             ("事件名称", "选项ID")),
    _Dataset("02_随机事件及对白/03_事件节点关系.csv", "event-node", "事件节点", ("节点ID",),
             ("事件名称", "节点ID", "节点类型")),
    _Dataset("02_随机事件及对白/04_完整对白.csv", "event-dialogue", "事件对白", ("对白ID",),
             ("对白ID", "说话者")),
    _Dataset("03_礼宾卡/01_礼宾卡名称效果.csv", "concierge", "礼宾卡", ("礼宾卡ID",),
             ("名称", "礼宾卡ID")),
    _Dataset("04_纪念品/01_纪念品名称效果.csv", "souvenir", "纪念品", ("纪念品ID",),
             ("名称", "纪念品ID")),
    _Dataset("05_旅馆层级房间路线/01_层级入口和难度.csv", "level-entry", "层级入口", ("入口ID",),
             ("层级", "难度", "入口ID")),
    _Dataset("05_旅馆层级房间路线/02_分步奖励和怪物.csv", "level-step", "层级步骤", ("入口ID", "步数"),
             ("入口ID", "层级", "难度", "步数")),
    _Dataset("06_商店奖励和会员特权/01_商品原始价格与候选名称.csv", "shop-product", "商店商品",
             ("商品ID",), ("商品ID", "商店类型", "组")),
    _Dataset("06_商店奖励和会员特权/02_会员特权节点.csv", "membership", "会员特权", ("节点ID",),
             ("名称", "节点ID")),
    _Dataset("08_玩法中文文本/旅馆相关中文文本.csv", "game-text", "玩法文本", ("Key",),
             ("Key", "TransInfo"), decode_field="TransInfo"),
)

_INFO_DOCS: tuple[tuple[str, str, str, str], ...] = (
    ("00_阅读我.txt", "hotel/info/readme", "资料库说明 · 阅读我", "总说明"),
    ("01_催化剂/README.txt", "hotel/info/catalyst-readme", "资料库说明 · 催化剂", "说明"),
)

_CJK_OR_WORD_RE = re.compile(r"[^\w.\-]+", flags=re.UNICODE)


def find_hotel_supplement(location: str | Path) -> Path | None:
    """在补充资料根目录中定位旅馆资料目录；也接受直接指向资料目录的路径。"""
    location = Path(location)
    if not location.is_dir():
        return None
    if (location / "00_素材索引.csv").is_file():
        return location
    candidates = sorted(
        child for child in location.iterdir()
        if child.is_dir()
        and child.name.startswith(HOTEL_DIR_PREFIX)
        and (child / "00_素材索引.csv").is_file()
    )
    if len(candidates) > 1:
        names = "、".join(child.name for child in candidates)
        raise ValueError(f"补充资料目录中存在多个旅馆资料库（{names}），请只保留一个或直接指定其中一个目录")
    return candidates[0] if candidates else None


def read_hotel_source_metadata(root: Path) -> dict[str, Any]:
    """读取解压时留下的可选来源信息；缺失或损坏时不影响索引。"""
    path = root / ".source.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _clean_cell(value: str) -> str:
    return clean_rich_text(normalize_newlines(value)).strip()


def _one_line(value: str, limit: int = 48) -> str:
    flat = " ".join(value.split())
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"


def _id_part(value: str) -> str:
    return _CJK_OR_WORD_RE.sub("_", value.strip()).strip("._") or "_"


def _read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if not header:
            raise ValueError(f"旅馆补充资料 CSV 缺少表头: {path}")
        if len(set(header)) != len(header):
            raise ValueError(f"旅馆补充资料 CSV 表头重复: {path}")
        rows: list[list[str]] = []
        for number, row in enumerate(reader, start=2):
            if len(row) != len(header):
                raise ValueError(
                    f"旅馆补充资料 CSV 列数不符: {path} 第 {number} 条（{len(row)} != {len(header)}）"
                )
            rows.append(row)
    return header, rows


def _cell_displays(header: list[str], row: list[str], decode_field: str | None) -> tuple[dict[str, str], bool]:
    """返回用于正文展示的单元格；原始值另存 meta，不能被清洗结果覆盖。"""
    displays: dict[str, str] = {}
    decoded_ok = True
    for name, raw in zip(header, row):
        value = raw
        if name == decode_field:
            try:
                parsed = json.loads(raw)
            except ValueError:
                decoded_ok = False
            else:
                if isinstance(parsed, str):
                    value = parsed
                else:
                    decoded_ok = False
        displays[name] = _clean_cell(value)
    return displays, decoded_ok


def _row_title(spec: _Dataset, displays: dict[str, str], row_number: int) -> str:
    parts = [spec.topic]
    for field in spec.title_fields:
        value = str(row_number) if field == "_row" else _one_line(displays.get(field, ""))
        if value:
            parts.append(value)
    return " · ".join(parts)


def _row_content(header: list[str], displays: dict[str, str]) -> str:
    return "\n".join(f"{name}: {displays.get(name) or '—'}" for name in header)


def add_hotel_supplement(writer: Any, root: str | Path) -> dict[str, Any]:
    """把旅馆补充资料写入知识库 ``writer``，返回 manifest 摘要与覆盖计数。"""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"旅馆补充资料目录不存在: {root}")
    provenance = read_hotel_source_metadata(root)
    info_count = 0
    row_count = 0

    for rel_path, chunk_id, title, _topic in _INFO_DOCS:
        path = root / rel_path
        if not path.is_file():
            raise FileNotFoundError(f"旅馆补充资料缺少说明文件: {path}")
        content = normalize_newlines(path.read_text(encoding="utf-8-sig")).strip()
        writer.add(
            id=chunk_id, category="hotel", subcategory="说明", title=title,
            source=f"{root.name}/{rel_path}", content=content or "（空文件）",
            meta={"dataset": rel_path, "kind": "info"},
        )
        info_count += 1

    for spec in _DATASETS:
        path = root / spec.rel_path
        if not path.is_file():
            raise FileNotFoundError(f"旅馆补充资料缺少数据文件: {path}")
        header, rows = _read_csv(path)
        missing_keys = [field for field in (*spec.key_fields, *spec.title_fields)
                        if field != "_row" and field not in header]
        if missing_keys:
            raise ValueError(f"旅馆补充资料 CSV 缺少列 {missing_keys}: {path}")
        seen_keys: set[str] = set()
        for row_number, row in enumerate(rows, start=1):
            raw = dict(zip(header, row))
            displays, decoded_ok = _cell_displays(header, row, spec.decode_field)
            key = "-".join(str(row_number) if field == "_row" else _id_part(raw[field])
                           for field in spec.key_fields)
            if key in seen_keys:
                raise ValueError(f"旅馆补充资料主键重复: {spec.rel_path} -> {key}")
            seen_keys.add(key)
            meta: dict[str, Any] = {
                "dataset": spec.rel_path,
                "row": row_number,
                "fields": raw,
            }
            if spec.decode_field is not None:
                meta["decoded_fields"] = {spec.decode_field: decoded_ok}
            writer.add(
                id=f"hotel/{spec.id_prefix}/{key}", category="hotel", subcategory=spec.topic,
                title=_row_title(spec, displays, row_number),
                source=f"{root.name}/{spec.rel_path}",
                content=_row_content(header, displays),
                meta=meta,
            )
            row_count += 1

    chunks = info_count + row_count
    manifest: dict[str, Any] = {
        "name": root.name,
        "chunks": chunks,
        "rows": row_count,
        "info_docs": info_count,
        "archive": str(provenance.get("archive") or ""),
        "archive_sha256": str(provenance.get("archive_sha256") or ""),
        "archive_files": provenance.get("files") if isinstance(provenance.get("files"), int) else None,
    }
    return {
        "manifest": manifest,
        "coverage": {
            "hotel_chunks": chunks,
            "hotel_csv_rows": row_count,
            "hotel_info_docs": info_count,
        },
    }
