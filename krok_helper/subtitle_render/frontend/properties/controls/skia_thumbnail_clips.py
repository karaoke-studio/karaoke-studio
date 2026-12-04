"""Sample clips the property-panel thumbnails render with Skia.

Each builder turns one preview loop (its phase schedule) into a one-line
project and the timestamps worth drawing. Loop phases map linearly onto clip
time, so a canvas asks ``frame(clip_time(phase))`` while its timer runs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from krok_helper.subtitle_render.domain.timing import visual_direction_field
from krok_helper.subtitle_render.native.skia_thumbnails import (
    ThumbnailClip, thumbnail_logical_size, thumbnail_style,
)
from .preview_samples import ANIMATION_PREVIEW_SING_DURATION_MS, sample_lyric_track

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
    clip_style = thumbnail_style(style, **overrides)
    logical, dpr = thumbnail_logical_size(clip_style, pixel_size, font_px=THUMBNAIL_FONT_PX)
    return ThumbnailClip(track=track, style=clip_style, logical_size=logical, dpr=dpr,
                         times_ms=loop.times(), duration_ms=clip_end + 1000)


__all__ = ["AnimationLoop", "FRAME_STEP_MS", "THUMBNAIL_FONT_PX", "animation_clip", "animation_loop"]
