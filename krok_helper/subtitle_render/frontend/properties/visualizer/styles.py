"""播放器场景和频谱样式的缩略图。"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from ....domain.player_scenes import PLAYER_THEMES
from ....domain.visualizer_elements import SPECTRUM_STYLES
from ...widgets.theme import palette
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot
from ..text import bind, t
from .clips import FRAME_MS, STILL_MS, THUMB_SIZE, PictureLine, loop_time

STYLE_NAMES = {
    "thin": "细条", "thick": "粗条", "segment": "分段", "dot": "点阵",
    "line": "曲线", "area": "山形", "arch": "拱形", "ring": "圆环",
    "sleeve": "落日唱片", "orbit": "星轨黑胶", "tape": "复古磁带",
    "postcard": "海风相纸", "skyline": "远山", "mini": "迷你播放器",
    "hanami": "花信 · 绯樱", "fireflies": "晚风 · 萤火", "snow": "初雪 · 星轨",
}
_CAPTION = 20
_GAP = 8
_NARROWEST = 90


@dataclass(frozen=True)
class StyleEntry:
    key: str
    values: dict[str, Any] = field(hash=False)
    name: str = ""
    """用户起的名字；内置样式为空，按语言显示。"""

    @property
    def label(self) -> str:
        return self.name or t(STYLE_NAMES[self.key])


BUILT_IN = tuple(StyleEntry(key, values) for key, values in SPECTRUM_STYLES.items())


class StyleCard(QAbstractButton):
    menuRequested = pyqtSignal(object)

    def __init__(self, entry: StyleEntry, parent: QWidget) -> None:
        super().__init__(parent)
        self.entry = entry
        self.backdrop: QPixmap | None = None
        self.slot = SkiaThumbnailSlot(self)
        self._started = 0.0
        self._frames = QTimer(self, interval=FRAME_MS)
        self._frames.timeout.connect(self.update)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        if entry.name:
            self.setAccessibleName(entry.name)
            self.setToolTip(entry.name)
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.customContextMenuRequested.connect(lambda at: self.menuRequested.emit(self.mapToGlobal(at)))
        else:
            bind(self.setAccessibleName, STYLE_NAMES[entry.key])
            if entry.key in PLAYER_THEMES:
                bind(self.setToolTip, "同时套用背景风格和动效，保留当前图片或视频。")

    def nextCheckState(self) -> None:  # noqa: N802
        """Which card is chosen follows from the settings, not from the click."""

    def enterEvent(self, event) -> None:  # noqa: N802
        self._started = time.monotonic()
        self._frames.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._frames.stop()
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._frames.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        frame = QRectF(self.rect()).adjusted(1, 1, -1, -1 - _CAPTION)
        clip = QPainterPath()
        clip.addRoundedRect(frame, 6, 6)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(frame, QColor("#15171A"))
        if self.backdrop is not None:
            painter.drawPixmap(frame, self.backdrop, QRectF(self.backdrop.rect()))
        moving = self._frames.isActive()
        now = loop_time((time.monotonic() - self._started) * 1000) if moving else STILL_MS
        self.slot.paint(painter, frame, now)
        painter.restore()
        chosen = self.isChecked()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(p.accent_primary if chosen or moving or self.hasFocus() else p.card_border),
                            2 if chosen else 1))
        painter.drawRoundedRect(frame, 6, 6)
        font = self.font()
        font.setPointSizeF(9)
        font.setBold(chosen)
        painter.setFont(font)
        painter.setPen(QColor(p.text_primary if chosen else p.text_secondary))
        caption = QRectF(0, self.height() - _CAPTION, self.width(), _CAPTION)
        text = painter.fontMetrics().elidedText(self.entry.label, Qt.TextElideMode.ElideRight, self.width() - 4)
        painter.drawText(caption, Qt.AlignmentFlag.AlignCenter, text)
        painter.end()


class StyleStrip(QWidget):
    """样式排成几列，宽度变了自动换行。"""

    picked = pyqtSignal(object)  # The chosen entry.
    menuRequested = pyqtSignal(object, object)  # entry, global position

    def __init__(self, parent: QWidget | None = None, *, entries=BUILT_IN) -> None:
        super().__init__(parent)
        self._aspect: float | None = None
        self.cards: list[StyleCard] = []
        self._backdrop: QPixmap | None = None
        self.line = PictureLine(self)
        self._pictures: Callable[[StyleEntry], tuple] | None = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.set_entries(entries)

    def set_aspect(self, aspect: float) -> None:
        if aspect != self._aspect:
            self._aspect = aspect
            self._arrange()

    def set_entries(self, entries) -> None:
        kept = {card.entry: card for card in self.cards}
        self.cards = [kept.pop(entry, None) or self._card(entry) for entry in entries]
        for card in kept.values():
            card.hide()
            card.deleteLater()
        self.line.forget()
        self._arrange()
        self.refresh()

    def _card(self, entry: StyleEntry) -> StyleCard:
        card = StyleCard(entry, self)
        card.backdrop = self._backdrop
        card.clicked.connect(lambda: self.picked.emit(entry))
        self.line.serve(card.slot)
        card.menuRequested.connect(lambda at: self.menuRequested.emit(entry, at))
        card.show()
        return card

    def set_chosen(self, key: str) -> None:
        for card in self.cards:
            card.setChecked(card.entry.key == key)

    def set_backdrop(self, pixmap: QPixmap | None) -> None:
        self._backdrop = pixmap
        for card in self.cards:
            card.backdrop = pixmap
            card.update()

    def show_pictures(self, pictures: Callable[[StyleEntry], tuple]) -> None:
        """``pictures(entry)`` returns the key and the builder of its picture."""
        self._pictures = pictures
        self.refresh()

    def refresh(self) -> None:
        if self._pictures is None or not self.isVisible():
            return
        self.line.ask((card.slot, *self._pictures(card.entry), card.update) for card in self.cards)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._arrange()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(2 * _NARROWEST + _GAP, 0)

    def _arrange(self) -> None:
        fit = (self.width() + _GAP) // (_NARROWEST + _GAP)
        if self._aspect is None:
            columns = next((count for count in (8, 4, 3) if count <= fit), 2)
        elif self._aspect < .85 and self.width() >= 440:
            columns = 6
        else:
            columns = 3 if fit >= 3 else 2
        width = (self.width() - (columns - 1) * _GAP) // columns
        height = round(width / (self._aspect or (THUMB_SIZE[0] / THUMB_SIZE[1]))) + _CAPTION
        for index, card in enumerate(self.cards):
            row, column = divmod(index, columns)
            card.setGeometry(column * (width + _GAP), row * (height + 4), width, height)
        rows = -(-len(self.cards) // columns)
        self.setFixedHeight(max(rows * (height + 4) - 4, 0))

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            for card in self.cards:
                card.update()


__all__ = ["BUILT_IN", "STYLE_NAMES", "StyleCard", "StyleEntry", "StyleStrip"]
