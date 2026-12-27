"""精简特效栏：在窄面板或完整演出轨滚出视野后，用一排名字切换特效。"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QWidget

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.theme import palette
from ..text import bind, icon_tip
from .effect_track import EffectTile, EffectTrack

_CHIP_HEIGHT = 26
_GAP = 3
_MARGIN = 5
_DOT_ROOM = 11
_MAX_PADDING = 16


class _Chip(QAbstractButton):
    """和演出轨上对应的那一格保持一致：开关、选中、能不能点都从那一格取。"""

    def __init__(self, tile: EffectTile, parent: QWidget) -> None:
        super().__init__(parent)
        self._tile = tile
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.clicked.connect(tile.click)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        steps = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}
        if event.key() in steps:
            self.parentWidget().step(self, steps[event.key()])
        else:
            super().keyPressEvent(event)

    def sync(self) -> None:
        tile = self._tile
        self.setText(tile.title())
        self.setVisible(not tile.isHidden())
        self.setEnabled(tile.isEnabled())
        self.setToolTip(tile.toolTip())
        self.setAccessibleName(tile.accessibleName())
        self.update()

    def text_width(self) -> int:
        return self._metrics().horizontalAdvance(self.text()) + 1

    def _font(self):
        font = self.font()
        font.setPixelSize(12)
        return windows_ui_font(font, device=self)

    def _metrics(self) -> QFontMetrics:
        return QFontMetrics(self._font())

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        current = self._tile.isChecked()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(.45)
        box = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        painter.setPen(Qt.PenStyle.NoPen)
        if current:
            painter.setBrush(QColor(p.accent_primary))
            painter.drawRoundedRect(box, 6, 6)
        elif self.underMouse() or self._tile.is_own():
            fill = QColor(p.secondary_button_hover_bg)
            if self._tile.is_own():
                fill = QColor(p.accent_primary)
                fill.setAlpha(40 if self.underMouse() else 26)
            painter.setBrush(fill)
            painter.drawRoundedRect(box, 6, 6)
        ink = QColor(p.on_accent if current else p.text_primary if self._tile.is_on() else p.text_secondary)
        width = min(self.text_width(), self.width() - _DOT_ROOM)
        left = (self.width() - width - _DOT_ROOM) / 2
        accent = ink if current else QColor(p.accent_primary)
        painter.setPen(Qt.PenStyle.NoPen if self._tile.is_on() else QPen(ink if current else QColor(p.text_hint), 1.1))
        painter.setBrush(accent if self._tile.is_on() else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(left + 3, self.height() / 2 + .5), 2.6, 2.6)
        painter.setPen(ink)
        painter.setFont(self._font())
        painter.drawText(QRectF(left + _DOT_ROOM, 0, width, self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                         self._metrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, width))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.on_accent if current else p.input_border_focus), 1))
            painter.drawRoundedRect(box.adjusted(1.5, 1.5, -1.5, -1.5), 5, 5)


class _TopButton(QAbstractButton):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        icon_tip(self, "回到顶部")

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse() or self.hasFocus():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.secondary_button_hover_bg))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 6, 6)
        painter.setPen(QPen(QColor(p.text_secondary), 1.6, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        x, y = self.width() / 2, self.height() / 2
        painter.drawLine(QPointF(x - 5, y - 5), QPointF(x + 5, y - 5))
        painter.drawPolyline([QPointF(x - 4, y + 2), QPointF(x, y - 2), QPointF(x + 4, y + 2)])
        painter.drawLine(QPointF(x, y - 1.5), QPointF(x, y + 5.5))


class EffectJumpBar(QWidget):
    """按可用宽度折行，点一个名称等于点演出轨上的那一格。"""

    topRequested = pyqtSignal()

    def __init__(self, track: EffectTrack, parent: QWidget) -> None:
        super().__init__(parent)
        bind(self.setAccessibleName, "切换特效")
        self.chips = {key: _Chip(tile, self) for key, tile in track.tiles.items()}
        self.top_button = _TopButton(self)
        self.top_button.clicked.connect(self.topRequested)
        self._gap = 0
        self.hide()

    def sync(self) -> None:
        for chip in self.chips.values():
            chip.sync()
        self._place()

    def step(self, source: _Chip, step: int) -> None:
        chips = [chip for chip in self.chips.values() if chip.isVisible() and chip.isEnabled()]
        if source in chips:
            target = chips[(chips.index(source) + step) % len(chips)]
            target.setFocus()
            target.click()

    def _rows(self, width: int) -> list[list[_Chip]]:
        room = width - 2 * _MARGIN - _CHIP_HEIGHT - _GAP
        chips = [chip for chip in self.chips.values() if not chip.isHidden()]
        widths = {chip: chip.text_width() + _DOT_ROOM + 6 + _GAP for chip in chips}
        rows: list[list[_Chip]] = [[]]
        used = 0
        for chip in chips:
            if used and used + widths[chip] > room + _GAP:
                rows.append([])
                used = 0
            rows[-1].append(chip)
            used += widths[chip]
        if len(rows) > 1:
            # 在不增加高度的前提下均分，避免最后一行只有一个特效。
            size = len(chips) / len(rows)
            balanced = [chips[round(i * size):round((i + 1) * size)] for i in range(len(rows))]
            if all(sum(widths[chip] for chip in row) <= room + _GAP for row in balanced):
                return balanced
        return rows

    def pin(self, top: int, width: int, gap: int) -> None:
        """停在 ``top``；与上面舞台之间的空隙也由这里盖住，不露出滚过去的内容。"""
        self._gap = gap
        self.setGeometry(0, top, width, gap + self.height_for(width))
        self.raise_()

    def height_for(self, width: int) -> int:
        rows = len(self._rows(width))
        return rows * _CHIP_HEIGHT + (rows - 1) * _GAP + 2 * _MARGIN

    def _place(self) -> None:
        room = self.width() - 2 * _MARGIN - _CHIP_HEIGHT - _GAP
        y = self._gap + _MARGIN
        for chips in self._rows(self.width()):
            if not chips:
                continue
            natural = [chip.text_width() + _DOT_ROOM for chip in chips]
            spare = room - sum(natural) - _GAP * (len(chips) - 1)
            padding = min(spare / len(chips), _MAX_PADDING)
            x = float(_MARGIN)
            for chip, width in zip(chips, natural):
                chip.setGeometry(round(x), y, round(x + width + padding) - round(x), _CHIP_HEIGHT)
                x += width + padding + _GAP
            y += _CHIP_HEIGHT + _GAP
        self.top_button.setGeometry(self.width() - _MARGIN - _CHIP_HEIGHT, self._gap + _MARGIN, _CHIP_HEIGHT,
                                    _CHIP_HEIGHT)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        # 下面的设置会从这里滚过去，底色不能透。
        p = palette()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(p.shell_bg))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(p.card_border), 1))
        painter.setBrush(QColor(p.card_bg))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, self._gap + .5, -.5, -.5), 8, 8)


__all__ = ["EffectJumpBar"]
