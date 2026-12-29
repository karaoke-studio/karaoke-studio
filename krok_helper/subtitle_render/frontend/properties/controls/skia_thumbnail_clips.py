"""Sample clips the property-panel thumbnails render with Skia.

Each builder turns one preview loop (its phase schedule) into a one-line
project and the timestamps worth drawing. Loop phases map linearly onto clip
time, so a canvas asks ``frame(clip_time(phase))`` while its timer runs.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from krok_helper.subtitle_render.domain.models import clamp_line_band_scale_pct
from krok_helper.subtitle_render.domain.timing import (
    POST_FILTER_SAMPLING_DEFAULTS,
    PostFilterEntry, RubyAnnotation, TimingChar, TimingLine, TimingTrack, visual_direction_field,
)
from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors
from krok_helper.subtitle_render.native.skia_thumbnails import (
    ThumbnailClip, thumbnail_logical_size, thumbnail_style,
)
from .preview_samples import ANIMATION_PREVIEW_LYRIC, ANIMATION_PREVIEW_SING_DURATION_MS, sample_lyric_track

# Main font size the mock previews draw at; thumbnails keep that scale.
THUMBNAIL_FONT_PX = 23.0
FRAME_STEP_MS = 28


@dataclass(frozen=True)
class AnimationLoop:
    """Where the entry/exit preview schedule puts the animation in clip time."""

    base_ms: int
    cycle_ms: int
    is_exit: bool

    # Phase schedule shared with the legacy canvas (see ``_resolve_stage``).
    @property
    def visible_phases(self) -> tuple[float, float]:
        return (0.0, 0.79) if self.is_exit else (0.07, 0.91)

    @property
    def active_phases(self) -> tuple[float, float]:
        return (0.24, 0.79) if self.is_exit else (0.07, 0.62)

    def time_at(self, phase: float) -> int:
        """Clip time for a loop phase; the reset tail replays the steady frame."""
        first, last = self.visible_phases
        if phase >= 0.91:
            phase = first if self.is_exit else last
        return self.base_ms + round(min(max(phase, first), last) * self.cycle_ms)

    def times(self) -> tuple[int, ...]:
        first, last = (self.base_ms + round(p * self.cycle_ms) for p in self.visible_phases)
        return tuple(sorted({*range(first, last, FRAME_STEP_MS), last}))


def animation_loop(direction: str, cycle_ms: int) -> AnimationLoop:
    cycle = max(int(cycle_ms), 800)
    is_exit = direction == "exit"
    # Exit clips sing the whole line before the loop starts.
    base = ANIMATION_PREVIEW_SING_DURATION_MS + 1500 if is_exit else 1000
    return AnimationLoop(base_ms=base, cycle_ms=cycle, is_exit=is_exit)


def animation_clip(
    style,
    loop: AnimationLoop,
    anim_key: str,
    pixel_size: tuple[int, int],
    *,
    wind_direction: Optional[str] = None,
    burn_direction: Optional[str] = None,
) -> ThumbnailClip:
    """Entry or exit animation of the sample lyric over the preview's active window."""

    start, end = (loop.base_ms + round(p * loop.cycle_ms) for p in loop.active_phases)
    duration = end - start
    overrides: dict = {}
    for kind, direction in (("wind_dissolve", wind_direction), ("burn_erosion", burn_direction)):
        field = visual_direction_field(kind, not loop.is_exit)
        if field and direction:
            overrides[field] = direction
    if loop.is_exit:
        origin = loop.base_ms - ANIMATION_PREVIEW_SING_DURATION_MS - 500
        track = sample_lyric_track(origin, display_start_ms=max(origin - 400, 0), display_end_ms=end)
        overrides.update(entry_anim="none", exit_anim=anim_key, exit_fade_ms=duration)
        clip_end = end
    else:
        # The line starts singing after the loop, so the hold stays steady.
        origin = loop.base_ms + 2 * loop.cycle_ms
        track = sample_lyric_track(origin, display_start_ms=start,
                                   display_end_ms=origin + ANIMATION_PREVIEW_SING_DURATION_MS + 500)
        overrides.update(entry_anim=anim_key, entry_lead_ms=duration, exit_anim="none")
        clip_end = track.lines[0].display_end_override_ms
    clip_style = thumbnail_style(style, image_path="", wave_pct=0, wipe_shine_pct=0, sing_fx="none", sing_fx_extra=(), **overrides)
    logical, dpr = thumbnail_logical_size(clip_style, pixel_size, font_px=THUMBNAIL_FONT_PX)
    return ThumbnailClip(track=track, style=clip_style, logical_size=logical, dpr=dpr,
                         times_ms=loop.times(), duration_ms=clip_end + 1000)


# Singing previews: a short lead, the whole sample lyric, then a tail.
SING_LEAD_MS = 220
SING_TAIL_MS = 640
SING_TOTAL_MS = SING_LEAD_MS + ANIMATION_PREVIEW_SING_DURATION_MS + SING_TAIL_MS
SING_FRAME_STEP_MS = 33
_SING_BASE_MS = 1000


def sing_time_at(phase: float) -> int:
    """Clip time for a singing-preview phase in ``[0, 1)``."""
    return sung_time_at(phase, SING_TOTAL_MS)


def _material_style(style, kind: str):
    """Show ``kind`` on the style's material fills, or on the sung text."""
    colors = effective_karaoke_colors(style)
    states = {}
    for name in ("before", "after"):
        state = getattr(colors, name)
        layers = {layer: replace(getattr(state, layer), material_kind=kind)
                  for layer in ("text", "stroke", "stroke2") if getattr(state, layer).mode == "material"}
        states[name] = replace(state, **layers)
    if not any(getattr(states[name], layer).mode == "material"
               for name in states for layer in ("text", "stroke", "stroke2")):
        after = states["after"]
        states["after"] = replace(after, text=replace(after.text, mode="material", material_kind=kind))
    return {"karaoke_colors": replace(colors, **states)}


SINGING_CATEGORIES = frozenset({
    "karaoke_anim", "reverse_karaoke_anim", "stroke_flash", "scanline_blend_mode", "scanline_shape",
    "scanline_effect", "sing_fx", "post_filter", "material",
})


def singing_overrides(style, category: str, key: str) -> tuple[dict, bool]:
    """Style overrides that demonstrate ``key`` of ``category``, and whether the line sings reversed."""
    if category == "karaoke_anim":
        return {"karaoke_anim": key}, False
    if category == "reverse_karaoke_anim":
        return {"reverse_karaoke_anim": key}, True
    if category == "stroke_flash":
        return {"karaoke_stroke_flash": True}, False
    if category == "scanline_blend_mode":
        return {"scanline_enabled": True, "scanline_blend_mode": key}, False
    if category == "scanline_shape":
        return {"scanline_enabled": True, "scanline_shape": key}, False
    if category == "scanline_effect":
        return {"scanline_enabled": True, "scanline_effect": key}, False
    if category == "sing_fx":
        return {"sing_fx": key}, False
    if category == "post_filter":
        return {"post_filter_enabled": True, "post_filters": (_post_filter_sample(style, key),)}, False
    if category == "material":
        return _material_style(style, key), False
    raise ValueError(category)


def _post_filter_sample(style, key: str) -> PostFilterEntry:
    """样片只演示一个滤镜：沿用工程中同类滤镜的参数，没有时取第一个滤镜的参数换成该类型。"""
    entries = tuple(getattr(style, "post_filters", ()) or ())
    same = next((entry for entry in entries if entry.kind == key), None)
    if same is not None:
        return replace(same, enabled=True)
    base = entries[0] if entries else PostFilterEntry()
    return replace(base, kind=key, enabled=True, sampling_mode=POST_FILTER_SAMPLING_DEFAULTS.get(key, "static"))


def sung_lyric_clip(
    style, pixel_size: tuple[int, int], *, lead_ms: int, tail_ms: int, font_px: float = THUMBNAIL_FONT_PX,
    reverse: bool = False, **overrides,
) -> ThumbnailClip:
    """The sample lyric on screen for ``lead + song + tail`` and sung once.

    Clip time ``_SING_BASE_MS + phase * total`` matches a loop over that span.
    """
    end = _SING_BASE_MS + lead_ms + ANIMATION_PREVIEW_SING_DURATION_MS + tail_ms
    track = sample_lyric_track(_SING_BASE_MS + lead_ms, display_start_ms=_SING_BASE_MS, display_end_ms=end + 1000)
    if reverse:
        track = replace(track, lines=[replace(track.lines[0], wipe_reverse=True)])
    clip_style = thumbnail_style(style, entry_anim="none", exit_anim="none",
                                 image_path="", wave_pct=0, wipe_shine_pct=0, sing_fx_extra=(), **overrides)
    logical, dpr = thumbnail_logical_size(clip_style, pixel_size, font_px=font_px)
    times = tuple(sorted({*range(_SING_BASE_MS, end, SING_FRAME_STEP_MS), end}))
    return ThumbnailClip(track=track, style=clip_style, logical_size=logical, dpr=dpr,
                         times_ms=times, duration_ms=end + 2000)


def sung_time_at(phase: float, total_ms: int) -> int:
    return _SING_BASE_MS + round(min(max(phase, 0.0), 1.0) * total_ms)


def singing_clip(style, category: str, key: str, pixel_size: tuple[int, int]) -> ThumbnailClip:
    """The sample lyric sung once with one singing effect applied."""

    overrides, reverse = singing_overrides(style, category, key)
    return sung_lyric_clip(style, pixel_size, lead_ms=SING_LEAD_MS, tail_ms=SING_TAIL_MS, reverse=reverse,
                           **overrides)


def zoom_pulse_clip(style, level: int, peak_pct: int, pixel_size: tuple[int, int], *, lead_ms: int,
                    tail_ms: int, font_px: float) -> ThumbnailClip:
    """Whole-character zoom with one easing level and peak."""

    return sung_lyric_clip(style, pixel_size, lead_ms=lead_ms, tail_ms=tail_ms, font_px=font_px,
                           karaoke_anim="zoom_pulse", zoom_pulse_curve_level=int(level),
                           zoom_pulse_peak_pct=int(peak_pct))


# Lit indicator preview: hold, a countdown over [0.08, 0.72), then singing.
LIT_CYCLE_MS = 3200
LIT_FRAME_STEP_MS = 40
_LIT_BASE_MS = 1000


def lit_time_at(phase: float) -> int:
    return _LIT_BASE_MS + round(min(max(phase, 0.0), 1.0) * LIT_CYCLE_MS)


def lit_clip(style, category: str, key: str, pixel_size: tuple[int, int], *, font_px: float = 20.0) -> ThumbnailClip:
    """Countdown lamps extinguishing before the sample lyric starts singing."""

    first = lit_time_at(0.72)
    track = sample_lyric_track(first, display_start_ms=_LIT_BASE_MS,
                               display_end_ms=first + ANIMATION_PREVIEW_SING_DURATION_MS + 500)
    overrides = {"lit_enabled": True, "signals_duration_ms": first - lit_time_at(0.08),
                 "lit_time_offset_ms": 0, "lit_waiting_time_ms": 0}
    overrides["lit_style" if category == "lit_style" else "lit_transition_mode"] = key
    clip_style = thumbnail_style(style, entry_anim="none", exit_anim="none",
                                 image_path="", wave_pct=0, wipe_shine_pct=0, sing_fx_extra=(), **overrides)
    logical, dpr = thumbnail_logical_size(clip_style, pixel_size, font_px=font_px)
    end = lit_time_at(1.0)
    return ThumbnailClip(track=track, style=clip_style, logical_size=logical, dpr=dpr,
                         times_ms=tuple(sorted({*range(_LIT_BASE_MS, end, LIT_FRAME_STEP_MS), end})),
                         duration_ms=end + 8000)


# Role/font sample: one character with its reading, half sung.
FONT_SAMPLE_TEXT = {"japanese": ("人", "ひと"), "latin": ("LinK", "リンク")}
_FONT_SAMPLE_START_MS = 1000
_FONT_SAMPLE_END_MS = 2000
FONT_SAMPLE_TIME_MS = (_FONT_SAMPLE_START_MS + _FONT_SAMPLE_END_MS) // 2


def font_sample_clip(style, script: str, dpr: float, *, sample: tuple[str, str] | None = None) -> ThumbnailClip:
    """The role sample at the moment its wipe crosses the middle.

    The sample is one timing cell and one reading group, so main text and
    reading both show the before and after looks side by side. Keep the
    glyph paints, outlines, shadow and glow. Exclude scene effects from
    both the displayed frames and the masks derived from this clip.
    """
    text, reading = sample or FONT_SAMPLE_TEXT["latin" if script == "latin" else "japanese"]
    start, end = _FONT_SAMPLE_START_MS, _FONT_SAMPLE_END_MS
    line = TimingLine(chars=[TimingChar(text, start)], end_ms=end, track_line_index=0,
                      display_start_override_ms=0, display_end_override_ms=end + 1000)
    ruby = RubyAnnotation(text, reading, pos_start_ms=start, pos_end_ms=end, reading_parts=[reading],
                          target_line_index=0, target_char_start=0, target_char_end=1)
    track = TimingTrack(lines=[line], rubies=[ruby])
    clip_style = thumbnail_style(
        style, line_band_enabled=False, entry_anim="none", exit_anim="none",
        entry_fx="none", exit_fx="none", sing_fx="none", karaoke_anim="none",
        karaoke_stroke_flash=False, scanline_enabled=False, scanline_effect="none",
        post_filter_enabled=False,
    )
    size = max(float(getattr(style, "font_size_px", 0) or 0), 1.0)
    logical = (max(round(size * (2.5 + 1.5 * len(text))), 1), max(round(size * 4), 1))
    return ThumbnailClip(track=track, style=clip_style, logical_size=logical, dpr=dpr,
                         times_ms=(FONT_SAMPLE_TIME_MS,), duration_ms=end + 2000)


LINE_BAND_TIME_MS = 1000
_LINE_BAND_ORIGIN_MS = 2000
LINE_BAND_PREVIEW_MAX = (840, 240)


def line_band_clip(style) -> ThumbnailClip:
    """The sample lyric on its line band, before it starts singing.

    The band is drawn around the lyric exactly as in the final video (paddings,
    caps, tint, stroke, shadow and glow); motion effects stay off. The canvas
    only has to hold the band: the result is cropped to the drawn pixels.
    """
    track = sample_lyric_track(_LINE_BAND_ORIGIN_MS, display_start_ms=0,
                               display_end_ms=_LINE_BAND_ORIGIN_MS + SING_TOTAL_MS)
    clip_style = thumbnail_style(style, entry_anim="none", exit_anim="none", karaoke_anim="none",
                                 karaoke_stroke_flash=False, scanline_enabled=False, sing_fx="none",
                                 post_filter_enabled=False)
    size = max(float(getattr(style, "font_size_px", 0) or 0), 1.0)
    effect = max((int(getattr(style, f"line_band_{kind}_size_px", 0) or 0)
                  for kind in ("shadow", "stroke", "glow")), default=0)
    effect += abs(int(getattr(style, "line_band_shadow_distance_px", 0) or 0))
    # Leave room for the unscaled text and for the band's off-center margins.
    scale = max(1.0, clamp_line_band_scale_pct(style.line_band_scale_pct) / 100)
    left, right = int(style.line_band_pad_left_px), int(style.line_band_pad_right_px)
    top, bottom = int(style.line_band_pad_top_px), int(style.line_band_pad_bottom_px)
    pad_x = scale * max(left + right, 0) + abs(left - right)
    pad_y = scale * max(top + bottom, 0) + abs(top - bottom) + 2 * abs(int(style.line_band_offset_y_px))
    width = scale * size * (len(ANIMATION_PREVIEW_LYRIC) + 2) + pad_x + 4 * effect
    height = scale * size * 4 + pad_y + 4 * effect
    band_height = scale * size * 1.5 + pad_y
    dpr = min(LINE_BAND_PREVIEW_MAX[0] / width, LINE_BAND_PREVIEW_MAX[1] / band_height, 2.0)
    return ThumbnailClip(track=track, style=clip_style, logical_size=(max(round(width), 1), max(round(height), 1)),
                         dpr=max(dpr, 0.02), times_ms=(LINE_BAND_TIME_MS,),
                         duration_ms=_LINE_BAND_ORIGIN_MS + SING_TOTAL_MS)


__all__ = [
    "LINE_BAND_TIME_MS", "line_band_clip",
    "AnimationLoop", "FRAME_STEP_MS", "SINGING_CATEGORIES", "SING_TOTAL_MS", "THUMBNAIL_FONT_PX",
    "FONT_SAMPLE_TIME_MS", "animation_clip", "animation_loop", "font_sample_clip", "lit_clip", "lit_time_at", "sing_time_at", "singing_clip",
    "singing_overrides", "sung_lyric_clip", "sung_time_at", "zoom_pulse_clip",
]


# Audio visualizer previews: the sample loop minus the fade at both ends.
VISUALIZER_THUMB_TIMES = tuple(range(400, 3600, 40))
VISUALIZER_THUMB_SIZE = (256, 144)


def visualizer_clip(config, features, pixel_size: tuple[int, int] = VISUALIZER_THUMB_SIZE) -> ThumbnailClip:
    """One preset on the synthetic sample music, at thumbnail size."""
    from krok_helper.subtitle_render.domain.models import Style
    from krok_helper.subtitle_render.engine.visualizer.scene import VisualizerScene

    shown = replace(config.normalized(), enabled=True, cover_image="", show_progress=False, show_song_info=False)
    scene = VisualizerScene(config=shown, features=features, start_ms=0, end_ms=features.duration_ms)
    return ThumbnailClip(track=TimingTrack(), style=thumbnail_style(Style()), logical_size=pixel_size, dpr=1.0,
                         times_ms=VISUALIZER_THUMB_TIMES, duration_ms=max(features.duration_ms, 1),
                         audio_visualizer=scene.to_ir())
