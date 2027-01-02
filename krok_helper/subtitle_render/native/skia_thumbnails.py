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
from dataclasses import dataclass, field, replace
import os
from typing import Any, Optional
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
    audio_visualizer: Optional[dict] = field(default=None, compare=False, hash=False)
    """可选的音频可视化场景描述（``VisualizerScene.to_ir``），画在样例之下。"""
    measure_rows: bool = False
    # Each timestamp adds one more row, last row first. Needs measure_rows.
    split_rows: bool = False
    # Every timestamp is a picture of its own. They come back as ``pieces``.
    cut_frames: bool = False
    title_row_view: Any = None  # A ``TitleRowView``: one title shows a row per slot.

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
    pieces: tuple[RowLayer | None, ...] = ()  # ``None`` where nothing was drawn.
    title_row_sizes: tuple[tuple[float, float], ...] = ()

    @property
    def nbytes(self) -> int:
        layers = (layer.image for layer in (*(row.layer for row in self.rows), *self.pieces) if layer is not None)
        return sum(image.sizeInBytes() for image in (*self.images, *layers))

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
        # Clips place their lyric on their own timeline.
        timing_offset_ms=0,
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
class RowLayer:
    """One title, title row or lyric row with everything drawn around it, cut out of the frame."""

    image: QImage
    origin: tuple[int, int]
    ink: tuple[float, float, float, float]  # Clearly visible part, in output pixels.


@dataclass(frozen=True)
class ThumbnailRow:
    slot: int
    rect: tuple[float, float, float, float]
    shift: float
    extra: float
    line: int = 0
    layer: RowLayer | None = None
    readings: tuple[tuple[float, float, float, float], ...] = ()  # Around the glyphs of each reading.


_INK_ALPHA = 64


def _bounds(mask):
    import numpy as np

    rows, columns = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    if not len(rows):
        return None
    return int(columns[0]), int(rows[0]), int(columns[-1]) + 1, int(rows[-1]) + 1


def cut_frames(loop: ThumbnailLoop, dpr: float) -> ThumbnailLoop:
    """Cut every frame down to what is drawn in it."""
    import numpy as np

    pieces = []
    for image in loop.images:
        data = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
        alpha = data.reshape(image.height(), image.bytesPerLine())[:, 3:image.width() * 4:4]
        area = _bounds(alpha > 0)
        if area is None:
            pieces.append(None)
            continue
        left, top, right, bottom = area
        ink = _bounds(alpha > _INK_ALPHA) or area
        pieces.append(RowLayer(
            image.copy(left, top, right - left, bottom - top), (loop.origin[0] + left, loop.origin[1] + top),
            ((loop.origin[0] + ink[0]) / dpr, (loop.origin[1] + ink[1]) / dpr,
             (ink[2] - ink[0]) / dpr, (ink[3] - ink[1]) / dpr)))
    return replace(loop, images=(), pieces=tuple(pieces))


def split_page_rows(loop: ThumbnailLoop, dpr: float) -> ThumbnailLoop:
    """Cut a page into rows that stack back into exactly the same picture.

    Every frame shows the frame before it plus one more row on top, so each row
    is solved from ``frame = row over previous frame``. Cutting out rectangles
    instead would tear glows and readings that reach into the next row.
    """
    import numpy as np

    frames = []
    for image in loop.images:
        data = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
        frames.append(data.reshape(image.height(), image.width(), 4))
    layers = {}
    below = np.zeros_like(frames[0])
    for line, frame in zip(range(len(frames) - 1, -1, -1), frames, strict=True):
        changed = (frame != below).any(axis=2)
        ys, xs = np.flatnonzero(changed.any(axis=1)), np.flatnonzero(changed.any(axis=0))
        if len(ys):
            area = np.s_[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1]
            top, under = frame[area].astype(np.float32), below[area].astype(np.float32)
            covered = 255 - under[..., 3:]
            alpha = np.where(covered > 0, (top[..., 3:] - under[..., 3:]) * 255 / np.maximum(covered, 1), 255)
            row = np.clip(np.rint(top - under * (255 - alpha) / 255), 0, 255)
            row[..., 3:] = np.clip(np.rint(alpha), 0, 255)
            row[..., :3] = np.minimum(row[..., :3], row[..., 3:])
            row = np.where(changed[area][..., None], row, 0).astype(np.uint8)
            height, width = row.shape[:2]
            origin = loop.origin[0] + int(xs[0]), loop.origin[1] + int(ys[0])
            solid = row[..., 3] > _INK_ALPHA
            if not solid.any():
                solid = row[..., 3] > 0
            iy, ix = np.flatnonzero(solid.any(axis=1)), np.flatnonzero(solid.any(axis=0))
            layers[line] = RowLayer(
                QImage(row.tobytes(), width, height, width * 4, QImage.Format.Format_ARGB32_Premultiplied).copy(),
                origin,
                ((origin[0] + int(ix[0])) / dpr, (origin[1] + int(iy[0])) / dpr,
                 int(ix[-1] - ix[0] + 1) / dpr, int(iy[-1] - iy[0] + 1) / dpr),
            )
        below = frame
    return replace(loop, times=loop.times[:1], images=loop.images[-1:],
                   rows=tuple(replace(row, layer=layers.get(row.line)) for row in loop.rows))


def _vertical_reading_rects(prepared, i, style, right, top, step):
    from ..engine.ruby.style_semantics import ruby_font_size

    if prepared.vertical_readings is None:
        return
    for target, _, _ in prepared.vertical_readings.entries[i][1]:
        first, end = min(target.indices), max(target.indices) + 1
        yield right + style.ruby_gap_px, top + first * step, ruby_font_size(target.style), (end - first) * step


def _reading_rects(geometry, i, position):
    if geometry.ruby is None:
        return
    for group in geometry.ruby.lines[i].rubies:
        glyphs = [(cell["origin_x"], cell["baseline_y"], *ink) for cell in group.cells
                  if (ink := cell["metrics"]["ink"])[2] > ink[0] and ink[3] > ink[1]]
        if glyphs:
            left = min(x + ink_left for x, _, ink_left, _, _, _ in glyphs)
            top = min(y + ink_top for _, y, _, ink_top, _, _ in glyphs)
            right = max(x + ink_right for x, _, _, _, ink_right, _ in glyphs)
            bottom = max(y + ink_bottom for _, y, _, _, _, ink_bottom in glyphs)
            yield left + position.offset_x, top + position.baseline_y, right - left, bottom - top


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
            yield ThumbnailRow(slot, (x - size / 2, y, size, count * step), 0, extra, i,
                               readings=tuple(_vertical_reading_rects(prepared, i, style, x + size / 2, y, step)))
        else:
            left, right = geometry.horizontal_extent(item, width, height)
            up, down, extra = horizontal_frame(style, measured.baseline_metrics, measured.row_frame)
            position = geometry.position(item, width, height)
            y = position.baseline_y - up
            shift = geometry.smart.shift(item, width)
            if item.center_override:
                # Single-line smart centering is part of the base anchor.
                margin = style.horizontal_margin_px
                delta = (width - (right - left)) / 2 - margin
                shift = {"left": delta, "center": 0, "right": -delta}[style.line_alignments[slot]]
            yield ThumbnailRow(slot, (left, y, right - left, up + down), shift, extra, i,
                               readings=tuple(_reading_rects(geometry, i, position)))


# Raster frames are independent, so a few native threads share a range.
_RASTER_THREADS = min(4, max((os.cpu_count() or 2) // 2, 1))


class SkiaThumbnailRenderer:
    """A Skia sidecar owned by one worker thread, raster unless ``selection`` says otherwise."""

    def __init__(self, executable=None, *, selection: SkiaSelection | None = None) -> None:
        self._executable = executable
        self._selection = selection or SkiaSelection("raster", "none", False)
        self._process: SkiaRendererProcess | None = None
        self._generation = 0

    def _ensure(self) -> SkiaRendererProcess:
        if self._process is None or not self._process.is_running:
            self.close()
            process = SkiaRendererProcess(self._executable, selection=self._selection, response_timeout_s=10.0)
            process.start()
            self._process = process
        return self._process

    def start(self) -> None:
        """Launch the sidecar ahead of the first clip."""
        self._ensure()

    def open(self, clip: ThumbnailClip, sizes: list | None = None) -> tuple[ThumbnailRow, ...]:
        """Compile ``clip`` and return its measured rows; ``frames_at`` then draws any of its timestamps."""
        width, height = clip.logical_size
        # The sample canvas crops the project. Its height must not set the texture density.
        options = {"material_height": clip.style.font_reference_height}
        rows = []
        if clip.measure_rows:
            def capture(prepared):
                rows[:] = thumbnail_rows(prepared, width, height)
            options["on_layout"] = capture
        if clip.title_row_view is not None:
            options["title_row_view"] = replace(clip.title_row_view, report=sizes.extend)
        if clip.audio_visualizer is not None:
            options["audio_visualizer"] = clip.audio_visualizer
        self._ensure().configure(clip.track, clip.style, width=width, height=height, dpr=clip.dpr,
                                 fps=THUMBNAIL_FPS, duration_ms=max(int(clip.duration_ms), 1), **options)
        return tuple(rows)

    def frames_at(self, times) -> dict[int, QImage]:
        """Frames of the opened clip. Close the renderer after any failure."""
        return self._render_range(self._process, times)

    def render(self, clip: ThumbnailClip) -> ThumbnailLoop:
        """Render one frame per distinct timestamp; raises on any renderer failure."""
        try:
            sizes = []
            rows = self.open(clip, sizes)
            times = sorted({int(t) for t in clip.times_ms})
            frames: dict[int, QImage] = {}
            for start in range(0, len(times), _CHUNK_FRAMES):
                frames.update(self.frames_at(times[start:start + _CHUNK_FRAMES]))
            loop = replace(crop_loop(frames, clip.pixel_size), rows=rows, title_row_sizes=tuple(sizes))
            if clip.cut_frames:
                return cut_frames(loop, clip.dpr)
            return split_page_rows(loop, clip.dpr) if clip.split_rows else loop
        except BaseException:
            # A failed configure or range leaves the sidecar in an unknown
            # protocol state; the next clip starts a fresh process.
            self.close()
            raise

    def _render_range(self, process, times) -> dict[int, QImage]:
        self._generation += 1
        generation = self._generation
        gpu = process.skia_info.get("execution_target") == "gpu"
        process.start_render_range(times, generation=generation, threads=1 if gpu else min(_RASTER_THREADS, len(times)),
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
    "RowLayer", "SkiaThumbnailRenderer", "THUMBNAIL_FPS", "ThumbnailClip", "ThumbnailLoop", "crop_loop",
    "split_page_rows", "thumbnail_logical_size", "thumbnail_style",
]
