"""波形对齐页的波形画布。

从 ``gui_qt`` 原样搬出：自绘双轨波形、播放头、拖拽调偏移、缩放与选区。
不持有宿主引用，状态全部通过属性写入、变化通过信号抛出。
"""

from __future__ import annotations

import math
import sys
import time

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QInputDevice, QPainter, QPen, QPixmap, QPolygon
from PyQt6.QtWidgets import QSizePolicy, QWidget

from krok_helper.alignment.text import bind_text, text as _t
from krok_helper.audio_alignment import WaveformData, format_offset
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.settings import ALIGN_TARGET_AUDIO, ALIGN_TARGET_VIDEO

__all__ = ["WaveformView"]


class WaveformView(QWidget):
    playheadChanged = Signal(float)
    offsetChanged = Signal(float)
    trimChanged = Signal(object)
    zoomChanged = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.video_waveform: WaveformData | None = None
        self.audio_waveform: WaveformData | None = None
        self.target_track = ALIGN_TARGET_VIDEO
        self.offset_seconds = 0.0
        self.playhead_seconds = 0.0
        self.view_start_seconds = 0.0
        # 尾裁点按目标轨分开存：给视频标的点不会在切到音频后跟着生效。
        self._trim_ends: dict[str, float] = {}
        self.pixels_per_second = 120.0
        self.drag_mode = "offset"
        self._drag_kind = ""
        self._drag_start_x = 0.0
        self._drag_start_offset = 0.0
        self._drag_start_view = 0.0
        self._layer: QPixmap | None = None
        self._layer_key = None
        self.track_label_width = 190
        self.right_reserved_width = 58
        self._auto_fit_view = True
        self._manual_view_until = 0.0
        self._scroll_active = False
        self._scroll_axis: str | None = None
        self._pinch_active = False
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(280)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        self.setMouseTracking(True)
        if sys.platform == "darwin":
            bind_text(self, "双指左右移动视图，捏合缩放；手动操作后暂停跟随播放头 6 秒。", setter="setToolTip")

    def _reset_navigation(self) -> None:
        self._manual_view_until = 0.0
        self._scroll_active = False
        self._scroll_axis = None
        self._pinch_active = False
        self._drag_kind = ""

    def owns_navigation_sequence(self, event_type) -> bool:
        """Keep receiving the end of a gesture if the pointer leaves the plot."""
        return (
            event_type == QEvent.Type.NativeGesture and self._pinch_active
        ) or (
            event_type == QEvent.Type.Wheel
            and self._scroll_active and self._scroll_axis == "horizontal"
        )

    def _manual_view_changed(self) -> None:
        self._auto_fit_view = False
        if sys.platform == "darwin":
            self._manual_view_until = time.monotonic() + 6.0

    def _following_suspended(self) -> bool:
        return (
            self._pinch_active
            or (self._scroll_active and self._scroll_axis == "horizontal")
            or (sys.platform == "darwin" and self._drag_kind == "pan")
            or time.monotonic() < self._manual_view_until
        )

    def invalidate_layer(self) -> None:
        self._layer = None
        self.update()

    def clear(self) -> None:
        self._reset_navigation()
        self._layer = None
        self.video_waveform = None
        self.audio_waveform = None
        self.offset_seconds = 0.0
        self.playhead_seconds = 0.0
        self.view_start_seconds = 0.0
        self._trim_ends.clear()
        self._auto_fit_view = True
        self.update()

    def set_waveforms(self, *, video_waveform: WaveformData, audio_waveform: WaveformData) -> None:
        self._reset_navigation()
        self._layer = None
        self.video_waveform = video_waveform
        self.audio_waveform = audio_waveform
        self.offset_seconds = 0.0
        self.playhead_seconds = 0.0
        self.view_start_seconds = 0.0
        self._trim_ends.clear()
        self._auto_fit_view = True
        self.fit_to_waveforms()
        self.update()

    def set_target_track(self, target_track: str) -> None:
        self.target_track = target_track
        self.set_offset(0.0)

    def set_drag_mode(self, mode: str) -> None:
        self.drag_mode = mode if mode in {"offset", "pan"} else "offset"

    def set_offset(self, seconds: float) -> None:
        self.offset_seconds = seconds
        self.offsetChanged.emit(seconds)
        self.update()

    def nudge_offset(self, delta_seconds: float) -> None:
        self.set_offset(self.offset_seconds + delta_seconds)

    def set_playhead(self, seconds: float, *, keep_visible: bool = False) -> None:
        old_time = self.playhead_seconds
        old_start = self.view_start_seconds
        self.playhead_seconds = max(0.0, seconds)
        if keep_visible and not self._following_suspended():
            self._ensure_visible(self.playhead_seconds)
        self.playheadChanged.emit(self.playhead_seconds)
        if old_start != self.view_start_seconds:
            self.update()
        elif old_time != self.playhead_seconds:
            for position in (old_time, self.playhead_seconds):
                x = self._time_to_x(position, self.track_label_width)
                if self.track_label_width <= x < self.width() - self.right_reserved_width:
                    self.update(int(x) - 7, 0, 15, self.height())

    @property
    def trim_end_seconds(self) -> float | None:
        """当前目标轨的手动尾裁点（时间轴秒），没有设置时为 ``None``。"""
        return self._trim_ends.get(self.target_track)

    def set_trim_end(self, seconds: float) -> None:
        self._trim_ends[self.target_track] = max(0.0, seconds)
        self.trimChanged.emit(self.trim_end_seconds)
        self.update()

    def clear_trim_end(self) -> None:
        self._trim_ends.pop(self.target_track, None)
        self.trimChanged.emit(None)
        self.update()

    def set_zoom(self, pixels_per_second: float) -> None:
        self._manual_view_changed()
        self._zoom_to(pixels_per_second, self._playhead_anchor_x())

    def fit_to_waveforms(self, *, reset_start: bool = True) -> None:
        if not self.video_waveform or not self.audio_waveform:
            return
        _plot_left, plot_width = self._plot_bounds()
        usable_width = max(1.0, plot_width - 8.0)
        self.pixels_per_second = max(0.5, min(1200.0, usable_width / 15.0))
        if reset_start:
            self.view_start_seconds = 0.0
        self._auto_fit_view = True
        self.zoomChanged.emit(self.pixels_per_second)
        self.update()

    def reset_view(self) -> None:
        self._reset_navigation()
        self.fit_to_waveforms()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._auto_fit_view and self.video_waveform and self.audio_waveform:
            self.fit_to_waveforms(reset_start=False)

    def jump_to_end(self) -> None:
        if not self.video_waveform or not self.audio_waveform:
            return
        visible_seconds = self._visible_seconds()
        video_end = self.video_waveform.duration + (self.offset_seconds if self.target_track == ALIGN_TARGET_VIDEO else 0.0)
        audio_end = self.audio_waveform.duration + (self.offset_seconds if self.target_track == ALIGN_TARGET_AUDIO else 0.0)
        timeline_end = max(video_end, audio_end)
        self.view_start_seconds = max(0.0, timeline_end - visible_seconds * (2 / 3))
        self.update()

    def source_starts(self) -> tuple[float, float]:
        video_offset = self.offset_seconds if self.target_track == ALIGN_TARGET_VIDEO else 0.0
        audio_offset = self.offset_seconds if self.target_track == ALIGN_TARGET_AUDIO else 0.0
        timeline_start = max(self.view_start_seconds, video_offset, audio_offset, 0.0)
        return max(0.0, timeline_start - video_offset), max(0.0, timeline_start - audio_offset)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self.video_waveform or not self.audio_waveform:
            event.ignore()
            return
        if sys.platform == "darwin" and (
            not event.pixelDelta().isNull()
            or event.phase() != Qt.ScrollPhase.NoScrollPhase
            or event.pointingDevice().type() == QInputDevice.DeviceType.TouchPad
        ):
            self._trackpad_scroll(event)
            return
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        factor = 1.15 if delta > 0 else (1 / 1.15)
        self._manual_view_changed()
        self._zoom_to(self.pixels_per_second * factor, self._playhead_anchor_x())
        event.accept()

    def _trackpad_scroll(self, event) -> None:
        phase = event.phase()
        if phase == Qt.ScrollPhase.ScrollBegin:
            self._scroll_axis = None
        if phase != Qt.ScrollPhase.NoScrollPhase:
            self._scroll_active = phase != Qt.ScrollPhase.ScrollEnd
        # Pixel deltas already reflect macOS natural scrolling. Do not invert
        # them again or quantize them into mouse-wheel notches.
        delta = event.pixelDelta()
        if delta.isNull():
            delta = event.angleDelta()
            dx, dy = delta.x() / 120.0 * 40.0, delta.y() / 120.0 * 40.0
        else:
            dx, dy = float(delta.x()), float(delta.y())
        if self._scroll_axis is None or phase == Qt.ScrollPhase.NoScrollPhase:
            if dx or dy:
                self._scroll_axis = "horizontal" if abs(dx) > abs(dy) else "vertical"
        horizontal = self._scroll_axis == "horizontal"
        if horizontal:
            self._manual_view_changed()
            if dx:
                video_end = self.video_waveform.duration + (
                    self.offset_seconds if self.target_track == ALIGN_TARGET_VIDEO else 0.0
                )
                audio_end = self.audio_waveform.duration + (
                    self.offset_seconds if self.target_track == ALIGN_TARGET_AUDIO else 0.0
                )
                _, width = self._plot_bounds()
                limit = max(0.0, max(video_end, audio_end) - width / self.pixels_per_second)
                self.view_start_seconds = max(0.0, min(
                    limit, self.view_start_seconds - dx / self.pixels_per_second
                ))
                self.update()
            event.accept()
        else:
            # Let the surrounding page handle vertical scrolling.
            event.ignore()
        if phase in (Qt.ScrollPhase.ScrollEnd, Qt.ScrollPhase.NoScrollPhase):
            self._scroll_axis = None

    def handle_native_gesture(self, event) -> bool:
        """Consume Mac pinch gestures, including events routed by the page."""
        if sys.platform != "darwin" or not self.video_waveform or not self.audio_waveform:
            event.ignore()
            return False
        kind = event.gestureType()
        if kind == Qt.NativeGestureType.BeginNativeGesture:
            self._pinch_active = True
        elif kind == Qt.NativeGestureType.EndNativeGesture:
            if self._pinch_active:
                self._manual_view_changed()
            self._pinch_active = False
        elif kind == Qt.NativeGestureType.ZoomNativeGesture:
            factor = 1.0 + event.value()
            if math.isfinite(factor) and factor > 0.0:
                self._manual_view_changed()
                # The event can originate at the enclosing scroll viewport;
                # always map its global anchor into the waveform's coordinates.
                anchor = self.mapFromGlobal(event.globalPosition()).x()
                self._zoom_to(self.pixels_per_second * factor, anchor)
        else:
            event.ignore()
            return False
        event.accept()
        return True

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.Hide, QEvent.Type.LanguageChange):
            self._layer = None
        if event.type() == QEvent.Type.NativeGesture:
            if self.handle_native_gesture(event):
                return True
        elif event.type() in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide):
            # An interrupted gesture must not leave following disabled forever.
            self._reset_navigation()
        return super().event(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self.video_waveform or not self.audio_waveform:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_x = event.position().x()
            self._drag_start_offset = self.offset_seconds
            self._drag_start_view = self.view_start_seconds
            if event.position().y() <= 24 and event.position().x() >= self.track_label_width:
                self._drag_kind = "playhead"
                self._set_playhead_from_x(event.position().x())
            elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._drag_kind = "playhead"
                self._set_playhead_from_x(event.position().x())
            elif self.drag_mode == "pan":
                self._drag_kind = "pan"
            else:
                self._drag_kind = "offset"

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_kind == "playhead":
            self._set_playhead_from_x(event.position().x())
            return
        if self._drag_kind == "pan":
            if sys.platform == "darwin":
                self._manual_view_changed()
            delta_seconds = (event.position().x() - self._drag_start_x) / self.pixels_per_second
            self.view_start_seconds = max(0.0, self._drag_start_view - delta_seconds)
            self.update()
            return
        if self._drag_kind == "offset":
            delta_seconds = (event.position().x() - self._drag_start_x) / self.pixels_per_second
            self.set_offset(self._drag_start_offset + delta_seconds)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._drag_kind == "pan" and sys.platform == "darwin":
                self._manual_view_changed()
            self._drag_kind = ""

    def paintEvent(self, event) -> None:  # noqa: N802
        from krok_helper.theme_workbench import palette

        p = palette()
        painter = QPainter(self)
        if not self.video_waveform or not self.audio_waveform:
            painter.fillRect(self.rect(), QColor(p.card_bg))
            return
        if self._auto_fit_view:
            _plot_left, plot_width = self._plot_bounds()
            fitted = max(0.5, min(1200.0, max(1.0, plot_width - 8.0) / 15.0))
            if abs(fitted - self.pixels_per_second) > 0.01:
                self.pixels_per_second = fitted
                self.zoomChanged.emit(self.pixels_per_second)

        plot = self.rect().adjusted(self.track_label_width, 0, -self.right_reserved_width, -1)
        if plot.isEmpty():
            painter.fillRect(self.rect(), QColor(p.card_bg))
            return
        ruler = QRect(plot.left(), 0, plot.width(), 24)
        tracks = plot.adjusted(0, ruler.height(), 0, 0)
        video = QRect(tracks.left(), tracks.top(), tracks.width(), tracks.height() // 2)
        audio = tracks.adjusted(0, video.height(), 0, 0)

        # Only keep the current viewport. Seeking and trimming do not change the peaks.
        dpr = self.devicePixelRatioF()
        key = (self.size(), dpr, self.font(), p, plot, self.view_start_seconds,
               self.pixels_per_second, self.target_track, self.offset_seconds)
        if self._drag_kind in ("pan", "offset"):
            painter.save()
            self._draw_layer(painter, ruler, video, audio)
            painter.restore()
        else:
            if self._layer is None or self._layer_key != key:
                self._layer = QPixmap(math.ceil(self.width() * dpr), math.ceil(self.height() * dpr))
                self._layer.setDevicePixelRatio(dpr)
                with QPainter(self._layer) as layer:
                    self._draw_layer(layer, ruler, video, audio)
                self._layer_key = key
            painter.drawPixmap(0, 0, self._layer)

        painter.setClipRect(plot)
        if self.trim_end_seconds is not None:
            x = int(self._time_to_x(self.trim_end_seconds, plot.left()))
            if x <= plot.right():
                amber = QColor("#F4BD64" if p.is_dark else "#A9660A")
                shade = QColor(amber)
                shade.setAlpha(28)
                track = audio if self.target_track == ALIGN_TARGET_AUDIO else video
                painter.fillRect(track.adjusted(max(0, x - plot.left()), 0, 0, 0), shade)
                if x >= plot.left():
                    painter.setPen(QPen(amber, 2, Qt.PenStyle.DashLine))
                    painter.drawLine(x, track.top(), x, track.bottom())

        x = self._time_to_x(self.playhead_seconds, plot.left())
        if plot.left() <= x < plot.right() + 1:
            x = int(x)
            ink = QColor(p.text_primary)
            painter.setPen(QPen(QColor(p.input_bg), 4))
            painter.drawLine(x, video.top(), x, plot.bottom())
            painter.setPen(QPen(ink, 2))
            painter.drawLine(x, ruler.bottom(), x, plot.bottom())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            y = ruler.bottom()
            painter.drawPolygon(QPolygon([QPoint(x - 5, y - 5), QPoint(x + 5, y - 5), QPoint(x, y + 2)]))

    def _draw_layer(self, painter: QPainter, ruler: QRect, video: QRect, audio: QRect) -> None:
        from krok_helper.theme_workbench import drop_card_palette, palette

        painter.fillRect(self.rect(), QColor(palette().card_bg))
        for rect, source, target, title, variant in (
            (video, self.video_waveform, ALIGN_TARGET_VIDEO, _t("字幕视频音轨"), "red"),
            (audio, self.audio_waveform, ALIGN_TARGET_AUDIO, _t("原唱音源"), "blue"),
        ):
            color = QColor(drop_card_palette(variant).accent)
            active = self.target_track == target
            offset = self.offset_seconds if active else 0.0
            label = QRect(0, rect.top(), rect.left(), rect.height())
            self._draw_label_block(painter, label, title, format_offset(offset) if active else "", color)
            self._draw_track(painter, rect, source, color, offset)
        self._draw_ruler(painter, ruler)

    def _draw_track(
        self,
        painter: QPainter,
        rect,
        waveform: WaveformData,
        color: QColor,
        track_offset: float,
    ) -> None:
        from krok_helper.theme_workbench import palette

        p = palette()
        painter.save()
        painter.setClipRect(rect)
        painter.fillRect(rect, QColor(p.input_bg))
        painter.setPen(QColor(p.table_border))
        painter.drawRect(rect.adjusted(0, 0, -1, -1))

        center_y = rect.center().y()
        painter.setPen(QColor(p.table_border))
        painter.drawLine(rect.left() + 1, center_y, rect.right() - 1, center_y)

        painter.setPen(QPen(color, 1))
        usable_height = max(12.0, rect.height() * 0.35)
        for x in range(rect.left() + 1, rect.right(), 2):
            absolute_time = self.view_start_seconds + ((x - rect.left()) / self.pixels_per_second)
            source_time = absolute_time - track_offset
            if source_time < 0 or source_time >= waveform.duration:
                continue
            index = int(source_time * waveform.peaks_per_second)
            if index < 0 or index >= len(waveform.peaks):
                continue
            amplitude = waveform.peaks[index]
            top = center_y - int(amplitude * usable_height)
            bottom = center_y + int(amplitude * usable_height)
            painter.drawLine(x, top, x, bottom)

        track_end_seconds = waveform.duration + track_offset
        end_x = self._time_to_x(track_end_seconds, rect.left())
        if rect.left() < end_x < rect.right():
            end_x_int = int(end_x)
            painter.fillRect(
                end_x_int + 1,
                rect.top() + 1,
                rect.right() - end_x_int - 1,
                rect.height() - 2,
                QColor(p.panel_bg),
            )
            painter.setPen(QPen(QColor(p.text_hint), 1, Qt.PenStyle.DashLine))
            painter.drawLine(end_x_int, rect.top() + 1, end_x_int, rect.bottom() - 1)
            painter.setPen(QColor(p.text_hint))
            label_font = self.font()
            label_font.setPointSize(8)
            painter.setFont(windows_ui_font(label_font, device=self))
            painter.drawText(end_x_int + 4, rect.top() + 12, _t("结束"))
        painter.restore()

    def _draw_label_block(self, painter: QPainter, rect, title: str, offset_text: str, title_color: QColor) -> None:
        from krok_helper.theme_workbench import palette

        if offset_text:
            tint = QColor(title_color)
            tint.setAlpha(18)
            painter.fillRect(rect, tint)
            painter.fillRect(rect.left(), rect.top(), 3, rect.height(), title_color)
        painter.setPen(QColor(palette().table_border))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        text_rect = rect.adjusted(14, 8, -10, -8)
        title_font = self.font()
        title_font.setPointSize(11)
        title_font.setBold(True)
        painter.setFont(windows_ui_font(title_font, device=self))
        metrics = painter.fontMetrics()
        line_gap = 4 if offset_text else 0
        content_height = metrics.height() * (2 if offset_text else 1) + line_gap
        start_y = text_rect.top() + max(0, (text_rect.height() - content_height) // 2)
        painter.setPen(title_color)
        title_display = metrics.elidedText(title, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.drawText(
            text_rect.left(),
            start_y,
            text_rect.width(),
            metrics.height(),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            title_display,
        )
        if offset_text:
            painter.setPen(QColor(palette().text_primary))
            offset_display = metrics.elidedText(offset_text, Qt.TextElideMode.ElideRight, text_rect.width())
            painter.drawText(
                text_rect.left(),
                start_y + metrics.height() + line_gap,
                text_rect.width(),
                metrics.height(),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                offset_display,
            )

    def _draw_ruler(self, painter: QPainter, rect) -> None:
        visible_seconds = self._visible_seconds()
        min_label_spacing_px = 72.0
        step = 1.0
        for candidate in (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0):
            if candidate * self.pixels_per_second >= min_label_spacing_px:
                step = candidate
                break
            step = candidate
        from krok_helper.theme_workbench import palette

        p = palette()
        painter.setClipRect(QRect(rect.left(), 0, rect.width(), self.height()))
        painter.setFont(windows_ui_font(self.font(), device=self))
        painter.fillRect(rect, QColor(p.panel_bg))
        guide = QColor(p.text_secondary)
        guide.setAlpha(35)
        start_tick = int(self.view_start_seconds // step)
        end_tick = int((self.view_start_seconds + visible_seconds) // step) + 1
        for tick in range(start_tick, end_tick):
            tick_seconds = tick * step
            x = self._time_to_x(tick_seconds, rect.left())
            if x < rect.left() or x > rect.right():
                continue
            painter.setPen(guide)
            painter.drawLine(int(x), rect.bottom() + 1, int(x), self.height() - 2)
            painter.setPen(QColor(p.text_secondary))
            painter.drawLine(int(x), rect.bottom() - 5, int(x), rect.bottom())
            label = f"{tick_seconds:.1f}s" if step < 10 else f"{tick_seconds:.0f}s"
            if x + 4 + painter.fontMetrics().horizontalAdvance(label) <= rect.right():
                painter.drawText(int(x) + 4, rect.top() + 15, label)

    def _plot_bounds(self) -> tuple[float, float]:
        plot_left = float(self.track_label_width)
        plot_width = max(1.0, float(self.width() - self.track_label_width - self.right_reserved_width - 1))
        return plot_left, plot_width

    def _zoom_to(self, pixels_per_second: float, anchor_x: float) -> None:
        plot_left, plot_width = self._plot_bounds()
        anchor_x = min(plot_left + plot_width, max(plot_left, anchor_x))
        old_pixels_per_second = max(0.5, self.pixels_per_second)
        anchor_seconds = self.view_start_seconds + (anchor_x - plot_left) / old_pixels_per_second
        self.pixels_per_second = max(0.5, min(1200.0, pixels_per_second))
        self.view_start_seconds = max(0.0, anchor_seconds - (anchor_x - plot_left) / self.pixels_per_second)
        self.zoomChanged.emit(self.pixels_per_second)
        self.update()

    def _playhead_anchor_x(self) -> float:
        plot_left, plot_width = self._plot_bounds()
        return min(plot_left + plot_width, max(plot_left, self._time_to_x(self.playhead_seconds, plot_left)))

    def _visible_seconds(self) -> float:
        _plot_left, plot_width = self._plot_bounds()
        return max(1.0, plot_width / self.pixels_per_second)

    def _ensure_visible(self, seconds: float) -> None:
        visible_seconds = self._visible_seconds()
        if seconds < self.view_start_seconds:
            self.view_start_seconds = max(0.0, seconds - visible_seconds * 0.1)
        elif seconds > self.view_start_seconds + visible_seconds:
            self.view_start_seconds = max(0.0, seconds - visible_seconds * 0.9)

    def _time_to_x(self, seconds: float, left_edge: int) -> float:
        return left_edge + (seconds - self.view_start_seconds) * self.pixels_per_second

    def _set_playhead_from_x(self, x_pos: float) -> None:
        rect_left, rect_width = self._plot_bounds()
        clamped_x = min(rect_left + rect_width, max(rect_left, x_pos))
        time_pos = self.view_start_seconds + (clamped_x - rect_left) / self.pixels_per_second
        self.set_playhead(time_pos)
