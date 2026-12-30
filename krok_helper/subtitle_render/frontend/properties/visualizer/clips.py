"""The pictures of the visualizer page: each element on its own, and one per spectrum style."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from math import cos, radians, sin

from PyQt6.QtCore import QObject

from ....domain.audio_visualizer import AudioVisualizerConfig, new_visualizer_config
from ....domain.models import Style
from ....domain.timing import TimingTrack
from ....domain.visualizer_elements import (
    ELEMENT_COVER, ELEMENT_PROGRESS, ELEMENT_SPECTRUM, VISUALIZER_ELEMENTS, SpectrumElement, VisualizerElements,
    CoverElement, ImageElement, SPINNING_COVERS, with_spectrum_style,
)
from ....engine.value_signature import value_signature
from ....native.skia_thumbnails import ThumbnailClip, thumbnail_style
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot
from ..text import t

LOOP_START_MS, LOOP_MS, FRAME_MS = 2000, 2000, 40
STILL_MS = LOOP_START_MS + 80
"""Just after a beat, when the spectrum is well up."""
THUMB_SIZE = 116, 65
_WIDTHS = 640, 960, 1280, 1920
_PROGRESS_SHARE = .35
_SAMPLE_SONG_MS = 60_000

_NOTHING = VisualizerElements(**{
    name: replace(getattr(VisualizerElements(), name), enabled=False) for name in VISUALIZER_ELEMENTS})


def loop_time(elapsed_ms: float, period: int = LOOP_MS) -> float:
    return LOOP_START_MS + elapsed_ms % period


def cover_period(part) -> int:
    if part.spin and part.shape in ("circle", "sleeve", "vinyl", "disc"):
        return 18_000
    return LOOP_MS


def shadow_margin(cover: CoverElement | ImageElement, height: float) -> float:
    """Allow four blur sigmas plus the downward shift in the artwork's 400-unit coordinates."""
    if not cover.shadow_strength:
        return 0.
    return height * (2 * cover.shadow_blur + cover.shadow_offset) / 400


def picture_width(pixels: float, *, moving: bool) -> int:
    """How wide the frame is drawn for a canvas of ``pixels``. The spectrum has fifty pictures, so it is smaller."""
    widths = _WIDTHS[:2] if moving else _WIDTHS
    return next((width for width in widths if width >= pixels), widths[-1])


def centered(part, size):
    """Where an element is drawn for the canvas: in the middle, so that moving it needs no new picture.

    One too large to fit there keeps its place, or its hidden end would be missing.
    """
    width, height = part.width * size[0], part.height * size[1]
    angle = radians(getattr(part, "rotation", 0))
    across = abs(width * cos(angle)) + abs(height * sin(angle))
    down = abs(width * sin(angle)) + abs(height * cos(angle))
    if isinstance(part, (CoverElement, ImageElement)):
        # A clipped shadow cannot be recovered when the canvas moves the cached picture.
        margin = shadow_margin(part, height)
        across += 2 * margin
        down += 2 * margin
    return replace(part, x=.5, y=.5) if across <= size[0] and down <= size[1] else part


def _clip(config, style, size, pixels, times, end_ms):
    from ....engine.visualizer.preview_sample import preview_features
    from ....engine.visualizer.scene import VisualizerScene

    scene = VisualizerScene(config=config, features=preview_features(config), start_ms=0, end_ms=end_ms)
    return ThumbnailClip(track=TimingTrack(), style=style, logical_size=size, dpr=pixels / size[0], times_ms=times,
                         duration_ms=end_ms, audio_visualizer=scene.to_ir())


def element_clip(config: AudioVisualizerConfig, name: str, style: Style, size, pixels: int, song_ms: int):
    """``(key, build)`` of one element on an empty picture."""
    part = centered(replace(config.elements.part(name), enabled=True), size)
    texts = name not in (ELEMENT_SPECTRUM, ELEMENT_COVER) and not isinstance(part, ImageElement)
    look = thumbnail_style(style if texts else Style())
    if name == ELEMENT_SPECTRUM:
        times, end = tuple(range(LOOP_START_MS, LOOP_START_MS + LOOP_MS, FRAME_MS)), LOOP_START_MS + LOOP_MS
    elif name == ELEMENT_COVER and part.spin and part.shape in SPINNING_COVERS:
        # The record takes nine spectrum loops to turn once. Bound the working set
        # even on high-DPI portrait screens. The tape moves one turn per loop.
        period = cover_period(part)
        pixels = min(pixels, 640, max(1, round(480 * size[0] / size[1])))
        times = tuple(range(LOOP_START_MS, LOOP_START_MS + period, 200 if period > LOOP_MS else FRAME_MS))
        end = _SAMPLE_SONG_MS
    elif name == ELEMENT_PROGRESS:
        end = song_ms if song_ms > 0 else _SAMPLE_SONG_MS
        times = (round(end * _PROGRESS_SHARE),)
    else:
        times, end = (STILL_MS,), LOOP_START_MS + LOOP_MS  # Everything fades in at the start.
    single = _NOTHING.insert(part) if isinstance(part, ImageElement) else replace(_NOTHING, **{name: part})
    shown = replace(config, enabled=True, elements=single,
                    cover_image=config.cover_image if name == ELEMENT_COVER else "")
    words = (config.song_title, config.song_artist, config.info_font, config.info_bold) if texts else ()
    key = ("visualizer element", name, value_signature(part), shown.cover_image, words,
           value_signature(look) if texts else "", tuple(size), pixels, end)
    return key, lambda: _clip(shown, look, size, pixels, times, end)


def player_clip(config: AudioVisualizerConfig, style: Style, size, source=None):
    """A single frame on the project's canvas. Example text stays out of the project."""
    look = thumbnail_style(style)
    # A preset thumbnail is for arranging all layers, including those only visible at the end.
    shown = replace(config, enabled=True, elements=replace(config.elements, timings=()))
    if not shown.song_title and not shown.song_artist:
        shown = replace(shown, song_title=t("歌名"), song_artist=t("歌手"))
    motion = source.active_motion if source else None
    key = ("visualizer player", value_signature(shown.elements), shown.cover_image, shown.song_title,
           shown.song_artist, shown.info_font, shown.info_bold, value_signature(look), tuple(size), motion)
    pixels = min(360, round(360 * size[0] / size[1]))

    def build():
        from ....engine.visualizer.scene import with_background_motion

        clip = _clip(shown, look, size, pixels, (STILL_MS,), round(STILL_MS / _PROGRESS_SHARE))
        return replace(clip, audio_visualizer=with_background_motion(clip.audio_visualizer, source))

    return key, build


def style_clip(spectrum: SpectrumElement, values, *, colors: bool):
    """``(key, build)`` of a spectrum style, enlarged to fill a small picture."""
    part = with_spectrum_style(spectrum, values, colors=colors)
    part = replace(part, enabled=True, x=.5, y=.5, rotation=0.0)
    if part.layout == "line":
        part = replace(part, width=.86, height=.62, count=min(part.count, 48))
    elif part.layout == "ring":
        part = replace(part, width=.5, height=.88, count=min(part.count, 84))
    else:
        part = replace(part, y=.52, width=.78, height=.7, count=min(part.count, 48))
    size = 1920, round(1920 * THUMB_SIZE[1] / THUMB_SIZE[0])
    shown = replace(new_visualizer_config(), enabled=True, elements=replace(_NOTHING, spectrum=part))
    times = tuple(range(LOOP_START_MS, LOOP_START_MS + LOOP_MS, FRAME_MS))
    key = "visualizer style", value_signature(part)
    return key, lambda: _clip(shown, thumbnail_style(Style()), size, THUMB_SIZE[0] * 2, times,
                              LOOP_START_MS + LOOP_MS)


class PictureLine(QObject):
    """Asks for one picture after another: the service drops the oldest of many requests."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._waiting: list[tuple] = []
        self._asked: SkiaThumbnailSlot | None = None
        self._shown: Callable[[], None] | None = None

    @property
    def busy(self) -> bool:
        return bool(self._waiting) or self._asked is not None

    def serve(self, slot: SkiaThumbnailSlot) -> None:
        slot.settled.connect(lambda: self._settled(slot))

    def ask(self, wanted: Iterable[tuple]) -> None:
        """``wanted``: slot, key, builder and what to do when the picture is there."""
        self._waiting = [item for item in wanted if item[0].key != item[1] or not item[0].active]
        self._next()

    def forget(self) -> None:
        self._waiting, self._asked, self._shown = [], None, None

    def discard(self, slot: SkiaThumbnailSlot) -> None:
        self._waiting = [item for item in self._waiting if item[0] is not slot]
        if self._asked is slot:
            self._asked = self._shown = None

    def _settled(self, slot) -> None:
        if slot is self._asked:
            self._asked = None
            if slot.ready:
                self._shown()
            self._next()

    def _next(self) -> None:
        if self._asked is not None and not self._asked.loading:
            self._asked = None  # Cleared in the meantime.
        while self._waiting and self._asked is None:
            slot, key, build, shown = self._waiting.pop(0)
            slot.show(key, build)
            if slot.ready:
                shown()
            elif slot.loading:
                self._asked, self._shown = slot, shown


__all__ = [
    "PictureLine", "STILL_MS", "THUMB_SIZE", "centered", "cover_period", "element_clip", "loop_time", "picture_width", "player_clip", "style_clip",
]
