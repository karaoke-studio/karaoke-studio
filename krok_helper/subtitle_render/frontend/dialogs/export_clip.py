"""Clip selection and audition using the normal subtitle preview pipeline."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from queue import Empty, Queue
import subprocess
import tempfile
from threading import Event, Thread

from PyQt6.QtCore import QElapsedTimer, QPointF, QRectF, QTimer, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QStackedWidget, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, LineEdit, PrimaryPushButton, PushButton, SpinBox

from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import find_tool
from krok_helper.qfluent_compat import ModelessDialog, dialog_actions, dialog_layout
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.domain.frame_rate import frame_count, frame_rate, frame_timestamp
from krok_helper.subtitle_render.engine.export.export_range import resolve_export_range
from krok_helper.subtitle_render.engine.export.render_job import OUTPUT_FORMAT_MP4, RenderJob, is_png_sequence
from krok_helper.subtitle_render.engine.export.render_job_policy import resolve_duration_ms, resolve_roll_timeline, resolved_background
from krok_helper.subtitle_render.frontend.preview.player_window import AspectRatioBox
from krok_helper.subtitle_render.frontend.preview.playback import PlaybackController
from krok_helper.subtitle_render.frontend.preview.preview_panel import PreviewPanel
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.workflow.ui_text import WorkflowLanguageMixin, bind, caption


def format_clip_time(ms: int) -> str:
    seconds, millis = divmod(max(ms, 0), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{millis:03}"


def _render_mp4_proof_frame(job: RenderJob, frame: int, ffmpeg_dir: Path | None,
                            cancelled: Event, nvenc_ffmpeg_dir: Path | None = None) -> bytes:
    """Encode and decode one output frame with the selected MP4 settings."""
    from krok_helper.subtitle_render.engine.renderer import render_subtitle_video

    start = frame_timestamp(frame, job.fps)
    stop = min(frame_timestamp(frame + 1, job.fps), resolve_duration_ms(job))
    with tempfile.TemporaryDirectory(prefix="krok-color-proof-") as directory:
        output = Path(directory) / "frame.mp4"
        proof_job = replace(job, output_path=output, output_format=OUTPUT_FORMAT_MP4,
                            include_audio=False, export_start_ms=start, export_end_ms=stop)
        render_subtitle_video(proof_job, ffmpeg_dir=ffmpeg_dir, nvenc_ffmpeg_dir=nvenc_ffmpeg_dir,
                              should_cancel=cancelled.is_set)
        if cancelled.is_set():
            return b""
        decoded = subprocess.run(
            [find_tool("ffmpeg", ffmpeg_dir), "-v", "error", "-i", str(output),
             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
            capture_output=True, timeout=30,
        )
        if decoded.returncode or not decoded.stdout:
            raise RuntimeError(decoded.stderr.decode("utf-8", errors="replace"))
        return decoded.stdout


def parse_clip_time(text: str) -> int:
    parts = text.strip().replace("：", ":").split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(text)
    from decimal import Decimal, InvalidOperation
    try:
        values = [Decimal(part) for part in parts]
        if any(not value.is_finite() or value < 0 for value in values):
            raise ValueError(text)
        if len(values) > 1 and any(value >= 60 for value in values[1:]):
            raise ValueError(text)
        if any(value != int(value) for value in values[:-1]):
            raise ValueError(text)
        seconds = Decimal(0)
        for value in values:
            seconds = seconds * 60 + value
        return int(round(seconds * 1000))
    except InvalidOperation as exc:
        raise ValueError(text) from exc


class FrameTimeEdit(SpinBox):
    """A timecode field whose arrows step on the actual output frame grid."""

    def __init__(self, fps: int | float, maximum: int, duration_ms: int, parent=None):
        self._fps = fps
        self._duration_ms = duration_ms
        super().__init__(parent)
        self.setRange(0, maximum)
        self.setKeyboardTracking(False)
        self.setMinimumWidth(170)
        bind(self.setToolTip, "输入 时:分:秒.毫秒、分:秒 或秒数；上下箭头逐帧调整")

    def textFromValue(self, value):  # noqa: N802
        return format_clip_time(min(frame_timestamp(value, self._fps), self._duration_ms))

    def valueFromText(self, text):  # noqa: N802
        try:
            ms = parse_clip_time(text)
            if ms == self._duration_ms:
                return self.maximum()
            return round(ms * frame_rate(self._fps) / 1000)
        except ValueError:
            return self.value()

    def validate(self, text, pos):
        from PyQt6.QtGui import QValidator
        try:
            ms = parse_clip_time(text)
            state = QValidator.State.Acceptable if ms <= self._duration_ms else QValidator.State.Intermediate
        except ValueError:
            state = QValidator.State.Intermediate
        return state, text, pos


class ClipRangeBar(QWidget):
    """Two distinct handles, with click-to-seek outside the handles."""

    rangeChanged = Signal(int, int)
    seekRequested = Signal(int)

    def __init__(self, maximum: int, fps: int | float = 60, parent=None, *, duration_ms=None):
        super().__init__(parent)
        self.maximum = max(maximum, 1)
        self.fps = fps
        self.duration_ms = frame_timestamp(maximum, fps) if duration_ms is None else duration_ms
        self.start, self.stop, self.position = 0, maximum, 0
        self._drag = None
        self._active_handle = "start"
        self._hover_handle = None
        self.setMinimumHeight(78)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        bind(self.setAccessibleName, "片段导出范围")
        bind(self.setToolTip, "拖动左右把手选择范围，点击横条定位预览；方向键逐帧调整把手")

    def set_range(self, start, stop):
        self.start, self.stop = start, stop
        self.update()

    def set_position(self, frame):
        self.position = frame
        self.update()

    def _x(self, frame):
        return 14 + max(self.width() - 28, 1) * frame / self.maximum

    def _frame(self, x):
        return round(max(0, min(1, (x - 14) / max(self.width() - 28, 1))) * self.maximum)

    def _handle_at(self, x):
        nearest = "start" if abs(x - self._x(self.start)) <= abs(x - self._x(self.stop)) else "stop"
        return nearest if abs(x - self._x(getattr(self, nearest))) <= 14 else None

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = palette()
        accent = QColor(theme.accent_primary)
        y = 29
        track = QRectF(14, y - 12, max(self.width() - 28, 1), 24)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.card_border))
        p.drawRoundedRect(track, 12, 12)
        # Subtle ruler marks keep long projects legible without adding another slider.
        p.setPen(QPen(QColor(theme.text_disabled), 1))
        for index in range(1, 20):
            x = self._x(self.maximum * index / 20)
            p.drawLine(QPointF(x, y - 3), QPointF(x, y + 3))
        selection = QRectF(self._x(self.start), y - 12, max(self._x(self.stop) - self._x(self.start), 0), 24)
        tint = QColor(accent)
        tint.setAlpha(65 if theme.is_dark else 38)
        p.setBrush(tint)
        p.setPen(QPen(accent, 1.2))
        p.drawRoundedRect(selection, 5, 5)
        for handle, frame in (("start", self.start), ("stop", self.stop)):
            x = self._x(frame)
            rect = QRectF(x - 9, y - 17, 18, 34)
            active = handle == self._drag or handle == self._hover_handle
            if active or (self.hasFocus() and handle == self._active_handle):
                halo = QColor(accent)
                halo.setAlpha(38)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(halo)
                p.drawRoundedRect(rect.adjusted(-4, -4, 4, 4), 10, 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 28))
            p.drawRoundedRect(rect.translated(0, 2), 6, 6)
            p.setBrush(QColor(theme.card_bg))
            p.setPen(QPen(accent, 2 if active else 1.4))
            p.drawRoundedRect(rect, 6, 6)
            p.setPen(QPen(accent, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for offset in (-2, 2):
                p.drawLine(QPointF(x + offset, y - 5), QPointF(x + offset, y + 5))
        # A fine playhead and small cap are distinct from both range handles.
        x = self._x(max(0, min(self.position, self.maximum)))
        p.setPen(QPen(QColor(theme.text_primary), 1.3))
        p.drawLine(QPointF(x, y - 10), QPointF(x, y + 10))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.text_primary))
        p.drawPolygon(QPolygonF([QPointF(x - 4, y - 24), QPointF(x + 4, y - 24), QPointF(x, y - 19)]))
        p.setPen(QColor(theme.text_secondary))
        font = p.font()
        font.setPointSizeF(8.5)
        p.setFont(windows_ui_font(font, device=self))
        p.drawText(QRectF(14, 54, 160, 20), Qt.AlignmentFlag.AlignLeft, format_clip_time(0))
        p.drawText(QRectF(self.width() - 174, 54, 160, 20), Qt.AlignmentFlag.AlignRight,
                   format_clip_time(self.duration_ms))

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.setFocus()
        x = event.position().x()
        self._drag = self._handle_at(x) or "seek"
        if self._drag != "seek":
            self._active_handle = self._drag
        self._move(x)

    def mouseMoveEvent(self, event):  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton and self._drag:
            self._move(event.position().x())
        else:
            self._hover_handle = self._handle_at(event.position().x())
            self.setCursor(Qt.CursorShape.SizeHorCursor if self._hover_handle else Qt.CursorShape.PointingHandCursor)
            self.update()

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._drag = None
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        self._hover_handle = None
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            delta = 1 if event.key() == Qt.Key.Key_Right else -1
            handle = self._active_handle
            self._change(handle, getattr(self, handle) + delta)
        else:
            super().keyPressEvent(event)

    def _move(self, x):
        frame = self._frame(x)
        if self._drag == "seek":
            self.seekRequested.emit(min(frame, self.maximum - 1))
        else:
            self._change(self._drag, frame)

    def _change(self, handle, frame):
        if handle == "start":
            self.start = max(0, min(frame, self.stop - 1))
        else:
            self.stop = max(self.start + 1, min(frame, self.maximum))
        self.rangeChanged.emit(self.start, self.stop)
        self.seekRequested.emit(self.start if handle == "start" else self.stop - 1)
        self.update()


class ExportClipDialog(WorkflowLanguageMixin, ModelessDialog):
    def __init__(self, job: RenderJob, *, position_ms=0, previous_range=None, gpu_preview=True,
                 ffmpeg_dir: Path | None = None, nvenc_ffmpeg_dir: Path | None = None, parent=None):
        super().__init__(parent)
        bind(self.setWindowTitle, "导出片段")
        self.setObjectName("ExportClipDialog")
        themed(self, lambda: f"#ExportClipDialog {{ background: {palette().shell_bg}; }}")
        self.resize(820, 720)
        self.job = job
        self._ffmpeg_dir = ffmpeg_dir
        self._nvenc_ffmpeg_dir = nvenc_ffmpeg_dir
        self._proof_cancel = Event()
        self._proof_result: Queue[tuple[bytes, str]] = Queue(maxsize=1)
        self._proof_thread: Thread | None = None
        self._proof_timer = QTimer(self)
        self._proof_timer.setInterval(50)
        self._proof_timer.timeout.connect(self._poll_proof_frame)
        self.duration_ms = resolve_duration_ms(job)
        self.total_frames = frame_count(self.duration_ms, job.fps)
        self._name_edited = False
        self._auditioning = False
        self._shutdown = False
        self._position_ms = 0
        self._preview_clock = QElapsedTimer()
        self._preview_timer = QTimer(self)
        self._preview_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._preview_timer.setInterval(16)
        self._preview_timer.timeout.connect(self._advance_preview)
        start = min(max(round(position_ms * frame_rate(job.fps) / 1000), 0), self.total_frames - 1)
        stop = min(self.total_frames, start + max(round(10 * frame_rate(job.fps)), 1))
        if previous_range is not None:
            try:
                selected = resolve_export_range(self.duration_ms, job.fps, *previous_range)
                start, stop = selected.start, selected.stop
            except ProcessingError:
                pass
        layout = dialog_layout(self, heading=True)
        self.preview = PreviewPanel(self)
        self.preview.setAcceptDrops(False)
        self.proof_image = QLabel(self)
        self.proof_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.proof_image.setScaledContents(True)
        self.proof_stack = QStackedWidget(self)
        self.proof_stack.addWidget(self.preview)
        self.proof_stack.addWidget(self.proof_image)
        layout.addWidget(AspectRatioBox(self.proof_stack, aspect_ratio=job.width / job.height), 1)
        # Keep the established single-player video path, with its audio output
        # detached. No transport widget or independent audio source is loaded.
        self._picture_player = PlaybackController(self)
        self._picture_player.set_volume(0)
        self._picture_player.media_player.setAudioOutput(None)
        self._uses_picture_player = self.preview.use_external_player(self._picture_player)
        self.preview.set_roll_preview_volume(0)
        self.preview.set_gpu_preview_enabled(gpu_preview)
        self.preview.set_output_size(job.width, job.height)
        self.preview.set_style(job.style)
        self.preview.set_track(job.track)
        self.preview.set_extra_tracks(list(job.extra_tracks))
        self.preview.set_background_source(resolved_background(job))
        source = resolved_background(job)
        if self._uses_picture_player and source.kind == "video" and source.path:
            self._picture_player.set_media(Path(source.path), interlaced=job.main_background_interlaced)
        plan = resolve_roll_timeline(job)
        self._main_start_ms = plan.pre_ms if plan.active else 0
        self._main_end_ms = plan.main_end_ms if plan.active else self.duration_ms
        self._media_offset_ms = source.video_offset_ms if source.kind == "video" else 0
        self.preview.set_roll_plan(plan if plan.active else None)
        self.preview.set_duration(plan.content_end_ms if plan.active else self.duration_ms)
        range_header = QHBoxLayout()
        range_header.addWidget(caption(BodyLabel("片段范围", self)))
        range_header.addStretch(1)
        self.position_label = CaptionLabel(self)
        range_header.addWidget(self.position_label)
        layout.addLayout(range_header)
        self.range_bar = ClipRangeBar(self.total_frames, job.fps, self, duration_ms=self.duration_ms)
        layout.addWidget(self.range_bar)
        self.start_edit = FrameTimeEdit(job.fps, self.total_frames, self.duration_ms, self)
        self.end_edit = FrameTimeEdit(job.fps, self.total_frames, self.duration_ms, self)
        bind(self.start_edit.setAccessibleName, "片段开始时间")
        bind(self.end_edit.setAccessibleName, "片段结束时间")
        for label, edit, is_start in (("开始时间", self.start_edit, True), ("结束时间", self.end_edit, False)):
            row = QHBoxLayout()
            row.addWidget(caption(BodyLabel(label, self)))
            row.addWidget(edit, 1)
            take = caption(PushButton("使用当前画面位置", self))
            take.clicked.connect(lambda _=False, begin=is_start: self._take_position(begin))
            row.addWidget(take)
            seek = caption(PushButton("定位", self))
            seek.clicked.connect(lambda _=False, begin=is_start: self._seek_frame(self.start_edit.value() if begin else self.end_edit.value() - 1))
            row.addWidget(seek)
            layout.addLayout(row)
        self.summary = CaptionLabel(self)
        layout.addWidget(self.summary)
        audition_row = QHBoxLayout()
        self.audition = caption(PushButton("预览片段", self))
        self.audition.clicked.connect(self._audition)
        audition_row.addWidget(self.audition)
        for text, delta in (("上一帧", -1), ("下一帧", 1)):
            button = caption(PushButton(text, self))
            button.clicked.connect(lambda _=False, d=delta: self._step_preview(d))
            audition_row.addWidget(button)
        self.proof_button = caption(PushButton("预览 MP4 成片帧", self))
        self.proof_button.setEnabled(job.output_format == OUTPUT_FORMAT_MP4)
        self.proof_button.clicked.connect(self._toggle_proof_frame)
        audition_row.addWidget(self.proof_button)
        audition_row.addStretch(1)
        layout.addLayout(audition_row)
        self.proof_status = CaptionLabel("", self)
        layout.addWidget(self.proof_status)
        name_row = QHBoxLayout()
        name_row.addWidget(caption(BodyLabel("输出名称", self)))
        self.name_edit = LineEdit(self)
        self.name_edit.textEdited.connect(self._edit_name)
        name_row.addWidget(self.name_edit, 1)
        layout.addLayout(name_row)
        self.path_label = CaptionLabel(self)
        self.path_label.setWordWrap(True)
        layout.addWidget(self.path_label)
        self.name_edit.textChanged.connect(self._update_output)
        hint = caption(CaptionLabel("沿用导出页的格式、分辨率、帧率和编码设置；范围包含片头片尾，结束时间不包含在内。", self))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        cancel = caption(PushButton("取消", self))
        cancel.clicked.connect(self.reject)
        self.export_button = caption(PrimaryPushButton("导出片段", self))
        self.export_button.clicked.connect(self.accept)
        layout.addLayout(dialog_actions(self.export_button, cancel))
        self.start_edit.valueChanged.connect(self._range_edited)
        self.end_edit.valueChanged.connect(self._range_edited)
        self.start_edit.lineEdit().textEdited.connect(self._update_output)
        self.end_edit.lineEdit().textEdited.connect(self._update_output)
        self.range_bar.rangeChanged.connect(self._set_range)
        self.range_bar.seekRequested.connect(self._seek_frame)
        self._set_range(start, stop)
        self._set_preview_time(frame_timestamp(start, job.fps), seek=True)
        self.finished.connect(self.shutdown)

    @property
    def range_ms(self):
        return (frame_timestamp(self.start_edit.value(), self.job.fps),
                min(frame_timestamp(self.end_edit.value(), self.job.fps), self.duration_ms))

    def selected_job(self):
        start, end = self.range_ms
        return replace(self.job, output_path=self.output_path(), export_start_ms=start, export_end_ms=end)

    def output_path(self):
        return self.job.output_path.parent / (self.name_edit.text().strip() + ("" if is_png_sequence(self.job.output_format) else self.job.output_path.suffix))

    def _edit_name(self, _text):
        self._name_edited = True

    def _update_output(self):
        bind(self.path_label.setText, "输出位置：{path}", path=str(self.output_path()))
        valid = (self.start_edit.hasAcceptableInput() and self.end_edit.hasAcceptableInput()
                 and self.start_edit.value() < self.end_edit.value())
        self.export_button.setEnabled(bool(self.name_edit.text().strip()) and valid)
        self.audition.setEnabled(valid)

    def accept(self):
        if not self.start_edit.hasAcceptableInput() or not self.end_edit.hasAcceptableInput():
            bind(self.summary.setText, "请输入有效的开始和结束时间。")
            return
        self.start_edit.interpretText()
        self.end_edit.interpretText()
        if self.start_edit.value() >= self.end_edit.value() or not self.name_edit.text().strip():
            return
        super().accept()

    def _set_range(self, start, stop):
        for edit, value in ((self.start_edit, start), (self.end_edit, stop)):
            edit.blockSignals(True)
            edit.setValue(value)
            edit.blockSignals(False)
        self._range_edited()

    def _range_edited(self):
        self._stop_audition()
        start, stop = self.start_edit.value(), self.end_edit.value()
        self.range_bar.set_range(start, stop)
        count = stop - start
        if count > 0:
            duration = format_clip_time(round(count * 1000 / frame_rate(self.job.fps)))
            bind(self.summary.setText, "片段时长：{time} · {count} 帧", time=duration, count=count)
        else:
            bind(self.summary.setText, "开始时间须早于结束时间。")
        self.audition.setEnabled(count > 0)
        if not self._name_edited:
            begin, end = self.range_ms
            base = self.job.output_path.name if is_png_sequence(self.job.output_format) else self.job.output_path.stem
            self.name_edit.setText(f"{base}_{begin:07d}-{end:07d}")
        self._update_output()

    def _take_position(self, begin):
        frame = round(self._position_ms * frame_rate(self.job.fps) / 1000)
        (self.start_edit if begin else self.end_edit).setValue(frame)

    def _seek_frame(self, frame):
        self._stop_audition()
        self._set_preview_time(frame_timestamp(max(0, min(frame, self.total_frames - 1)), self.job.fps), seek=True)

    def _step_preview(self, delta):
        self._seek_frame(round(self._position_ms * frame_rate(self.job.fps) / 1000) + delta)

    def _toggle_proof_frame(self):
        if self.proof_stack.currentIndex() == 1:
            self._hide_proof_frame()
            return
        if self._proof_thread is not None and self._proof_thread.is_alive():
            return
        self._stop_audition()
        frame = max(0, min(round(self._position_ms * frame_rate(self.job.fps) / 1000),
                           self.total_frames - 1))
        self._proof_cancel = Event()
        self._proof_result = Queue(maxsize=1)
        self.proof_button.setEnabled(False)
        bind(self.proof_status.setText, "正在生成 MP4 成片帧…")
        job = self.job
        ffmpeg_dir = self._ffmpeg_dir
        nvenc_ffmpeg_dir = self._nvenc_ffmpeg_dir
        cancelled = self._proof_cancel
        result_queue = self._proof_result

        def render() -> None:
            try:
                result = (_render_mp4_proof_frame(
                    job, frame, ffmpeg_dir, cancelled, nvenc_ffmpeg_dir=nvenc_ffmpeg_dir,
                ), "")
            except Exception as exc:  # noqa: BLE001
                result = (b"", str(exc))
            result_queue.put(result)

        self._proof_thread = Thread(target=render, name="krok-mp4-proof", daemon=True)
        self._proof_thread.start()
        self._proof_timer.start()

    def _poll_proof_frame(self):
        try:
            data, error = self._proof_result.get_nowait()
        except Empty:
            return
        self._proof_timer.stop()
        if self._shutdown:
            return
        self.proof_button.setEnabled(True)
        if error:
            bind(self.proof_status.setText, "无法生成成片帧：{error}", error=error)
            return
        image = QImage.fromData(data, "PNG")
        if image.isNull():
            bind(self.proof_status.setText, "无法读取成片帧")
            return
        self.proof_image.setPixmap(QPixmap.fromImage(image))
        self.proof_stack.setCurrentIndex(1)
        bind(self.proof_button.setText, "返回实时预览")
        bind(self.proof_status.setText, "当前显示 MP4 编码后画面")

    def _hide_proof_frame(self):
        if self.proof_stack.currentIndex() != 1:
            return
        self.proof_stack.setCurrentIndex(0)
        bind(self.proof_button.setText, "预览 MP4 成片帧")
        self.proof_status.setText("")

    def _audition(self):
        if self._auditioning:
            self._stop_audition()
            return
        self._set_preview_time(self.range_ms[0], seek=True)
        self._playback_start_ms = self.range_ms[0]
        self._preview_clock.start()
        self._auditioning = True
        bind(self.audition.setText, "停止预览")
        self.preview.set_playing(True)
        self._sync_picture_player()
        self._preview_timer.start()

    def _stop_audition(self):
        self._preview_timer.stop()
        if self._auditioning:
            self._picture_player.pause()
            self.preview.set_playing(False)
        self._auditioning = False
        if hasattr(self, "audition"):
            bind(self.audition.setText, "预览片段")

    def _set_preview_time(self, ms, *, seek=False):
        if hasattr(self, "proof_stack"):
            self._hide_proof_frame()
        self._position_ms = ms
        if seek:
            self.preview.seek(ms)
        self.preview.set_time(ms)
        if self._uses_picture_player:
            self._sync_picture_player(seek=seek)
        elif seek:
            # Explicit positioning must bypass the silent video's playback
            # drift tolerance, including one-frame steps while paused.
            self.preview.set_playing(False)
        bind(self.position_label.setText, "当前画面  {time}", time=format_clip_time(ms))
        self.range_bar.set_position(round(ms * frame_rate(self.job.fps) / 1000))

    def _sync_picture_player(self, *, seek=False):
        player = self._picture_player
        if not self._uses_picture_player or not player.has_media():
            return
        media_ms = max(self._position_ms - self._main_start_ms, 0) + self._media_offset_ms
        in_main = self._main_start_ms <= self._position_ms < self._main_end_ms
        can_play = in_main and (player.duration() <= 0 or media_ms < player.duration())
        if seek or (self._auditioning and can_play and not player.is_playing()):
            player.seek(media_ms)
        if self._auditioning and can_play:
            player.play()
        else:
            player.pause()

    def _advance_preview(self):
        if not self._auditioning or self._shutdown:
            return
        ms = self._playback_start_ms + self._preview_clock.elapsed()
        if ms >= self.range_ms[1]:
            self._stop_audition()
            self._set_preview_time(frame_timestamp(self.end_edit.value() - 1, self.job.fps), seek=True)
        else:
            self._set_preview_time(ms)

    def shutdown(self, *_args):
        if self._shutdown:
            return
        self._shutdown = True
        self._proof_cancel.set()
        self._proof_timer.stop()
        self._stop_audition()
        self.preview.set_playing(False)
        self.preview.set_roll_plan(None)
        self.preview.set_video_source(None)
        self._picture_player.shutdown()
        self.preview.canvas.close()
