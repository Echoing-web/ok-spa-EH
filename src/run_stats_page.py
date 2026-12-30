"""Read-only Run Statistics page.

The page only reads ``reports/run_stats/runs.json`` through
:mod:`src.run_stats`; it never starts a task, never writes game state and
never claims a reward.  Aggregates are grouped by task and scope, and any
amount the run could not observe stays ``None`` so the page can print
"unknown" instead of an estimate.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QSizePolicy, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Card, Label, Table
from ok.ui.qt.widget.CustomTab import CustomTab

from src import run_stats
from src.ui_page_parts import EmptyState, MetricStrip, NoteCallout, PageHeader, SectionHeader
from src.ui_text import tr as _tr

UNKNOWN = "—"


def _duration(value):
    if value is None:
        return UNKNOWN
    return f"{float(value):.1f}s"


def _amounts(amounts):
    if not amounts:
        return UNKNOWN
    parts = []
    for name, amount in amounts.items():
        parts.append(f"{name}: {UNKNOWN}" if amount is None else f"{name}: {amount:g}")
    return "  ".join(parts)


_KIND_LABELS = {
    run_stats.DETAIL_KIND_TRAINING: ("历练副本", "Training dungeon"),
    run_stats.DETAIL_KIND_MATERIAL: ("历练材料", "Training material"),
    run_stats.DETAIL_KIND_HOTEL_ROOM: ("旅馆房间", "Hotel room"),
    run_stats.DETAIL_KIND_HOTEL_DOOR: ("旅馆找门", "Hotel door search"),
    run_stats.DETAIL_KIND_HOTEL_RENEW: ("旅馆续期", "Hotel renewal"),
    run_stats.DETAIL_KIND_HOTEL_STAMINA: ("旅馆体力", "Hotel stamina"),
}

_UNIT_LABELS = {
    "runs": ("局", "runs"),
    "items": ("个", "items"),
    "rooms": ("间", "rooms"),
    "times": ("次", "times"),
    "points": ("点", "points"),
}


def _kind_label(kind):
    zh, en = _KIND_LABELS.get(kind, (kind, kind))
    return _tr(zh, en)


def _unit_label(unit):
    if not unit:
        return UNKNOWN
    zh, en = _UNIT_LABELS.get(unit, (unit, unit))
    return _tr(zh, en)


def _number(value):
    if value is None:
        return UNKNOWN
    return f"{round(float(value), 1):g}"


def _readable_time(value):
    """Show recorded timestamps as ``YYYY-MM-DD HH:MM:SS`` for reading."""
    text = str(value or "").strip()
    if not text:
        return UNKNOWN
    try:
        return datetime.fromisoformat(text).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text


def display_detail_rows(details):
    """Return the detail table rows as plain lists for tests and the page."""

    rows = []
    for row in details or ():
        if not isinstance(row, dict):
            continue
        rows.append([
            _readable_time(row.get("time")),
            row.get("task") or UNKNOWN,
            _kind_label(row.get("kind") or ""),
            row.get("name") or UNKNOWN,
            _number(row.get("count")),
            _unit_label(row.get("unit") or ""),
            _number(row.get("seconds")),
        ])
    return rows


def display_rows(records):
    """Return the table rows as plain lists; pure so tests need no widgets."""

    rows = []
    for group in run_stats.summarise(records):
        rows.append([
            group["task"] or UNKNOWN,
            group["scope"] or UNKNOWN,
            str(group["runs"]),
            str(group.get(run_stats.RESULT_COMPLETED, 0)),
            str(group.get(run_stats.RESULT_FAILED, 0)),
            str(group.get(run_stats.RESULT_STOPPED, 0)),
            _duration(group.get("avg_duration_s")),
            str(group.get("settled", 0)),
            _amounts(group.get("consumption")),
            _amounts(group.get("income")),
            ", ".join(group.get("unknown") or []) or "",
        ])
    return rows


_NUMERIC_COLUMNS = frozenset({2, 3, 4, 5, 6, 7, 8, 9})
_DETAIL_NUMERIC_COLUMNS = frozenset({4, 6})


class RunStatsPage(CustomTab):
    """A small custom tab that shows the local run history and exports it."""

    add_after_default_tabs = True

    @property
    def name(self):
        return _tr("运行统计", "Run Stats")

    def __init__(self, store=None):
        super().__init__()
        self.store = store if store is not None else run_stats.default_store()
        self._loaded = False
        self._build_ui()

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("runStatsContent")
        self.content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding,
        )
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        header = PageHeader(
            _tr("运行统计", "Run Stats"),
            _tr(
                "本地记录每次任务运行的结果、耗时与已知消耗收益；页面只读。",
                "Local history of each task run's result, duration and known costs and "
                "income; this page is read-only.",
            ),
            self.content,
        )
        self.status = Label("", "secondary", self.content, word_wrap=False)
        self.status.setObjectName("runStatsStatus")
        self.status.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        header.add_action(self.status)
        self.export_button = Button(
            _tr("导出 CSV", "Export CSV"), icon="export", variant="secondary",
            parent=self.content,
        )
        self.export_button.setObjectName("runStatsExport")
        self.export_button.clicked.connect(self.export)
        header.add_action(self.export_button)
        self.detail_export_button = Button(
            _tr("导出明细 CSV", "Export details CSV"), icon="download",
            variant="secondary", parent=self.content,
        )
        self.detail_export_button.setObjectName("runStatsDetailExport")
        self.detail_export_button.clicked.connect(self.export_details)
        header.add_action(self.detail_export_button)
        self.refresh_button = Button(
            _tr("刷新", "Refresh"), icon="refresh", variant="primary",
            parent=self.content,
        )
        self.refresh_button.setObjectName("runStatsRefresh")
        self.refresh_button.clicked.connect(self.refresh)
        header.add_action(self.refresh_button)
        root.addWidget(header)

        intro = NoteCallout(
            _tr(
                "每次任务运行会留下一条本地记录：任务、范围、开始与结束时间、结果、"
                "已核销领奖次数，以及已知的消耗与收益。这里只读，不会启动任务，也不会领奖或消费。"
                "无法观察到的数值显示为「—」而不是估算值；导出 CSV 不含账号、UID、"
                "识别原文、个人路径与截图。",
                "Each task run leaves one local row: task, scope, start and end time, "
                "result, settled reward claims, and the known consumption and income. "
                "This page is read-only: it never starts a task and never claims or spends "
                "anything. Amounts the run could not observe show as — instead of an "
                "estimate, and the CSV export contains no account, UID, recognised text, "
                "personal paths or screenshots.",
            ),
            self.content,
        )
        root.addWidget(intro)

        self.metrics = MetricStrip(self.content)
        self.metrics.setObjectName("runStatsMetrics")
        self.metrics.setVisible(False)
        root.addWidget(self.metrics)

        self.card = Card(self.content)
        self.card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(16, 12, 16, 14)
        card_layout.setSpacing(10)
        self.table_header = SectionHeader(
            _tr("按任务汇总", "Summary by task"), self.card,
        )
        card_layout.addWidget(self.table_header)
        self.table = Table(0, len(_COLUMNS), self.card)
        self.table.setObjectName("runStatsTable")
        self._compact_table_padding(self.table)
        self.table.setHorizontalHeaderLabels([_tr(zh, en) for zh, en in _COLUMNS])
        self._align_numeric_headers(self.table, _NUMERIC_COLUMNS)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        main_header = self.table.horizontalHeader()
        for column in range(len(_COLUMNS)):
            main_header.setSectionResizeMode(
                column,
                QHeaderView.ResizeMode.ResizeToContents
                if column in _NUMERIC_COLUMNS
                else QHeaderView.ResizeMode.Stretch,
            )
        card_layout.addWidget(self.table, 1)
        self.empty_label = EmptyState(
            "tasks",
            _tr("还没有运行记录", "No runs recorded yet"),
            _tr(
                "开始任意任务后，这里会按任务汇总每次运行的次数、耗时与已知消耗收益。",
                "Start any task and its runs, durations and known costs and income will "
                "be summarised here.",
            ),
            self.card,
        )
        self.empty_label.setObjectName("runStatsEmpty")
        card_layout.addWidget(self.empty_label, 1)
        root.addWidget(self.card, 3)

        self.detail_card = Card(self.content)
        self.detail_card.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding,
        )
        detail_layout = QVBoxLayout(self.detail_card)
        detail_layout.setContentsMargins(16, 12, 16, 14)
        detail_layout.setSpacing(10)
        detail_header = SectionHeader(
            _tr(
                "最近 500 条明细（副本 / 房间 / 收益）",
                "Latest 500 detail rows (dungeon / room / income)",
            ),
            self.detail_card,
        )
        self.detail_title = detail_header.title_label
        detail_layout.addWidget(detail_header)
        self.detail_table = Table(0, len(_DETAIL_COLUMNS), self.detail_card)
        self.detail_table.setObjectName("runStatsDetailTable")
        self._compact_table_padding(self.detail_table)
        self.detail_table.setHorizontalHeaderLabels(
            [_tr(zh, en) for zh, en in _DETAIL_COLUMNS]
        )
        self._align_numeric_headers(self.detail_table, _DETAIL_NUMERIC_COLUMNS)
        self.detail_table.setWordWrap(False)
        self.detail_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.detail_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.detail_table.verticalHeader().setVisible(False)
        self.detail_table.verticalHeader().setDefaultSectionSize(36)
        self.detail_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.detail_table.horizontalHeader().setStretchLastSection(True)
        detail_layout.addWidget(self.detail_table, 1)
        self.detail_empty_label = EmptyState(
            "history",
            _tr("暂无明细记录", "No detail rows yet"),
            _tr(
                "运行任务后，副本、房间与收益明细会显示在这里。",
                "Dungeon, room and income rows appear here after tasks run.",
            ),
            self.detail_card,
        )
        self.detail_empty_label.setObjectName("runStatsDetailEmpty")
        detail_layout.addWidget(self.detail_empty_label, 1)
        root.addWidget(self.detail_card, 2)

    @staticmethod
    def _compact_table_padding(table):
        # The report has many numeric columns; slimmer padding keeps them on one row.
        table.setStyleSheet(
            table.styleSheet()
            + " QTableView::item { padding: 0 6px; }"
            " QHeaderView::section { padding: 6px 6px; }"
        )

    @staticmethod
    def _align_numeric_headers(table, numeric_columns):
        for column in numeric_columns:
            item = table.horizontalHeaderItem(column)
            if item is not None:
                item.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )

    # -- data -----------------------------------------------------------------
    def refresh(self) -> None:
        records = self.store.records()
        rows = display_rows(records)
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, text in enumerate(row):
                item = QTableWidgetItem(str(text))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled
                              | Qt.ItemFlag.ItemIsSelectable)
                if column in _NUMERIC_COLUMNS:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                else:
                    item.setToolTip(str(text))
                self.table.setItem(index, column, item)
        details = run_stats.recent_details(records)
        detail_rows = display_detail_rows(details)
        self.detail_table.setRowCount(0)
        self.detail_table.setRowCount(len(detail_rows))
        for index, row in enumerate(detail_rows):
            for column, text in enumerate(row):
                item = QTableWidgetItem(str(text))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled
                              | Qt.ItemFlag.ItemIsSelectable)
                if column in _DETAIL_NUMERIC_COLUMNS:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                self.detail_table.setItem(index, column, item)
        self.table.setVisible(bool(rows))
        self.empty_label.setVisible(not rows)
        self.detail_table.setVisible(bool(detail_rows))
        self.detail_empty_label.setVisible(not detail_rows)
        groups = run_stats.summarise(records)
        if groups:
            self.metrics.set_metrics([
                (_tr("任务组", "Task groups"), len(groups)),
                (_tr("总运行", "Total runs"), sum(int(g.get("runs", 0) or 0) for g in groups)),
                (_tr("完成", "Completed"), sum(int(g.get(run_stats.RESULT_COMPLETED, 0) or 0) for g in groups)),
                (_tr("失败", "Failed"), sum(int(g.get(run_stats.RESULT_FAILED, 0) or 0) for g in groups)),
                (_tr("停止", "Stopped"), sum(int(g.get(run_stats.RESULT_STOPPED, 0) or 0) for g in groups)),
            ])
        self.metrics.setVisible(bool(groups))
        self._loaded = True
        if rows:
            self.status.setText(
                _tr("共 {n} 组记录 · {m} 条明细", "{n} group(s) · {m} detail(s)")
                .format(n=len(rows), m=len(detail_rows))
            )
        elif detail_rows:
            self.status.setText(
                _tr("{m} 条明细", "{m} detail(s)").format(m=len(detail_rows))
            )
        else:
            self.status.setText(_tr("还没有运行记录", "No runs recorded yet"))

    def export(self):
        """Write the CSV next to the store and report where it went."""

        target = run_stats.export_default(self.store)
        if target is None:
            self.status.setText(_tr("导出失败：目录不可写", "Export failed: folder is not writable"))
            return None
        self.status.setText(
            _tr("已导出 {name}", "Exported {name}").format(name=Path(target).name)
        )
        return target

    def export_details(self):
        """Write the newest detail CSV next to the store and report where it went."""

        target = run_stats.export_details(self.store)
        if target is None:
            self.status.setText(_tr("导出失败：目录不可写", "Export failed: folder is not writable"))
            return None
        self.status.setText(
            _tr("已导出 {name}", "Exported {name}").format(name=Path(target).name)
        )
        return target

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded:
            self.refresh()


_COLUMNS = (
    ("任务", "Task"),
    ("范围", "Scope"),
    ("次数", "Runs"),
    ("完成", "Done"),
    ("失败", "Failed"),
    ("停止", "Stopped"),
    ("平均耗时", "Avg time"),
    ("已核销", "Settled"),
    ("消耗", "Consumed"),
    ("收益", "Income"),
    ("未知项", "Unknown"),
)

_DETAIL_COLUMNS = (
    ("记录时间", "Time"),
    ("任务", "Task"),
    ("类型", "Kind"),
    ("名称", "Name"),
    ("数量", "Count"),
    ("单位", "Unit"),
    ("耗时（秒）", "Seconds"),
)
