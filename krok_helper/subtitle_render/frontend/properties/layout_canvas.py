"""Interactive output-space guides for the layout property editor."""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import QPointF, QRectF, QSignalBlocker, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QSpinBox, QWidget
from strange_uta_game.frontend.middle_autoscroll import exclude_from_middle_autoscroll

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

    def __init__(self, size, style, parent=None, *, compact=False):
        super().__init__(parent)
        self.output = size
        self.font_px = max(style.font_size_px, 1)
        self.vertical = style.vertical
        self.draft = None
        # Room for the distance labels around the screen.
        self.margins = (76, 60) if compact else (106, 100)
        self.selection = set() if compact else {0}
        self.compact = compact
        self.ruby = False  # The readings are selected. Only the layout page has settings for them.
        self.zoom = 1.0
        self.pan = QPointF()
        self.guides = self.snap = True
        self.rulers = False
        self.frame = self.rendered = self.background = None
        self.waiting = False  # The first page is still being rendered.
        self._labels = {}
        self._drag = self._guide = self._rubber = None
        self._space = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        exclude_from_middle_autoscroll(self)  # The middle button moves the picture.
        self.setMinimumSize(260, 180) if compact else self.setMinimumSize(320, 260)
        bind(self.setAccessibleName, "布局画布")
        self.toolbar = None
        if not compact:  # The layout page shows the alignment next to the canvas.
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

    def set_selection(self, rows, ruby=False):
        self.selection, self.ruby = set(rows), ruby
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
        scale = min((self.width() - self.margins[0]) / w, (self.height() - self.margins[1]) / h) * self.zoom
        screen = QRectF(0, 0, w * scale, h * scale)
        screen.moveCenter(QPointF(self.rect().center()) + self.pan)
        return screen, scale

    def show_page(self, frame, layout):
        """Show lyrics rendered with ``layout``; ``None`` brings back the plain blocks."""
        self.frame, self.rendered = frame, layout
        self.update()

    @property
    def measured(self):
        """Lyric rows of the picture, as long as it has one for every layout row."""
        if self.frame is None or len(self.rendered.line_alignments) != len(self.draft.line_alignments):
            return ()
        return self.frame.rows

    def geometry_rows(self):
        rows = self.measured
        boxes, shifts = row_boxes(self.draft, self.output, self.font_px, self.vertical, rows)
        if rows:
            # Move the rendered rows by as much as the layout moved since then.
            before, base = row_boxes(self.rendered, self.output, self.font_px, self.vertical, rows)
            for row in rows:
                if row.slot < len(boxes):
                    boxes[row.slot] = QRectF(*row.rect).translated(
                        boxes[row.slot].topLeft() - before[row.slot].topLeft())
                    shifts[row.slot] += row.shift - base[row.slot]
        return boxes, shifts

    def _to_screen(self, box):
        rect, scale = self.viewport()
        return QRectF(rect.left() + box.left() * scale, rect.top() + box.top() * scale,
                      box.width() * scale, box.height() * scale)

    def screen_boxes(self):
        return [self._to_screen(box) for box in self.geometry_rows()[0]]

    def ink_boxes(self):
        """What each row covers on screen, with its readings and outlines."""
        boxes = self.geometry_rows()[0]
        covers = [self._to_screen(box) for box in boxes]
        for row in self.measured:
            if row.layer is not None and row.slot < len(boxes):
                moved = boxes[row.slot].topLeft() - QPointF(*row.rect[:2])
                ink = self._to_screen(QRectF(*row.layer.ink).translated(moved))
                covers[row.slot] = covers[row.slot].united(ink)
        return covers

    def reading_boxes(self):
        """The readings of each row on screen."""
        boxes = self.geometry_rows()[0]
        return [(row.slot, self._to_screen(QRectF(*rect).translated(boxes[row.slot].topLeft() - QPointF(*row.rect[:2]))))
                for row in self.measured if row.slot < len(boxes) for rect in row.readings]

    def _draw_lyrics(self, p, r):
        frame = self.frame
        sx, sy = r.width() / frame.pixel_size[0], r.height() / frame.pixel_size[1]
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        def draw(image, origin, moved=QPointF()):
            p.drawImage(QRectF(r.left() + origin[0] * sx + moved.x(), r.top() + origin[1] * sy + moved.y(),
                               image.width() * sx, image.height() * sy), image)

        rows = self.measured
        if self.draft == self.rendered or not rows:
            draw(frame.images[0], frame.origin)
            return
        boxes, scale = self.geometry_rows()[0], self.viewport()[1]
        for row in sorted(rows, key=lambda row: row.line, reverse=True):  # The first line is on top.
            if row.layer is not None and row.slot < len(boxes):
                draw(row.layer.image, row.layer.origin, (boxes[row.slot].topLeft() - QPointF(*row.rect[:2])) * scale)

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

    def _gap_x(self, r, y, row):
        """Where the row spacing can be shown without hiding readings, or else the middle."""
        covers = [box.adjusted(3, 3, -3, -3) for box in self.ink_boxes()[row:row + 2]]
        for x in (r.center().x(), *(x for box in reversed(covers) for x in (box.left() - 32, box.right() + 32))):
            tag = QRectF(x - 27, y - 11, 54, 22)
            if r.left() <= tag.left() and tag.right() <= r.right() and not any(tag.intersects(box) for box in covers):
                return x
        return r.center().x()

    def _dimensions(self, p, r, scale, boxes):
        layout = self.draft
        if not self.vertical:
            m = layout.horizontal_margin_px
            y = r.bottom() - 17 if layout.line_y_position == "top" else r.top() + 17  # Away from the lyrics.
            self._label(p, "horizontal_margin_px", QPointF(r.left() + m * scale, y), m, CYAN)
            if len(boxes) > 1 and not layout.line_offsets_y:
                i = min(min(self.selection, default=0), len(boxes) - 2)
                y1, y2 = boxes[i].bottom(), boxes[i + 1].top()
                x = self._gap_x(r, (y1 + y2) / 2, i)
                p.setPen(CYAN)
                p.drawLine(QPointF(x, y1), QPointF(x, y2))
                self._label(p, "line_gap_px", QPointF(x, (y1 + y2) / 2), layout.line_gap_px, CYAN)
        if layout.line_y_position != "center":
            top = layout.line_y_position == "top"
            x, y = r.center().x(), r.top() if top else r.bottom()
            p.setPen(CYAN)
            p.drawLine(QPointF(x, y), QPointF(x, y + (1 if top else -1) * layout.line_y_margin_px * scale))
            self._label(p, "line_y_margin_px", QPointF(x, y + (-19 if top else 19)), layout.line_y_margin_px, CYAN)
        if boxes and len(self.selection) == 1:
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
        measured = self.measured
        # Rows that could not be cut apart fall back to blocks while they move.
        movable = bool(measured) and (self.draft == self.rendered or any(row.layer for row in measured))
        ready = self.frame is not None and (movable or not measured)
        if ready:
            self._draw_lyrics(p, r)
        # A picture with another number of rows stays up without boxes until the next one arrives.
        blocks = not ready and (self.frame is not None or not self.waiting)
        boxes = self.screen_boxes() if movable or blocks else []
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
        if self.ruby and ready:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(accent, 2))
            for _, box in self.reading_boxes():
                p.drawRoundedRect(box.adjusted(-3, -3, 3, 3), 3, 3)
        p.restore()
        if self.guides:
            self._dimensions(p, r, scale, boxes)
        if self._rubber is not None:
            p.setPen(CYAN)
            p.fillRect(self._rubber, QColor(98, 216, 239, 35))
            p.drawRect(self._rubber)
        if self.toolbar is not None:
            self._place_toolbar(boxes)
        p.end()

    def _place_toolbar(self, boxes):
        show = bool(boxes) and len(self.selection) == 1 and not self.vertical
        show = show and self._drag is None and self.editor.isHidden()
        if show:
            i = next(iter(self.selection))
            b = boxes[i]
            show = b.intersects(QRectF(self.rect()))
            with QSignalBlocker(self.toolbar):
                self.toolbar.setValue(self.draft.line_alignments[i])
            self.toolbar.adjustSize()
            width, height = self.toolbar.width(), self.toolbar.height()
            x = max(0, min(self.width() - width, b.center().x() - width / 2))
            # Keep the buttons clear of lyrics, readings and editable dimensions.
            covers = self.ink_boxes()
            obstacles = covers + [rect for rect, _ in self._labels.values()]
            for y in (covers[i].top() - height - 8, covers[i].bottom() + 8,
                      min(box.top() for box in covers) - height - 8,
                      max(box.bottom() for box in covers) + 8):
                candidate = QRectF(x, y, width, height)
                if 0 <= y <= self.height() - height and not any(candidate.intersects(rect) for rect in obstacles):
                    self.toolbar.move(round(x), round(y))
                    break
            else:
                show = False
        self.toolbar.setVisible(show)

    def _hit(self, pt):
        for key, (rect, _) in reversed(self._labels.items()):
            if rect.contains(pt):
                return key
        # A row with lower ruby is as tall as its readings, so they come first.
        rows = [(i, box) for i, box in reversed(list(enumerate(self.screen_boxes())))]
        readings = [(("ruby", i), box) for i, box in self.reading_boxes()] if self.compact else []
        for grow in (0, 3):
            for key, box in readings + rows:
                if box.adjusted(-grow, -grow, grow, grow).contains(pt):
                    return key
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
                           cursor.PointingHandCursor if isinstance(hit, tuple) else
                           cursor.SizeAllCursor if isinstance(hit, int) else
                           cursor.SizeVerCursor if hit in ("line_y_margin_px", "line_gap_px") else
                           cursor.SizeHorCursor if hit else cursor.CrossCursor)
            return
        key, start, layout, boxes, pan = self._drag
        delta = pt - start
        scale = self.viewport()[1]
        dx, dy = round(delta.x() / scale), round(delta.y() / scale)
        if isinstance(key, tuple):
            if delta.manhattanLength() < 4:
                return
            # Dragging a reading moves the row it belongs to.
            if key[1] not in self.selection:
                self.set_selection({key[1]})
            key = "rows"
            self._drag = (key, start, layout, boxes, pan)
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
        elif isinstance(key, tuple):
            self.set_selection((), ruby=True)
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
