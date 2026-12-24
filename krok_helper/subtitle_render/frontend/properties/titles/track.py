"""One row per title: its switch, what it says and when it is on screen."""
from __future__ import annotations

from dataclasses import dataclass, replace

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QSizePolicy, QToolTip, QWidget
from qfluentwidgets import FluentIcon as FIF
from strange_uta_game.frontend.middle_autoscroll import exclude_from_middle_autoscroll

from krok_helper.qt_ui_font import windows_ui_font

from ...widgets.theme import palette
from ..text import bind, t
from .segments import MIN_MS, Segment
from .time_entry import TimeEntry

RULER = 26
ROW = 32
_EYE = 30  # Width of the switch at the start of a row.
_GRIP = 7
_SNAP = 7
_STEPS = (100, 200, 500, 1000, 2000, 5000, 10_000, 15_000, 30_000, 60_000, 120_000, 300_000, 600_000)
_UNKNOWN_SONG = 240_000


def clock(ms: int, tenths: bool = True) -> str:
    minutes, rest = divmod(max(round(ms / 100), 0), 600)
    seconds, tenth = divmod(rest, 10)
    return f"{minutes}:{seconds:02d}.{tenth}" if tenths else f"{minutes}:{seconds:02d}"


@dataclass(frozen=True)
class TrackRow:
    text: str
    name: str
    enabled: bool
    segments: tuple[Segment, ...]
    follows: str = ""  # Name of the title whose time it uses.


class TitleTrack(QWidget):
    selected = pyqtSignal(int, str)
    toggled = pyqtSignal(int)
    placed = pyqtSignal(int, str, int, int)
    renameRequested = pyqtSignal(int)
    removeRequested = pyqtSignal(int)
    menuRequested = pyqtSignal(int, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[TrackRow] = []
        self.current = -1
        self.key = ""
        self.total = 0  # 0 while the length of the song is unknown.
        self.lyrics: list[tuple[int, int]] = []
        self.view = (0, _UNKNOWN_SONG)
        self._drag = None
        self._draft: Segment | None = None
        self._hover = None
        self._guide = None
        self._entry: TimeEntry | None = None
        self._typed = (-1, "", "")  # Row, segment and end the entry is open for.
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        exclude_from_middle_autoscroll(self)
        bind(self.setAccessibleName, "标题时间条")

    # ------------------------------------------------------------------ data

    def set_song(self, total: int, lyrics) -> None:
        if (total, lyrics) == (self.total, self.lyrics):
            return
        whole = self.view == (0, self.total or _UNKNOWN_SONG)
        self.total, self.lyrics = total, lyrics
        if whole or self.view[1] > (total or _UNKNOWN_SONG):
            self.view = (0, total or _UNKNOWN_SONG)
        self.update()

    def set_rows(self, rows, current: int, key: str) -> None:
        self._cancel()
        self.rows, self.current, self.key = list(rows), current, key
        if self._entry is not None and self._segment(*self._typed[:2]) is None:
            self._entry.hide()
        self.setFixedHeight(RULER + ROW * max(len(self.rows), 1) + 4)
        if 0 <= current < len(self.rows):
            self.setAccessibleDescription(self.rows[current].text)
        self.update()

    def set_view(self, part: str) -> None:
        """``"whole"``, ``"head"`` or ``"tail"``."""
        total = self.total or _UNKNOWN_SONG
        first = self.lyrics[0][0] if self.lyrics else 0
        length = min(total, max(30_000, min(first + 5000, 60_000)))
        self.view = {"head": (0, length), "tail": (total - min(total, 30_000), total)}.get(part, (0, total))
        self.update()

    def reveal(self, index: int, key: str, *, readable: bool = True) -> None:
        """Bring a segment into view. ``readable`` also zooms in when it is too short to grab."""
        segment = self._segment(index, key)
        if segment is None:
            return
        begin, end = max(segment.begin, self.view[0]), min(segment.end, self.view[1])
        if end > begin and (not readable or self._x(end) - self._x(begin) >= 48):
            return
        self.set_view("head" if segment.end <= 60_000 else "tail" if segment.begin >= self.total - 30_000 else "whole")

    # ------------------------------------------------------------------ geometry

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(640, self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(260, self.height())

    def _label_width(self) -> int:
        return round(min(max(self.width() * .3, 120), 280))

    def _lane(self) -> QRectF:
        left = self._label_width() + 8
        return QRectF(left, RULER, max(self.width() - left - 10, 10), ROW * len(self.rows))

    def _x(self, ms: float) -> float:
        lane, (begin, end) = self._lane(), self.view
        return lane.left() + (ms - begin) * lane.width() / max(end - begin, 1)

    def _ms(self, x: float) -> float:
        lane, (begin, end) = self._lane(), self.view
        return begin + (x - lane.left()) * (end - begin) / lane.width()

    def _segment(self, index, key):
        if not 0 <= index < len(self.rows):
            return None
        return next((s for s in self.rows[index].segments if s.key == key), None)

    def _bar(self, index: int, segment: Segment) -> QRectF:
        """A short segment keeps a width that can be seen and grabbed."""
        left, right = self._x(segment.begin), self._x(segment.end)
        if right - left < 10:
            middle = (left + right) / 2
            left, right = middle - 5, middle + 5
        return QRectF(left, RULER + index * ROW + 6, right - left, ROW - 12)

    def _hit(self, point: QPointF):
        """``(row, segment key, part)``; part is ``eye``, ``label``, ``begin``, ``end``, ``body`` or ``lane``."""
        index = int((point.y() - RULER) // ROW)
        if point.y() < RULER or not 0 <= index < len(self.rows):
            return None
        if point.x() < _EYE:
            return index, "", "eye"
        if point.x() < self._label_width():
            return index, "", "label"
        # The selected segment comes first where two of them overlap.
        order = sorted(self.rows[index].segments, key=lambda s: (index, s.key) != (self.current, self.key))
        for segment in order:
            bar = self._bar(index, segment)
            if not bar.adjusted(-4, -4, 4, 4).contains(point):
                continue
            grip = min(_GRIP, bar.width() / 3)
            part = "begin" if point.x() < bar.left() + grip else "end" if point.x() > bar.right() - grip else "body"
            return index, segment.key, part
        return index, "", "lane"

    def _movable(self, index: int) -> bool:
        return self.total > 0 and not self.rows[index].follows

    # ------------------------------------------------------------------ painting

    def _font(self, pixels, weight=QFont.Weight.Normal):
        font = QFont(self.font())
        font.setPixelSize(pixels)
        font.setWeight(weight)
        return windows_ui_font(font, device=self)

    def paintEvent(self, event):  # noqa: N802, ARG002
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        lane = self._lane()
        self._paint_ruler(painter, p, lane)
        for index, row in enumerate(self.rows):
            self._paint_row(painter, p, lane, index, row)
        if self._guide is not None:
            painter.setPen(QPen(QColor(p.accent_primary), 1, Qt.PenStyle.DashLine))
            x = self._x(self._guide)
            painter.drawLine(QPointF(x, RULER - 6), QPointF(x, lane.bottom()))
        if self._draft is not None:
            self._paint_time(painter, p, lane)
        if self.hasFocus() and 0 <= self.current < len(self.rows):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.input_border_focus), 1))
            painter.drawRoundedRect(QRectF(1, RULER + self.current * ROW + 1, self.width() - 2, ROW - 2), 5, 5)
        painter.end()

    def _paint_ruler(self, painter, p, lane):
        begin, end = self.view
        scale = lane.width() / max(end - begin, 1)
        step = next((s for s in _STEPS if s * scale >= 64), _STEPS[-1])
        painter.setFont(self._font(11))
        shade = QColor(p.text_secondary)
        shade.setAlpha(22)
        painter.save()
        painter.setClipRect(QRectF(lane.left(), 0, lane.width(), self.height()))
        shown: list[list[float]] = []
        for start, stop in self.lyrics:
            left, right = self._x(start), self._x(stop)
            if shown and left - shown[-1][1] < 2:  # Too narrow a gap to see.
                shown[-1][1] = max(right, shown[-1][1])
            else:
                shown.append([left, right])
        for left, right in shown:
            painter.fillRect(QRectF(left, RULER - 4, max(right - left, 1), lane.height() + 4), shade)
        painter.restore()
        line = QColor(p.card_border)
        tick = (begin + step - 1) // step * step
        while tick <= end:
            x = self._x(tick)
            painter.setPen(QPen(line, 1))
            painter.drawLine(QPointF(x, RULER - 4), QPointF(x, lane.bottom()))
            text = clock(tick, tenths=step < 1000)
            width = painter.fontMetrics().horizontalAdvance(text)
            left = min(max(x - width / 2, lane.left() - 6), self.width() - width - 2)
            painter.setPen(QColor(p.text_hint))
            painter.drawText(QPointF(left, RULER - 9), text)
            tick += step

    def _paint_row(self, painter, p, lane, index, row):
        top = RULER + index * ROW
        whole = QRectF(0, top, self.width(), ROW)
        chosen = index == self.current
        accent = QColor(p.accent_primary)
        if chosen or (self._hover and self._hover[0] == index):
            fill = QColor(accent if chosen else p.text_secondary)
            fill.setAlpha(26 if chosen else 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(whole.adjusted(1, 1, -1, -1), 5, 5)
        painter.setOpacity(1 if row.enabled else .45)
        (FIF.VIEW if row.enabled else FIF.HIDE).render(painter, QRectF(8, top + (ROW - 15) / 2, 15, 15).toRect())
        painter.setOpacity(1)

        text = row.text or t("（没有文字）")
        box = QRectF(_EYE, top, self._label_width() - _EYE - 4, ROW)
        flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        painter.setFont(self._font(13, QFont.Weight.DemiBold if chosen else QFont.Weight.Normal))
        painter.setPen(QColor(p.text_primary if row.enabled and row.text else p.text_hint))
        used = min(painter.fontMetrics().horizontalAdvance(text) + 8, box.width())
        painter.drawText(box, flags, painter.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, int(box.width())))
        rest = box.adjusted(used, 0, 0, 0)
        if row.name and row.name != row.text and rest.width() > 40:
            painter.setFont(self._font(11))
            painter.setPen(QColor(p.text_hint))
            painter.drawText(rest, flags, painter.fontMetrics().elidedText(
                row.name, Qt.TextElideMode.ElideRight, int(rest.width())))

        painter.save()
        painter.setClipRect(QRectF(lane.left() - 6, top, lane.width() + 12, ROW))
        for segment in row.segments:
            current = chosen and segment.key == self.key
            shown = self._draft if current and self._draft is not None else segment
            self._paint_bar(painter, p, self._bar(index, shown), shown, row, current)
        painter.restore()

    def _paint_bar(self, painter, p, bar, segment, row, current):
        accent = QColor(p.accent_primary if row.enabled else p.text_disabled)
        body = QColor(accent)
        body.setAlpha(230 if current else 120)
        # The fades are drawn as slopes, so a hard cut looks different from a soft one.
        scale = bar.width() / max(segment.end - segment.begin, 1)
        rise = min(segment.fade_in * scale, bar.width() / 2)
        fall = min(segment.fade_out * scale, bar.width() / 2)
        base = QColor(accent)
        base.setAlpha(60)
        outline = QPainterPath()
        outline.addRoundedRect(bar, 4, 4)
        painter.fillPath(outline, base)
        slope = QPainterPath(QPointF(bar.left(), bar.bottom()))
        slope.lineTo(bar.left() + rise, bar.top())
        slope.lineTo(bar.right() - fall, bar.top())
        slope.lineTo(bar.right(), bar.bottom())
        slope.closeSubpath()
        painter.fillPath(outline.intersected(slope), body)
        if row.follows:
            pen = QPen(accent, 1, Qt.PenStyle.DashLine)
        else:
            pen = QPen(accent, 1.6 if current else 1)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(outline)
        if row.follows:
            visible = bar.intersected(QRectF(self._lane().left(), bar.top(), self._lane().width(), bar.height()))
            if visible.width() > 70:
                painter.setFont(self._font(11))
                painter.setPen(QColor(p.on_accent if current else p.text_primary))
                painter.drawText(visible.adjusted(8, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter,
                                 painter.fontMetrics().elidedText(
                                     t("跟随「{name}」", name=row.follows), Qt.TextElideMode.ElideRight,
                                     int(visible.width() - 16)))
        elif current and bar.width() > 26:
            painter.setPen(QPen(QColor(p.on_accent), 1.5))
            for x in (bar.left() + 4, bar.right() - 4):
                painter.drawLine(QPointF(x, bar.center().y() - 4), QPointF(x, bar.center().y() + 4))

    def _paint_time(self, painter, p, lane):
        draft = self._draft
        text = t("{begin} – {end}（{seconds} 秒）", begin=clock(draft.begin), end=clock(draft.end),
                 seconds=f"{(draft.end - draft.begin) / 1000:.1f}")
        painter.setFont(self._font(11, QFont.Weight.DemiBold))
        bar = self._bar(self.current, draft)
        box = QRectF(0, 0, painter.fontMetrics().horizontalAdvance(text) + 14, 20)
        above = bar.top() - 24 >= 0
        box.moveCenter(QPointF(bar.center().x(), bar.top() - 13 if above else bar.bottom() + 13))
        box.moveLeft(min(max(box.left(), lane.left()), self.width() - box.width() - 2))
        painter.setPen(QPen(QColor(p.card_border), 1))
        painter.setBrush(QColor(p.card_bg))
        painter.drawRoundedRect(box, 5, 5)
        painter.setPen(QColor(p.text_primary))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    # ------------------------------------------------------------------ mouse

    def _snap_targets(self, index):
        targets = {0, self.total}
        if self.lyrics:
            targets |= {self.lyrics[0][0], self.lyrics[-1][1]}
        targets |= {edge for i, row in enumerate(self.rows) for s in row.segments
                    if (i, s.key) != (index, self.key) for edge in (s.begin, s.end)}
        return targets

    def _drag_to(self, x: float, free: bool):
        part, start_x, origin = self._drag
        scale = self._lane().width() / max(self.view[1] - self.view[0], 1)
        delta = (x - start_x) / scale
        begin, end = origin.begin, origin.end
        edges = {"begin": (begin,), "end": (end,), "body": (begin, end)}[part]
        self._guide = None
        if not free:
            correction, target = min(((target - edge - delta, target) for edge in edges
                                      for target in self._snap_targets(self.current)), key=lambda c: abs(c[0]))
            if abs(correction) * scale <= _SNAP:
                delta += correction
                self._guide = target
        delta = round(delta) if self._guide is not None else round((edges[0] + delta) / 100) * 100 - edges[0]
        shortest = min(MIN_MS, end - begin)
        if part == "begin":
            begin = min(max(begin + delta, 0), end - shortest)
        elif part == "end":
            end = max(min(end + delta, self.total), begin + shortest)
        else:
            delta = min(max(delta, -begin), max(self.total - end, 0))
            begin, end = begin + delta, end + delta
        self._draft = replace(origin, begin=begin, end=end)
        self.update()

    def mousePressEvent(self, event):  # noqa: N802
        hit = self._hit(event.position())
        if hit is None or event.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return
        index, key, part = hit
        if part == "eye" and event.button() == Qt.MouseButton.LeftButton:
            self.toggled.emit(index)
            return
        row = self.rows[index]
        if not key and row.segments:
            keep = index == self.current and self._segment(index, self.key) is not None
            key = self.key if keep else row.segments[0].key
        if (index, key) != (self.current, self.key):
            self.current, self.key = index, key
            self.selected.emit(index, key)
            self.update()
        if event.button() == Qt.MouseButton.LeftButton and part in ("begin", "end", "body") and self._movable(index):
            segment = self._segment(index, key)
            if segment is not None:
                self._drag = (part, event.position().x(), segment)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag is not None:
            if self._draft is not None or abs(event.position().x() - self._drag[1]) >= 3:
                self._drag_to(event.position().x(), bool(event.modifiers() & Qt.KeyboardModifier.AltModifier))
            return
        hit = self._hit(event.position())
        if hit != self._hover:
            self._hover = hit
            self.update()
        shape = Qt.CursorShape.ArrowCursor
        if hit is not None:
            if hit[2] == "eye":
                shape = Qt.CursorShape.PointingHandCursor
            elif self._movable(hit[0]) and hit[2] in ("begin", "end"):
                shape = Qt.CursorShape.SizeHorCursor
            elif self._movable(hit[0]) and hit[2] == "body" and hit[1] != "whole":
                shape = Qt.CursorShape.OpenHandCursor
        self.setCursor(shape)

    def mouseReleaseEvent(self, event):  # noqa: N802, ARG002
        if self._drag is None:
            return
        origin, draft = self._drag[2], self._draft
        self._drag = self._draft = self._guide = None
        self.update()
        if draft is not None and draft != origin:
            self.placed.emit(self.current, self.key, draft.begin, draft.end)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        hit = self._hit(event.position())
        if hit is not None and hit[2] == "label":
            self.renameRequested.emit(hit[0])
        elif hit is not None and hit[2] == "eye":
            self.toggled.emit(hit[0])
        elif hit is not None and hit[1] and event.button() == Qt.MouseButton.LeftButton and self._movable(hit[0]):
            self._cancel()
            self._type_time(*hit, event.position().x())

    def _type_time(self, index: int, key: str, part: str, x: float) -> None:
        """Type the time of the end that was double-clicked, or of the nearer one."""
        segment = self._segment(index, key)
        bar = self._bar(index, segment)
        if part == "body":
            part = "begin" if x < bar.center().x() else "end"
        self._typed = index, key, part
        if self._entry is None:
            self._entry = TimeEntry(self)
            self._entry.confirmed.connect(self._time_typed)
        edge = bar.left() if part == "begin" else bar.right()
        self._entry.open("开始" if part == "begin" else "结束", segment.begin if part == "begin" else segment.end,
                         QRectF(edge, bar.top(), 0, bar.height()))

    def _time_typed(self, ms: int) -> None:
        index, key, part = self._typed
        segment = self._segment(index, key)
        self.setFocus()
        if segment is None:
            return
        begin, end = segment.begin, segment.end
        shortest = min(MIN_MS, end - begin)
        if part == "end":
            end = max(min(ms, self.total), begin + shortest)
        elif ms < end:
            begin = min(ms, end - shortest)
        else:  # Starting after the end moves the segment.
            begin = min(ms, self.total - shortest)
            end = min(begin + segment.end - segment.begin, self.total)
        if (begin, end) != (segment.begin, segment.end):
            self.placed.emit(index, key, begin, end)

    def contextMenuEvent(self, event):  # noqa: N802
        hit = self._hit(QPointF(event.pos()))
        if event.reason() == event.Reason.Keyboard and 0 <= self.current < len(self.rows):
            self.menuRequested.emit(self.current, self.mapToGlobal(
                QPoint(self._label_width(), RULER + self.current * ROW + ROW // 2)))
        elif hit is not None:
            self.menuRequested.emit(hit[0], event.globalPos())

    def _cancel(self):
        self._drag = self._draft = self._guide = None

    def wheelEvent(self, event):  # noqa: N802
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()  # The page scrolls.
            return
        total = self.total or _UNKNOWN_SONG
        begin, end = self.view
        at = min(max(self._ms(event.position().x()), begin), end)
        length = min(max((end - begin) * .8 ** (event.angleDelta().y() / 120), min(5000, total)), total)
        ratio = (at - begin) / max(end - begin, 1)
        start = min(max(at - length * ratio, 0), total - length)
        self.view = (round(start), round(start + length))
        self.update()

    def keyPressEvent(self, event):  # noqa: N802
        key = Qt.Key
        if event.key() == key.Key_Escape and self._drag is not None:
            self._cancel()
            self.update()
        elif event.key() in (key.Key_Up, key.Key_Down) and self.rows:
            index = min(max(self.current + (1 if event.key() == key.Key_Down else -1), 0), len(self.rows) - 1)
            if index != self.current:
                segments = self.rows[index].segments
                self.selected.emit(index, segments[0].key if segments else "")
        elif event.key() in (key.Key_Left, key.Key_Right) and 0 <= self.current < len(self.rows):
            segment = self._segment(self.current, self.key)
            if segment is None or segment.key == "whole" or not self._movable(self.current):
                return
            step = 1000 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 100
            step = min(step, self.total - segment.end) if event.key() == key.Key_Right else -min(step, segment.begin)
            if step:
                self.placed.emit(self.current, self.key, segment.begin + step, segment.end + step)
        elif 0 <= self.current < len(self.rows) and event.key() == key.Key_Space:
            self.toggled.emit(self.current)
        elif 0 <= self.current < len(self.rows) and event.key() == key.Key_F2:
            self.renameRequested.emit(self.current)
        elif 0 <= self.current < len(self.rows) and event.key() == key.Key_Delete:
            self.removeRequested.emit(self.current)
        else:
            super().keyPressEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            hit = self._hit(QPointF(event.pos()))
            text = self._tip(hit) if hit is not None and self._drag is None else ""
            if text:
                QToolTip.showText(event.globalPos(), text, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def _tip(self, hit):
        index, key, part = hit
        row = self.rows[index]
        if part == "eye":
            return t("隐藏这个标题") if row.enabled else t("显示这个标题")
        if part == "label":
            return "\n".join(filter(None, (row.name, row.text if row.text != row.name else "")))
        segment = self._segment(index, key)
        if segment is None:
            return ""
        if row.follows:
            return t("时间跟随「{name}」，请在那个标题里改。", name=row.follows)
        return t("{begin} – {end}\n拖两端改起止时间，双击可以输入时间，按住 Alt 不吸附，Ctrl + 滚轮缩放。",
                 begin=clock(segment.begin), end=clock(segment.end))

    def leaveEvent(self, event):  # noqa: N802
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event):  # noqa: N802
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):  # noqa: N802
        super().focusOutEvent(event)
        self.update()

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.update()


__all__ = ["TitleTrack", "TrackRow", "clock"]
