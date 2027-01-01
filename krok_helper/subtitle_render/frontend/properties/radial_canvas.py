"""Direct colour editing on the expanded radial preview. All distances here are logical pixels."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import cached_property

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtGui import (
    QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QTransform,
)
from PyQt6.QtWidgets import QApplication

from .color_controls import _normalize_hex, display_color
from .roles.fills import GradientStopsEditor, RadialGradientPad, _normalized_stop_position
from .text import bind, t


@dataclass(frozen=True)
class RadialAxis:
    """The unit disk maps to the same rotated ellipse as the live gradient brush."""

    transform: QTransform
    angle: float  # Screen angle of the control line, independent of the brush.
    viewport: QRectF

    @cached_property
    def center(self):
        return self.transform.map(QPointF())

    def fraction(self, point: QPointF) -> float:
        local = self.transform.inverted()[0].map(point)
        return math.hypot(local.x(), local.y())

    @cached_property
    def direction(self):
        return QPointF(math.cos(self.angle), math.sin(self.angle))

    @cached_property
    def vector(self):
        unit = self.direction
        return unit / self.fraction(self.center + unit)

    @cached_property
    def handle(self):
        end = self.center + self.vector
        outward = end + self.direction * 25
        margin = self.viewport.adjusted(10, 10, -10, -10)
        if margin.contains(outward):
            return outward
        # A fitted ellipse can end right against the canvas edge.
        tangent = QPointF(-self.direction.y(), self.direction.x())
        for sign in (1, -1):
            side = end + tangent * (sign * 26)
            if margin.contains(side):
                return side
        return outward

    def ring(self, fraction: float) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(QPointF(), fraction, fraction)
        return self.transform.map(path)

    def ring_distance(self, point: QPointF, fraction: float) -> float:
        # Convert a radial error to a perpendicular distance near the ellipse.
        # A fixed percentage tolerance is unusable on thin or zoomed ellipses.
        inverse = self.transform.inverted()[0]
        local = inverse.map(point)
        length = math.hypot(local.x(), local.y())
        if length < 1e-8:
            return math.inf
        dx = local.x() * inverse.m11() + local.y() * inverse.m12()
        dy = local.x() * inverse.m21() + local.y() * inverse.m22()
        return abs(length - fraction) * length / math.hypot(dx, dy)

    def markers(self, stops):
        """Fan out close neighbours, keeping the real radial positions on the line."""
        vector = self.vector
        length = math.hypot(vector.x(), vector.y())
        normal = QPointF(-vector.y(), vector.x()) / length
        # Reuse a lane once the last diamond in it is 17 px away. A long
        # sequence of close stops should not grow into an off-screen column.
        lanes = []
        for pos, _ in stops:
            point = self.center + vector * (pos / 100)
            distance = pos * length / 100
            lane = next((i for i, last in enumerate(lanes) if distance - last >= 17), len(lanes))
            if lane == len(lanes):
                lanes.append(distance)
            else:
                lanes[lane] = distance
            offset = ((lane + 1) // 2) * (18 if lane % 2 else -18)
            yield point, point + normal * offset


class RadialStopsEditor(GradientStopsEditor):
    """Use one list and one selection for both the strip and the canvas."""

    started = Signal()
    finished = Signal()
    cancelled = Signal()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self.started.emit()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._end_drag(merge=False)
            self.finished.emit()

    def mouseDoubleClickEvent(self, event):
        super().mouseDoubleClickEvent(event)
        self.finished.emit()

    def keyPressEvent(self, event):
        if self._dragging and event.key() == Qt.Key.Key_Escape:
            self._end_drag(merge=False)
            self.cancelled.emit()
            return
        super().keyPressEvent(event)

    def _apply_drag_position(self, position):
        if self._drag_snapshot is not None:
            self.move_marker(self._drag_snapshot, self._dragged_snapshot_index, position)

    def cancel_drag(self):
        if self._dragging:
            self._end_drag(merge=False)

    def move_marker(self, origin, index, position):
        # Keep equal-position colours in stable order. Never coalesce two neighbouring
        # stops as a side effect of moving one on a short control line.
        if origin[index][0] in (0, 100):
            return
        pos = _normalized_stop_position(max(0.001, min(position, 99.999)))
        stops = list(origin)
        stops[index] = (pos, origin[index][1])
        order = sorted(range(len(stops)), key=lambda i: stops[i][0])
        moved = [stops[i] for i in order]
        selected = order.index(index)
        if moved == self._stops and selected == self._selected:
            return
        self._stops = moved
        self._selected = selected
        self._emit_stops_changed()

    def color_at(self, percent):
        return self._interpolated_color(percent)


@dataclass
class _Drag:
    kind: str
    start: QPointF
    axis: RadialAxis
    index: int
    stops: list
    direction: float | None
    moved: bool = False


class RadialCanvas(RadialGradientPad):
    modeChanged = Signal(str)
    editStarted = Signal()
    editCancelled = Signal()
    chooseColor = Signal()

    def __init__(self, strip: RadialStopsEditor, parent):
        super().__init__(parent, expanded=True)
        self.strip = strip
        self._mode = "shape"
        self._alt = self._hidden = False
        self._guides = "auto"
        self._direction = None
        self._display_mode = None
        self._pointer = None
        self._drag: _Drag | None = None
        self._pending_click = QTimer(self)
        self._pending_click.setSingleShot(True)
        self._pending_click.timeout.connect(self.editFinished)
        self._update_mode()

    @property
    def color_mode(self):
        if self._drag is not None:
            return True
        if self._drag_handle is not None:
            return False
        return (self._mode == "color") != self._alt

    @property
    def dragging(self):
        return self._drag is not None or self._drag_handle is not None

    def set_mode(self, mode):
        if self.dragging:
            return
        self._mode = mode
        self._update_mode()

    def set_guides(self, guides):
        self._guides = guides
        self.update()

    def _update_mode(self):
        mode = "color" if self.color_mode else "shape"
        self.update()
        if mode == self._display_mode:
            return
        self._display_mode = mode
        self._pointer = None
        self._hover_handle = None
        if self.color_mode:
            bind(self.setToolTip, "单击添加色阶，双击改色。拖动菱形或等色线调整位置，拖动末端圆环只改变控制线方向。")
        else:
            bind(self.setToolTip, "拖动蓝点移动中心，拖动白点调整半径。拖动椭圆虚线旋转，按住 Shift 每 15° 吸附，双击虚线将角度归零。")
        self.modeChanged.emit(mode)
        self._update_cursor(None)

    def axis(self):
        box = self._box_rect()
        transform = self._ellipse_transform()
        transform.scale(box.width() * self._rx / 100, box.height() * self._ry / 100)
        rect = self._pad_rect()
        if self._direction is not None:
            return RadialAxis(transform, self._direction, rect)
        # Prefer a horizontal strip. If it is clipped or very short, use the
        # longest visible alternative (including the ellipse's own major axis).
        right = RadialAxis(transform, 0, rect)
        if right.vector.x() >= 90 and rect.contains(right.center + right.vector):
            return right
        choices = [RadialAxis(transform, math.radians(a), rect)
                   for a in (0, 180, 90, 270, self.rotation_deg, self.rotation_deg + 90,
                             self.rotation_deg + 180, self.rotation_deg + 270)]
        return max(choices, key=lambda a: (rect.contains(a.center + a.vector),
                                            math.hypot(a.vector.x(), a.vector.y())))

    def _visible_rings(self):
        if self._guides == "off":
            return []
        selected = self.strip.selected_index
        return [i for i, (pct, _) in enumerate(self._stops)
                if 0 < pct < 100 and (self._guides == "all" or i == selected)]

    def _color_hit(self, point, axis):
        if (point - axis.handle).manhattanLength() < 14:
            return "direction", -1
        selected = self.strip.selected_index

        def priority(item):
            distance, index = item
            return distance, index != selected

        distance, index = min(
            ((math.hypot(p.x() - point.x(), p.y() - point.y()), i)
             for i, (_, p) in enumerate(axis.markers(self._stops))), key=priority)
        if distance <= 9:
            return "marker", index
        fraction = axis.fraction(point)
        if fraction >= 1:
            return "outside", len(self._stops) - 1
        rings = self._visible_rings()
        if selected in rings and axis.ring_distance(point, self._stops[selected][0] / 100) <= 4:
            return "ring", selected
        if rings:
            distance, index = min(((axis.ring_distance(point, self._stops[i][0] / 100), i)
                                   for i in rings), key=priority)
            if distance <= 4:
                return "ring", index
        percent = _normalized_stop_position(fraction * 100)
        for i, (pos, _) in enumerate(self._stops):
            if percent == pos:
                return "marker", i
        return "insert", -1

    def _paint_controls(self, painter: QPainter) -> bool:
        if self._hidden:
            return True
        axis = self.axis()
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        selected = self.strip.selected_index
        rings = self._visible_rings()
        if self._drag and self._drag.kind in ("marker", "ring"):
            rings = [i for i in rings if i == selected]
        for i in rings:
            active = i == selected and self.color_mode
            path = axis.ring(self._stops[i][0] / 100)
            painter.setPen(QPen(QColor(0, 0, 0, 140 if active else 85), 3 if active else 2))
            painter.drawPath(path)
            painter.setPen(QPen(QColor("#65DFFF") if active else QColor(255, 255, 255, 140),
                                1.6 if active else 1))
            painter.drawPath(path)
        if self.color_mode:
            self._paint_axis(painter, axis)
        painter.restore()
        return self.color_mode

    @staticmethod
    def _diamond(painter, point, color, selected):
        size = 8 if selected else 6
        dx, dy = QPointF(size, 0), QPointF(0, size)
        polygon = QPolygonF([point + dx, point + dy, point - dx, point - dy])
        painter.setBrush(display_color(color))
        painter.setPen(QPen(QColor("#152033"), 4))
        painter.drawPolygon(polygon)
        painter.setPen(QPen(QColor("#65DFFF" if selected else "#FFFFFF"), 2 if selected else 1))
        painter.drawPolygon(polygon)

    def _paint_axis(self, painter, axis):
        center, vector = axis.center, axis.vector
        end = center + vector
        if self._guides != "off":
            for color, width in ((QColor(0, 0, 0, 130), 2.5), (QColor("white"), 1)):
                painter.setPen(QPen(color, width, Qt.PenStyle.DashLine))
                painter.drawPath(axis.ring(1))
        point = self._pointer
        if self._drag:
            kind, index = self._drag.kind, self.strip.selected_index
        elif point is not None:
            kind, index = self._color_hit(point, axis)
        else:
            kind, index = "", -1
        candidate = kind == "insert" and point is not None
        if candidate:
            fraction = min(1., axis.fraction(point))
            color = self.strip.color_at(fraction * 100)
            if self._guides != "off":
                painter.setPen(QPen(QColor(0, 0, 0, 150), 2.5, Qt.PenStyle.DashLine))
                painter.drawPath(axis.ring(fraction))
                painter.setPen(QPen(QColor("white"), 1, Qt.PenStyle.DashLine))
                painter.drawPath(axis.ring(fraction))

        line = QLinearGradient(center, end)
        for pos, value in self._stops:
            line.setColorAt(pos / 100, display_color(value))
        painter.setPen(QPen(QColor("#263347"), 2))
        painter.drawLine(end, axis.handle)
        for brush, width in ((QBrush(QColor("#192333")), 7), (QBrush(QColor("white")), 5),
                             (QBrush(line), 3)):
            painter.setPen(QPen(brush, width))
            painter.drawLine(center, end)
        painter.setPen(QPen(QColor("#142239"), 2))
        painter.setBrush(QColor("#65DFFF" if kind == "direction" else "#FFFFFF"))
        painter.drawEllipse(axis.handle, 7, 7)
        painter.setBrush(QColor("#263347"))
        painter.drawEllipse(axis.handle, 3, 3)
        if candidate:
            painter.setOpacity(.65)
            self._diamond(painter, center + vector * fraction, color, False)
            painter.setOpacity(1.)
        selected = self.strip.selected_index
        markers = list(axis.markers(self._stops))
        for tip, marker in markers:
            if tip != marker:
                painter.setPen(QPen(QColor("#142239"), 1.5))
                painter.drawLine(tip, marker)
        for i in sorted(range(len(markers)), key=lambda j: j == selected):
            self._diamond(painter, markers[i][1], self._stops[i][1], i == selected)
        if point is None:
            return
        if kind == "direction":
            label = t("控制线方向")
        elif kind == "outside" or (candidate and fraction >= 1):
            label = t("超出渐变范围，使用末端颜色。可在形状模式扩大半径。")
        else:
            pos, value = (fraction * 100, color) if candidate else self._stops[index]
            label = f"{pos:.2f}%   {_normalize_hex(value)}"
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
        rect = painter.boundingRect(QRectF(0, 0, min(260, self.width() - 24), 100), flags, label)
        rect.adjust(-8, -4, 8, 4)
        x = point.x() + 16
        if x + rect.width() > self.width():
            x = point.x() - rect.width() - 16
        y = point.y() - rect.height() - 16
        rect.moveTo(max(4., x), y if y >= 4 else point.y() + 16)
        painter.setBrush(QColor(15, 23, 40, 225))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 5., 5.)
        painter.setPen(QColor("white"))
        painter.drawText(rect, flags, label)

    def finish_click(self):
        if self._pending_click.isActive():
            self._pending_click.stop()
            self.editFinished.emit()

    def cancel_drag(self):
        self._pending_click.stop()
        if self._drag:
            self._direction = self._drag.direction
        self._drag = self._drag_handle = None
        self.strip.cancel_drag()
        self.release_view()
        self.editCancelled.emit()
        self._update_mode()

    def mousePressEvent(self, event):
        if self.dragging or self._pan_last is not None or self._hidden:
            return
        self.finish_click()
        if event.button() != Qt.MouseButton.LeftButton:
            self._pointer = None
            super().mousePressEvent(event)
            return
        self.editStarted.emit()
        if not self.color_mode:
            super().mousePressEvent(event)
            return
        self.freeze_view()
        self._pointer = point = event.position()
        axis = self.axis()
        kind, index = self._color_hit(point, axis)
        self._drag = _Drag(kind, point, axis, index, self.strip.stops, self._direction)
        if index >= 0:
            self.strip.select_stop(index)
        self.update()

    def _move_color(self, point):
        drag = self._drag
        delta = point - drag.start
        if not drag.moved and math.hypot(delta.x(), delta.y()) < 5:
            return
        drag.moved = True
        axis = drag.axis
        if drag.kind == "direction":
            vector = axis.handle + delta - axis.center
            self._direction = math.atan2(vector.y(), vector.x())
        elif drag.kind in ("marker", "ring"):
            # Relative movement prevents a jump when grabbing an offset marker.
            if drag.kind == "marker":
                change = QPointF.dotProduct(delta, axis.vector) / QPointF.dotProduct(axis.vector, axis.vector)
            else:
                change = axis.fraction(point) - axis.fraction(drag.start)
            position = drag.stops[drag.index][0] + change * 100
            self.strip.move_marker(drag.stops, drag.index, position)

    def mouseMoveEvent(self, event):
        if self._pan_last is not None or not self.color_mode:
            super().mouseMoveEvent(event)
            return
        self._pointer = event.position()
        if self._drag:
            self._move_color(self._pointer)
        else:
            kind, _ = self._color_hit(self._pointer, self.axis())
            if kind == "direction":
                self._update_cursor("rotate")
            elif kind in ("marker", "ring"):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            elif kind == "outside":
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()

    def _insert_at(self, point):
        percent = _normalized_stop_position(self.axis().fraction(point) * 100)
        for index, (pos, _) in enumerate(self._stops):
            if pos == percent:
                self.strip.select_stop(index)
                return
        self.strip.add_stop(percent)

    def mouseReleaseEvent(self, event):
        if self.dragging and event.button() != Qt.MouseButton.LeftButton:
            return
        if not self._drag:
            super().mouseReleaseEvent(event)
        else:
            self._pointer = event.position()
            self._move_color(self._pointer)
            drag, self._drag = self._drag, None
            if drag.kind == "insert":
                self._insert_at(self._pointer)
            self.release_view()
            # The first release of a double-click must be visible immediately,
            # but cancelling the picker must also remove this provisional stop.
            if drag.kind == "insert" and not drag.moved:
                self._pending_click.start(QApplication.doubleClickInterval())
            else:
                self.editFinished.emit()
        self._update_mode()

    def mouseDoubleClickEvent(self, event):
        if self._hidden or self.dragging or event.button() != Qt.MouseButton.LeftButton:
            return
        if not self.color_mode:
            super().mouseDoubleClickEvent(event)
            return
        if self._pending_click.isActive():
            self._pending_click.stop()
        else:
            kind, index = self._color_hit(event.position(), self.axis())
            if kind == "direction":
                return
            self.editStarted.emit()
            if index >= 0:
                self.strip.select_stop(index)
            else:
                self._insert_at(event.position())
        self.chooseColor.emit()

    def zoom_view(self, factor, anchor=None):
        # A trackpad pinch does not go through wheelEvent.
        if not self.dragging:
            super().zoom_view(factor, anchor)

    def wheelEvent(self, event):
        if not self.dragging:
            super().wheelEvent(event)

    def leaveEvent(self, event):
        if not self.dragging:
            self._pointer = None
        super().leaveEvent(event)

    def focusOutEvent(self, event):
        self.finish_click()
        if self.dragging:
            self.cancel_drag()
        self._pan_last = None
        self._alt = self._hidden = False
        self._pointer = None
        self._update_mode()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Alt, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                if key == Qt.Key.Key_Alt:
                    self._alt = True
                else:
                    self._hidden = True
                self._update_mode()
            return
        if key == Qt.Key.Key_Escape and (self.dragging or self._pending_click.isActive()):
            self.cancel_drag()
            return
        if self.dragging or self._hidden:
            return
        self.finish_click()
        if key == Qt.Key.Key_C and not event.modifiers():
            if not event.isAutoRepeat():
                self.set_mode("shape" if self.color_mode else "color")
        elif self.color_mode and key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.strip.delete_selected_stop()
        elif self.color_mode and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.editStarted.emit()
            self.chooseColor.emit()
        elif self.color_mode and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = 1.0 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 0.1
            pos = self.strip.selected_stop[0] + (step if key == Qt.Key.Key_Right else -step)
            self.strip.move_marker(self.strip.stops, self.strip.selected_index, pos)
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() in (Qt.Key.Key_Alt, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                if event.key() == Qt.Key.Key_Alt:
                    self._alt = False
                else:
                    self._hidden = False
                self._update_mode()
            return
        super().keyReleaseEvent(event)
