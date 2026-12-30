"""Card, cover and background-loading widgets for the workshop page.

The page renders works as a card grid (cover, title, author/type, tags, short
description, stats and an action button).  Cover images are optional: works
without one get a deterministic pastel placeholder painted locally.  Cover
downloads run in their own small thread pool so browsing stays responsive.
"""

from __future__ import annotations

import hashlib
import re

from PySide6.QtCore import QObject, QRectF, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import (
    QColor, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLayout, QSizePolicy, QWidget

from ok.ui.qt.kit import Button
from ok.ui.qt.kit.icons import icon as kit_icon
from ok.ui.qt.kit.theme import rgba, theme

CARD_RADIUS = 16
COVER_RADIUS = 13
CARD_COVER_HEIGHT = 148

# Pastel top/bottom gradients with a sun, hills and a skyline silhouette.
_PLACEHOLDERS = (
    ("#D7E6F6", "#F4F7FB", "#F2C9C1", "#8FB4E0", "#40597A"),
    ("#D8EDE5", "#F3F8F5", "#F3D6C4", "#93C7B1", "#3F6655"),
    ("#F6DEDC", "#FBF3F2", "#F6CFB4", "#E2A7A1", "#7B4641"),
    ("#E8E0F6", "#F6F3FB", "#F0C8D8", "#B5A1E0", "#54427A"),
    ("#F5EBD7", "#FAF6EE", "#F1D2A8", "#DFC28C", "#775B2D"),
)


def _stable_int(seed: str) -> int:
    return int(hashlib.sha1(str(seed or "work").encode("utf-8")).hexdigest()[:10], 16)


def elide_text(text: str, metrics, width: int, max_lines: int) -> str:
    """Elide plain text to ``max_lines`` lines within ``width`` pixels."""
    text = " ".join(str(text or "").split())
    if not text or width <= 0:
        return ""
    if max_lines <= 1:
        return metrics.elidedText(text, Qt.TextElideMode.ElideRight, width)
    # Keep Latin words intact where possible; CJK text falls back to per-char.
    tokens = re.findall(r"[A-Za-z0-9_@#./+\-]+|\s+|[^\s]", text)
    lines: list[str] = []
    current = ""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        candidate = current + token
        if metrics.horizontalAdvance(candidate) <= width or not current:
            if not current and metrics.horizontalAdvance(token) > width:
                # A single token wider than the line: break it by character.
                piece = ""
                for char in token:
                    if piece and metrics.horizontalAdvance(piece + char) > width:
                        break
                    piece += char
                consumed = len(piece)
                lines.append(piece)
                current = ""
                remainder = token[consumed:]
                if remainder:
                    tokens[index] = remainder
                    continue
                index += 1
                if len(lines) >= max_lines:
                    break
                continue
            current = candidate
            index += 1
        else:
            lines.append(current.rstrip())
            current = ""
            if len(lines) >= max_lines:
                break
            if token.isspace():
                index += 1
    if len(lines) < max_lines and current:
        lines.append(current.rstrip())
        current = ""
    truncated = index < len(tokens) or (len(lines) >= max_lines and bool(current))
    if len(lines) > max_lines:
        truncated = True
        lines = lines[:max_lines]
    if truncated and lines:
        last = lines[-1]
        while last and metrics.horizontalAdvance(last + "…") > width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return "\n".join(lines)


class ElidedLabel(QLabel):
    """A label that elides its text to one or more lines at the current width."""

    def __init__(self, text: str = "", parent=None, *, max_lines: int = 1,
                 color: str | None = None, bold: bool = False, pixel_size: int | None = None):
        super().__init__(parent)
        self._overflow = False
        self._card_hover = None
        self._full_text = ""
        self._max_lines = max(1, int(max_lines))
        self._width_lock = None
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        if pixel_size:
            font = self.font()
            font.setPixelSize(int(pixel_size))
            if bold:
                font.setBold(True)
            self.setFont(font)
        elif bold:
            font = self.font()
            font.setBold(True)
            self.setFont(font)
        if color:
            self.setStyleSheet(f"color: {color};")
        self.set_full_text(text)

    def full_text(self) -> str:
        return self._full_text

    def set_pixel_size(self, px: int) -> None:
        font = self.font()
        font.setPixelSize(int(px))
        self.setFont(font)
        self._relayout()

    def set_bold(self, bold: bool = True) -> None:
        font = self.font()
        font.setBold(bool(bold))
        self.setFont(font)
        self._relayout()

    def set_size(self, width: int, *, size_policy=None) -> None:
        self._width_lock = max(1, width)
        self.setMaximumWidth(self._width_lock)
        self._relayout()

    def set_full_text(self, text: str) -> None:
        self._full_text = " ".join(str(text or "").split())
        self._relayout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        parent_width = self.parentWidget().contentsRect().width() if self.parentWidget() is not None else 0
        width = self._width_lock or max(1, min(self.width(), parent_width) if parent_width > 1 else self.width())
        elided = elide_text(self._full_text, self.fontMetrics(), width, self._max_lines)
        metrics = self.fontMetrics()
        # Apply the stylesheet's pixel font before measuring. Reserve each
        # line's real leading and a small slack for the ellipsis's baseline.
        lines = len(elided.splitlines())
        self.setMinimumHeight(metrics.lineSpacing() * lines + 2 if lines else 0)
        self._overflow = bool(self._full_text) and elided != self._full_text
        self.setToolTip("" if self._card_hover is not None else (self._full_text if self._overflow else ""))
        if self.text() != elided:
            self.setText(elided)
        if self.width() != width:
            self.resize(width, self.height())

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(hint.width(), max(self.minimumHeight(), hint.height()))

    def has_overflow(self) -> bool:
        return self._overflow

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()


class CardHoverTip(QWidget):
    """In-page copy of an elided card field, painted from theme colors.

    Native item tooltips compete with this copy and can paint as an opaque
    black box under the card.  Keep the only visible tip inside the page's
    own paint tree; the model still lives on the field so accessible text is
    intact.
    """

    MAX_WIDTH = 360
    PAD_X = 12
    PAD_Y = 8
    GAP = 16

    def __init__(self, owner):
        super().__init__(owner)
        self.setObjectName("workshopCardTip")
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._text = ""
        self._source = None
        self.color = QColor()
        self.surface = QColor()
        self.outline = QColor()
        self.font = QLabel.font(self)
        self.font.setPixelSize(13)
        self.setFont(self.font)
        self.hide()

    def text(self) -> str:
        return self._text

    def source(self):
        return self._source

    def refresh_theme(self) -> None:
        self.color = QColor(theme.color("text"))
        self.surface = QColor(theme.color("surface_alt"))
        self.outline = QColor(theme.color("border_strong"))
        if not self.isHidden():
            self.place()
        self.update()

    def show_for(self, source: QLabel) -> bool:
        self._source = source
        self._text = source.full_text()
        return self.place()

    def place(self) -> bool:
        source = self._source
        if source is None or not source._overflow or not source.isVisible():
            self.hide()
            return False
        parent = self.parentWidget()
        metrics = QFontMetrics(self.font, self)
        bounds = metrics.boundingRect(0, 0, self.MAX_WIDTH - 2 * self.PAD_X, 2048,
                                      int(Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextDontClip), self._text)
        w = bounds.width() + 2 * self.PAD_X + 2
        h = bounds.height() + 2 * self.PAD_Y + 2
        anchor = source.mapTo(parent, source.rect().bottomLeft())
        x = max(6, min(anchor.x(), parent.width() - w - 6))
        y = anchor.y() + self.GAP
        if y + h > parent.height() - 6:
            y = anchor.y() - h - 6
        # Avoid covering the inspected field or its compact footer.
        source_rect = QRectF(source.mapTo(parent, source.rect().topLeft()), source.rect().bottomRight())
        foot = QRectF(source_rect.left(), source_rect.bottom() + 5, source_rect.width(), 36)
        tip_rect = QRectF(x, y, w, h)
        if tip_rect.intersects(source_rect) or tip_rect.intersects(foot):
            above = source_rect.y() - h - 6
            y = above if above >= 6 or source_rect.y() - h < 6 else anchor.y() + self.GAP
            y = max(6, min(y, parent.height() - h - 6))
        self.setGeometry(x, y, w, h)
        self.show()
        self.raise_()
        self.update()
        return True

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(self.outline, 1))
        p.setBrush(self.surface)
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 7, 7)
        p.setPen(self.color)
        p.setFont(self.font)
        p.drawText(self.rect().adjusted(self.PAD_X, self.PAD_Y, -self.PAD_X, -self.PAD_Y),
                   Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextDontClip, self._text)
        p.end()


class CoverView(QWidget):
    """Rounded cover image with a deterministic pastel placeholder."""

    def __init__(self, parent=None, *, height: int = CARD_COVER_HEIGHT):
        super().__init__(parent)
        # The row height belongs to the card. A late style hint must never
        # be able to pin this widget tall enough to push the button outside.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(int(height))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._pixmap: QPixmap | None = None
        self._seed = "work"

    def set_seed(self, seed: str) -> None:
        self._seed = str(seed or "work")
        self.update()

    def has_cover(self) -> bool:
        return self._pixmap is not None and not self._pixmap.isNull()

    def set_cover(self, data: bytes) -> bool:
        image = QImage()
        if not data or not image.loadFromData(bytes(data)):
            return False
        if image.isNull():
            return False
        self._pixmap = QPixmap.fromImage(image)
        self.update()
        return True

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # Keep the artwork within the cover band. Any extra card height is
        # room for the body rather than a second, stretched cover.
        rect = QRectF(0, 0, self.width(), min(self.height(), CARD_COVER_HEIGHT))
        path = QPainterPath()
        path.addRoundedRect(rect, COVER_RADIUS, COVER_RADIUS)
        painter.setClipPath(path)
        if self._pixmap is not None and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = (self.width() - scaled.width()) // 2
            y = int(rect.top() + (rect.height() - scaled.height()) / 2)
            painter.drawPixmap(x, y, scaled)
            return
        self._paint_placeholder(painter, rect)

    def _paint_placeholder(self, painter: QPainter, rect: QRectF) -> None:
        seed = _stable_int(self._seed)
        top_hex, bottom_hex, sun_hex, hill_hex, ink_hex = _PLACEHOLDERS[seed % len(_PLACEHOLDERS)]
        top = QColor(top_hex)
        bottom = QColor(bottom_hex)
        if theme.is_dark():
            shade = QColor(theme.color("surface"))
            top = QColor(
                int(top.red() * 0.55 + shade.red() * 0.45),
                int(top.green() * 0.55 + shade.green() * 0.45),
                int(top.blue() * 0.55 + shade.blue() * 0.45),
            )
            bottom = QColor(
                int(bottom.red() * 0.45 + shade.red() * 0.55),
                int(bottom.green() * 0.45 + shade.green() * 0.55),
                int(bottom.blue() * 0.45 + shade.blue() * 0.55),
            )
        gradient = QLinearGradient(0, rect.top(), 0, rect.bottom())
        gradient.setColorAt(0.0, top)
        gradient.setColorAt(1.0, bottom)
        painter.fillRect(rect, gradient)

        # Sun
        sun = QColor(sun_hex)
        sun.setAlpha(210)
        radius = rect.height() * 0.16
        sun_x = rect.left() + rect.width() * (0.28 + (seed >> 4) % 45 / 100.0)
        sun_y = rect.top() + rect.height() * 0.34
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(sun)
        painter.drawEllipse(QRectF(sun_x - radius, sun_y - radius, radius * 2, radius * 2))

        # Soft back hills
        hill = QColor(hill_hex)
        hill.setAlpha(180)
        painter.setBrush(hill)
        back = QPainterPath()
        back.moveTo(rect.left(), rect.bottom())
        back.lineTo(rect.left(), rect.top() + rect.height() * 0.62)
        back.cubicTo(
            rect.left() + rect.width() * 0.30, rect.top() + rect.height() * 0.42,
            rect.left() + rect.width() * 0.55, rect.top() + rect.height() * 0.78,
            rect.left() + rect.width() * 0.80, rect.top() + rect.height() * 0.60,
        )
        back.cubicTo(
            rect.left() + rect.width() * 0.90, rect.top() + rect.height() * 0.52,
            rect.right(), rect.top() + rect.height() * 0.60,
            rect.right(), rect.top() + rect.height() * 0.66,
        )
        back.lineTo(rect.right(), rect.bottom())
        back.closeSubpath()
        painter.drawPath(back)

        # Skyline silhouette (buildings) and simple trees
        ink = QColor(ink_hex)
        ink.setAlpha(215)
        painter.setBrush(ink)
        baseline = rect.bottom()
        count = 3 + (seed >> 8) % 4
        span = rect.width() * 0.62
        start = rect.left() + rect.width() * (0.06 + (seed >> 12) % 30 / 100.0)
        unit = span / max(1, count * 2)
        for index in range(count):
            height_factor = 0.24 + ((seed >> (index * 3 + 5)) % 32) / 100.0
            width_factor = 0.75 + ((seed >> (index * 2 + 9)) % 55) / 100.0
            w = unit * width_factor
            h = rect.height() * height_factor
            x = start + index * unit * 1.25
            painter.drawRoundedRect(QRectF(x, baseline - h, w, h), 2, 2)
            if (seed >> (index + 3)) % 3 == 0:
                roof = QPainterPath()
                roof.moveTo(x - w * 0.08, baseline - h)
                roof.lineTo(x + w * 0.5, baseline - h - rect.height() * 0.10)
                roof.lineTo(x + w * 1.08, baseline - h)
                roof.closeSubpath()
                painter.drawPath(roof)

        # Front hill strip
        front = QColor(hill_hex)
        front.setAlpha(120)
        painter.setBrush(front)
        strip = QPainterPath()
        strip.moveTo(rect.left(), rect.bottom())
        strip.lineTo(rect.left(), rect.bottom() - rect.height() * 0.16)
        strip.cubicTo(
            rect.left() + rect.width() * 0.35, rect.bottom() - rect.height() * 0.26,
            rect.left() + rect.width() * 0.65, rect.bottom() - rect.height() * 0.08,
            rect.right(), rect.bottom() - rect.height() * 0.18,
        )
        strip.lineTo(rect.right(), rect.bottom())
        strip.closeSubpath()
        painter.drawPath(strip)


class WorkCard(QFrame):
    """Catalog card: paint the file-backed artwork and position its own actions."""

    install_clicked = Signal(object)
    open_clicked = Signal(object)
    COVER_HEIGHT = 148

    def __init__(self, work, *, kind_text: str, stats_labels: dict, parent=None, hover_tip_host=None):
        super().__init__(parent)
        self.work = work
        self.setObjectName("workshopCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("selected", False)
        self.hover_tip_host = hover_tip_host
        self._icon_labels = []
        self._stat_pairs = []
        self._card_width = 0
        # A full-card canvas, painted by the host: its cover/body are free-form
        # children, not another layout that can starve a button cell.
        canvas = QWidget(self)
        canvas.setObjectName("workshopCardCanvas")
        canvas.setGeometry(1, 1, max(1, self.width() - 2), max(1, self.height() - 2))
        self._canvas = canvas
        canvas.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        # _fit_contents positions the canvas manually.  A parent layout here
        # would reactivate on a stylesheet/palette change and reset the canvas
        # geometry (and every child control) to an empty rect.
        self.cover = CoverView(canvas)
        self.cover.set_seed(f"{work.id}:{work.author}")
        self.cover.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.cover.setFixedHeight(self.COVER_HEIGHT)
        body = QWidget(canvas)
        body.setObjectName("workshopCardBody")
        self.body = body
        body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.title_label = ElidedLabel(work.name, body, max_lines=1)
        self.title_label.setObjectName("workshopCardTitle")
        self.title_label.set_pixel_size(15)
        self.title_label.set_bold(True)
        category = str(work.category or "").strip() or kind_text
        self.meta_label = ElidedLabel(f"@{work.author} · {category}", body, max_lines=1)
        self.meta_label.setObjectName("workshopCardMeta")
        self.desc_label = ElidedLabel(work.description or "", body, max_lines=2)
        self.desc_label.setObjectName("workshopCardDesc")
        self._elided_labels = [self.title_label, self.meta_label, self.desc_label]
        for label in self._elided_labels:
            label._card_hover = self.hover_tip_host
            label.setToolTip("")
            policy = label.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            label.setSizePolicy(policy)
        self.tag_label = None
        if work.tags:
            self.tag_label = QLabel(" ".join("#" + tag for tag in work.tags[:2]), body)
            self.tag_label.setObjectName("workshopCardTag")
            self.tag_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        for icon_name, text in (("download", str(work.downloads)), ("heart", str(work.likes))):
            icon_label = QLabel(body)
            icon_label.setObjectName("workshopCardStat")
            icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._icon_labels.append((icon_label, icon_name))
            value = QLabel(text, body)
            value.setObjectName("workshopCardStat")
            value.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._stat_pairs.append((icon_label, value))
        rating_value = f"{work.rating:.1f}" if work.ratings else "—"
        self._rating_label = QLabel(rating_value, body)
        self._rating_label.setObjectName("workshopCardStat")
        self._rating_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.action_button = Button(stats_labels.get("install", ""), variant="primary", size="small", parent=body)
        self.action_button.clicked.connect(lambda: self.install_clicked.emit(self.work))
        self.action_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.refresh_theme()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_contents()

    def _relayout_for_width(self, width):
        if self.width() != width:
            self.setFixedWidth(width)
        self._fit_contents()

    def _measure_label(self, label, width, min_width=1):
        width = max(min_width, int(width))
        label.ensurePolished()
        height = label.heightForWidth(width)
        if height <= 0:
            height = label.sizeHint().height()
        label.setGeometry(0, 0, width, height)
        return width, height

    def _fit_contents(self):
        w = self.width()
        inner_w = w - 2
        if inner_w < 220:
            return
        inner = inner_w - 28
        for name in ("workshopCardTitle", "workshopCardMeta", "workshopCardDesc", "workshopCardTag", "workshopCardStat"):
            for label in self.findChildren(QLabel, name):
                label.ensurePolished()
        tag_w = 0
        if self.tag_label is not None:
            self.tag_label.ensurePolished()
            tag_w = min(112, self.tag_label.sizeHint().width())
            # Tags only occupy a row if there is room for both pieces; never
            # let the author meta collapse into a one-glyph column.
            if inner - 8 - tag_w < 120:
                self.tag_label.hide()
                tag_w = 0
            else:
                self.tag_label.show()
        title_w, title_h = self._measure_label(self.title_label, inner)
        meta_w, meta_h = self._measure_label(self.meta_label, inner - 8 - tag_w, min_width=112)
        desc_w, desc_h = self._measure_label(self.desc_label, inner, min_width=112)
        row_h = max(title_h, meta_h)
        if self.tag_label is not None:
            tag_label = self.tag_label
            self._measure_label(tag_label, tag_w)
        content_h = title_h + 7 + row_h
        if self.desc_label.text():
            content_h += 7 + desc_h
        self.action_button.setFixedSize(max(96, self.action_button.sizeHint().width()), max(30, self.action_button.sizeHint().height()))
        gap, stat_gap, icon_gap = 10, 12, 4
        button_w = self.action_button.width()

        def prepare_stats():
            widths = []
            for icon, value in self._stat_pairs:
                icon.ensurePolished()
                value.ensurePolished()
                icon.setFixedSize(icon.sizeHint())
                value.setFixedSize(value.sizeHint())
                widths.append(icon.width() + icon_gap + value.width() + stat_gap)
            self._rating_label.ensurePolished()
            self._rating_label.setFixedSize(self._rating_label.sizeHint())
            return sum(widths)

        stats_w = prepare_stats()
        compact = inner - button_w - gap < stats_w
        if compact:
            gap, stat_gap, icon_gap = 4, 4, 2
            stats_w = prepare_stats()
        if inner - button_w - gap < stats_w:
            for icon, value in self._stat_pairs:
                icon.hide()
                value.hide()
            self._rating_label.hide()
        else:
            self._rating_label.show()
            for icon, value in self._stat_pairs:
                icon.setVisible(not compact)
                value.show()
        # At very narrow widths, only clip a number field in the gap before the button.
        button_left = inner - 14 - button_w
        icon_plus_value = 14 + icon_gap if not compact else 0
        stat_label_right = button_left - gap - self._rating_label.width()
        rating_right = button_left - gap
        for icon, value in reversed(self._stat_pairs):
            value_right = stat_label_right - stat_gap
            value.setFixedWidth(max(1, min(value.width(), value_right - icon_plus_value - 14)))
            stat_label_right = value_right - value.width() - stat_gap
        self._rating_label.setFixedWidth(max(1, min(self._rating_label.width(), rating_right - 14)))
        footer_h = max(30, self.action_button.height())
        body_h = 12 + content_h + (7 + footer_h if content_h else footer_h) + 14
        body_h = max(body_h, 30)
        canvas_h = self.COVER_HEIGHT + body_h
        self._canvas.setGeometry(1, 1, inner_w, canvas_h)
        self.cover.setGeometry(0, 0, inner_w, self.COVER_HEIGHT)
        self.body.setGeometry(0, self.COVER_HEIGHT, inner_w, body_h)
        self.title_label.move(14, 12)
        meta_y = 12 + title_h + 7
        self.meta_label.move(14, meta_y + (row_h - meta_h) // 2)
        if self.tag_label is not None:
            self.tag_label.move(inner_w - 14 - tag_w, meta_y + (row_h - self.tag_label.height()) // 2)
        self.desc_label.move(14, meta_y + row_h + 7)
        footer_y = 12 + content_h + 7
        x = 14
        for icon, value in self._stat_pairs:
            for label in (icon, value):
                if compact:
                    label.hide()
                label.move(x, footer_y + (footer_h - label.height()) // 2)
                x += label.width() + (icon_gap if label is icon else stat_gap)
        self._rating_label.move(x, footer_y + (footer_h - self._rating_label.height()) // 2)
        self.action_button.move(inner_w - 14 - button_w, footer_y + (footer_h - self.action_button.height()) // 2)
        self.action_button.raise_()
        if self._card_width != w:
            self._card_width = w
        self.setFixedHeight(canvas_h)

    def set_action(self, label: str, enabled: bool, primary: bool) -> None:
        self.action_button.setText(label)
        self.action_button.setEnabled(bool(enabled))
        variant = "primary" if primary else "secondary"
        if self.action_button.variant != variant:
            self.action_button.set_variant(variant)

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        if bool(self.property("selected")) == selected:
            return
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def set_cover(self, data: bytes) -> bool:
        return self.cover.set_cover(data)

    def refresh_theme(self) -> None:
        color = theme.color("text_tertiary")
        for label, name in self._icon_labels:
            label.setPixmap(kit_icon(name, color).pixmap(QSize(14, 14)))
        self.cover.update()
        self._card_width = 0
        self._fit_contents()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.open_clicked.emit(self.work)
        super().mouseReleaseEvent(event)


class _CoverSignals(QObject):
    loaded = Signal(object, object)
    failed = Signal(object, object)


class _CoverJob(QRunnable):
    def __init__(self, key, fetch, signals: _CoverSignals):
        super().__init__()
        self.key = key
        self.fetch = fetch
        self.signals = signals

    def run(self) -> None:
        try:
            data = self.fetch()
        except Exception as error:  # covers are optional; failures keep the placeholder
            try:
                self.signals.failed.emit(self.key, str(error))
            except RuntimeError:
                pass
            return
        try:
            self.signals.loaded.emit(self.key, bytes(data))
        except RuntimeError:
            pass


class CoverLoader(QObject):
    """Background cover fetcher with an in-memory cache and in-flight dedupe."""

    loaded = Signal(object, object)
    failed = Signal(object, object)

    def __init__(self, parent=None, *, max_workers: int = 4):
        super().__init__(parent)
        self._cache: dict = {}
        self._failed: set = set()
        self._pending: set = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, int(max_workers)))
        self._signals = _CoverSignals(self)
        self._signals.loaded.connect(self._on_loaded)
        self._signals.failed.connect(self._on_failed)

    def cached(self, key):
        return self._cache.get(key)

    def request(self, key, fetch) -> bytes | None:
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if key in self._failed or key in self._pending:
            return None
        self._pending.add(key)
        self._pool.start(_CoverJob(key, fetch, self._signals))
        return None

    def _on_loaded(self, key, data) -> None:
        self._pending.discard(key)
        payload = bytes(data)
        self._cache[key] = payload
        self.loaded.emit(key, payload)

    def _on_failed(self, key, error) -> None:
        self._pending.discard(key)
        self._failed.add(key)
        self.failed.emit(key, error)
