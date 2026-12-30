"""Fill-editor pages used by the role color section."""

from __future__ import annotations

import json
import math
from typing import Any, Callable, Optional

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPolygonF,
    QRadialGradient,
    QTransform,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    LineEdit as FluentLineEdit,
    PlainTextEdit as FluentPlainTextEdit,
    PushButton as FluentPushButton,
    RoundMenu,
    TransparentToolButton as FluentTransparentToolButton,
)

from strange_uta_game.frontend.middle_autoscroll import exclude_from_middle_autoscroll

from krok_helper.qfluent_compat import dialog_layout
from krok_helper.qt_cursor import move_cursor
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.domain.paint import (
    MATERIAL_KIND_LABELS, ColorLayerKey, KaraokeColorState, PaintFill,
)
from krok_helper.subtitle_render.domain.color import linear_rgba, rgba_float, linear_color
from krok_helper.subtitle_render.engine.render.fill_brushes import brush_for_fill
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (
    fluent_button_row,
)
from krok_helper.subtitle_render.frontend.properties.color_controls import (
    _normalize_hex,
    _parse_hex_color,
    display_color,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import (
    make_effect_preview_combo,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    CanvasSliderSpinBox,
    WheelFocusedComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    compact_property_control,
    property_field,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.widgets.trackpad import (
    is_trackpad_scroll,
    pinch_factor,
    scroll_offset,
)
from ..text import PropertyDialog, add_choice, bind, caption, icon_tip, t
from .fill_tools import compact_stops, group, tool


class GradientStopsEditor(QWidget):
    """Compact gradient stop editor for horizontal/vertical PaintFill gradients."""

    stopsChanged = Signal(list)
    stopsReversed = Signal(list)
    selectedChanged = Signal(int)
    gradientCopied = Signal()
    colorRequested = Signal()
    infoPasted = Signal()
    clipboardPasteRejected = Signal(str)

    _POINTER_BLUE = "#0B84FF"
    _POINTER_OUTLINE = "#46505F"
    _POINTER_GAP = 3
    _POINTER_ARROW_LENGTH = 6
    _POINTER_BODY_LENGTH = 18
    _POINTER_HALF_THICKNESS = 5
    _BAR_LEFT = 12
    _BAR_WIDTH = 48
    _BAR_MIN_WIDTH = 1
    _BAR_RIGHT_MARGIN = 4
    # Drop-to-merge windows (percent of the bar): releasing within these
    # distances of another marker / of a bar end counts as dropping onto it,
    # because a mouse release can never land pixel-exact. The end windows are
    # narrower so a drop near an edge snaps flush onto the endpoint.
    _DROP_MERGE_INTERIOR_PCT = 1.0
    _DROP_MERGE_ENDPOINT_PCT = 0.5

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._stops: list[tuple[float, str]] = [(0, "#FFFFFF"), (100, "#FF5A6F")]
        self._selected = 0
        self._orientation = "horizontal"
        self._hard_edges = False
        self._strip = False
        self._dragging = False
        self._drag_moved = False
        self._drag_snapshot: Optional[list[tuple[float, str]]] = None
        self._dragged_snapshot_index: Optional[int] = None
        self._last_drag_position: Optional[float] = None
        self.setMinimumHeight(52)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:  # noqa: N802
        height = 140 if self._orientation == "vertical" else 52
        if self._orientation == "vertical":
            # 12 left + 48 bar + 3 gap + 6 arrow + 18 tag + 4 right.
            # Every color bar uses the same external pointer geometry.
            return QSize(self._vertical_total_width(), height)
        return QSize(220, height)

    def _vertical_total_width(self) -> int:
        return (
            self._BAR_LEFT
            + self._BAR_WIDTH
            + self._POINTER_GAP
            + self._POINTER_ARROW_LENGTH
            + self._POINTER_BODY_LENGTH
            + self._BAR_RIGHT_MARGIN
        )

    @property
    def selected_index(self) -> int:
        return self._selected

    @property
    def selected_stop(self) -> tuple[float, str]:
        return self._stops[self._selected]

    @property
    def stops(self) -> list[tuple[float, str]]:
        return list(self._stops)

    def set_orientation(self, mode: str) -> None:
        orientation = (
            "vertical"
            if mode in {"gradient_vertical", "split_vertical"}
            else "horizontal"
        )
        hard_edges = mode == "split_vertical"
        if orientation == self._orientation and hard_edges == self._hard_edges:
            return
        self._orientation = orientation
        self._hard_edges = hard_edges
        self.setMinimumHeight(132 if orientation == "vertical" else 52)
        self.updateGeometry()
        self.update()

    def use_horizontal_strip(self, *, split: bool = False) -> None:
        # Direction belongs to the paint. The role editor always runs from 0 to 100.
        self.set_orientation("gradient_horizontal")
        self._strip = True
        self._hard_edges = split
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        bind(self.setAccessibleName, "拼色" if split else "渐变")
        self.update()

    def reverse_stops(self) -> None:
        positions = [_normalized_stop_position(100 - p) for p, _ in reversed(self._stops)]
        colors = [color for _, color in reversed(self._stops)]
        if self._hard_edges:
            # A split stop colors the interval on its right. The last point
            # closes the final band and isn't a band of its own.
            colors = colors[1:] + [colors[-1]]
        self._selected = len(positions) - 1 - self._selected
        self._stops = list(zip(positions, colors))
        self.update()
        self.selectedChanged.emit(self._selected)
        self.stopsReversed.emit(self.stops)

    def select_stop(self, index: int) -> None:
        self._selected = index
        self.selectedChanged.emit(index)
        self.update()

    def set_stops(self, stops: list[tuple[float, str]]) -> None:
        selected_position = self._stops[self._selected][0] if self._stops else 0
        self._stops = _normalize_gradient_stops(stops)
        # The panel round-trips stops back into set_stops on every drag frame;
        # among equal-position candidates keep the previously selected marker,
        # otherwise the neighbour would steal the ongoing drag.
        self._selected = min(
            range(len(self._stops)),
            key=lambda index: (
                abs(self._stops[index][0] - selected_position),
                abs(index - self._selected),
            ),
        )
        self.update()
        self.selectedChanged.emit(self._selected)

    def set_selected_color(self, color: str) -> None:
        position, old = self._stops[self._selected]
        normalized = _normalize_hex(color, old)
        self._stops[self._selected] = (position, normalized)
        if self._hard_edges and position == 100 and self._selected > 0:
            previous_position, _previous_color = self._stops[self._selected - 1]
            self._stops[self._selected - 1] = (previous_position, normalized)
        self._emit_stops_changed()

    def set_selected_position(self, position: float) -> None:
        # An explicit value (spin box) is a one-shot drag: move from a fresh
        # baseline, then settle immediately like a drop.
        self._begin_drag()
        self._drag_moved = True
        self._apply_drag_position(position)
        self._end_drag(merge=True)

    def add_stop(self, position: float, color: Optional[str] = None) -> None:
        pos = _normalized_stop_position(position)
        color = _normalize_hex(color or self._interpolated_color(pos))
        self._stops.append((pos, color))
        self._stops = _normalize_gradient_stops(self._stops)
        self._selected = self._index_for_position(pos)
        self._emit_stops_changed()

    def delete_selected_stop(self) -> None:
        if len(self._stops) <= 2:
            return
        position, _color = self._stops[self._selected]
        if position in {0, 100}:
            return
        del self._stops[self._selected]
        self._selected = max(0, min(self._selected, len(self._stops) - 1))
        self._emit_stops_changed()

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = self._bar_rect()
            painter.setPen(QColor(palette().card_border))
            if self._hard_edges:
                # Clip all bands to the same rounded outline used by gradients.
                clip = QPainterPath()
                clip.addRoundedRect(rect, 4, 4)
                painter.save()
                painter.setClipPath(clip)
                for index, (position, color) in enumerate(self._stops[:-1]):
                    next_position = self._stops[index + 1][0]
                    top = rect.top() + rect.height() * position / 100.0
                    bottom = rect.top() + rect.height() * next_position / 100.0
                    if self._strip:
                        left = rect.left() + rect.width() * position / 100.0
                        width = rect.width() * (next_position - position) / 100.0
                        band = QRectF(left, rect.top(), width, rect.height())
                    else:
                        band = QRectF(rect.left(), top, rect.width(), max(bottom - top, 0.0))
                    painter.fillRect(band, display_color(color))
                painter.restore()
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(rect, 4, 4)
            else:
                gradient = (
                    QLinearGradient(rect.left(), rect.top(), rect.right(), rect.top())
                    if self._orientation == "horizontal"
                    else QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
                )
                for position, color in self._stops:
                    gradient.setColorAt(position / 100.0, display_color(color))
                painter.setBrush(gradient)
                painter.drawRoundedRect(rect, 4, 4)

            # Draw the selected pointer last so clustered stops never cover it.
            indices = [
                index for index in range(len(self._stops)) if index != self._selected
            ]
            indices.append(self._selected)
            for index in indices:
                position, _color = self._stops[index]
                selected = index == self._selected
                marker = self._marker_polygon(position, selected=selected)
                if self._strip:
                    if selected:
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.setPen(QPen(QColor("#14161B"), 4, join=Qt.PenJoinStyle.RoundJoin))
                        painter.drawPolygon(marker)
                    painter.setBrush(QColor(palette().input_bg))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawPolygon(marker)
                    painter.setBrush(display_color(_color))
                    painter.setPen(QPen(QColor("#FFFFFF" if selected else palette().text_secondary),
                                        1.7 if selected else 1, join=Qt.PenJoinStyle.RoundJoin))
                else:
                    painter.setBrush(QColor(self._POINTER_BLUE if selected else palette().input_bg))
                    painter.setPen(QPen(QColor(self._POINTER_OUTLINE), 1.5))
                painter.drawPolygon(marker)
        finally:
            painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._strip:
            QToolTip.hideText()
        pos = self._position_from_point(event.position())
        nearest = self._nearest_marker_index(event.position())
        if self._dragging:
            self._end_drag(merge=False)
        hit_rect = self._bar_rect().adjusted(-8, -8, 8, 8).united(
            self._pointer_lane_rect().adjusted(-10, -10, 10, 10)
        )
        if nearest is not None:
            self.select_stop(nearest)
            self._begin_drag()
        elif hit_rect.contains(event.position()):
            self.add_stop(pos)
            self._begin_drag()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._dragging:
            if self._strip:
                index = self._nearest_marker_index(event.position())
                if index is None:
                    QToolTip.hideText()
                else:
                    pos, color = self._stops[index]
                    QToolTip.showText(event.globalPosition().toPoint(), f"{pos:.3f}%  ·  {color}", self)
            return
        self._apply_drag_position(self._position_from_point(event.position()))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802, ARG002
        if not self._dragging:
            return
        self._end_drag(merge=True)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if self._strip and event.button() == Qt.MouseButton.LeftButton:
            index = self._nearest_marker_index(event.position())
            if index is not None:
                self._end_drag(merge=False)
                self._selected = index
                self.selectedChanged.emit(index)
                self.update()
                self.colorRequested.emit()
            # The first press already inserted a stop if this was empty space.
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self._strip and not self._dragging:
            key = event.key()
            if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                self.delete_selected_stop()
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                step = 1 if key == Qt.Key.Key_Right else -1
                self._selected = (self._selected + step) % len(self._stops)
                self.selectedChanged.emit(self._selected)
                self.update()
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.colorRequested.emit()
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        label = "拼色" if self._hard_edges else "渐变"
        menu = RoundMenu(parent=self)
        copy_action = Action(t("复制{label}信息", label=t(label)), menu)
        copy_action.triggered.connect(self.copy_gradient_info)
        menu.addAction(copy_action)
        paste_action = Action(t("粘贴{label}信息…", label=t(label)), menu)
        paste_action.triggered.connect(self.paste_gradient_info)
        menu.addAction(paste_action)
        menu.exec(event.globalPos())
        event.accept()

    def copy_gradient_info(self) -> str:
        text = _gradient_stops_to_json(self._stops)
        QApplication.clipboard().setText(text)
        self.gradientCopied.emit()
        return text

    def paste_gradient_info(self) -> bool:
        dialog = _GradientStopsPasteDialog(
            QApplication.clipboard().text(),
            parent=self,
            label="拼色" if self._hard_edges else "渐变",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        self._apply_pasted_stops(dialog.stops())
        return True

    def paste_clipboard_info(self) -> bool:
        """Paste valid clipboard data immediately; offer the editor for invalid data."""
        try:
            stops = _gradient_stops_from_json(QApplication.clipboard().text())
        except ValueError as exc:
            self.clipboardPasteRejected.emit(str(exc))
            return self.paste_gradient_info()
        self._apply_pasted_stops(stops)
        return True

    def _apply_pasted_stops(self, stops: list[tuple[float, str]]) -> None:
        self.set_stops(stops)
        self.stopsChanged.emit(list(self._stops))
        self.infoPasted.emit()

    def _bar_rect(self) -> QRectF:
        if self._orientation == "horizontal":
            if self._strip:
                return QRectF(10, 2, max(self.width() - 20, 1), 25)
            return QRectF(15, 8, max(self.width() - 30, 1), 22)
        return QRectF(
            self._BAR_LEFT, 15, self._vertical_bar_width(), max(self.height() - 30, 1)
        )

    def _vertical_bar_width(self) -> float:
        # Under horizontal squeeze the bar shrinks before the right-side
        # pointer lane (tag) does. Floor of 1px matches the other adaptive
        # spans (horizontal bar width / vertical bar height).
        reserved = (
            self._BAR_LEFT
            + self._POINTER_GAP
            + self._POINTER_ARROW_LENGTH
            + self._POINTER_BODY_LENGTH
            + self._BAR_RIGHT_MARGIN
        )
        return max(min(self._BAR_WIDTH, self.width() - reserved), self._BAR_MIN_WIDTH)

    def _pointer_lane_rect(self) -> QRectF:
        if self._orientation == "horizontal":
            top = self._bar_rect().bottom() + self._POINTER_GAP + self._POINTER_ARROW_LENGTH
            return QRectF(
                self._bar_rect().left(),
                top,
                self._bar_rect().width(),
                self._POINTER_HALF_THICKNESS * 2,
            )
        left = self._bar_rect().right() + self._POINTER_GAP + self._POINTER_ARROW_LENGTH
        return QRectF(
            left,
            15,
            self._POINTER_BODY_LENGTH,
            max(self.height() - 30, 1),
        )

    def _marker_center(self, position: float) -> QPointF:
        pos = max(0.0, min(1.0, position / 100.0))
        if self._orientation == "horizontal":
            lane = self._pointer_lane_rect()
            return QPointF(lane.left() + lane.width() * pos, lane.center().y())
        lane = self._pointer_lane_rect()
        return QPointF(lane.center().x(), lane.top() + lane.height() * pos)

    def _marker_tip(self, position: float) -> QPointF:
        pos = max(0.0, min(1.0, position / 100.0))
        bar = self._bar_rect()
        if self._orientation == "horizontal":
            return QPointF(
                bar.left() + bar.width() * pos,
                bar.bottom() + self._POINTER_GAP,
            )
        return QPointF(
            bar.right() + self._POINTER_GAP,
            bar.top() + bar.height() * pos,
        )

    def _marker_polygon(self, position: float, *, selected: bool) -> QPolygonF:
        """Return an external pointer aimed at the exact stop position."""
        tip = self._marker_tip(position)
        half_thickness = self._POINTER_HALF_THICKNESS
        if self._strip:
            half_thickness = 7 if selected else 6
        if self._orientation == "horizontal":
            body_top = tip.y() + self._POINTER_ARROW_LENGTH
            body_bottom = self._pointer_lane_rect().bottom() + (2 if self._strip and selected else 0)
            points = [
                tip,
                QPointF(tip.x() - half_thickness, body_top),
                QPointF(tip.x() - half_thickness, body_bottom),
                QPointF(tip.x() + half_thickness, body_bottom),
                QPointF(tip.x() + half_thickness, body_top),
            ]
        else:
            body_left = tip.x() + self._POINTER_ARROW_LENGTH
            body_right = self._pointer_lane_rect().right()
            points = [
                tip,
                QPointF(body_left, tip.y() - half_thickness),
                QPointF(body_right, tip.y() - half_thickness),
                QPointF(body_right, tip.y() + half_thickness),
                QPointF(body_left, tip.y() + half_thickness),
            ]
        return QPolygonF(points)

    def _position_from_point(self, point: QPointF) -> float:
        if self._orientation == "horizontal":
            rect = self._bar_rect()
            ratio = (point.x() - rect.left()) / max(rect.width(), 1.0)
        else:
            rect = self._bar_rect()
            ratio = (point.y() - rect.top()) / max(rect.height(), 1.0)
        return _normalized_stop_position(round(ratio * 100, 3))

    def _nearest_marker_index(self, point: QPointF) -> Optional[int]:
        if not self._stops:
            return None
        containing = [
            index
            for index, (position, _color) in enumerate(self._stops)
            if self._marker_polygon(
                position,
                selected=index == self._selected,
            ).containsPoint(point, Qt.FillRule.WindingFill)
        ]
        candidates = containing or list(range(len(self._stops)))
        nearest = min(
            candidates,
            key=lambda index: (
                self._marker_center(self._stops[index][0]).x() - point.x()
            )
            ** 2
            + (
                self._marker_center(self._stops[index][0]).y() - point.y()
            )
            ** 2,
        )
        center = self._marker_center(self._stops[nearest][0])
        distance_sq = (center.x() - point.x()) ** 2 + (center.y() - point.y()) ** 2
        radius = 11 if self._strip else 20
        return nearest if containing or distance_sq <= radius**2 else None

    def _index_for_position(self, position: float) -> int:
        return min(range(len(self._stops)), key=lambda index: abs(self._stops[index][0] - position))

    def _begin_drag(self) -> None:
        """Freeze the drag baseline; only one marker ever moves per drag."""
        self._dragging = True
        self._drag_moved = False
        self._drag_snapshot = list(self._stops)
        self._dragged_snapshot_index = self._selected
        self._last_drag_position = self._stops[self._selected][0]

    def _end_drag(self, *, merge: bool) -> None:
        self._dragging = False
        moved = self._drag_moved
        self._drag_moved = False
        self._drag_snapshot = None
        self._dragged_snapshot_index = None
        self._last_drag_position = None
        if merge and moved:
            # Dropping a marker onto another one merges (the moved color
            # wins). Exact equality always merges; a mouse drop additionally
            # counts within the drop windows, while merely passing over a
            # marker mid-drag never deletes anything.
            self._merge_selected_collisions(
                interior_pct=self._DROP_MERGE_INTERIOR_PCT,
                endpoint_pct=self._DROP_MERGE_ENDPOINT_PCT,
            )

    def _apply_drag_position(self, position: float) -> None:
        """Rebuild the stops from the frozen baseline with the dragged marker
        at a new position.

        The baseline plus the dragged index fully determine the result, so the
        drag never consults live state that the panel round-trip rewrites, and
        a marker visiting an endpoint mid-drag can never be mistaken for the
        endpoint anchor.
        """
        snapshot = self._drag_snapshot
        dragged_index = self._dragged_snapshot_index
        if snapshot is None or dragged_index is None:
            return
        dragged_position, dragged_color = snapshot[dragged_index]
        pos = _normalized_stop_position(position)
        if pos != self._last_drag_position:
            self._drag_moved = True
            self._last_drag_position = pos
        sole_endpoint_anchor = dragged_position in {0, 100} and not any(
            stop[0] == dragged_position
            for index, stop in enumerate(snapshot)
            if index != dragged_index
        )
        if sole_endpoint_anchor and pos != dragged_position:
            # The endpoint anchor stays put; dragging it off spawns a new stop.
            stops = list(snapshot) + [(pos, dragged_color)]
        else:
            stops = [
                stop
                for index, stop in enumerate(snapshot)
                if index != dragged_index
            ] + [(pos, dragged_color)]
        moved_stop = (pos, dragged_color)
        self._stops = _normalize_gradient_stops(stops)
        # Pin the selection to the dragged marker; an equal-position neighbour
        # must not steal it (value-identical ties are visually equivalent).
        self._selected = self._stops.index(moved_stop)
        self._emit_stops_changed()

    def _merge_selected_collisions(
        self,
        *,
        interior_pct: float = 0.0,
        endpoint_pct: float = 0.0,
    ) -> None:
        """Merge the selected stop onto a nearby stop once its position settles.

        Called when the position settles (mouse release / explicit spin value),
        never per drag frame, so passing over a marker mid-drag cannot delete
        it. Exact position equality always merges. With ``interior_pct`` a
        mouse drop within that window of an interior marker snaps onto it; with
        ``endpoint_pct`` a drop within that window of a bar end snaps flush
        onto the endpoint, so the dragged color lands exactly on the bar edge.
        The dragged color wins. The spin box passes no windows: typed values
        are exact and merge only on exact equality.
        """
        position, color = self._stops[self._selected]
        if endpoint_pct and (
            position < endpoint_pct or position > 100 - endpoint_pct
        ):
            self._snap_selected_onto(0 if position < 50 else 100, color)
            return
        nearest_index: Optional[int] = None
        nearest_delta: Optional[float] = None
        for index, (other_position, _other_color) in enumerate(self._stops):
            if index == self._selected:
                continue
            if endpoint_pct and other_position in {0, 100}:
                # Bar-end stops are governed by the narrower endpoint window.
                continue
            delta = abs(other_position - position)
            if delta > 0 and not (interior_pct and delta < interior_pct):
                continue
            if nearest_delta is None or delta < nearest_delta:
                nearest_index = index
                nearest_delta = delta
        if nearest_index is not None:
            self._snap_selected_onto(self._stops[nearest_index][0], color)

    def _snap_selected_onto(self, position: float, color: str) -> None:
        """Replace any stop at ``position`` with the selected stop moved onto
        it (dragged color wins)."""
        selected_stop = self._stops[self._selected]
        stops = [
            stop
            for stop in self._stops
            if stop[0] != position and stop is not selected_stop
        ]
        stops.append((position, color))
        self._stops = _normalize_gradient_stops(stops)
        self._selected = self._stops.index((position, color))
        self._emit_stops_changed()

    def _interpolated_color(self, position: float) -> str:
        stops = _normalize_gradient_stops(self._stops)
        pos = _normalized_stop_position(position)
        left = stops[0]
        right = stops[-1]
        for index, stop in enumerate(stops):
            if stop[0] <= pos:
                left = stop
            if stop[0] >= pos:
                right = stop
                break
            if index == len(stops) - 1:
                right = stop
        if self._hard_edges or left[0] == right[0]:
            return left[1]
        ratio = (pos - left[0]) / max(right[0] - left[0], 1e-9)
        if linear_rgba(left[1]) is not None or linear_rgba(right[1]) is not None:
            a, b = rgba_float(left[1]), rgba_float(right[1])
            return linear_color(x + (y - x) * ratio for x, y in zip(a, b))
        a = QColor(left[1])
        b = QColor(right[1])
        return QColor(
            round(a.red() + (b.red() - a.red()) * ratio),
            round(a.green() + (b.green() - a.green()) * ratio),
            round(a.blue() + (b.blue() - a.blue()) * ratio),
            round(a.alpha() + (b.alpha() - a.alpha()) * ratio),
        ).name(QColor.NameFormat.HexArgb).upper()

    def _emit_stops_changed(self) -> None:
        self.update()
        self.selectedChanged.emit(self._selected)
        self.stopsChanged.emit(list(self._stops))


class _GradientStopsPasteDialog(PropertyDialog):
    """Import portable gradient-stop JSON into the current gradient bar."""

    def __init__(
        self, text: str, parent: Optional[QWidget] = None, *, label: str = "渐变"
    ) -> None:
        super().__init__(parent.window() if parent is not None else None)
        bind(self.setWindowTitle, "粘贴{label}信息", label=t(label))
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(520, 360)
        self._stops: list[tuple[float, str]] = []

        layout = dialog_layout(self)

        hint = CaptionLabel("", self)
        bind(hint.setText, "粘贴 Lin-K Lyrics {label}关键点 JSON。应用后仅替换当前{label}条的颜色和位置。", label=t(label))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.text_edit = FluentPlainTextEdit(self)
        bind(self.text_edit.setPlaceholderText, "在此粘贴{label}信息…", label=t(label))
        self.text_edit.setPlainText(text)
        layout.addWidget(self.text_edit, 1)

        from krok_helper.theme_workbench import color_scheme

        self.error_label = CaptionLabel("", self)
        self.error_label.setWordWrap(True)
        colors = color_scheme()
        self.error_label.setTextColor(colors.light_palette.error_text, colors.dark_palette.error_text)
        layout.addWidget(self.error_label)

        button_row, self.apply_button, _cancel_button = fluent_button_row(
            self, ok_text=t("应用"), cancel_text=t("取消")
        )
        layout.addLayout(button_row)
        self.text_edit.textChanged.connect(self._validate)
        self._validate()

    def stops(self) -> list[tuple[float, str]]:
        return list(self._stops)

    def _validate(self) -> bool:
        try:
            self._stops = _gradient_stops_from_json(self.text_edit.toPlainText())
        except ValueError as exc:
            self._stops = []
            bind(self.error_label.setText, exc.args[0])
            self.error_label.show()
            self.apply_button.setEnabled(False)
            return False
        bind(self.error_label.setText, "")
        self.error_label.hide()
        self.apply_button.setEnabled(True)
        return True



def _normalized_stop_position(value: object) -> float:
    try:
        position = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        position = 0.0
    if not math.isfinite(position):
        position = 0.0
    position = round(max(0.0, min(100.0, position)), 6)
    return int(position) if position.is_integer() else position


_GRADIENT_STOPS_FORMAT = "karaoke-studio/gradient-stops"
_GRADIENT_STOPS_VERSION = 1


def _gradient_stops_to_json(stops: list[tuple[float, str]]) -> str:
    normalized = _normalize_gradient_stops(stops)
    payload = {
        "format": _GRADIENT_STOPS_FORMAT,
        "version": _GRADIENT_STOPS_VERSION,
        "stops": [
            {"position": position, "color": color}
            for position, color in normalized
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _gradient_stops_from_json(text: str) -> list[tuple[float, str]]:
    if not text.strip():
        raise ValueError(t("请输入渐变信息。"))
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            t("JSON 格式错误：第 {line} 行，第 {column} 列。", line=exc.lineno, column=exc.colno)
        ) from exc
    if not isinstance(payload, dict):
        raise ValueError(t("渐变信息必须是 JSON 对象。"))
    if payload.get("format") != _GRADIENT_STOPS_FORMAT:
        raise ValueError(t("无法识别该渐变信息格式。"))
    version = payload.get("version")
    if type(version) is not int or version != _GRADIENT_STOPS_VERSION:
        raise ValueError(t("不支持的渐变信息版本：{version!r}。", version=version))
    raw_stops = payload.get("stops")
    if not isinstance(raw_stops, list) or len(raw_stops) < 2:
        raise ValueError(t("渐变信息至少需要两个关键点。"))

    stops: list[tuple[float, str]] = []
    for index, item in enumerate(raw_stops, start=1):
        if not isinstance(item, dict):
            raise ValueError(t("第 {index} 个关键点必须是 JSON 对象。", index=index))
        raw_position = item.get("position")
        if isinstance(raw_position, bool) or not isinstance(
            raw_position, (int, float)
        ):
            raise ValueError(t("第 {index} 个关键点的位置必须是数字。", index=index))
        position = float(raw_position)
        if not math.isfinite(position) or not 0 <= position <= 100:
            raise ValueError(t("第 {index} 个关键点的位置必须在 0 到 100 之间。", index=index))
        raw_color = item.get("color")
        color = _parse_hex_color(raw_color) if isinstance(raw_color, str) else None
        if color is None:
            raise ValueError(t("第 {index} 个关键点的色号无效。", index=index))
        stops.append((_normalized_stop_position(position), color))
    return _normalize_gradient_stops(stops)


def _normalize_gradient_stops(
    stops: list[tuple[float, str]],
) -> list[tuple[float, str]]:
    normalized: list[tuple[float, str]] = []
    for position, color in stops:
        normalized.append(
            (_normalized_stop_position(position), _normalize_hex(str(color), "#FFFFFF"))
        )
    normalized.sort(key=lambda item: item[0])
    if not normalized:
        return [(0, "#FFFFFF"), (100, "#FFFFFF")]
    positions = {position for position, _color in normalized}
    if 0 not in positions:
        normalized.insert(0, (0, normalized[0][1]))
    if 100 not in positions:
        normalized.append((100, normalized[-1][1]))
    return normalized


def _gradient_stops(fill: PaintFill) -> list[tuple[float, str]]:
    if fill.gradient_stops:
        return _normalize_gradient_stops(fill.gradient_stops)
    return _normalize_gradient_stops([(0, fill.start_color), (100, fill.end_color)])


def _split_stops(fill: PaintFill) -> list[tuple[float, str]]:
    if fill.split_stops:
        return _normalize_gradient_stops(fill.split_stops)
    return _normalize_gradient_stops(
        [
            (0, fill.split_top_color),
            (fill.split_position_pct, fill.split_bottom_color),
            (100, fill.split_bottom_color),
        ]
    )




class RadialGradientPad(QWidget):
    """Interactive WYSIWYG pad for dragging radial gradient center and ellipse radii.

    The inner dashed rectangle represents the target text box (0%..100%).
    During a drag the coordinate frame stays frozen for 1:1 jitter-free tracking
    (even if the pointer leaves the widget); on release the viewport auto-fits
    so the text box, full ellipse, and all handles remain visible and grabbable.

    ``expanded`` builds the resizable variant used by the expanded editor; with a
    sample outline the box keeps the sample's aspect and the gradient fills it.
    """

    geometryChanged = Signal(float, float, float, float)
    rotationChanged = Signal(float)
    #: A handle drag ended (mouse released); throttled hosts flush on it.
    editFinished = Signal()
    #: Expanded view zoom factor changed (Ctrl+wheel, reset_view).
    viewChanged = Signal(float)

    _PAD_MARGIN_X = 12.0
    _PAD_MARGIN_Y = 12.0
    _CENTER_RADIUS = 6.0
    _HANDLE_RADIUS = 5.0
    _CENTER_MIN = -50.0
    _CENTER_MAX = 150.0
    _RADIUS_MIN = 1.0
    _RADIUS_MAX = 200.0
    _ZOOM_MIN = 0.25
    _ZOOM_MAX = 8.0

    def __init__(self, parent: Optional[QWidget] = None, *, expanded: bool = False) -> None:
        super().__init__(parent)
        self._stops: list[tuple[float, str]] = [(0.0, "#FFFFFF"), (100.0, "#FF5A6F")]
        self._expanded = bool(expanded)
        if self._expanded:
            # The expanded pad pans with the middle button; keep it from autoscroll.
            exclude_from_middle_autoscroll(self)
        self._sample: Optional[QPainterPath] = None
        self._sample_box: Optional[QRectF] = None
        self._sample_stroke = self._sample_stroke2 = 0.0
        self._sample_colors: Optional[KaraokeColorState] = None
        self._sample_layer: ColorLayerKey = "text"
        self._cx = 50.0
        self._cy = 50.0
        self._rx = 50.0
        self._ry = 50.0
        self.rotation_deg = 0.0
        self._rotation_offset = 0.0
        self._rotation_pointer = QPointF()
        self._rotation_cursors: dict[bool, QCursor] = {}
        self._lock_aspect = True
        self._drag_handle: Optional[str] = None
        self._drag_box: Optional[QRectF] = None
        self._hover_handle: Optional[str] = None
        self._hovered = False
        # Expanded view only: zoom/pan over a frozen fit so the frame stays put.
        self._view_zoom = 1.0
        self._view_pan = QPointF(0.0, 0.0)
        self._view_base: Optional[QRectF] = None
        self._pan_last: Optional[QPointF] = None
        if self._expanded:
            self.setMinimumSize(360, 240)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            # Clicking the canvas takes focus off a spin box, so Ctrl+Z reaches the window.
            self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        else:
            self.setFixedHeight(104)
            self.setMinimumWidth(140)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        bind(self.setToolTip, "拖动蓝点移动中心，拖动白点调整半径。拖动椭圆虚线旋转，按住 Shift 每 15° 吸附，双击虚线将角度归零。")

    def set_lock_aspect(self, locked: bool) -> None:
        self._lock_aspect = bool(locked)

    def set_sample_colors(self, state: KaraokeColorState, layer: ColorLayerKey) -> None:
        """Change the live brush target without rebuilding the path or resetting zoom."""
        self._sample_colors = state
        self._sample_layer = layer
        self.update()

    def set_sample(
        self, path: Optional[QPainterPath], vertical_pad: float = 0.0, *,
        stroke: float = 0.0, stroke2: float = 0.0,
    ) -> None:
        """Keep the gradient frame on the ink box plus vertical outline padding."""
        self._sample_stroke, self._sample_stroke2 = stroke, stroke2
        box = path.boundingRect() if path is not None and not path.isEmpty() else None
        if box is None or box.width() <= 0.0 or box.height() <= 0.0:
            self._sample = None
            self._sample_box = None
        else:
            pad = max(float(vertical_pad), 0.0)
            self._sample = QPainterPath(path)
            self._sample_box = box.adjusted(0.0, -pad, 0.0, pad)
        self.reset_view()

    @property
    def view_zoom(self) -> float:
        return self._view_zoom

    def reset_view(self) -> None:
        """Back to the auto-fitted view."""
        changed = self._view_zoom != 1.0
        self._view_zoom = 1.0
        self._view_pan = QPointF(0.0, 0.0)
        self._view_base = None
        self.update()
        if changed:
            self.viewChanged.emit(1.0)

    def zoom_view(self, factor: float, anchor: Optional[QPointF] = None) -> None:
        """Scale the view (not the gradient) keeping ``anchor`` under the pointer."""
        old = self._view_zoom
        zoom = max(self._ZOOM_MIN, min(self._ZOOM_MAX, old * float(factor)))
        if abs(zoom - old) < 1e-9:
            return
        if self._view_base is None:
            self._view_base = self._fit_box_rect()
        center = self._pad_rect().center()
        point = anchor if anchor is not None else center
        base_point = center + (point - self._view_pan - center) / old
        self._view_pan = point - center - (base_point - center) * zoom
        self._view_zoom = zoom
        self.update()
        self.viewChanged.emit(zoom)

    def geometry_values(self) -> tuple[float, float, float, float]:
        return self._cx, self._cy, self._rx, self._ry

    def set_stops(self, stops: list[tuple[float, str]]) -> None:
        normalized = _normalize_gradient_stops(stops)
        if normalized != self._stops:
            self._stops = normalized
            self.update()

    def set_geometry_values(
        self, cx: float, cy: float, rx: float, ry: float
    ) -> None:
        cx = max(self._CENTER_MIN, min(self._CENTER_MAX, float(cx)))
        cy = max(self._CENTER_MIN, min(self._CENTER_MAX, float(cy)))
        rx = max(self._RADIUS_MIN, min(self._RADIUS_MAX, float(rx)))
        ry = max(self._RADIUS_MIN, min(self._RADIUS_MAX, float(ry)))
        if (
            abs(cx - self._cx) < 1e-4
            and abs(cy - self._cy) < 1e-4
            and abs(rx - self._rx) < 1e-4
            and abs(ry - self._ry) < 1e-4
        ):
            return
        self._cx, self._cy, self._rx, self._ry = cx, cy, rx, ry
        self.update()

    def set_rotation(self, angle: float) -> None:
        angle %= 360.0
        if self.rotation_deg != angle:
            self.rotation_deg = angle
            self.update()

    def freeze_view(self) -> None:
        self._drag_box = self._box_rect()

    def release_view(self) -> None:
        self._drag_box = None
        self.update()

    def _rotate_to(self, angle: float) -> None:
        angle = round(angle, 1) % 360.0
        if angle != self.rotation_deg:
            self.set_rotation(angle)
            self.rotationChanged.emit(angle)

    def reset_geometry(self) -> None:
        self._drag_handle = None
        self._drag_box = None
        self.rotation_deg = 0.0
        self._cx, self._cy, self._rx, self._ry = 50.0, 50.0, 50.0, 50.0
        self.update()
        self.geometryChanged.emit(self._cx, self._cy, self._rx, self._ry)
        self.editFinished.emit()

    def _pad_rect(self) -> QRectF:
        return QRectF(1.0, 1.0, max(self.width() - 2.0, 1.0), max(self.height() - 2.0, 1.0))

    def _box_rect(self) -> QRectF:
        if self._drag_box is not None:
            return self._drag_box
        if self._view_base is None:
            return self._fit_box_rect()
        center = self._pad_rect().center()
        base = self._view_base
        zoom = self._view_zoom
        top_left = center + (base.topLeft() - center) * zoom + self._view_pan
        return QRectF(top_left.x(), top_left.y(), base.width() * zoom, base.height() * zoom)

    def _fit_box_rect(self) -> QRectF:
        pad = self._pad_rect()
        inner = pad.adjusted(
            self._PAD_MARGIN_X,
            self._PAD_MARGIN_Y,
            -self._PAD_MARGIN_X,
            -self._PAD_MARGIN_Y,
        )
        if inner.width() <= 1.0 or inner.height() <= 1.0:
            return inner
        cx = self._cx / 100.0
        cy = self._cy / 100.0
        rx = self._rx / 100.0
        ry = self._ry / 100.0
        # Rotation acts on pixel radii. Keep a fixed box aspect while fitting
        # so a tilted ellipse cannot change its own axes as the view resizes.
        aspect = (self._sample_box.width() / self._sample_box.height()
                  if self._sample_box is not None else inner.width() / inner.height())
        angle = math.radians(self.rotation_deg)
        c, s = math.cos(angle), math.sin(angle)
        rx, ry = math.hypot(rx * c, ry * s / aspect), math.hypot(rx * s * aspect, ry * c)
        # Fit both the [0, 1] text box and the full ellipse + handles inside inner.
        min_x = min(0.0, cx - rx)
        max_x = max(1.0, cx + rx)
        if self._sample_box is not None:
            # Fit the side strokes without moving the gradient's 0% and 100% edges.
            overhang = (self._sample_stroke + self._sample_stroke2) / (2 * self._sample_box.width())
            min_x = min(min_x, -overhang)
            max_x = max(max_x, 1.0 + overhang)
        min_y = min(0.0, cy - ry)
        max_y = max(1.0, cy + ry)
        span_x = max(max_x - min_x, 1.0)
        span_y = max(max_y - min_y, 1.0)
        box_h = min(inner.height() / span_y, inner.width() / (span_x * aspect))
        box_w = box_h * aspect
        offset_x = (inner.width() - span_x * box_w) / 2.0
        offset_y = (inner.height() - span_y * box_h) / 2.0
        box_left = inner.left() + offset_x + (0.0 - min_x) * box_w
        box_top = inner.top() + offset_y + (0.0 - min_y) * box_h
        return QRectF(box_left, box_top, box_w, box_h)

    def _center_point(self) -> QPointF:
        box = self._box_rect()
        return QPointF(
            box.left() + box.width() * (self._cx / 100.0),
            box.top() + box.height() * (self._cy / 100.0),
        )

    def _ellipse_transform(self) -> QTransform:
        center = self._center_point()
        return QTransform().translate(center.x(), center.y()).rotate(self.rotation_deg)

    def _ellipse_path(self) -> QPainterPath:
        box = self._box_rect()
        path = QPainterPath()
        path.addEllipse(QPointF(), box.width() * self._rx / 100, box.height() * self._ry / 100)
        return self._ellipse_transform().map(path)

    def _rx_handle_point(self) -> QPointF:
        return self._ellipse_transform().map(QPointF(self._box_rect().width() * self._rx / 100, 0))

    def _ry_handle_point(self) -> QPointF:
        return self._ellipse_transform().map(QPointF(0, self._box_rect().height() * self._ry / 100))

    def _hit_test(self, pos: QPointF) -> Optional[str]:
        def dist(a: QPointF, b: QPointF) -> float:
            return math.hypot(a.x() - b.x(), a.y() - b.y())

        if dist(pos, self._center_point()) <= 11.0:
            return "center"
        if dist(pos, self._rx_handle_point()) <= 10.0:
            return "rx"
        if dist(pos, self._ry_handle_point()) <= 10.0:
            return "ry"
        edge = QPainterPathStroker()
        edge.setWidth(12.0)
        if edge.createStroke(self._ellipse_path()).contains(pos):
            return "rotate"
        return None

    def _update_cursor(self, handle: Optional[str]) -> None:
        handle = self._drag_handle or handle
        if handle == "rotate":
            dark = palette().is_dark
            if dark not in self._rotation_cursors:
                self._rotation_cursors[dark] = QCursor(FIF.ROTATE.icon().pixmap(22, 22))
            self.setCursor(self._rotation_cursors[dark])
        elif self._drag_handle == "center":
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif handle in {"rx", "ry"}:
            angle = self.rotation_deg + (90 if handle == "ry" else 0)
            cursors = (Qt.CursorShape.SizeHorCursor, Qt.CursorShape.SizeFDiagCursor,
                       Qt.CursorShape.SizeVerCursor, Qt.CursorShape.SizeBDiagCursor)
            self.setCursor(cursors[int((angle + 22.5) // 45) % 4])
        elif handle == "center":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def _paint_sample(
        self, painter: QPainter, glyph: QPainterPath, box: QRectF, scale: float, live: QBrush,
    ) -> None:
        state = self._sample_colors
        if state is None or self._sample_layer not in {"text", "stroke", "stroke2"}:
            painter.fillPath(glyph, live)
            painter.strokePath(glyph, QPen(QColor(0, 0, 0, 90), 1.0))
            return

        def brush(layer: str) -> QBrush:
            fill = getattr(state, layer)
            if layer == self._sample_layer and fill.mode == "gradient_radial":
                return live
            return brush_for_fill(fill, box)

        # Replace covered pixels on an isolated surface so a translucent body or
        # inner stroke reveals the backdrop, never the stroke underneath it.
        dpr = self.devicePixelRatioF()
        image = QImage(self.size() * dpr, QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as ink:
            ink.setRenderHint(QPainter.RenderHint.Antialiasing)
            ink.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            for layer, width, total in (
                ("stroke2", self._sample_stroke2, self._sample_stroke + self._sample_stroke2),
                ("stroke", self._sample_stroke, self._sample_stroke),
            ):
                if width > 0:
                    pen = QPen(brush(layer), total * scale)
                    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                    ink.strokePath(glyph, pen)
            ink.fillPath(glyph, brush("text"))
        painter.drawImage(0, 0, image)

    def _paint_controls(self, painter: QPainter) -> bool:
        """Return true when a specialized editor replaces the geometry overlay."""
        return False

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pad = self._pad_rect()
            box = self._box_rect()
            center = self._center_point()
            rx_px = box.width() * (self._rx / 100.0)
            ry_px = box.height() * (self._ry / 100.0)

            clip = QPainterPath()
            clip.addRoundedRect(pad, 6.0, 6.0)
            painter.save()
            painter.setClipPath(clip)

            # Subtle checkerboard underneath translucent gradients.
            translucent = any(display_color(c).alpha() < 255 for _p, c in self._stops)
            if translucent:
                cell = 8
                c1, c2 = QColor("#E5E7EB"), QColor("#FFFFFF")
                cols = int(math.ceil(pad.width() / cell))
                rows = int(math.ceil(pad.height() / cell))
                for r in range(rows):
                    for col in range(cols):
                        painter.fillRect(
                            QRectF(pad.left() + col * cell, pad.top() + r * cell, cell, cell),
                            c1 if (r + col) % 2 == 0 else c2,
                        )

            gradient = QRadialGradient(QPointF(0.0, 0.0), 1.0)
            for position, color in self._stops:
                gradient.setColorAt(position / 100.0, display_color(color))
            brush = QBrush(gradient)
            transform = self._ellipse_transform()
            transform.scale(rx_px, ry_px)
            brush.setTransform(transform)
            if self._sample is not None and self._sample_box is not None:
                # Faint field over neutral grey keeps the whole ellipse readable and both
                # light and dark stops distinct from it; the sample gets the real paint.
                if not translucent:
                    painter.fillRect(pad, QColor(128, 132, 140))
                painter.setOpacity(0.3)
                painter.fillRect(pad, brush)
                painter.setOpacity(1.0)
                source = self._sample_box
                to_box = QTransform()
                to_box.translate(box.left(), box.top())
                to_box.scale(box.width() / source.width(), box.height() / source.height())
                to_box.translate(-source.left(), -source.top())
                glyph = to_box.map(self._sample)
                self._paint_sample(painter, glyph, box, to_box.m11(), brush)
            else:
                painter.fillRect(pad, brush)

                # Dim area outside the 0%..100% text box lightly so the text region stays unmistakable.
                outside = QPainterPath()
                outside.addRect(pad)
                inner_text = QPainterPath()
                inner_text.addRect(box)
                painter.fillPath(outside.subtracted(inner_text), QColor(17, 24, 39, 34))

            if self._paint_controls(painter):
                painter.restore()
                return

            # Inner text-box reference frame (0%..100%).
            frame_pen = QPen(QColor(0, 0, 0, 95), 1.0, Qt.PenStyle.DotLine)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(frame_pen)
            painter.drawRect(box)
            painter.setPen(QPen(QColor(255, 255, 255, 165), 1.0, Qt.PenStyle.DotLine))
            painter.drawRect(box.adjusted(0.5, 0.5, -0.5, -0.5))

            # Dashed ellipse for 100% stop boundary.
            ellipse = self._ellipse_path()
            rotating = self._drag_handle == "rotate"
            highlight = (self._drag_handle or self._hover_handle) == "rotate"
            painter.setPen(QPen(QColor(0, 0, 0, 120), 2.2, Qt.PenStyle.DashLine))
            painter.drawPath(ellipse)
            edge = QColor("#0B84FF") if highlight else QColor(255, 255, 255, 230)
            painter.setPen(QPen(edge, 2.4 if highlight else 1.2, Qt.PenStyle.DashLine))
            painter.drawPath(ellipse)

            rx_pt = self._rx_handle_point()
            ry_pt = self._ry_handle_point()
            guide_pen = QPen(QColor(255, 255, 255, 175), 1.0)
            painter.setPen(guide_pen)
            painter.drawLine(center, rx_pt)
            painter.drawLine(center, ry_pt)

            for name, pt in (("rx", rx_pt), ("ry", ry_pt)):
                active = self._drag_handle == name or self._hover_handle == name
                r = self._HANDLE_RADIUS + (1.0 if active else 0.0)
                painter.setBrush(QColor("#FFFFFF"))
                painter.setPen(
                    QPen(QColor("#0B84FF" if active else "#1F2937"), 1.8)
                )
                painter.drawEllipse(pt, r, r)

            center_active = self._drag_handle == "center" or self._hover_handle == "center"
            cr = self._CENTER_RADIUS + (1.0 if center_active else 0.0)
            painter.setBrush(QColor("#0B84FF"))
            painter.setPen(QPen(QColor("#FFFFFF"), 2.0))
            painter.drawEllipse(center, cr, cr)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(0, 0, 0, 110), 0.9))
            painter.drawEllipse(center, cr + 1.0, cr + 1.0)

            if self._hovered or self._drag_handle is not None or highlight:
                digits = 1 if self._expanded else 0
                badge = (
                    f"{self._cx:.{digits}f}%, {self._cy:.{digits}f}% · "
                    f"{self._rx:.{digits}f}%×{self._ry:.{digits}f}%"
                )
                if highlight:
                    badge = f"{self.rotation_deg:.1f}°"
                font = painter.font()
                font.setPixelSize(13 if highlight else 10)
                painter.setFont(windows_ui_font(font, device=self))
                fm = painter.fontMetrics()
                tw = fm.horizontalAdvance(badge) + 10
                th = fm.height() + 4
                pill = QRectF(pad.left() + 5.0, pad.top() + 5.0, tw, th)
                if rotating:
                    pt = self._rotation_pointer
                    x = pt.x() + 12 if pt.x() + 12 + tw < pad.right() else pt.x() - tw - 12
                    y = pt.y() - th - 12 if pt.y() > th + 12 else pt.y() + 12
                    pill.moveTo(max(3., min(x, pad.right() - tw - 3)),
                                max(3., min(y, pad.bottom() - th - 3)))
                painter.setBrush(QColor(17, 24, 39, 170))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(pill, 4.0, 4.0)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, badge)

            painter.restore()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QColor(palette().card_border))
            painter.drawRoundedRect(pad, 6.0, 6.0)
        finally:
            painter.end()

    def _pointer_angle(self, pos: QPointF) -> float:
        delta = pos - self._center_point()
        return math.degrees(math.atan2(delta.y(), delta.x()))

    def _apply_drag(self, pos: QPointF, modifiers: Qt.KeyboardModifier) -> None:
        if self._drag_handle == "rotate":
            self._rotation_pointer = pos
            angle = self._pointer_angle(pos) + self._rotation_offset
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                angle = round(angle / 15) * 15
            self._rotate_to(angle)
            self.update()
            return
        box = self._box_rect()
        if box.width() <= 0.0 or box.height() <= 0.0:
            return
        uniform = self._lock_aspect or bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        if self._drag_handle == "center":
            self._cx = round(
                max(
                    self._CENTER_MIN,
                    min(self._CENTER_MAX, (pos.x() - box.left()) / box.width() * 100.0),
                ),
                1,
            )
            self._cy = round(
                max(
                    self._CENTER_MIN,
                    min(self._CENTER_MAX, (pos.y() - box.top()) / box.height() * 100.0),
                ),
                1,
            )
        elif self._drag_handle in {"rx", "ry"}:
            local = self._ellipse_transform().inverted()[0].map(pos)
            horizontal = self._drag_handle == "rx"
            fraction = local.x() / box.width() if horizontal else local.y() / box.height()
            radius = round(max(self._RADIUS_MIN, min(self._RADIUS_MAX, abs(fraction) * 100)), 1)
            if horizontal or uniform:
                self._rx = radius
            if not horizontal or uniform:
                self._ry = radius
        self.update()
        self.geometryChanged.emit(self._cx, self._cy, self._rx, self._ry)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._hover_handle = None
        self.update()
        super().leaveEvent(event)

    def event(self, event) -> bool:
        factor = pinch_factor(event) if self._expanded else None
        if factor is None:
            return super().event(event)
        self.zoom_view(factor, self.mapFromGlobal(event.globalPosition()))
        event.accept()
        return True

    def wheelEvent(self, event) -> None:  # noqa: N802
        zooms = event.modifiers() & Qt.KeyboardModifier.ControlModifier
        if self._expanded and not zooms and is_trackpad_scroll(event):
            offset = scroll_offset(event, self._box_rect(), self._pad_rect())
            if not offset.isNull():
                if self._view_base is None:
                    self._view_base = self._fit_box_rect()
                self._view_pan += offset
                self.update()
            event.accept()
            return
        if not (self._expanded and zooms):
            super().wheelEvent(event)
            return
        steps = event.angleDelta().y() / 120.0
        if steps:
            self.zoom_view(1.2 ** steps, event.position())
        event.accept()

    def resizeEvent(self, event) -> None:  # noqa: N802
        # Refit a zoomed view without losing its focal point when captions
        # reflow, e.g. during a live language change.
        if self._view_base is not None:
            old = self._view_base
            new = self._fit_box_rect()
            if event.oldSize().isValid() and not old.isEmpty():
                center = QPointF(event.oldSize().width() / 2, event.oldSize().height() / 2)
                offset = center - old.topLeft() - self._view_pan / self._view_zoom
                mapped = new.topLeft() + QPointF(
                    offset.x() * new.width() / old.width(), offset.y() * new.height() / old.height()
                )
                self._view_pan = (self._pad_rect().center() - mapped) * self._view_zoom
            self._view_base = new
        super().resizeEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._expanded and event.button() in (
            Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton
        ):
            if self._view_base is None:
                self._view_base = self._fit_box_rect()
            self._pan_last = event.position()
            self.setCursor(move_cursor())
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        hit = self._hit_test(pos)
        self.freeze_view()
        self._drag_handle = hit or "center"
        self._update_cursor(self._drag_handle)
        if hit == "rotate":
            self._rotation_offset = self.rotation_deg - self._pointer_angle(pos)
            self._rotation_pointer = pos
            self.update()
            return
        self._apply_drag(pos, event.modifiers())

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._pan_last is not None:
            self._view_pan += pos - self._pan_last
            self._pan_last = pos
            self.update()
            return
        if self._drag_handle is not None:
            self._apply_drag(pos, event.modifiers())
            return
        hit = self._hit_test(pos)
        if hit != self._hover_handle:
            self._hover_handle = hit
            self.update()
        self._update_cursor(hit)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._pan_last is not None:
            self._pan_last = None
            self._update_cursor(self._hit_test(event.position()))
            return
        if self._drag_handle is not None:
            if self._drag_handle == "rotate" and event.position() != self._rotation_pointer:
                self._apply_drag(event.position(), event.modifiers())
            self._drag_handle = None
            self.release_view()
            self._hover_handle = self._hit_test(event.position())
            self._update_cursor(self._hover_handle)
            self.editFinished.emit()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._hit_test(event.position()) == "rotate":
                self._rotate_to(0)
                self.editFinished.emit()
            else:
                self.reset_geometry()


def _scope_text_color(colors) -> str:
    """选中值使用品牌色，按主题调整明度，让两种底色上的文字都清晰。"""
    accent = QColor(colors.accent_primary)
    return (accent.lighter(140) if colors.is_dark else accent.darker(170)).name()


class _GradientSpaceComboBox(WheelFocusedComboBox):
    """让实际弹出的渐变范围菜单也沿用按钮的选中配色。"""

    def _createComboMenu(self):  # noqa: N802 - Fluent 的菜单创建入口
        menu = super()._createComboMenu()
        # 弹层有自己的 Fluent 样式表，选中行的颜色需要设在列表上。
        themed(menu.view, lambda: (
            "QListWidget#comboListWidget::item:selected {"
            f" background: {palette().preview_selection_bg}; color: {_scope_text_color(palette())}; }}"
        ))
        return menu


def make_gradient_space_combo(parent: QWidget, combo_factory: Callable[..., Any] | None = None) -> Any:
    """Line/glyph scope picker shared by the property page and the expanded editor."""
    combo = (combo_factory or _GradientSpaceComboBox)(parent)
    compact_property_control(combo)
    for label, value in RoleFillPagesBuilder._SPACE_ITEMS:
        add_choice(combo, label, value)
    combo.setCurrentIndex(combo.findData("glyph"))
    combo.setObjectName("SubtitleGradientSpaceCombo")
    bind(combo.setAccessibleName, "渐变范围")
    bind(combo.setToolTip, "单字：每个字与每个注音独立显示完整渐变（默认）；整行：按同角色整行（含注音）包围盒映射")

    def scope_style() -> str:
        """用主题强调色标出范围选项，并给键盘焦点保留独立轮廓。"""
        colors = palette()
        base, accent = QColor(colors.input_bg), QColor(colors.accent_primary)

        def tint(amount: float) -> str:
            return QColor(*(
                round(background * (1 - amount) + highlight * amount)
                for background, highlight in zip(base.getRgb()[:3], accent.getRgb()[:3])
            )).name()

        return (
            "#SubtitleGradientSpaceCombo {"
            f" background: {tint(0.22)}; color: {_scope_text_color(colors)};"
            f" border: 2px solid {colors.accent_primary};"
            " border-radius: 6px; padding: 0 10px; font-weight: 700; }"
            "#SubtitleGradientSpaceCombo:hover {"
            f" background: {tint(0.32)}; }}"
            "#SubtitleGradientSpaceCombo:focus {"
            f" background: {tint(0.28)}; border-color: {colors.input_border_focus}; }}"
            "#SubtitleGradientSpaceCombo:pressed {"
            f" background: {tint(0.42)}; }}"
            "#SubtitleGradientSpaceCombo:disabled {"
            f" background: {colors.input_bg}; color: {colors.text_disabled};"
            f" border-color: {colors.input_border}; }}"
        )

    # 隐藏的属性页首次显示时，Fluent 的延迟刷新也应保留范围控件的样式。
    from krok_helper.theme_workbench import detach_fluent_qss

    detach_fluent_qss(combo)
    themed(combo, scope_style)
    return combo


def make_gradient_space_field(combo: QWidget, label: str = "渐变范围") -> QWidget:
    field = QWidget()
    layout = QVBoxLayout(field)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    title = caption(QLabel(label, field))
    themed(
        title,
        lambda: f"color: {palette().accent_primary}; font-size: 9pt; font-weight: 600;",
    )
    layout.addWidget(title)
    layout.addWidget(combo)
    return field


class RoleFillPagesBuilder:
    """Build fill editors while color mutations remain on the panel host."""

    _SPACE_ITEMS = (("整行", "line"), ("单字", "glyph"))

    def __init__(
        self,
        host: Any,
        *,
        gradient_editor_factory: Callable[..., Any] | None = None,
        color_button_factory: Callable[..., Any] | None = None,
        double_spin_factory: Callable[..., Any] | None = None,
        spin_factory: Callable[..., Any] | None = None,
        combo_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._host = host
        self._gradient_editor_factory = gradient_editor_factory
        self._color_button_factory = color_button_factory
        self._double_spin_factory = double_spin_factory
        self._spin_factory = spin_factory
        self._combo_factory = combo_factory or _GradientSpaceComboBox

    def _make_space_combo(self, parent: QWidget) -> Any:
        return make_gradient_space_combo(parent, self._combo_factory)

    @staticmethod
    def _make_space_field(combo: QWidget, label: str = "渐变范围") -> QWidget:
        return make_gradient_space_field(combo, label)

    @staticmethod
    def _make_quick_angle_button(label: str, tooltip: str, parent: QWidget) -> QToolButton:
        btn = QToolButton(parent)
        bind(btn.setText, label)
        icon_tip(btn, tooltip)
        btn.setFixedSize(32, 30)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        themed(
            btn,
            lambda: (
                "QToolButton {"
                f" background: {palette().input_bg};"
                f" color: {palette().text_primary};"
                f" border: 1px solid {palette().input_border};"
                " border-radius: 6px; padding: 0px; font-size: 12px; }"
                "QToolButton:hover {"
                f" background: {palette().secondary_button_hover_bg}; }}"
                "QToolButton:pressed {"
                f" background: {palette().secondary_button_pressed_bg}; }}"
            ),
        )
        return btn

    def make_solid_page(self) -> QWidget:
        host = self._host
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        host._paint_solid_btn = host._paint_color_button("color", "#FFFFFF", role_fill=True)
        layout.addWidget(host._paint_solid_btn)
        if hasattr(host, "_role_fill_toolbar"):
            host._solid_copy_btn = tool(page, FIF.COPY, "复制色号", host._paint_solid_btn._copy_color_to_clipboard)
            host._solid_paste_btn = tool(page, FIF.PASTE, "粘贴色号", host._paint_solid_btn._paste_color_from_clipboard)
            host._role_fill_toolbar.register("solid", group(host._solid_copy_btn, host._solid_paste_btn))
        return page

    def make_gradient_page(self) -> QWidget:
        host = self._host
        if any(
            factory is None
            for factory in (
                self._gradient_editor_factory,
                self._color_button_factory,
                self._double_spin_factory,
            )
        ):
            raise RuntimeError("gradient editor factories are required")

        page = QWidget()
        layout = QGridLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)
        host._paint_gradient_start_btn = host._paint_color_button(
            "start_color",
            "#FFFFFF",
        )
        host._paint_gradient_end_btn = host._paint_color_button(
            "end_color",
            "#FF5A6F",
        )
        host._paint_gradient_start_btn.hide()
        host._paint_gradient_end_btn.hide()
        compact = hasattr(host, "_role_fill_toolbar")
        host._gradient_editor = self._gradient_editor_factory(page)
        host._gradient_editor.stopsChanged.connect(host._update_gradient_stops)
        host._gradient_editor.selectedChanged.connect(
            lambda _index: host._sync_gradient_stop_controls()
        )
        host._gradient_editor.gradientCopied.connect(host._show_gradient_copy_success)
        host._gradient_editor.infoPasted.connect(
            lambda: host._show_color_info_paste_success("渐变")
        )
        host._gradient_editor.clipboardPasteRejected.connect(
            lambda reason: host._show_color_info_paste_invalid("渐变", reason)
        )
        host._gradient_bar_field = host._gradient_editor

        host._gradient_actions_row = QWidget(page)
        gradient_actions_layout = QHBoxLayout(host._gradient_actions_row)
        gradient_actions_layout.setContentsMargins(0, 0, 0, 0)
        gradient_actions_layout.setSpacing(4)
        host._gradient_path_btn = caption(FluentPushButton("勾勒渐变", host._gradient_actions_row))
        bind(host._gradient_path_btn.setAccessibleName, "勾勒渐变")
        bind(host._gradient_path_btn.setToolTip, "在色盘或调色板上绘制颜色路线，自动生成渐变关键点")
        host._gradient_path_btn.clicked.connect(host._edit_gradient_path)
        gradient_actions_layout.addWidget(host._gradient_path_btn)
        for name, icon, label, callback in (
            ("_gradient_copy_btn", FIF.COPY, "复制渐变信息", host._gradient_editor.copy_gradient_info),
            ("_gradient_paste_btn", FIF.PASTE, "粘贴渐变信息", host._gradient_editor.paste_clipboard_info),
        ):
            button = FluentTransparentToolButton(icon, host._gradient_actions_row)
            bind(button.setToolTip, label)
            bind(button.setAccessibleName, label)
            button.setFixedSize(26, 26)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(callback)
            setattr(host, name, button)
            gradient_actions_layout.addWidget(button)
        if not compact:
            gradient_actions_layout.addStretch(1)

        host._gradient_stop_color_btn = self._color_button_factory("#FFFFFF", page)
        host._wire_color_edit_session(host._gradient_stop_color_btn)
        host._gradient_stop_color_btn.clicked.connect(host._choose_gradient_stop_color)
        host._gradient_stop_color_btn.colorEntered.connect(
            host._gradient_editor.set_selected_color
        )
        host._gradient_stop_color_btn.screenPickRequested.connect(
            lambda: host._choose_gradient_stop_color(screen_pick=True)
        )
        host._gradient_stop_position_spin = self._double_spin_factory(
            0,
            100,
            decimals=3,
            suffix=" %",
        )
        host._gradient_stop_position_spin.valueChanged.connect(
            host._set_gradient_stop_position
        )
        host._gradient_stop_delete_btn = FluentTransparentToolButton(FIF.DELETE, page)
        bind(host._gradient_stop_delete_btn.setToolTip, "删除关键点")
        bind(host._gradient_stop_delete_btn.setAccessibleName, "删除关键点")
        host._gradient_stop_delete_btn.setFixedSize(30, 30)
        host._gradient_stop_delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        host._gradient_stop_delete_btn.clicked.connect(
            host._gradient_editor.delete_selected_stop
        )
        if not compact:
            host._gradient_color_field = property_field(
                "关键点颜色",
                host._gradient_stop_color_btn,
            )
            position_row = QWidget(page)
            position_layout = QHBoxLayout(position_row)
            position_layout.setContentsMargins(0, 0, 0, 0)
            position_layout.setSpacing(6)
            position_layout.addWidget(host._gradient_stop_position_spin, 1)
            position_layout.addWidget(
                host._gradient_stop_delete_btn,
                0,
                Qt.AlignmentFlag.AlignBottom,
            )
            host._gradient_position_field = property_field("关键点位置", position_row)

        # 极简渐变参数区：线性模式仅 1 行（角度 + 范围），径向模式仅 2 行（中心/半径 + 范围）
        host._gradient_footer = QWidget(page)
        footer_layout = QVBoxLayout(host._gradient_footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(6)

        host._gradient_linear_options_row = QWidget(host._gradient_footer)
        linear_opts_layout = QHBoxLayout(host._gradient_linear_options_row)
        linear_opts_layout.setContentsMargins(0, 0, 0, 0)
        linear_opts_layout.setSpacing(8)
        host._gradient_angle_spin = self._double_spin_factory(
            0, 360, decimals=0, suffix="°"
        )
        host._gradient_angle_spin.setWrapping(True)
        host._gradient_angle_spin.setSingleStep(5.0)
        host._gradient_angle_spin.setMinimumWidth(96)
        host._gradient_angle_spin.valueChanged.connect(
            lambda value: (
                host._set_gradient_angle(value)
                if hasattr(host, "_set_gradient_angle")
                else host._update_current_fill(gradient_angle_deg=float(value))
            )
        )
        host._gradient_angle_h_btn = self._make_quick_angle_button(
            "横", "横向渐变 (0°)", host._gradient_linear_options_row
        )
        host._gradient_angle_h_btn.clicked.connect(
            lambda: host._update_current_fill(
                mode="gradient_horizontal", gradient_angle_deg=None
            )
        )
        host._gradient_angle_v_btn = self._make_quick_angle_button(
            "纵", "纵向渐变 (90°)", host._gradient_linear_options_row
        )
        host._gradient_angle_v_btn.clicked.connect(
            lambda: host._update_current_fill(
                mode="gradient_vertical", gradient_angle_deg=None
            )
        )
        if not compact:
            angle_row = QWidget(host._gradient_linear_options_row)
            angle_row_layout = QHBoxLayout(angle_row)
            angle_row_layout.setContentsMargins(0, 0, 0, 0)
            angle_row_layout.setSpacing(4)
            angle_row_layout.addWidget(host._gradient_angle_spin, 1)
            angle_row_layout.addWidget(host._gradient_angle_h_btn, 0)
            angle_row_layout.addWidget(host._gradient_angle_v_btn, 0)
            host._gradient_angle_field = property_field("角度", angle_row)
        host._gradient_space_combo = self._make_space_combo(
            host._gradient_linear_options_row
        )
        host._gradient_space_combo.setFixedWidth(96)
        host._gradient_space_combo.currentIndexChanged.connect(
            lambda _index: host._update_current_fill(
                gradient_space=str(host._gradient_space_combo.currentData() or "glyph")
            )
        )
        if not compact:
            host._gradient_space_field = self._make_space_field(host._gradient_space_combo)
            linear_opts_layout.addWidget(host._gradient_angle_field, 1)
            linear_opts_layout.addWidget(host._gradient_space_field, 0)
        footer_layout.addWidget(host._gradient_linear_options_row)

        host._gradient_radial_options_grid = QWidget(host._gradient_footer)
        radial_layout = QVBoxLayout(host._gradient_radial_options_grid)
        radial_layout.setContentsMargins(0, 0, 0, 0)
        radial_layout.setSpacing(6)
        host._radial_pad = RadialGradientPad(host._gradient_radial_options_grid)
        host._radial_pad.rotationChanged.connect(
            lambda angle: host._update_current_fill(radial_rotation_deg=angle)
        )
        host._radial_pad.geometryChanged.connect(
            lambda cx, cy, rx, ry: host._update_current_fill(
                radial_center_x_pct=cx,
                radial_center_y_pct=cy,
                radial_radius_x_pct=rx,
                radial_radius_y_pct=ry,
                radial_rotation_deg=host._radial_pad.rotation_deg,
            )
        )
        radial_layout.addWidget(host._radial_pad)

        radial_bottom_row = QWidget(host._gradient_radial_options_grid)
        radial_bottom_layout = QHBoxLayout(radial_bottom_row)
        radial_bottom_layout.setContentsMargins(0, 0, 0, 0)
        radial_bottom_layout.setSpacing(8)
        host._radial_space_combo = self._make_space_combo(radial_bottom_row)
        host._radial_space_combo.currentIndexChanged.connect(
            lambda _index: host._update_current_fill(
                gradient_space=str(host._radial_space_combo.currentData() or "glyph")
            )
        )
        host._radial_space_field = self._make_space_field(host._radial_space_combo)
        host._radial_lock_aspect_check = caption(CheckBox("等比", radial_bottom_row))
        host._radial_lock_aspect_check.setChecked(True)
        bind(host._radial_lock_aspect_check.setToolTip, "勾选时拖动手柄保持横纵半径比例一致；取消可自由拉伸椭圆")
        host._radial_lock_aspect_check.toggled.connect(
            host._radial_pad.set_lock_aspect
        )
        host._radial_reset_btn = self._make_quick_angle_button(
            "重置", "恢复默认中心和半径，旋转角度归零", radial_bottom_row
        )
        host._radial_reset_btn.setFixedWidth(44)
        host._radial_reset_btn.clicked.connect(host._radial_pad.reset_geometry)
        host._radial_expand_btn = FluentTransparentToolButton(FIF.ZOOM_IN, radial_bottom_row)
        bind(host._radial_expand_btn.setToolTip, "在大窗口中调整径向渐变，可按实际字形预览并输入精确数值")
        bind(host._radial_expand_btn.setAccessibleName, "展开编辑径向渐变")
        host._radial_expand_btn.setFixedSize(30, 30)
        host._radial_expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        host._radial_expand_btn.clicked.connect(host._edit_radial_gradient)
        radial_bottom_layout.addWidget(host._radial_space_field, 1)
        radial_bottom_layout.addWidget(
            host._radial_lock_aspect_check, 0, Qt.AlignmentFlag.AlignBottom
        )
        radial_bottom_layout.addWidget(
            host._radial_reset_btn, 0, Qt.AlignmentFlag.AlignBottom
        )
        radial_bottom_layout.addWidget(
            host._radial_expand_btn, 0, Qt.AlignmentFlag.AlignBottom
        )
        radial_layout.addWidget(radial_bottom_row)
        host._gradient_radial_options_grid.hide()
        footer_layout.addWidget(host._gradient_radial_options_grid)

        host._ruby_horizontal_gradient_with_main_check = caption(CheckBox(
            "注音与主文字共享横向渐变",
            host._gradient_footer,
        ))
        host._ruby_horizontal_gradient_with_main_check.setChecked(True)
        bind(host._ruby_horizontal_gradient_with_main_check.setToolTip, "开启后，注音与下方主文字使用同一个整行横向渐变范围，颜色进度保持一致。")
        host._ruby_horizontal_gradient_with_main_check.toggled.connect(
            lambda checked: host._update_style(
                ruby_horizontal_gradient_with_main=checked
            )
        )
        footer_layout.addWidget(host._ruby_horizontal_gradient_with_main_check)
        host._gradient_editor_layout = layout
        if compact:
            compact_stops(host, page, split=False)
            return page
        host._arrange_stop_editor(
            layout,
            host._gradient_bar_field,
            host._gradient_color_field,
            host._gradient_position_field,
            vertical=False,
            footer=host._gradient_footer,
            actions=host._gradient_actions_row,
        )
        return page

    def make_split_page(self) -> QWidget:
        host = self._host
        if any(
            factory is None
            for factory in (
                self._gradient_editor_factory,
                self._color_button_factory,
                self._double_spin_factory,
            )
        ):
            raise RuntimeError("split editor factories are required")

        page = QWidget()
        layout = QGridLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)
        compact = hasattr(host, "_role_fill_toolbar")
        host._split_editor = self._gradient_editor_factory(page)
        host._split_editor.set_orientation("split_vertical")
        host._split_editor.stopsChanged.connect(host._update_split_stops)
        host._split_editor.selectedChanged.connect(
            lambda _index: host._sync_split_stop_controls()
        )
        host._split_editor.gradientCopied.connect(host._show_split_copy_success)
        host._split_editor.infoPasted.connect(
            lambda: host._show_color_info_paste_success("拼色")
        )
        host._split_editor.clipboardPasteRejected.connect(
            lambda reason: host._show_color_info_paste_invalid("拼色", reason)
        )
        host._split_bar_field = host._split_editor

        host._split_actions_row = QWidget(page)
        split_actions_layout = QHBoxLayout(host._split_actions_row)
        split_actions_layout.setContentsMargins(0, 0, 0, 0)
        split_actions_layout.setSpacing(4)
        for name, icon, label, callback in (
            ("_split_copy_btn", FIF.COPY, "复制拼色信息", host._split_editor.copy_gradient_info),
            ("_split_paste_btn", FIF.PASTE, "粘贴拼色信息", host._split_editor.paste_clipboard_info),
        ):
            button = FluentTransparentToolButton(icon, host._split_actions_row)
            bind(button.setToolTip, label)
            bind(button.setAccessibleName, label)
            button.setFixedSize(26, 26)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(callback)
            setattr(host, name, button)
            split_actions_layout.addWidget(button)
        if not compact:
            split_actions_layout.addStretch(1)

        host._split_stop_color_btn = self._color_button_factory("#FFFFFF", page)
        host._wire_color_edit_session(host._split_stop_color_btn)
        host._split_stop_color_btn.clicked.connect(host._choose_split_stop_color)
        host._split_stop_color_btn.colorEntered.connect(
            host._split_editor.set_selected_color
        )
        host._split_stop_color_btn.screenPickRequested.connect(
            lambda: host._choose_split_stop_color(screen_pick=True)
        )
        host._split_stop_position_spin = self._double_spin_factory(
            0,
            100,
            decimals=3,
            suffix=" %",
        )
        host._split_stop_position_spin.valueChanged.connect(
            host._set_split_stop_position
        )
        host._split_stop_delete_btn = FluentTransparentToolButton(FIF.DELETE, page)
        bind(host._split_stop_delete_btn.setToolTip, "删除分段点")
        bind(host._split_stop_delete_btn.setAccessibleName, "删除分段点")
        host._split_stop_delete_btn.setFixedSize(30, 30)
        host._split_stop_delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        host._split_stop_delete_btn.clicked.connect(
            host._split_editor.delete_selected_stop
        )
        if not compact:
            host._split_color_field = property_field(
                "分段颜色",
                host._split_stop_color_btn,
            )
            position_row = QWidget(page)
            position_layout = QHBoxLayout(position_row)
            position_layout.setContentsMargins(0, 0, 0, 0)
            position_layout.setSpacing(6)
            position_layout.addWidget(host._split_stop_position_spin, 1)
            position_layout.addWidget(
                host._split_stop_delete_btn,
                0,
                Qt.AlignmentFlag.AlignBottom,
            )
            host._split_position_field = property_field("分段位置", position_row)

        host._split_options_row = QWidget(page)
        split_opts_layout = QHBoxLayout(host._split_options_row)
        split_opts_layout.setContentsMargins(0, 0, 0, 0)
        split_opts_layout.setSpacing(8)
        host._split_angle_spin = self._double_spin_factory(
            0, 360, decimals=0, suffix="°"
        )
        host._split_angle_spin.setWrapping(True)
        host._split_angle_spin.setSingleStep(5.0)
        host._split_angle_spin.setMinimumWidth(96)
        host._split_angle_spin.setValue(90.0)
        host._split_angle_spin.valueChanged.connect(
            lambda value: (
                host._set_split_angle(value)
                if hasattr(host, "_set_split_angle")
                else host._update_current_fill(gradient_angle_deg=float(value))
            )
        )
        host._split_angle_h_btn = self._make_quick_angle_button(
            "横", "横向拼色 (0°)", host._split_options_row
        )
        host._split_angle_h_btn.clicked.connect(
            lambda: host._update_current_fill(gradient_angle_deg=0.0)
        )
        host._split_angle_v_btn = self._make_quick_angle_button(
            "纵", "纵向拼色 (90°)", host._split_options_row
        )
        host._split_angle_v_btn.clicked.connect(
            lambda: host._update_current_fill(gradient_angle_deg=None)
        )
        if not compact:
            split_angle_row = QWidget(host._split_options_row)
            split_angle_layout = QHBoxLayout(split_angle_row)
            split_angle_layout.setContentsMargins(0, 0, 0, 0)
            split_angle_layout.setSpacing(4)
            split_angle_layout.addWidget(host._split_angle_spin, 1)
            split_angle_layout.addWidget(host._split_angle_h_btn, 0)
            split_angle_layout.addWidget(host._split_angle_v_btn, 0)
            host._split_angle_field = property_field("角度", split_angle_row)
        host._split_space_combo = self._make_space_combo(host._split_options_row)
        host._split_space_combo.setFixedWidth(96)
        host._split_space_combo.currentIndexChanged.connect(
            lambda _index: host._update_current_fill(
                gradient_space=str(host._split_space_combo.currentData() or "glyph")
            )
        )
        if not compact:
            host._split_space_field = self._make_space_field(host._split_space_combo, "拼色范围")
            split_opts_layout.addWidget(host._split_angle_field, 1)
            split_opts_layout.addWidget(host._split_space_field, 0)

        host._split_editor_layout = layout
        if compact:
            compact_stops(host, page, split=True)
            return page
        host._arrange_stop_editor(
            layout,
            host._split_bar_field,
            host._split_color_field,
            host._split_position_field,
            vertical=True,
            footer=host._split_options_row,
            actions=host._split_actions_row,
        )
        return page

    def make_image_page(self) -> QWidget:
        host = self._host
        if self._spin_factory is None:
            raise RuntimeError("image fill spin factory is required")

        page = QWidget()
        layout = QGridLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)
        host._paint_image_path_edit = FluentLineEdit(page)
        compact_property_control(host._paint_image_path_edit)
        host._paint_image_path_edit.editingFinished.connect(
            lambda: host._update_current_fill(
                image_path=host._paint_image_path_edit.text()
            )
        )
        host._paint_image_browse_btn = caption(FluentPushButton("浏览...", page))
        host._paint_image_browse_btn.setMinimumHeight(32)
        host._paint_image_browse_btn.clicked.connect(host._choose_paint_image)
        host._paint_image_scale_spin = self._spin_factory(1, 1000, suffix=" %")
        host._paint_image_scale_spin.valueChanged.connect(
            lambda value: host._update_current_fill(image_scale_pct=value)
        )
        path_row = QWidget(page)
        path_layout = QHBoxLayout(path_row)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.setSpacing(4)
        path_layout.addWidget(host._paint_image_path_edit, 1)
        if hasattr(host, "_role_fill_toolbar"):
            icon_tip(host._paint_image_browse_btn, "选择填充图像")
            host._paint_image_reload_btn = tool(
                page, FIF.SYNC, "重新加载样字填充图像", lambda: host._role_editor.reload_image()
            )
            host._role_fill_toolbar.register("image", group(host._paint_image_browse_btn, host._paint_image_reload_btn))
        else:
            path_layout.addWidget(host._paint_image_browse_btn)
        layout.addWidget(property_field("图像文件", path_row), 0, 0, 1, 2)
        layout.addWidget(property_field("缩放", host._paint_image_scale_spin), 1, 0)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)
        return page

    def make_material_page(self) -> QWidget:
        host = self._host
        if self._spin_factory is None:
            raise RuntimeError("material fill spin factory is required")

        page = QWidget()
        layout = QGridLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)

        host._paint_material_kind_combo = make_effect_preview_combo(
            "material",
            page,
            style_provider=lambda: getattr(host, "_style", None),
        )
        compact_property_control(host._paint_material_kind_combo)
        for value, label in MATERIAL_KIND_LABELS.items():
            add_choice(host._paint_material_kind_combo, label, value)
        bind(host._paint_material_kind_combo.setToolTip, "内置表面材质（透明导出安全）")
        host._paint_material_kind_combo.currentIndexChanged.connect(
            lambda _index: host._update_current_fill(
                material_kind=str(host._paint_material_kind_combo.currentData() or "chrome")
            )
        )

        host._paint_material_color_btn = host._paint_color_button("color", "#FFFFFF")
        bind(host._paint_material_color_btn.setToolTip, "材质基础色调")
        host._paint_material_spot_color_btn = host._paint_color_button("material_spot_color", "#000000")
        bind(host._paint_material_spot_color_btn.setToolTip, "斑点与划痕颜色；直接选色即可改为自定义颜色")
        host._paint_material_spot_auto = caption(CheckBox("自动"))
        bind(host._paint_material_spot_auto.setToolTip, "自动使用主色调的反色；取消后可独立设置斑点颜色")
        host._paint_material_spot_auto.setChecked(True)
        host._paint_material_spot_auto.toggled.connect(
            lambda automatic: host._update_current_fill(
                material_spot_color=None if automatic else host._paint_material_spot_color_btn.color
            )
        )

        host._paint_material_space_combo = WheelFocusedComboBox(page)
        compact_property_control(host._paint_material_space_combo)
        add_choice(host._paint_material_space_combo, "整行", "line")
        add_choice(host._paint_material_space_combo, "单字", "glyph")
        bind(host._paint_material_space_combo.setToolTip, "整行=光泽/纹理跨越整句连贯流动；单字=每个字独立映射材质")
        host._paint_material_space_combo.currentIndexChanged.connect(
            lambda _index: host._update_current_fill(
                gradient_space=str(host._paint_material_space_combo.currentData() or "line")
            )
        )

        host._paint_material_speed_control = CanvasSliderSpinBox(
            self._spin_factory(0, 200, suffix=" %")
        )
        host._paint_material_speed_control.set_slider_range(0, 200)
        host._paint_material_speed_control.blockSignals(True)
        try:
            host._paint_material_speed_control.setValue(40)
        finally:
            host._paint_material_speed_control.blockSignals(False)
        bind(host._paint_material_speed_control.setToolTip, "反光流动或明暗闪烁速度；熔岩余烬只改变热光明暗，裂纹保持固定")
        host._paint_material_speed_control.valueChanged.connect(
            lambda value: host._update_current_fill(material_speed_pct=value)
        )
        host._paint_material_size_control = CanvasSliderSpinBox(
            self._spin_factory(25, 300, suffix=" %")
        )
        host._paint_material_size_control.set_slider_range(25, 300)
        host._paint_material_size_control.setValue(100)
        bind(host._paint_material_size_control.setToolTip, "只调整斑点与划痕的大小，不改变其数量或中心位置")
        host._paint_material_size_control.valueChanged.connect(
            lambda value: host._update_current_fill(material_size_pct=value)
        )

        host._paint_material_scale_control = CanvasSliderSpinBox(
            self._spin_factory(25, 300, suffix=" %")
        )
        host._paint_material_scale_control.set_slider_range(25, 300)
        host._paint_material_scale_control.blockSignals(True)
        try:
            host._paint_material_scale_control.setValue(100)
        finally:
            host._paint_material_scale_control.blockSignals(False)
        bind(host._paint_material_scale_control.setToolTip, "材质纹理频率、网点颗粒或星尘密度")
        host._paint_material_scale_control.valueChanged.connect(
            lambda value: host._update_current_fill(material_scale_pct=value)
        )

        if hasattr(host, "_role_fill_toolbar"):
            bind(host._paint_material_kind_combo.setAccessibleName, "材质样式")
            host._paint_material_kind_combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            host._paint_material_kind_combo.setFixedWidth(162)
            host._role_fill_toolbar.register("material", host._paint_material_kind_combo)
            layout.addWidget(property_field("范围", host._paint_material_space_combo), 0, 0, 1, 2)
        else:
            layout.addWidget(property_field("材质样式", host._paint_material_kind_combo), 0, 0)
            layout.addWidget(property_field("范围", host._paint_material_space_combo), 0, 1)
        host._paint_material_grid = layout
        host._paint_material_color_field = property_field("主色调", host._paint_material_color_btn)
        host._paint_material_spot_field = property_field(
            "斑点颜色", host._paint_material_spot_color_btn, label_suffix=host._paint_material_spot_auto
        )
        layout.addWidget(host._paint_material_color_field, 1, 0, 1, 2, Qt.AlignmentFlag.AlignBottom)
        layout.addWidget(host._paint_material_spot_field, 1, 1, Qt.AlignmentFlag.AlignBottom)
        host._paint_material_spot_field.hide()
        host._paint_material_speed_field = property_field("变化速度", host._paint_material_speed_control)
        host._paint_material_size_field = property_field("纹理大小", host._paint_material_size_control)
        layout.addWidget(host._paint_material_speed_field, 2, 0, 1, 2)
        layout.addWidget(host._paint_material_size_field, 2, 0, 1, 2)
        host._paint_material_size_field.hide()
        layout.addWidget(property_field("纹理密度", host._paint_material_scale_control), 3, 0, 1, 2)
        layout.setColumnStretch(0, 3)
        layout.setColumnStretch(1, 2)
        return page
