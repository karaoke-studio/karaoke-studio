"""Interactive output-space guides for the layout property editor."""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import QPointF, QRectF, QSignalBlocker, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QSpinBox, QWidget

from .controls.layout import _ALIGN_SEGMENT_OPTIONS, _GlyphSegment
from .layout_edit import ALIGN, LIMIT, bounded, move_rows, realign, row_boxes
from .text import bind, t
from ..widgets.theme import palette

CYAN = QColor("#62d8ef")
WHITE = QColor("#e9edf6")
GUIDE = QColor("#8494ad")
AMBER = QColor("#ffae58")


class LayoutCanvas(QWidget):
    edited = pyqtSignal(object, bool)  # candidate, end of gesture
    selectionChanged = pyqtSignal()
    zoomChanged = pyqtSignal()

    def __init__(self, size, style, parent=None):
        super().__init__(parent)
        self.output = size
        self.font_px = max(style.font_size_px, 1)
        self.vertical = style.vertical
        self.draft = None
        self.selection = {0}
        self.zoom = 1.0
        self.pan = QPointF()
        self.guides = self.snap = True
        self.rulers = False
        self.measured = ()
        self.preview = self.background = None
        self._labels = {}
        self._drag = self._guide = self._rubber = None
        self._space = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(320, 260)
        bind(self.setAccessibleName, "布局画布")
        self.toolbar = _GlyphSegment(_ALIGN_SEGMENT_OPTIONS, self)
        self.toolbar.valueChanged.connect(self._align)
        self.toolbar.hide()
        self.editor = QSpinBox(self)
        self.editor.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.editor.setRange(-LIMIT, LIMIT)
        self.editor.setSuffix(" px")
        self.editor.setFixedSize(108, 32)
        self.editor.hide()
        self.editor.editingFinished.connect(self._finish_number)

    def _align(self, value):
        if len(self.selection) == 1:
            self.edited.emit(realign(self.draft, next(iter(self.selection)), value), True)

    def set_selection(self, rows):
        self.selection = set(rows)
        self.selectionChanged.emit()
        self.update()

    def set_zoom(self, factor, at=None):
        old = self.zoom
        self.zoom = min(6.0, max(.35, factor))
        if at is None:
            self.pan = QPointF()
        else:
            delta = at - QPointF(self.rect().center())
            self.pan = delta - (delta - self.pan) * (self.zoom / old)
        self.zoomChanged.emit()
        self.update()

    def viewport(self):
        w, h = self.output
        scale = min((self.width() - 106) / w, (self.height() - 100) / h) * self.zoom
        screen = QRectF(0, 0, w * scale, h * scale)
        screen.moveCenter(QPointF(self.rect().center()) + self.pan)
        return screen, scale

    def geometry_rows(self):
        boxes, shifts = row_boxes(self.draft, self.output, self.font_px, self.vertical, self.measured)
        if self.preview is not None and self.preview.ready:
            for row in self.measured:
                if row.slot < len(boxes):
                    boxes[row.slot] = QRectF(*row.rect)
                    shifts[row.slot] = row.shift
        return boxes, shifts

    def screen_boxes(self):
        rect, scale = self.viewport()
        return [QRectF(rect.left() + b.left() * scale, rect.top() + b.top() * scale,
                       b.width() * scale, b.height() * scale) for b in self.geometry_rows()[0]]

    def _label(self, p, key, center, value, color):
        text = f"{round(value)} px"
        rect = QRectF(0, 0, max(48, p.fontMetrics().horizontalAdvance(text) + 14), 22)
        rect.moveCenter(center)
        rect.moveLeft(max(2, min(rect.left(), self.width() - rect.width() - 2)))
        rect.moveTop(max(2, min(rect.top(), self.height() - rect.height() - 2)))
        self._labels[key] = (rect, value)
        p.setPen(QPen(color, .8))
        p.setBrush(QColor("#192232"))
        p.drawRoundedRect(rect, 5, 5)
        p.setPen(color)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_guides(self, p, r, scale):
        layout = self.draft
        p.setPen(QPen(GUIDE, 1, Qt.PenStyle.DashLine))
        x, y = r.center().x(), r.center().y()
        p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        if not self.vertical:
            m = layout.horizontal_margin_px * scale
            for x in (r.left() + m, r.right() - m):
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        if layout.line_y_position != "center":
            m = layout.line_y_margin_px * scale
            y = r.top() + m if layout.line_y_position == "top" else r.bottom() - m
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        if self._guide is not None:
            x = r.left() + self._guide * scale
            p.setPen(QPen(CYAN, 2))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))

    def _draw_rulers(self, p, r, scale):
        p.setPen(GUIDE)
        step = 10
        while step * scale < 55:
            step *= 2
        for i in range(0, self.output[0], step):
            x = r.left() + i * scale
            p.drawLine(QPointF(x, r.top() - 5), QPointF(x, r.top()))
            p.drawText(QPointF(x + 2, r.top() - 8), str(i))
        for i in range(0, self.output[1], step):
            y = r.top() + i * scale
            p.drawLine(QPointF(r.left() - 5, y), QPointF(r.left(), y))
            p.drawText(QRectF(r.left() - 49, y - 10, 42, 20), Qt.AlignmentFlag.AlignCenter, str(i))

    def _dimensions(self, p, r, scale, boxes):
        layout = self.draft
        if not self.vertical:
            m = layout.horizontal_margin_px
            self._label(p, "horizontal_margin_px", QPointF(r.left() + m * scale, r.top() + 17), m, CYAN)
            if len(boxes) > 1 and not layout.line_offsets_y:
                i = min(min(self.selection, default=0), len(boxes) - 2)
                y1, y2 = boxes[i].bottom(), boxes[i + 1].top()
                x = r.center().x()
                p.setPen(CYAN)
                p.drawLine(QPointF(x, y1), QPointF(x, y2))
                self._label(p, "line_gap_px", QPointF(x, (y1 + y2) / 2), layout.line_gap_px, CYAN)
        if layout.line_y_position != "center":
            top = layout.line_y_position == "top"
            x, y = r.center().x(), r.top() if top else r.bottom()
            p.setPen(CYAN)
            p.drawLine(QPointF(x, y), QPointF(x, y + (1 if top else -1) * layout.line_y_margin_px * scale))
            self._label(p, "line_y_margin_px", QPointF(x, y + (-19 if top else 19)), layout.line_y_margin_px, CYAN)
        if len(self.selection) == 1:
            i = next(iter(self.selection))
            b = boxes[i]
            y = b.center().y()
            for key, outer, inner, sign in (("left", r.left(), b.left(), -1), ("right", r.right(), b.right(), 1)):
                p.setPen(QPen(WHITE, 1, Qt.PenStyle.DotLine))
                p.drawLine(QPointF(outer, y), QPointF(inner, y))
                distance = sign * (outer - inner) / scale
                x = (outer + inner) / 2 if abs(outer - inner) > 76 else outer + sign * 24
                self._label(p, key, QPointF(x, y), distance, WHITE if distance >= 0 else AMBER)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#161a22"))
        if self.draft is None:
            p.end()
            return
        r, scale = self.viewport()
        p.fillRect(r, QColor("#080b11"))
        if self.background is not None:
            # Same contain rule and black bars as the main preview and the export.
            p.fillRect(r, Qt.GlobalColor.black)
            fitted = QRectF(QPointF(), QSizeF(self.background.size()).scaled(
                r.size(), Qt.AspectRatioMode.KeepAspectRatio))
            fitted.moveCenter(r.center())
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(fitted, self.background)
        p.setPen(GUIDE)
        p.drawRect(r)
        self._labels.clear()
        if self.rulers:
            self._draw_rulers(p, r, scale)
        p.save()
        p.setClipRect(r)
        if self.guides:
            self._draw_guides(p, r, scale)
        ready = self.preview is not None and self.preview.paint(p, r, 0)
        boxes = self.screen_boxes()
        shifts = self.geometry_rows()[1]
        accent = QColor(palette().accent_primary)
        for i, box in enumerate(boxes):
            selected = i in self.selection
            warning = not r.adjusted(-.1, -.1, .1, .1).contains(box) or any(
                i != j and box.intersects(other) for j, other in enumerate(boxes))
            color = AMBER if warning else accent if selected else WHITE
            if self.guides and shifts[i]:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(GUIDE, 1, Qt.PenStyle.DashLine))
                p.drawRect(box.translated(-shifts[i] * scale, 0))
            if not ready:
                fill = QColor(accent)
                fill.setAlpha(205 if selected else 104)
                p.fillRect(box, fill)
            if self.guides or selected or not ready:
                p.setPen(QPen(color, 2 if selected else 1))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(box)
                if not self.vertical:
                    a = self.draft.line_alignments[i]
                    x = (box.left(), box.center().x(), box.right())[ALIGN.index(a)]
                    p.setBrush(color)
                    p.setPen(QColor("#141923"))
                    p.drawEllipse(QPointF(x, box.center().y()), 5, 5)
            if not ready:
                a = self.draft.line_alignments[i]
                label = t(("左对齐", "居中", "右对齐")[ALIGN.index(a)])
                p.setPen(WHITE)
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, str(i + 1) if self.vertical else f"{i + 1}   {label}")
        p.restore()
        if self.guides:
            self._dimensions(p, r, scale, boxes)
        if self._rubber is not None:
            p.setPen(CYAN)
            p.fillRect(self._rubber, QColor(98, 216, 239, 35))
            p.drawRect(self._rubber)
        show = len(self.selection) == 1 and not self.vertical and self._drag is None and self.editor.isHidden()
        if show:
            i = next(iter(self.selection))
            b = boxes[i]
            show = b.intersects(QRectF(self.rect()))
            with QSignalBlocker(self.toolbar):
                self.toolbar.setValue(self.draft.line_alignments[i])
            self.toolbar.adjustSize()
            width, height = self.toolbar.width(), self.toolbar.height()
            x = max(0, min(self.width() - width, b.center().x() - width / 2))
            # Keep the buttons clear of adjacent lyrics and editable dimensions.
            obstacles = boxes + [rect for rect, _ in self._labels.values()]
            for y in (b.top() - height - 8, b.bottom() + 8,
                      min(box.top() for box in boxes) - height - 8,
                      max(box.bottom() for box in boxes) + 8):
                candidate = QRectF(x, y, width, height)
                if 0 <= y <= self.height() - height and not any(candidate.intersects(rect) for rect in obstacles):
                    self.toolbar.move(round(x), round(y))
                    break
            else:
                show = False
        self.toolbar.setVisible(show)
        p.end()

    def _hit(self, pt):
        for key, (rect, _) in reversed(self._labels.items()):
            if rect.contains(pt):
                return key
        for i, box in reversed(list(enumerate(self.screen_boxes()))):
            if box.adjusted(-3, -4, 3, 4).contains(pt):
                return i
        return None

    def mouseDoubleClickEvent(self, event):
        key = self._hit(event.position())
        if isinstance(key, str):
            rect, value = self._labels[key]
            self._drag = None
            self._number_key = key
            self._number_start = round(value)
            self.editor.setValue(round(value))
            self.editor.move(int(min(rect.left(), self.width() - self.editor.width())), int(rect.top()))
            self.editor.show()
            self.editor.setFocus()
            self.editor.selectAll()
            self.update()

    def _finish_number(self):
        if self.editor.isHidden():
            return
        self.editor.hide()
        key = self._number_key
        if key in ("left", "right"):
            sign = 1 if key == "left" else -1
            self._move(sign * (self.editor.value() - self._number_start), 0)
        else:
            self.edited.emit(replace(self.draft, **{key: self.editor.value()}), True)
        self.update()

    def mousePressEvent(self, event):
        if event.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            return
        self.setFocus()
        pt = event.position()
        key = self._hit(pt)
        if self._space or event.button() == Qt.MouseButton.MiddleButton:
            key = "pan"
        elif isinstance(key, int):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.set_selection(self.selection ^ {key})
                return
            if key not in self.selection:
                self.set_selection({key})
            key = "rows"
        elif key is None:
            self.set_selection(set())
            key = "select"
        self._drag = (key, pt, self.draft, self.geometry_rows()[0], self.pan)
        self.update()

    def mouseMoveEvent(self, event):
        pt = event.position()
        if not self._drag:
            hit = self._hit(pt)
            cursor = Qt.CursorShape
            self.setCursor(cursor.OpenHandCursor if self._space else
                           cursor.SizeAllCursor if isinstance(hit, int) else
                           cursor.SizeVerCursor if hit in ("line_y_margin_px", "line_gap_px") else
                           cursor.SizeHorCursor if hit else cursor.CrossCursor)
            return
        key, start, layout, boxes, pan = self._drag
        delta = pt - start
        scale = self.viewport()[1]
        dx, dy = round(delta.x() / scale), round(delta.y() / scale)
        if key == "pan":
            self.pan = pan + delta
        elif key == "select":
            self._rubber = QRectF(start, pt).normalized()
        else:
            if key in ("rows", "left", "right"):
                threshold = 7 / scale if self.snap and not event.modifiers() & Qt.KeyboardModifier.AltModifier else 0
                draft, self._guide = move_rows(layout, self.selection, dx, dy if key == "rows" else 0,
                                               boxes, self.output, vertical=self.vertical, snap=threshold)
            else:
                amount = dx if key == "horizontal_margin_px" else dy
                if key != "horizontal_margin_px" and layout.line_y_position == "bottom":
                    amount = -amount
                draft = replace(layout, **{key: bounded(getattr(layout, key) + amount)})
            self.edited.emit(draft, False)
        self.update()

    def mouseReleaseEvent(self, event):
        if not self._drag:
            return
        key = self._drag[0]
        self._drag = self._guide = None
        if key == "select" and self._rubber is not None:
            self.set_selection({i for i, box in enumerate(self.screen_boxes()) if self._rubber.intersects(box)})
            self._rubber = None
        elif key != "pan":
            self.edited.emit(self.draft, True)
        self.update()

    def _move(self, dx, dy):
        if self.selection:
            draft, _ = move_rows(self.draft, self.selection, dx, dy, self.geometry_rows()[0],
                                  self.output, vertical=self.vertical)
            self.edited.emit(draft, True)

    def keyPressEvent(self, event):
        key = Qt.Key
        directions = {key.Key_Left: (-1, 0), key.Key_Right: (1, 0), key.Key_Up: (0, -1), key.Key_Down: (0, 1)}
        if event.key() == key.Key_Space:
            self._space = True
        elif event.key() in directions:
            step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            x, y = directions[event.key()]
            self._move(x * step, y * step)
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self._space = False
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self._space = False
        super().focusOutEvent(event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(self.zoom * 1.15 ** (event.angleDelta().y() / 120), event.position())
        else:
            event.ignore()
