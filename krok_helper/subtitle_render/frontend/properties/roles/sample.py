"""Registered Skia role samples and layer coverage for the interactive editor."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import cached_property

import numpy as np
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QImage

from krok_helper.subtitle_render.domain.models import (
    Style,
    has_phase_strokes,
    effective_ruby_font_size_px,
    effective_ruby_latin_font_size_px,
)
from krok_helper.subtitle_render.domain.paint import (
    KaraokeColors,
    KaraokeColorState,
    PaintFill,
)
from krok_helper.subtitle_render.engine.ruby.style_semantics import (
    linked_outline_switches,
)
from krok_helper.subtitle_render.engine.text.font_capabilities import capabilities_generation
from krok_helper.subtitle_render.engine.value_signature import value_signature

from ..controls.skia_thumbnail_clips import font_sample_clip
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot

BEFORE, AFTER = 500, 2500
PHASES = {"before": BEFORE, "after": AFTER}
SAMPLES = {"japanese": ("人", "ひと"), "latin": ("Aa", "hito")}
LAYERS = ("text", "stroke", "stroke2", "shadow", "glow")


def font_pixels(style, subject, script):
    if subject == "ruby":
        latin = effective_ruby_latin_font_size_px(style) if script == "latin" else None
        return latin or effective_ruby_font_size_px(style)
    return (style.latin_font_size_px if script == "latin" else None) or style.font_size_px


def marked_style(style: Style, part: str) -> Style:
    """Use Skia itself to separate touching outlines, even when paints match.

    When outlines differ, each subject needs both time samples. Otherwise
    share a single ink pass between the main text and the reading.
    """
    black, red, green, blue = (PaintFill(color=c) for c in ("#000000", "#FF0000", "#00FF00", "#0000FF"))
    off = KaraokeColorState(black, black, black, black, black)
    ink = KaraokeColorState(red, green, blue, black, black)
    effects = KaraokeColorState(black, black, black, red, green)
    if part.startswith("ink"):
        if part == "ink":
            main, ruby = KaraokeColors(ink, off), KaraokeColors(off, ink)
        else:
            main = KaraokeColors(ink, ink) if part == "ink_main" else KaraokeColors(off, off)
            ruby = KaraokeColors(ink, ink) if part == "ink_ruby" else KaraokeColors(off, off)
        style = replace(
            style,
            decoration_kind="none",
            decoration_kind_before="none",
            ruby_decoration_kind="none",
            ruby_decoration_kind_before="none",
        )
    else:
        main = KaraokeColors(effects, effects) if part == "main" else KaraokeColors(off, off)
        ruby = KaraokeColors(effects, effects) if part == "ruby" else KaraokeColors(off, off)
    return replace(style, karaoke_colors=main, ruby_karaoke_colors=ruby,
                   ruby_colors_follow_main=False, **linked_outline_switches(style))


def _rgba(image):
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    return np.frombuffer(converted.constBits().asstring(converted.sizeInBytes()), np.uint8).reshape(
        converted.height(), converted.width(), 4
    )


@dataclass
class LayerMask:
    pixels: np.ndarray
    rect: QRectF
    rivals: np.ndarray | None = None  # Strongest coverage of the other layers here.

    @cached_property
    def anchors(self) -> np.ndarray:
        """Visible paint as (x, y, distance to the layer's edge) in image pixels.

        Soft glows never reach full coverage, so "solid" is relative to the
        layer's own peak. The depth lets a callout dot avoid adjacent layers.
        Color edits repeat this for every new frame, so large samples are thinned.
        """
        step = max(1, max(self.pixels.shape) // 300)
        pixels = self.pixels[::step, ::step]
        if self.rivals is not None:
            # A glow also shines through its shadow. Point at where it stands alone.
            own = np.where(pixels > self.rivals[::step, ::step], pixels, 0)
            pixels = own if own.any() else pixels
        solid = np.pad(pixels >= max(1, int(pixels.max()) * 0.35), 1)
        depth = solid.astype(np.uint8)
        for _ in range(11):
            inner = solid.copy()
            inner[1:-1, 1:-1] &= solid[:-2, 1:-1] & solid[2:, 1:-1] & solid[1:-1, :-2] & solid[1:-1, 2:]
            solid = inner
            depth += solid
        depth = depth[1:-1, 1:-1]
        ys, xs = np.nonzero(depth)
        points = np.column_stack(
            (xs * step + self.rect.x() + 0.5, ys * step + self.rect.y() + 0.5, depth[ys, xs] * float(step))
        )
        return points[:: max(1, len(points) // 6000)]


class RoleSample:
    """Keep original canvas coordinates across differently cropped thumbnail passes."""

    def __init__(self, widget, notify):
        self.picture = SkiaThumbnailSlot(widget, on_change=self._advance)
        self.index = SkiaThumbnailSlot(widget, on_change=self._advance)
        self.notify = notify
        self.scale = 1.0
        self.masks = {}
        self.boxes = {}
        self.pending = []
        self.display = None
        self.key = None
        self.image_revision = None

    def request(self, style, script, sample, *, fonts=False, wipe=False):
        largest = max(font_pixels(style, s, script) for s in ("main", "ruby"))
        # Bound the backing surfaces even for very large imported fonts.
        extent = max(1, largest, style.font_size_px)
        size = (round(extent * max(4, len(sample[0]) + 2, len(sample[1]) + 1)), round(extent * 4))
        # The hold-to-play comparison keeps 21 frames in a single shared ring.
        scale = min(4.0, (720 if wipe else 1350) / max(size), 290 / extent)
        clip = replace(
            font_sample_clip(style, script, scale, sample=sample),
            logical_size=size,
            times_ms=(BEFORE, AFTER),
        )
        # 字体替换不改变样式值，但样字和命中蒙版都需要重新渲染。
        geometry = (script, sample, size, scale, capabilities_generation())
        key = ("role_sample", geometry, value_signature(clip.style), fonts, wipe, self.image_revision)
        if key == self.key and self.picture.active:
            return
        self.key = key
        self.clip = clip
        ink = ["ink_main", "ink_ruby"] if has_phase_strokes(style) else ["ink"]
        self.pending = [] if wipe else ink + ([] if fonts else ["main", "ruby"])
        self.index.clear()
        if wipe:
            clip = replace(clip, times_ms=tuple(range(1000, 2001, 50)))
        self.picture.show(key, lambda: clip)
        self._advance()

    @property
    def busy(self):
        """Layers are still being measured, so a missing mask is not final."""
        return self.picture.loading or self.index.loading or bool(self.pending)

    def _advance(self):
        if not self.picture.ready:
            if not self.picture.loading:
                self.display = None
                self.masks.clear()
                self.boxes.clear()
                self.notify()
            return
        if self.display is not self.picture.loop:
            self.display = self.picture.loop
            self.scale = self.clip.dpr
            self.masks.clear()
            self.boxes.clear()
        if self.index.ready:
            self._extract(self.index.loop, self.part)
            self.index.clear()
        while self.pending:
            self.part = self.pending.pop(0)
            marked = replace(self.clip, style=marked_style(self.clip.style, self.part))
            key = ("role_mask", self.part, self.key[1], value_signature(marked.style))
            self.index.show(key, lambda clip=marked: clip)
            if self.index.loading:
                break
            if self.index.ready:
                self._extract(self.index.loop, self.part)
                self.index.clear()
        self.notify()

    def _extract(self, loop, part):
        dx, dy = (a - b for a, b in zip(loop.origin, self.display.origin))
        width, height = self.display.images[0].width(), self.display.images[0].height()
        x, y = max(0, dx), max(0, dy)
        w = min(width - x, loop.images[0].width() + dx - x)
        h = min(height - y, loop.images[0].height() + dy - y)
        if w <= 0 or h <= 0:
            return
        for i, frame in enumerate(loop.images):
            rgb = _rgba(frame)[y - dy : y - dy + h, x - dx : x - dx + w]
            subject = ("main", "ruby")[i] if part == "ink" else part.removeprefix("ink_")
            layers = LAYERS[:3] if part.startswith("ink") else LAYERS[3:]
            for channel, layer in enumerate(layers):
                values = rgb[:, :, channel]
                ys, xs = np.nonzero(values > 12)
                if not len(xs):
                    continue
                a, b, c, d = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
                rect = QRectF(a + x, b + y, c - a, d - b)
                others = (rgb[b:d, a:c, other] for other in range(3) if other != channel)
                mask = LayerMask(values[b:d, a:c].copy(), rect, np.maximum(*others))
                if part.startswith("ink"):
                    self.boxes[subject] = self.boxes.get(subject, QRectF()).united(rect)
                times = PHASES.values() if part == "ink" else (loop.times[i],)
                for time in times:
                    self.masks[time, subject, layer] = mask

    def candidates(self, time, px, py, tolerance):
        """Prefer coverage under the pointer. Adjacent layers stay accessible."""
        result = []
        if self.display is None or self.picture.loading:
            return result
        frame = self.display.frame_at(time)
        for (phase, subject, layer), mask in self.masks.items():
            if time != phase:
                continue
            x, y = int(px - mask.rect.x()), int(py - mask.rect.y())
            r = max(1, round(tolerance))
            left, top = max(0, x - r), max(0, y - r)
            if x + r < 0 or y + r < 0:
                continue
            block = mask.pixels[top : y + r + 1, left : x + r + 1]
            if not block.size:
                continue
            ys, xs = np.nonzero(block > 24)
            if not len(xs):
                continue
            distances = np.hypot(xs + left - x, ys + top - y)
            nearest = int(np.argmin(distances))
            ix, iy = int(xs[nearest]), int(ys[nearest])
            if (
                distances[nearest] > r
                or not frame.pixelColor(
                    int(mask.rect.x()) + left + ix, int(mask.rect.y()) + top + iy
                ).alpha()
            ):
                continue
            result.append((distances[nearest], -int(block[iy, ix]), subject, layer))
        return [(s, l) for _, _, s, l in sorted(result)]
