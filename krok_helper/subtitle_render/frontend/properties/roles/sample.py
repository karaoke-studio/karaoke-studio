"""Registered Skia role samples and layer coverage for the interactive editor."""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QGradient, QImage, QLinearGradient, QPainter

from krok_helper.subtitle_render.domain.models import (
    Style,
    effective_ruby_font_size_px,
    effective_ruby_latin_font_size_px,
)
from krok_helper.subtitle_render.domain.paint import (
    KaraokeColors,
    KaraokeColorState,
    PaintFill,
)
from krok_helper.subtitle_render.engine.value_signature import value_signature

from ..controls.skia_thumbnail_clips import font_sample_clip
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot

BEFORE, AFTER = 500, 2500
PHASES = {"before": BEFORE, "after": AFTER}
SAMPLES = {"japanese": ("人", "ひと"), "latin": ("Aa", "hito")}
LAYERS = ("text", "stroke", "stroke2", "shadow", "glow")
# Make faint shadows and glows legible without extending their footprint.
_HATCH_ALPHA = np.minimum(np.arange(256) * 3, 215).astype(np.uint8)
# Restore full opacity early enough to bring out soft shadow and glow edges.
_FOCUS_ALPHA = np.interp(np.arange(256), [0, 96], [88, 255]).astype(np.uint8)


def font_pixels(style, subject, script):
    if subject == "ruby":
        latin = effective_ruby_latin_font_size_px(style) if script == "latin" else None
        return latin or effective_ruby_font_size_px(style)
    return (style.latin_font_size_px if script == "latin" else None) or style.font_size_px


def marked_style(style: Style, part: str) -> Style:
    """Use Skia itself to separate touching outlines, even when paints match.

    The two times in the ink pass encode main and ruby respectively. Outline
    geometry is independent of singing phase. Effects have phase-specific
    geometry, so use a separate pass per subject with both time samples.
    """
    black, red, green, blue = (PaintFill(color=c) for c in ("#000000", "#FF0000", "#00FF00", "#0000FF"))
    off = KaraokeColorState(black, black, black, black, black)
    ink = KaraokeColorState(red, green, blue, black, black)
    effects = KaraokeColorState(black, black, black, red, green)
    if part == "ink":
        main, ruby = KaraokeColors(ink, off), KaraokeColors(off, ink)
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
    return replace(style, karaoke_colors=main, ruby_karaoke_colors=ruby, ruby_colors_follow_main=False)


def _rgba(image):
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    return np.frombuffer(converted.constBits().asstring(converted.sizeInBytes()), np.uint8).reshape(
        converted.height(), converted.width(), 4
    )


@dataclass
class LayerMask:
    pixels: np.ndarray
    rect: QRectF

    def emphasize(self, frame: QImage) -> QImage:
        """Attenuate the rest of this frame, leaving the shared Skia image intact."""
        coverage = QImage(frame.size(), QImage.Format.Format_Alpha8)
        coverage.fill(int(_FOCUS_ALPHA[0]))
        rows = np.frombuffer(coverage.bits().asarray(coverage.sizeInBytes()), np.uint8).reshape(
            coverage.height(), coverage.bytesPerLine()
        )
        x, y = int(self.rect.x()), int(self.rect.y())
        h, w = self.pixels.shape
        rows[y : y + h, x : x + w] = _FOCUS_ALPHA[self.pixels]
        focused = QImage(frame)
        focused.setAlphaChannel(coverage)
        return focused

    def highlight(self, scale):
        # Paired dark/light hatch lines, spaced in screen pixels. Gaps keep
        # the underlying paint visible, even on very thick outlines.
        image = QImage(self.pixels.shape[1], self.pixels.shape[0], QImage.Format.Format_RGBA8888)
        step = max(3.0, 4 / scale)  # Keep both stripes when magnifying small samples.
        stripe = QLinearGradient(0, 0, step, step)
        stripe.setSpread(QGradient.Spread.RepeatSpread)
        stripe.setColorAt(0, QColor("black"))
        stripe.setColorAt(0.20, QColor("black"))
        stripe.setColorAt(0.21, QColor("white"))
        stripe.setColorAt(0.41, QColor("white"))
        stripe.setColorAt(0.42, QColor("transparent"))
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.fillRect(image.rect(), stripe)
        painter.end()
        alpha = np.frombuffer(image.bits().asarray(image.sizeInBytes()), np.uint8).reshape(-1, 4)[:, 3]
        np.minimum(alpha, _HATCH_ALPHA[self.pixels.ravel()], out=alpha)
        return image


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
        key = ("role_sample", script, sample, size, scale, value_signature(clip.style), fonts, wipe)
        if key == self.key and self.picture.active:
            return
        self.key = key
        self.clip = clip
        self.pending = [] if wipe else (["ink"] if fonts else ["ink", "main", "ruby"])
        self.index.clear()
        if wipe:
            clip = replace(clip, times_ms=tuple(range(1000, 2001, 50)))
        self.picture.show(key, lambda: clip)
        self._advance()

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
            key = ("role_mask", self.part, *self.key[1:5], value_signature(marked.style))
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
            subject = ("main", "ruby")[i] if part == "ink" else part
            layers = LAYERS[:3] if part == "ink" else LAYERS[3:]
            for channel, layer in enumerate(layers):
                values = rgb[:, :, channel]
                ys, xs = np.nonzero(values > 12)
                if not len(xs):
                    continue
                a, b, c, d = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
                rect = QRectF(a + x, b + y, c - a, d - b)
                mask = LayerMask(values[b:d, a:c].copy(), rect)
                if part == "ink":
                    self.boxes[subject] = self.boxes.get(subject, QRectF()).united(rect)
                    for time in PHASES.values():
                        self.masks[time, subject, layer] = mask
                else:
                    self.masks[loop.times[i], subject, layer] = mask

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
