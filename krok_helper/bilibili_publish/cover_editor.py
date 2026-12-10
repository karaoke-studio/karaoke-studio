"""Step 7 cover dialog: pick a video frame on a timeline and frame it for both cover ratios.

Bilibili shows two crops of a cover: 16:9 on the uploader's space page and 4:3
in home-page recommendations. Like the creator center's own dialog, the user
picks a frame by dragging along a strip of thumbnails (or uploads an image),
then moves and zooms a crop box per ratio; by default the two boxes move
together.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    PrimaryPushButton,
    PushButton,
    Slider,
    SubtitleLabel,
)

from krok_helper.localization import bind_text
from krok_helper.qfluent_compat import ModelessDialog, show_fluent_error
from krok_helper.project_folder import current_project_folder

from .publish import (
    grab_video_frame,
    grab_video_thumbnails,
    preview_frame_rate,
    preview_frame_path,
    start_video_previews,
    video_duration,
    video_frame_rate,
)
from .widgets import CONTEXT, _t, caption, image_to_jpeg, palette, themed

RATIO_WIDE = "16:9"
RATIO_HOME = "4:3"
RATIOS = {RATIO_WIDE: 16 / 9, RATIO_HOME: 4 / 3}
ZOOM_MAX = 3.0
THUMBNAIL_COUNT = 7  # fewer, wider cells: a 16:9 frame loses less of its sides
_ACCENT = "#00AEEC"


def _decode(data: bytes) -> QImage:
    image = QImage()
    if data:
        image.loadFromData(data)
    return image


@dataclass
class CoverLayout:
    """A cover source image plus where each ratio's crop sits on it.

    ``centers`` are fractions of the source size, ``zooms`` enlarge from the
    largest crop of that ratio (1.0) up to :data:`ZOOM_MAX`.
    """

    source: bytes
    centers: dict[str, tuple[float, float]] = field(
        default_factory=lambda: {key: (0.5, 0.5) for key in RATIOS})
    zooms: dict[str, float] = field(default_factory=lambda: {key: 1.0 for key in RATIOS})
    synced: bool = True
    seconds: float | None = None
    # A ratio given its own frame or image while unsynced: key → (source, seconds).
    overrides: dict[str, tuple[bytes, float | None]] = field(default_factory=dict)

    def with_source(self, source: bytes, seconds: float | None, key: str | None = None) -> "CoverLayout":
        """A new frame or image, keeping how the boxes are framed (as the creator center does).

        With ``key`` only that ratio takes it; otherwise both do.
        """

        if key is None:
            return replace(self, source=source, seconds=seconds, overrides={},
                           centers=dict(self.centers), zooms=dict(self.zooms))
        overrides = dict(self.overrides)
        overrides[key] = (source, seconds)
        return replace(self, overrides=overrides, centers=dict(self.centers), zooms=dict(self.zooms))

    def source_for(self, key: str) -> bytes:
        return self.overrides[key][0] if key in self.overrides else self.source

    def seconds_for(self, key: str) -> float | None:
        return self.overrides[key][1] if key in self.overrides else self.seconds

    def share(self, key: str) -> None:
        """Make ``key``'s frame the one both ratios use."""

        self.source, self.seconds = self.source_for(key), self.seconds_for(key)
        self.overrides = {}

    def rect(self, key: str, width: int, height: int) -> QRectF:
        """The crop of ratio ``key`` in source pixels, kept inside the image."""

        if width <= 0 or height <= 0:
            return QRectF()
        aspect = RATIOS[key]
        crop_w, crop_h = (height * aspect, height) if width / height > aspect else (width, width / aspect)
        zoom = min(ZOOM_MAX, max(1.0, self.zooms.get(key, 1.0)))
        crop_w, crop_h = crop_w / zoom, crop_h / zoom
        cx, cy = self.centers.get(key, (0.5, 0.5))
        left = min(max(cx * width - crop_w / 2, 0.0), width - crop_w)
        top = min(max(cy * height - crop_h / 2, 0.0), height - crop_h)
        return QRectF(left, top, crop_w, crop_h)

    def move(self, key: str, dx: float, dy: float, width: int, height: int) -> None:
        """Shift the ``key`` box by source pixels; with sync on, the other box follows the same shift."""

        for target in (RATIOS if self.synced else (key,)):
            rect = self.rect(target, width, height)
            center = rect.center() + QPointF(dx, dy)
            self.centers[target] = (center.x() / width, center.y() / height)
            # Store the clamped position so a box pinned at the edge moves back at once.
            clamped = self.rect(target, width, height).center()
            self.centers[target] = (clamped.x() / width, clamped.y() / height)

    def set_zoom(self, key: str, zoom: float) -> None:
        for target in (RATIOS if self.synced else (key,)):
            self.zooms[target] = min(ZOOM_MAX, max(1.0, zoom))

    def crops(self) -> dict[str, bytes]:
        """JPEG crops of both ratios, or empty when there is no usable source."""

        images = {key: _decode(self.source_for(key)) for key in RATIOS}
        if any(image.isNull() for image in images.values()):
            return {key: b"" for key in RATIOS}
        result = {}
        for key, image in images.items():
            rect = self.rect(key, image.width(), image.height())
            box = QRect(round(rect.left()), round(rect.top()), round(rect.width()), round(rect.height()))
            result[key] = image_to_jpeg(image.copy(box))
        return result


class CropCanvas(QWidget):
    """The whole source image with one ratio's crop box on top; drag the box to move it."""

    dragged = Signal(float, float)
    activated = Signal()

    def __init__(self, parent: QWidget | None = None, *, size: QSize = QSize(400, 225)) -> None:
        super().__init__(parent)
        self.setFixedSize(size)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self._image = QImage()
        self._pixmap = QPixmap()
        self._crop = QRectF()
        self._active = False
        self._placeholder = ""
        self._last: QPointF | None = None

    def set_image(self, image: QImage) -> None:
        self._image = image
        self._pixmap = QPixmap()  # scaled when painted, for the screen it is on
        self.update()

    def _scaled(self) -> QPixmap:
        """The image reduced once, straight to the canvas's device pixels: scaling to its logical
        size would leave Qt to stretch it again on a scaled (say 125%) screen, which blurs it."""

        if self._image.isNull():
            return QPixmap()
        ratio = self.devicePixelRatioF()
        if self._pixmap.isNull() or self._pixmap.devicePixelRatio() != ratio:
            target = QSize(max(1, round(self.width() * ratio)), max(1, round(self.height() * ratio)))
            self._pixmap = QPixmap.fromImage(self._image.scaled(
                target, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self._pixmap.setDevicePixelRatio(ratio)
        return self._pixmap

    def set_crop(self, rect: QRectF) -> None:
        self._crop = QRectF(rect)
        self.update()

    def set_active(self, active: bool) -> None:
        self._active = active
        self.update()

    def image_size(self) -> QSize:
        return self._image.size()

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text
        self.update()

    def _image_area(self) -> QRectF:
        pixmap = self._scaled()
        if pixmap.isNull():
            return QRectF()
        ratio = pixmap.devicePixelRatio() or 1.0
        # Centred on whole device pixels, so the pixmap is copied 1:1 rather than resampled.
        left = round((self.width() * ratio - pixmap.width()) / 2) / ratio
        top = round((self.height() * ratio - pixmap.height()) / 2) / ratio
        return QRectF(left, top, pixmap.width() / ratio, pixmap.height() / ratio)

    def _scale(self) -> float:
        area = self._image_area()
        return area.width() / self._image.width() if not self._image.isNull() and self._image.width() else 0.0

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._last = event.position()
            self.activated.emit()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        scale = self._scale()
        if self._last is not None and scale > 0:
            delta = event.position() - self._last
            self._last = event.position()
            self.dragged.emit(delta.x() / scale, delta.y() / scale)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._last = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QPainterPath()
        frame.addRoundedRect(QRectF(self.rect()), 6, 6)
        painter.setClipPath(frame)
        painter.fillRect(self.rect(), QColor("#1c1c1e"))
        area = self._image_area()
        if area.isNull():
            painter.setPen(QColor("#9a9a9f"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self._placeholder)
            return
        painter.drawPixmap(area.topLeft(), self._scaled())
        scale = self._scale()
        crop = QRectF(area.left() + self._crop.left() * scale, area.top() + self._crop.top() * scale,
                      self._crop.width() * scale, self._crop.height() * scale)
        outside = QPainterPath()
        outside.addRect(area)
        inner = QPainterPath()
        inner.addRect(crop)
        painter.fillPath(outside.subtracted(inner), QColor(0, 0, 0, 140))
        pen = QPen(QColor(_ACCENT if self._active else "#FFFFFF"), 3 if self._active else 2)
        if not self._active:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(crop.adjusted(1, 1, -1, -1))


class FrameStrip(QWidget):
    """Thumbnails across a video; press or drag to pick the moment used as the cover."""

    scrubbed = Signal(float)
    chosen = Signal(float)

    BUBBLE = 28  # room above the thumbnails for the time bubble and its pointer
    THUMB_HEIGHT = 120
    WHEEL_SETTLE_MS = 350  # a pause in wheel turning that counts as choosing the frame

    def __init__(self, parent: QWidget | None = None, *, thumb_height: int = THUMB_HEIGHT) -> None:
        super().__init__(parent)
        self.thumb_height = thumb_height
        self.setMinimumWidth(420)
        self.setFixedHeight(thumb_height + self.BUBBLE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._duration = 0.0
        self._frame_rate = 30.0
        self._position: float | None = None
        self._thumbnails: list[QPixmap] = []
        self._cells: tuple[tuple, list[QPixmap]] = ((), [])  # thumbnails scaled to their cells
        self._dragging = False
        self._wheel_settle = QTimer(self)
        self._wheel_settle.setSingleShot(True)
        self._wheel_settle.setInterval(self.WHEEL_SETTLE_MS)
        self._wheel_settle.timeout.connect(lambda: self.chosen.emit(self._position or 0.0))

    def set_duration(self, seconds: float) -> None:
        self._duration = max(0.0, seconds)
        self.update()

    def duration(self) -> float:
        return self._duration

    def set_frame_rate(self, rate: float) -> None:
        if rate > 0:
            self._frame_rate = rate

    def thumbnail_pixels(self) -> int:
        """Pixel height to grab thumbnails at, so they are drawn without scaling."""

        return max(1, math.ceil(self.thumb_height * self.devicePixelRatioF()))

    def set_thumbnails(self, images: list[bytes]) -> None:
        self._thumbnails = [QPixmap.fromImage(_decode(data)) for data in images]
        self._cells = ((), [])
        self.update()

    def _cell_pixmaps(self, width: float, height: float) -> list[QPixmap]:
        """The thumbnails cropped to the cells' shape and scaled smoothly to their device pixels."""

        ratio = self.devicePixelRatioF()
        key = (len(self._thumbnails), round(width, 2), round(height, 2), ratio)
        if self._cells[0] != key:
            target = QSize(max(1, round(width * ratio)), max(1, round(height * ratio)))
            cells = []
            for pixmap in self._thumbnails[:THUMBNAIL_COUNT]:
                if pixmap.isNull():
                    cells.append(pixmap)
                    continue
                scaled = pixmap if pixmap.height() == target.height() and pixmap.width() >= target.width() \
                    else pixmap.scaled(target, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                       Qt.TransformationMode.SmoothTransformation)
                cell = scaled.copy((scaled.width() - target.width()) // 2, (scaled.height() - target.height()) // 2,
                                   target.width(), target.height())
                cell.setDevicePixelRatio(ratio)
                cells.append(cell)
            self._cells = (key, cells)
        return self._cells[1]

    def set_position(self, seconds: float | None) -> None:
        self._position = seconds
        self.update()

    def position(self) -> float | None:
        return self._position

    def _strip(self) -> QRectF:
        return QRectF(0, self.BUBBLE, self.width(), self.height() - self.BUBBLE)

    def _cell_width(self) -> float:
        return self._strip().width() / THUMBNAIL_COUNT

    def _seconds_at(self, x: float) -> float:
        cell = self._cell_width()
        usable = max(1.0, self.width() - cell)
        return max(0.0, min(1.0, (x - cell / 2) / usable)) * self._duration

    def _x_of(self, seconds: float) -> float:
        cell = self._cell_width()
        fraction = seconds / self._duration if self._duration else 0.0
        return cell / 2 + fraction * (self.width() - cell)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._duration > 0:
            self._dragging = True
            self._scrub(event.position().x())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._scrub(event.position().x())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._dragging = False
            self._scrub(event.position().x())
            self.chosen.emit(self._position or 0.0)
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._duration <= 0:
            return super().wheelEvent(event)
        delta = event.angleDelta()
        notches = (delta.y() or delta.x()) / 120
        if not notches:
            return event.accept()
        # A notch moves 1% of the video; with Shift a single frame, to settle on an exact one.
        fine = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        step = 1 / self._frame_rate if fine else max(0.5, self._duration / 100)
        start = self._position if self._position is not None else 0.0
        self._move_to(start - notches * step)  # wheel down / towards you: later in the video
        self._wheel_settle.start()
        event.accept()

    def _scrub(self, x: float) -> None:
        self._wheel_settle.stop()
        self._move_to(self._seconds_at(x))

    def _move_to(self, seconds: float) -> None:
        seconds = max(0.0, min(self._duration, seconds))
        if seconds == self._position:
            return
        self._position = seconds
        self.update()
        self.scrubbed.emit(seconds)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        strip = self._strip()
        clip = QPainterPath()
        clip.addRoundedRect(strip, 6, 6)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(strip, QColor("#2a2a2e"))
        cell = self._cell_width()
        for index, pixmap in enumerate(self._cell_pixmaps(cell, strip.height())):
            if not pixmap.isNull():
                painter.drawPixmap(QPointF(strip.left() + index * cell, strip.top()), pixmap)
        painter.restore()
        if self._position is None or self._duration <= 0:
            return
        x = self._x_of(self._position)
        box = QRectF(x - cell / 2, strip.top() - 2, cell, strip.height() + 4)
        frame = box.adjusted(1.5, 1.5, -1.5, -1.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 70), 5))  # a soft edge that keeps white visible on light frames
        painter.drawRoundedRect(frame, 5, 5)
        painter.setPen(QPen(QColor("#FFFFFF"), 3))
        painter.drawRoundedRect(frame, 5, 5)
        # Notches on the box's top and bottom edges point at the exact moment.
        notch_w, notch_h = 16.0, 9.0
        top, bottom = frame.top(), frame.bottom()
        notches = [
            QPolygonF([QPointF(x - notch_w / 2, top), QPointF(x + notch_w / 2, top), QPointF(x, top + notch_h)]),
            QPolygonF([QPointF(x - notch_w / 2, bottom), QPointF(x + notch_w / 2, bottom),
                       QPointF(x, bottom - notch_h)]),
        ]
        painter.setPen(QPen(QColor(0, 0, 0, 80), 1))
        painter.setBrush(QColor("#FFFFFF"))
        for notch in notches:
            painter.drawPolygon(notch)
        # The time in a bubble whose tail points down at the same spot.
        label = format_seconds(self._position, precise=True)
        metrics = painter.fontMetrics()
        bubble = QRectF(0, 0, metrics.horizontalAdvance(label) + 16, self.BUBBLE - 9)
        bubble.moveCenter(QPointF(min(max(x, bubble.width() / 2), self.width() - bubble.width() / 2),
                                  bubble.height() / 2))
        tail_x = min(max(x, bubble.left() + 8), bubble.right() - 8)
        shape = QPainterPath()
        shape.addRoundedRect(bubble, 5, 5)
        tail = QPainterPath()
        tail.addPolygon(QPolygonF([QPointF(tail_x - 6, bubble.bottom() - 1), QPointF(tail_x + 6, bubble.bottom() - 1),
                                   QPointF(tail_x, bubble.bottom() + 6)]))
        shape = shape.united(tail)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(20, 20, 24, 220))
        painter.drawPath(shape)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(bubble, Qt.AlignmentFlag.AlignCenter, label)

class ScrubPreview(QObject):
    """The exact video frame under the timeline handle while it moves.

    Qt's decoder seeks to a precise frame in well under half a second, but every new
    seek cancels the one in flight; so a seek is sent only once the previous frame has
    arrived, always for the latest position. Dragging thus shows a steady run of frames.
    """

    frameReady = Signal(QImage, float)  # the frame, and the position it was asked for
    STALL_MS = 1500  # a seek that never delivers a frame (past the end, say) stops blocking

    def __init__(self, video: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        from PyQt6.QtMultimedia import QMediaPlayer, QVideoSink

        self._loaded = QMediaPlayer.MediaStatus.LoadedMedia
        self._player = QMediaPlayer(self)  # no audio output: silent
        self._sink = QVideoSink(self)
        self._player.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._frame_arrived)
        self._player.mediaStatusChanged.connect(self._status_changed)
        self._ready = False
        self._busy = False
        self._pending: int | None = None
        self._target = 0
        self._stall = QTimer(self)
        self._stall.setSingleShot(True)
        self._stall.setInterval(self.STALL_MS)
        self._stall.timeout.connect(self._next)
        self._player.setSource(QUrl.fromLocalFile(str(video)))

    def seek(self, seconds: float) -> None:
        self._pending = max(0, int(seconds * 1000))
        if self._ready and not self._busy:
            self._next()

    def close(self) -> None:
        self._stall.stop()
        self._pending = None
        self._player.stop()
        self._player.setSource(QUrl())

    def _status_changed(self, status) -> None:
        if status in (self._loaded, type(status).BufferedMedia) and not self._ready:
            self._ready = True
            self._player.pause()
            self._next()

    def _next(self) -> None:
        self._busy = False
        if self._pending is None:
            return
        position, self._pending = self._pending, None
        self._target = position
        self._busy = True
        self._stall.start()
        self._player.setPosition(position)

    def _frame_arrived(self, frame) -> None:
        if not self._busy or not frame.isValid():
            return  # the first frame after opening, or one nobody asked for
        self._stall.stop()
        image, target = frame.toImage(), self._target
        self._next()  # start the next seek before handing this frame on
        if not image.isNull():
            self.frameReady.emit(image, target / 1000)


def format_seconds(seconds: float, *, precise: bool = False) -> str:
    """``mm:ss`` (``h:mm:ss`` past an hour); ``precise`` adds hundredths, so single frames show."""

    hundredths = round(max(0.0, seconds) * 100)
    total, fraction = divmod(hundredths, 100)
    hours, rest = divmod(total, 3600)
    text = f"{hours}:{rest // 60:02}:{rest % 60:02}" if hours else f"{rest // 60:02}:{rest % 60:02}"
    return f"{text}.{fraction:02}" if precise else text


class CoverEditorDialog(ModelessDialog):
    """Choose a frame or image and frame it for 4:3 and 16:9; ``layout`` holds the result."""

    def __init__(self, parent: QWidget, *, layout: CoverLayout | None, video: Path | None,
                 ffmpeg_dir: Path | None, run: Callable[..., Any]) -> None:
        super().__init__(parent.window())
        self.setWindowTitle(_t("设置封面"))
        self._run = run
        self._video = video
        self._ffmpeg_dir = ffmpeg_dir
        self._alive = True
        self._frame_request = 0
        self.layout_state = layout or CoverLayout(source=b"")
        self._images = {key: _decode(self.layout_state.source_for(key)) for key in RATIOS}
        self._active = RATIO_HOME
        self.changed = False

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        root.addWidget(SubtitleLabel(self.windowTitle(), self))
        root.addWidget(caption("两个比例的封面都会展示给观众，请确认 4:3、16:9 比例下的封面效果。", self))

        tools = QHBoxLayout()
        tools.setSpacing(10)
        zoom_label = CaptionLabel(_t("缩放"), self)
        themed(zoom_label, lambda: f"color: {palette().text_secondary}; background: transparent;")
        tools.addWidget(zoom_label)
        self.zoom_slider = Slider(Qt.Orientation.Horizontal, self)
        self.zoom_slider.setRange(100, int(ZOOM_MAX * 100))
        self.zoom_slider.setFixedWidth(180)
        self.zoom_slider.valueChanged.connect(self._zoom_changed)
        tools.addWidget(self.zoom_slider)
        tools.addSpacing(16)
        self.sync_check = CheckBox(_t("双比例同步改动"), self)
        self.sync_check.setChecked(self.layout_state.synced)
        self.sync_check.toggled.connect(self._sync_toggled)
        tools.addWidget(self.sync_check)
        tools.addStretch(1)
        root.addLayout(tools)

        # As large as the screen allows: the picture and the thumbnails stay sharp only when
        # they are not reduced too far from the video's own size.
        canvas_size, thumb_height = self._sizes_for(parent)
        canvases = QHBoxLayout()
        canvases.setSpacing(16)
        self.canvases: dict[str, CropCanvas] = {}
        for key, source in ((RATIO_HOME, "首页推荐封面（4:3）"), (RATIO_WIDE, "个人空间封面（16:9）")):
            column = QVBoxLayout()
            column.setSpacing(6)
            label = CaptionLabel(_t(source), self)
            themed(label, lambda: f"color: {palette().text_secondary}; background: transparent;")
            column.addWidget(label)
            canvas = CropCanvas(self, size=canvas_size)
            canvas.set_placeholder(_t("上传图片，或在下方视频画面中选取"))
            canvas.dragged.connect(lambda dx, dy, key=key: self._drag(key, dx, dy))
            canvas.activated.connect(lambda key=key: self._activate(key))
            self.canvases[key] = canvas
            column.addWidget(canvas)
            canvases.addLayout(column)
        root.addLayout(canvases)

        bottom = QHBoxLayout()
        bottom.setSpacing(14)
        # The button and its hint sit centred on the thumbnails, level with them.
        self.upload_box = QWidget(self)
        upload_column = QVBoxLayout(self.upload_box)
        upload_column.setContentsMargins(0, FrameStrip.BUBBLE, 0, 0)
        upload_column.setSpacing(6)
        self.upload_button = PushButton(FIF.PHOTO, _t("上传封面"), self.upload_box)
        self.upload_button.clicked.connect(self._choose_image)
        upload_hint = caption("建议至少 1280×720", self.upload_box)
        upload_hint.setWordWrap(False)
        upload_hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        upload_column.addStretch(1)
        upload_column.addWidget(self.upload_button)
        upload_column.addWidget(upload_hint)
        upload_column.addStretch(1)
        self.upload_box.setFixedHeight(thumb_height + FrameStrip.BUBBLE)
        bottom.addWidget(self.upload_box, 0, Qt.AlignmentFlag.AlignTop)
        self.strip = FrameStrip(self, thumb_height=thumb_height)
        self.strip.chosen.connect(self._grab_frame)
        self.strip.scrubbed.connect(self._scrub)
        self._preview: ScrubPreview | None = None
        self._previewing = False  # showing scrub frames until the chosen frame lands
        self._scrub_at = 0.0
        self._scrub_serial = 0  # bumped by every move, so a grab for a spot already left is dropped
        # Small frames over the whole video, decoded once in the background, show at once while scrubbing;
        # the exact frame follows when the handle rests.
        self._frame_dir: Path | None = None  # ffmpeg writes the frames here, numbered from 0
        self._frame_process: subprocess.Popen | None = None
        self._frame_rate = 0.0
        self._decoded: OrderedDict[int, QImage] = OrderedDict()
        self._rest = QTimer(self)
        self._rest.setSingleShot(True)
        self._rest.setInterval(160)
        self._rest.timeout.connect(lambda: self._exact(self._scrub_at))
        self.strip.set_position(self.layout_state.seconds)
        strip_column = QVBoxLayout()
        strip_column.setSpacing(6)
        strip_column.addWidget(self.strip)
        self.scrub_hint = caption("拖动或滚动鼠标滚轮选取画面；按住 Shift 滚动可逐帧微调。", self)
        strip_column.addWidget(self.scrub_hint)
        bottom.addLayout(strip_column, 1)
        self.strip_hint = caption("添加本地视频后，可以在这里拖动选取视频画面。", self)
        bottom.addWidget(self.strip_hint, 1)
        root.addLayout(bottom)
        self.status_label = caption("", self)
        root.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_button = PrimaryPushButton(_t("完成"), self)
        self.ok_button.clicked.connect(self._accept)
        cancel = PushButton(_t("取消"), self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(cancel)
        root.addLayout(buttons)

        self.strip.setVisible(video is not None)
        self.strip_hint.setVisible(video is None)
        self.scrub_hint.setVisible(video is not None)
        self.finished.connect(self._closed)
        self._render(image=True)
        if video is not None:
            self._load_timeline()

    @staticmethod
    def _sizes_for(parent: QWidget) -> tuple[QSize, int]:
        """Crop canvas size and thumbnail height that fit the screen ``parent`` is on."""

        screen = parent.window().screen() or QApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1040)
        thumb_height = FrameStrip.THUMB_HEIGHT if area.height() >= 760 else 84
        # Everything but the canvases (margins, title, tools, labels, timeline, hint, buttons: about
        # 300 px) plus the window's title bar and some room around the dialog.
        spare_height = area.height() - 390 - thumb_height
        width = min(640, (area.width() * 0.9 - 64) / 2, spare_height * 16 / 9)
        width = int(max(400, width))
        return QSize(width, round(width * 9 / 16)), thumb_height

    # -- state ---------------------------------------------------------------

    def _closed(self, _code: int = 0) -> None:
        self._alive = False
        self._stop_previews()
        self._rest.stop()
        if self._preview is not None:
            self._preview.close()

    def _scrub(self, seconds: float) -> None:
        """Show the frame under the moving handle at once; the full-quality grab follows on release."""

        if self._video is None:
            return
        self._scrub_serial += 1
        # Moves finer than the decoded frames' spacing (frame by frame) go straight to the exact frame;
        # a nearby decoded one would flash a different moment first.
        fine = bool(self._frame_rate) and abs(seconds - self._scrub_at) < 1 / self._frame_rate
        self._scrub_at = seconds
        self._previewing = True
        image = None if fine else self._cached_frame(seconds)
        if image is None:
            self._exact(seconds)  # not decoded yet, or a fine step: ask the player straight away
            return
        self._show_frame(image)
        self._rest.start()

    def _exact(self, seconds: float) -> None:
        if self._video is None or not self._alive:
            return
        if self._preview is None:
            self._preview = ScrubPreview(self._video, self)
            self._preview.frameReady.connect(self._show_preview)
        self._preview.seek(seconds)

    def _show_preview(self, image: QImage, seconds: float) -> None:
        if not self._alive or not self._previewing:
            return  # the chosen frame has landed; a late preview must not replace it
        if seconds != self._scrub_at and self._cached_frame(self._scrub_at) is not None:
            return  # the handle moved on and a decoded frame already shows where it is
        self._show_frame(image)

    def _cached_frame(self, seconds: float) -> QImage | None:
        if not self._frame_rate or self._frame_dir is None:
            return None
        index = round(seconds * self._frame_rate)
        for candidate in (index, index - 1, index + 1):
            image = self._decoded.pop(candidate, None)
            if image is None:
                image = self._read_frame(candidate)
            if image is None:
                continue
            self._decoded[candidate] = image
            while len(self._decoded) > 24:
                self._decoded.popitem(last=False)
            return image
        return None

    def _read_frame(self, index: int) -> QImage | None:
        """Frame ``index`` once ffmpeg has finished writing it: the next one exists, or ffmpeg is done."""

        if index < 0 or self._frame_dir is None:
            return None
        path = preview_frame_path(self._frame_dir, index)
        if not path.exists():
            return None
        finished = self._frame_process is None or self._frame_process.poll() is not None
        if not finished and not preview_frame_path(self._frame_dir, index + 1).exists():
            return None  # possibly still being written
        image = QImage(str(path))
        return None if image.isNull() else image

    def _stream_previews(self, duration: float) -> None:
        if self._video is None or self._frame_dir is not None:
            return
        canvas = next(iter(self.canvases.values()))
        height = min(720, math.ceil(canvas.height() * canvas.devicePixelRatioF()))  # no upscaling while scrubbing
        self._frame_dir = Path(tempfile.mkdtemp(prefix="krok-cover-frames-"))
        try:
            self._frame_process = start_video_previews(self._video, duration, self._frame_dir, self._ffmpeg_dir,
                                                       height=height)
        except OSError:
            self._frame_process = None
        if self._frame_process is not None:
            self._frame_rate = preview_frame_rate(duration)

    def _stop_previews(self) -> None:
        process, self._frame_process = self._frame_process, None
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        folder, self._frame_dir = self._frame_dir, None
        self._decoded.clear()
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)

    def _targets(self) -> tuple[str, ...]:
        """The ratios a new frame or image goes to: both, or only the selected one while unsynced."""

        return tuple(RATIOS) if self.layout_state.synced else (self._active,)

    def _show_frame(self, image: QImage) -> None:
        for key in self._targets():
            canvas = self.canvases[key]
            canvas.set_image(image)
            canvas.set_crop(self.layout_state.rect(key, image.width(), image.height()))

    def _render(self, *, image: bool = False) -> None:
        for key, canvas in self.canvases.items():
            if image:
                canvas.set_image(self._images[key])
            # The size of what the canvas shows, which is a small scrub frame while scrubbing.
            shown = canvas.image_size()
            canvas.set_crop(self.layout_state.rect(key, shown.width(), shown.height()))
            canvas.set_active(key == self._active or self.layout_state.synced)
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(round(self.layout_state.zooms.get(self._active, 1.0) * 100))
        self.zoom_slider.blockSignals(False)
        self.zoom_slider.setEnabled(not self._images[self._active].isNull())
        self.ok_button.setEnabled(not any(image.isNull() for image in self._images.values()))

    def _activate(self, key: str) -> None:
        self._active = key
        if not self.layout_state.synced and not self._previewing:
            self.strip.set_position(self.layout_state.seconds_for(key))  # where this ratio's frame came from
        self._render()

    def _drag(self, key: str, dx: float, dy: float) -> None:
        image = self._images[key]
        if image.isNull():
            return
        # ``dx``/``dy`` are pixels of the image on screen, which is a small scrub frame while scrubbing.
        shown = self.canvases[key].image_size()
        width, height = (shown.width(), shown.height()) if not shown.isEmpty() else (image.width(), image.height())
        self.layout_state.move(key, dx, dy, width, height)
        self.changed = True
        self._render()

    def _zoom_changed(self, value: int) -> None:
        self.layout_state.set_zoom(self._active, value / 100)
        self.changed = True
        self._render()

    def _sync_toggled(self, checked: bool) -> None:
        self.layout_state.synced = checked
        if checked:
            # Line the other box up with the one being edited, on the same frame.
            other = RATIO_WIDE if self._active == RATIO_HOME else RATIO_HOME
            self.layout_state.centers[other] = self.layout_state.centers[self._active]
            self.layout_state.zooms[other] = self.layout_state.zooms[self._active]
            if self.layout_state.overrides:
                self.layout_state.share(self._active)
                self._images = {key: self._images[self._active] for key in RATIOS}
            self.changed = True
        self._render(image=checked)

    def set_source(self, source: bytes, seconds: float | None, targets: tuple[str, ...] | None = None) -> None:
        """Use ``source`` for ``targets`` (by default both ratios, or the selected one while unsynced)."""

        image = _decode(source)
        if image.isNull():
            show_fluent_error(self, _t("无法读取这张图片。"))
            return
        targets = self._targets() if targets is None else targets
        if set(targets) >= set(RATIOS):
            self.layout_state = self.layout_state.with_source(source, seconds)
        else:
            for key in targets:
                self.layout_state = self.layout_state.with_source(source, seconds, key)
        for key in targets:
            self._images[key] = image
        self.strip.set_position(seconds)
        self.changed = True
        self._render(image=True)

    # -- sources -------------------------------------------------------------

    def _choose_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, _t("选择封面"), current_project_folder().dialog_start_dir(), f"{_t('图片')} (*.jpg *.jpeg *.png *.webp *.bmp)"
        )
        if not path:
            return
        image = QImage(path)
        if image.isNull():
            show_fluent_error(self, _t("无法读取这张图片。"))
            return
        self.set_source(image_to_jpeg(image), None)

    def _load_timeline(self) -> None:
        video, ffmpeg_dir = self._video, self._ffmpeg_dir
        self.status_label.setText(_t("正在读取视频画面…"))
        thumb_pixels = self.strip.thumbnail_pixels()

        def runner(_log):
            duration = video_duration(video, ffmpeg_dir)
            if not duration:
                return duration, 0.0, []
            thumbnails = grab_video_thumbnails(video, duration, THUMBNAIL_COUNT, ffmpeg_dir, height=thumb_pixels)
            return duration, video_frame_rate(video, ffmpeg_dir), thumbnails

        def done(result) -> None:
            if not self._alive:
                return
            duration, rate, thumbnails = result
            self.strip.set_frame_rate(rate)
            self.status_label.setText("")
            self.strip.set_duration(duration)
            self.strip.set_thumbnails(thumbnails)
            if duration:
                self._stream_previews(duration)
            if all(image.isNull() for image in self._images.values()) and duration:
                self._grab_frame(duration * 0.1)

        def failed(message: str) -> None:
            if self._alive:
                self.status_label.setText(message)

        self._run(runner, done, failed)

    def _grab_frame(self, seconds: float) -> None:
        if self._video is None:
            return
        self._frame_request += 1
        request, serial = self._frame_request, self._scrub_serial
        targets = self._targets()  # the ratio selected now, even if another is clicked before it lands
        video, ffmpeg_dir = self._video, self._ffmpeg_dir
        self.strip.set_position(seconds)
        self.status_label.setText(_t("正在截取画面…"))

        def done(frame: bytes) -> None:
            if not self._alive or request != self._frame_request:
                return
            if serial != self._scrub_serial:
                return  # the handle moved on since; landing here would pull it back
            self.status_label.setText("")
            self._previewing = False
            self.set_source(frame, seconds, targets)

        def failed(message: str) -> None:
            if self._alive and request == self._frame_request:
                self.status_label.setText(message)

        self._run(lambda _log: grab_video_frame(video, seconds, ffmpeg_dir), done, failed)

    def _accept(self) -> None:
        if any(image.isNull() for image in self._images.values()):
            return
        self.accept()
