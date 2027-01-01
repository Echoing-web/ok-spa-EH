"""Tile grids used by the Axis page.

The in-game reminder overlay already paints compact action tiles from the
local model; the editor page reuses that painting so a step looks the same
while editing and while playing.  The lists stay real ``QListWidget`` widgets
so selection, keyboard navigation and the existing page API keep working.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QListView, QListWidget, QListWidgetItem,
    QStyle, QStyledItemDelegate,
)

from ok.ui.qt.kit.theme import theme

from src.ui_text import tr as _tr

from .model import EMPTY, KINDS, Step, describe, number
from .overlay import avatar, paint_tile

GRID_W, GRID_H = 84, 90
EMPTY_HEIGHT = 112

STEP_ROLE = Qt.ItemDataRole.UserRole + 1
SLOT_ROLE = Qt.ItemDataRole.UserRole + 2
TEAM_ROLE = Qt.ItemDataRole.UserRole + 3
CAPTION_ROLE = Qt.ItemDataRole.UserRole + 4
PALETTE_ROLE = Qt.ItemDataRole.UserRole + 5


def tile_caption(step: Step) -> str | None:
    """Page label for an action tile; ``None`` keeps the overlay's default."""
    info = KINDS.get(step.kind)
    if step.kind == 'switch' or info is None:
        return None
    words = {
        'hold_skill': '长按技能',
        'charge': '蓄力',
        'gauge': '普攻到充满',
    }.get(step.kind, info.name)
    if step.seconds and step.kind != 'gauge':
        words += f'{number(step.seconds)}秒'
    return words


def _describe_step(step: Step, team, n: int | None = None) -> str:
    text = describe(step, team)
    if step.optional:
        text += _tr('（没亮就跳过）', ' (skip if dark)')
    if step.joined:
        text = '+' + text
    if n is not None:
        text = f'{n}. {text}'
    return text


class _TileDelegate(QStyledItemDelegate):
    def __init__(self, widget: 'TileList', *, selectable: bool):
        super().__init__(widget)
        self._widget = widget
        self._selectable = selectable

    def sizeHint(self, option, index):  # noqa: N802 - Qt override
        return QSize(GRID_W, GRID_H)

    def paint(self, painter, option, index):  # noqa: N802 - Qt override
        step = index.data(STEP_ROLE)
        if step is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not (option.state & QStyle.StateFlag.State_Enabled):
            painter.setOpacity(0.42)
        rect = QRectF(option.rect).adjusted(4.0, 3.0, -4.0, -3.0)
        slot = int(index.data(SLOT_ROLE) or 0)
        team = tuple(index.data(TEAM_ROLE) or ())
        caption = index.data(CAPTION_ROLE)
        paint_tile(
            painter, rect, step, slot, team,
            solid=True, caption=caption,
        )
        if self._selectable and index.row() == self._widget.currentRow():
            accent = theme.accent()
            radius = rect.width() * 0.14 + 1.0
            painter.setPen(QPen(accent, 2.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), radius, radius)
        if step.joined:
            # The overlay links joined tiles with a white/blue bridge; in a
            # wrapped grid a small blue tab on the left edge carries the cue.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#6EC8FF'))
            height = 10.0
            painter.drawRoundedRect(
                QRectF(rect.left() - 1.0, rect.center().y() - height / 2.0, 12.0, height),
                5.0, 5.0,
            )
            painter.setBrush(QColor('#10141F'))
            painter.drawEllipse(QRectF(rect.left() + 2.5, rect.center().y() - 1.75, 3.5, 3.5))
        painter.restore()


class TileList(QListWidget):
    """Wrapping grid of painted action cards with a dashed empty hint."""

    def __init__(self, parent=None, *, selectable: bool = True, placeholder: str = ''):
        super().__init__(parent)
        self._selectable = selectable
        self._placeholder = placeholder
        self.setObjectName('axisTileList')
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setGridSize(QSize(GRID_W, GRID_H))
        self.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
            if selectable else QAbstractItemView.SelectionMode.NoSelection
        )
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus if selectable else Qt.FocusPolicy.NoFocus
        )
        self.setCursor(Qt.CursorShape.PointingHandCursor if not selectable
                       else Qt.CursorShape.ArrowCursor)
        self.setItemDelegate(_TileDelegate(self, selectable=selectable))
        self.setStyleSheet(
            "QListWidget#axisTileList { background: transparent; border: none; outline: 0; }"
        )
        self.viewport().setStyleSheet("background: transparent;")
        self.setFixedHeight(EMPTY_HEIGHT)
        if selectable:
            self.currentRowChanged.connect(lambda _row: self.viewport().update())

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text
        self.viewport().update()

    def set_steps(self, section: str, steps, team) -> None:
        self.clear()
        display_slot = 0
        for index, step in enumerate(steps, 1):
            if step.kind == 'switch':
                display_slot = step.slot
            shown_slot = step.slot if step.kind == 'switch' else display_slot
            item = QListWidgetItem()
            item.setData(STEP_ROLE, step)
            item.setData(SLOT_ROLE, int(shown_slot))
            item.setData(TEAM_ROLE, tuple(team))
            item.setData(CAPTION_ROLE, tile_caption(step))
            item.setData(PALETTE_ROLE, False)
            item.setSizeHint(QSize(GRID_W, GRID_H))
            description = _describe_step(step, team, index)
            item.setText(description)
            item.setToolTip(description)
            if step.kind == 'switch':
                name = team[step.slot - 1] if 0 < step.slot <= len(team) else ''
                picture = avatar(name) if name and name != EMPTY else None
                if picture is not None:
                    item.setIcon(QIcon(picture.scaled(
                        26, 26, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )))
            self.addItem(item)
        self._sync_height()
        QTimer.singleShot(0, self, self._sync_height)

    def set_palette(self, team) -> None:
        self.clear()
        team = tuple(team or ())
        specs = []
        for slot in range(1, 5):
            name = team[slot - 1] if slot - 1 < len(team) and team[slot - 1] != EMPTY else ''
            specs.append((Step('switch', slot), slot, None))
        for kind, seconds in (
            ('skill', 0.0),
            ('hold_skill', 1.0),
            ('ultimate', 0.0),
            ('click_attack', 0.0),
            ('attack', 1.5),
            ('attack', 2.5),
            ('attack', 4.0),
            ('attack', 4.5),
            ('attack', 5.0),
            ('charge', 1.0),
            ('gauge', 0.0),
            ('dodge', 0.0),
            ('wait', 0.5),
        ):
            specs.append((Step(kind, 0, seconds), 0, tile_caption(Step(kind, 0, seconds))))
        for step, slot, caption in specs:
            item = QListWidgetItem()
            item.setData(STEP_ROLE, step)
            item.setData(SLOT_ROLE, int(slot))
            item.setData(TEAM_ROLE, team)
            item.setData(CAPTION_ROLE, caption)
            item.setData(PALETTE_ROLE, True)
            item.setSizeHint(QSize(GRID_W, GRID_H))
            description = describe(step, team)
            item.setText(description)
            item.setToolTip(_tr('点一下加到最后：', 'Click to append: ') + description)
            self.addItem(item)
        self._sync_height()
        QTimer.singleShot(0, self, self._sync_height)

    def _sync_height(self) -> None:
        count = self.count()
        if count == 0:
            target = EMPTY_HEIGHT
        else:
            width = max(GRID_W, self.viewport().width() or self.width())
            columns = max(1, width // GRID_W)
            rows = math.ceil(count / columns)
            target = rows * GRID_H + 8
        if self.minimumHeight() != target or self.maximumHeight() != target:
            self.setFixedHeight(target)

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._sync_height()

    def paintEvent(self, event):  # noqa: N802 - Qt override
        super().paintEvent(event)
        if self.count() or not self._placeholder:
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.viewport().rect()).adjusted(8.0, 8.0, -8.0, -8.0)
        if rect.width() <= 0 or rect.height() <= 0:
            painter.end()
            return
        path = QPainterPath()
        path.addRoundedRect(rect, 12.0, 12.0)
        painter.fillPath(path, theme.color('surface_alt'))
        pen = QPen(theme.color('border_strong'), 1.2, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        font = self.font()
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(theme.color('text_tertiary'))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._placeholder)
        painter.end()
