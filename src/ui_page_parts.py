"""Shared layout pieces for ok-spa's custom pages.

The custom tabs are built on the ok-script kit (Card, Label, Button, Table);
these four small wrappers keep their page header, inline note, card heading
and empty state consistent without replacing any kit widget.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Card, Label, Pill
from ok.ui.qt.kit.icons import icon as kit_icon
from ok.ui.qt.kit.theme import theme


class PageHeader(QWidget):
    """Page title and optional subtitle on the left, page actions on the right."""

    def __init__(self, title: str, subtitle: str = "", parent=None, *,
                 badge: str = "", badge_tone: str = "neutral"):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(4)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self.title_label = Label(title, "display", self)
        title_row.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.badge = None
        if badge:
            self.badge = Pill(badge, badge_tone, self)
            title_row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        text.addLayout(title_row)
        self.subtitle_label = Label(subtitle, "secondary", self, word_wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        text.addWidget(self.subtitle_label)
        layout.addLayout(text, 1)

        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(8)
        layout.addLayout(self.actions, 0)

    def add_action(self, widget: QWidget) -> QWidget:
        self.actions.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        return widget


class NoteCallout(Card):
    """Quiet inset note for safety, privacy, or how-it-works explanations."""

    def __init__(self, text: str, parent=None, *, icon_name: str = "info",
                 tone: str = "neutral"):
        super().__init__(parent, look="inset")
        self._icon_name = icon_name
        self._tone = tone
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)
        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(18, 18)
        layout.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)
        self.text_label = Label(text, "secondary", self, word_wrap=True)
        self.text_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.text_label, 1)
        theme.changed.connect(self._refresh_icon)
        self._refresh_icon()

    def _refresh_icon(self) -> None:
        token = "warning" if self._tone == "warning" else "text_tertiary"
        pixmap = kit_icon(self._icon_name, token).pixmap(
            QSize(16, 16), self.devicePixelRatioF()
        )
        self.icon_label.setPixmap(pixmap)


class SectionHeader(QWidget):
    """Card heading row: title, optional count pill, then right-aligned actions."""

    def __init__(self, title: str, parent=None, *, count: str = ""):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.title_label = Label(title, "strong", self)
        layout.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.pill = Pill(count, "neutral", self)
        self.pill.setVisible(bool(count))
        layout.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)
        self.actions = QHBoxLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(6)
        layout.addLayout(self.actions)

    def set_count(self, text: str) -> None:
        self.pill.setText(text)
        self.pill.setVisible(bool(text))

    def add_action(self, widget: QWidget) -> QWidget:
        self.actions.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        return widget


class _IconBadge(QWidget):
    """Soft rounded tile holding a muted line icon for empty states."""

    def __init__(self, icon_name: str, parent=None):
        super().__init__(parent)
        self._icon_name = icon_name
        self.setFixedSize(52, 52)
        theme.changed.connect(self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tile = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(theme.color("border"), 1))
        painter.setBrush(theme.color("control"))
        painter.drawRoundedRect(tile, 14, 14)
        ratio = self.devicePixelRatioF()
        pixmap = kit_icon(self._icon_name, "text_secondary").pixmap(
            QSize(24, 24), ratio
        )
        width = pixmap.width() / ratio
        height = pixmap.height() / ratio
        painter.drawPixmap(
            (self.width() - width) / 2.0, (self.height() - height) / 2.0, pixmap
        )
        painter.end()


class EmptyState(QWidget):
    """Centered icon, title and explanation for an empty list or table."""

    def __init__(self, icon_name: str, title: str, description: str, parent=None):
        super().__init__(parent)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(10)
        layout.addStretch(1)
        layout.addWidget(_IconBadge(icon_name, self), 0, Qt.AlignmentFlag.AlignHCenter)
        self.title_label = Label(title, "subtitle", self)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)
        self.description_label = Label(description, "secondary", self, word_wrap=True)
        self.description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.description_label)
        layout.addStretch(1)


class _MetricDivider(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(1)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        theme.changed.connect(self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect().adjusted(0, 4, 0, -4), theme.color("separator"))
        painter.end()


class Divider(QWidget):
    """One-pixel separator between rows inside a card."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme.color("separator"))
        painter.end()


class MetricStrip(Card):
    """Compact inset strip of real summary numbers with captions above them."""

    def __init__(self, parent=None):
        super().__init__(parent, look="inset")
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(16, 10, 16, 10)
        self._layout.setSpacing(16)
        self._labels: list[tuple[Label, Label]] = []

    def set_metrics(self, metrics) -> None:
        """Replace the strip with ``[(caption, value), ...]`` pairs."""
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._labels = []
        for index, (caption, value) in enumerate(metrics):
            if index:
                self._layout.addWidget(_MetricDivider(self))
            cell = QWidget(self)
            box = QVBoxLayout(cell)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(2)
            caption_label = Label(caption, "caption", cell)
            value_label = Label(str(value), "title", cell)
            box.addWidget(caption_label)
            box.addWidget(value_label)
            self._layout.addWidget(cell, 1)
            self._labels.append((caption_label, value_label))

    def metric_count(self) -> int:
        return len(self._labels)