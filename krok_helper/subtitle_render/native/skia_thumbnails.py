"""Short Skia Raster frame loops for property-panel thumbnails.

Thumbnails go through the same scene compiler and raster core as preview and
export, so what a hover preview shows is what the video will draw. A clip is a
neutral one-line project (``thumbnail_style``) rendered at a handful of
timestamps; the caller decides which timestamps tell the effect's story.

``SkiaThumbnailRenderer`` is confined to one worker thread. Workers only read
font decisions the GUI thread prepared (``iter_prepare_skia_fallbacks``).
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
import os
from typing import Any
import uuid

from PyQt6.QtCore import QRect
from PyQt6.QtGui import QImage

from krok_helper.messages import SourceMessage
from .sidecar import NativeRendererError, SharedFrameRingReader
from .skia_backend import SkiaRendererProcess, SkiaSelection

THUMBNAIL_FPS = 60
_CHUNK_FRAMES = 32


@dataclass(frozen=True)
class ThumbnailClip:
    """One thumbnail loop: a project, its canvas and the timestamps to draw."""

    track: Any
    style: Any
    logical_size: tuple[int, int]
    dpr: float
    times_ms: tuple[int, ...]
    duration_ms: int
    measure_rows: bool = False

    @property
    def pixel_size(self) -> tuple[int, int]:
        return (max(round(self.logical_size[0] * self.dpr), 1), max(round(self.logical_size[1] * self.dpr), 1))


@dataclass(frozen=True)
class ThumbnailLoop:
    """Rendered frames, cropped to the area any frame draws into."""

    times: tuple[int, ...]
    images: tuple[QImage, ...]
    origin: tuple[int, int]
    pixel_size: tuple[int, int]
    rows: tuple[ThumbnailRow, ...] = ()

    @property
    def nbytes(self) -> int:
        return sum(image.sizeInBytes() for image in self.images)

    def frame_at(self, t_ms: float) -> QImage:
        """The frame at or just before ``t_ms`` (the first frame before the loop)."""
        return self.images[max(bisect_right(self.times, t_ms) - 1, 0)]


def crop_loop(frames: dict[int, QImage], pixel_size: tuple[int, int]) -> ThumbnailLoop:
    """Crop every frame to the union of drawn pixels and premultiply for painting."""
    import numpy as np

    times = tuple(sorted(frames))
    covered = None
    for t in times:
        image = frames[t].convertToFormat(QImage.Format.Format_RGBA8888)
        rows = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
        alpha = rows.reshape(image.height(), image.bytesPerLine())[:, 3:image.width() * 4:4] > 0
        covered = alpha if covered is None else covered | alpha
    ys = np.flatnonzero(covered.any(axis=1)) if covered is not None else ()
    xs = np.flatnonzero(covered.any(axis=0)) if covered is not None else ()
    if len(ys) == 0:
        rect = QRect(0, 0, 1, 1)
    else:
        rect = QRect(int(xs[0]), int(ys[0]), int(xs[-1] - xs[0] + 1), int(ys[-1] - ys[0] + 1))
    images = tuple(frames[t].copy(rect).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied) for t in times)
    return ThumbnailLoop(times=times, images=images, origin=(rect.x(), rect.y()), pixel_size=pixel_size)


def thumbnail_style(style, **overrides):
    """Center one horizontal line on an untransformed canvas.

    Every look-related field (fonts, colors, strokes, effects, animations) is
    kept. Neutralize placement, page layouts, section overrides and signal
    indicators so the sample shows the requested effect.
    """
    neutral = dict(
        vertical=False,
        right_to_left=False,
        dual_line_layout=False,
        line_y_position="center",
        line_y_margin_px=0,
        line_horizontal_layout="center",
        line_alignments=["center"],
        line_offsets_x=[],
        line_offsets_y=[],
        horizontal_margin_px=0,
        smart_horizontal="none",
        layouts=[],
        # The sample line is both section head and tail. Keep the clip's own animations.
        section_edge_anim_enabled=False,
        title_overlays=[],
        viewport_align="center",
        viewport_offset_x=0,
        viewport_offset_y=0,
        viewport_scale_pct=100,
        viewport_rotation_deg=0,
        lower_ruby_enabled=False,
        lit_enabled=False,
        volume_enabled=False,
    )
    neutral.update(overrides)
    return replace(style, **neutral)


def thumbnail_logical_size(style, pixel_size: tuple[int, int], *, font_px: float) -> tuple[tuple[int, int], float]:
    """Project canvas and DPR that draw the style's main font at ``font_px``.

    Scaling the whole canvas keeps every stroke, glow and offset in proportion
    to the font instead of re-deriving thumbnail-sized parameters.
    """
    width, height = pixel_size
    scale = max(float(getattr(style, "font_size_px", 0) or 0), 1.0) / max(font_px, 1.0)
    logical = (max(round(width * scale), 1), max(round(height * scale), 1))
    return logical, width / logical[0]


@dataclass(frozen=True)
class ThumbnailRow:
    slot: int
    rect: tuple[float, float, float, float]
    shift: float
    extra: float


def thumbnail_rows(prepared, width, height):
    """Capture aligned row boxes in output pixels, before cropping the preview."""
    from ..engine.layout.line.alignment import lane_slot
    from ..engine.layout.line.skia_placement import horizontal_frame
    from ..engine.layout.line.skia_vertical import vertical_line_box

    geometry = prepared.geometry
    for item in prepared.plan.lines:
        i = item.track_index
        style = item.layout_style
        measured = prepared.measured.lines[i]
        slot = lane_slot(style, item.lane, item.page_line_count)
        if style.vertical:
            extra = geometry.vertical_reading_allowances[i]
            count = len(geometry.locals[i].cells)
            x, y, step, _ = vertical_line_box(item, measured, count, width, height, extra)
            size = style.font_size_px
            yield ThumbnailRow(slot, (x - size / 2, y, size, count * step), 0, extra)
        else:
            left, right = geometry.horizontal_extent(item, width, height)
            up, down, extra = horizontal_frame(style, measured.baseline_metrics, measured.row_frame)
            y = geometry.position(item, width, height).baseline_y - up
            shift = geometry.smart.shift(item, width)
            if item.center_override:
                # Single-line smart centering is part of the base anchor.
                margin = style.horizontal_margin_px
                delta = (width - (right - left)) / 2 - margin
                shift = {"left": delta, "center": 0, "right": -delta}[style.line_alignments[slot]]
            yield ThumbnailRow(slot, (left, y, right - left, up + down), shift, extra)


class SkiaThumbnailRenderer:
    """A raster Skia sidecar owned by one worker thread."""

    def __init__(self, executable=None) -> None:
        self._executable = executable
        self._process: SkiaRendererProcess | None = None
        self._generation = 0

    def _ensure(self) -> SkiaRendererProcess:
        if self._process is None or not self._process.is_running:
            self.close()
            process = SkiaRendererProcess(self._executable, selection=SkiaSelection("raster", "none", False),
                                          response_timeout_s=10.0)
            process.start()
            self._process = process
        return self._process

    def render(self, clip: ThumbnailClip) -> ThumbnailLoop:
        """Render one frame per distinct timestamp; raises on any renderer failure."""
        process = self._ensure()
        try:
            width, height = clip.logical_size
            options = {}
            rows = []
            if clip.measure_rows:
                def capture(prepared):
                    rows[:] = thumbnail_rows(prepared, width, height)
                options["on_layout"] = capture
            process.configure(clip.track, clip.style, width=width, height=height, dpr=clip.dpr,
                              fps=THUMBNAIL_FPS, duration_ms=max(int(clip.duration_ms), 1), **options)
            times = sorted({int(t) for t in clip.times_ms})
            frames: dict[int, QImage] = {}
            for start in range(0, len(times), _CHUNK_FRAMES):
                frames.update(self._render_range(process, times[start:start + _CHUNK_FRAMES]))
            return replace(crop_loop(frames, clip.pixel_size), rows=tuple(rows))
        except BaseException:
            # A failed configure or range leaves the sidecar in an unknown
            # protocol state; the next clip starts a fresh process.
            self.close()
            raise

    def _render_range(self, process, times) -> dict[int, QImage]:
        self._generation += 1
        generation = self._generation
        process.start_render_range(times, generation=generation, threads=1,
                                   shm_key=f"krok-thumb-{os.getpid()}-{uuid.uuid4().hex}", ring_slots=len(times))
        frames: dict[int, QImage] = {}
        while True:
            event = process.read_event()
            if not event.get("ok", False):
                raise NativeRendererError(str(event.get("error") or event))
            if event.get("generation") != generation:
                continue
            if event.get("event") == "frame_ready":
                with SharedFrameRingReader.from_event(event) as reader:
                    with reader.borrow_packed_rgba_view(event) as payload:
                        image = QImage(payload, event["width"], event["height"], event["stride"],
                                       QImage.Format.Format_RGBA8888).copy()
                frames[int(event["t_ms"])] = image
            elif event.get("event") == "range_done":
                break
        if len(frames) != len(times):
            raise NativeRendererError(SourceMessage("Skia 缩略图帧缺失"))
        return frames

    def close(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            try:
                process.close()
            except Exception:  # noqa: BLE001 - shutting down a broken sidecar
                process.abort(reason="thumbnail renderer closed")

    def abort(self) -> None:
        process = self._process
        if process is not None:
            process.abort(reason="thumbnail renderer aborted")


__all__ = [
    "SkiaThumbnailRenderer", "THUMBNAIL_FPS", "ThumbnailClip", "ThumbnailLoop", "crop_loop",
    "thumbnail_logical_size", "thumbnail_style",
]
