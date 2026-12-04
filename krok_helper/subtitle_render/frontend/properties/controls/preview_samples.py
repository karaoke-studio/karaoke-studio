"""Sample lyric shared by every property-panel preview.

Kept free of renderer imports so both the legacy Painter mocks and the Skia
thumbnail pipeline use the same rhythm.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from krok_helper.subtitle_render.domain.timing import (
    RubyAnnotation,
    TimingChar,
    TimingLine,
    TimingTrack,
)


ANIMATION_PREVIEW_LYRIC = "渇いた 心で駆け抜ける"


@dataclass(frozen=True)
class SampleSingChar:
    """One timed character in the shared singing preview lyric (from God knows... line 1).

    All timestamps are normalized relative to the first character's start (0 ms)
    so every singing-effect hover preview (zoom pulse, karaoke wipe, scanline,
    sing particles, stroke flash, etc.) shares the exact same musical rhythm.
    """

    char: str
    checkpoints_ms: tuple[int, ...] = ()
    end_ms: Optional[int] = None
    ruby: str = ""

    @property
    def start_ms(self) -> Optional[int]:
        return self.checkpoints_ms[0] if self.checkpoints_ms else None

    @property
    def is_sung(self) -> bool:
        return bool(self.checkpoints_ms) and self.end_ms is not None and self.end_ms > self.checkpoints_ms[0]


# Derived directly from the user's timed SUG lyric (offset by -24074 ms):
# 「渇(かわ)いた 心(こころ)で駆(か)け抜(ぬ)ける」— total singing span 0..5561 ms.
ANIMATION_PREVIEW_SING_CHARS: tuple[SampleSingChar, ...] = (
    SampleSingChar("渇", (0, 468), 710, "かわ"),
    SampleSingChar("い", (710,), 917),
    SampleSingChar("た", (917,), 1677),
    SampleSingChar(" ", (), None),
    SampleSingChar("心", (2607, 2839, 3067), 3273, "こころ"),
    SampleSingChar("で", (3273,), 3507),
    SampleSingChar("駆", (3507,), 3730, "か"),
    SampleSingChar("け", (3730,), 4239),
    SampleSingChar("抜", (4239,), 4484, "ぬ"),
    SampleSingChar("け", (4484,), 4727),
    SampleSingChar("る", (4727,), 5561),
)
ANIMATION_PREVIEW_SING_DURATION_MS = 5561


def sample_lyric_track(
    origin_ms: int,
    *,
    display_start_ms: Optional[int] = None,
    display_end_ms: Optional[int] = None,
) -> TimingTrack:
    """The sample lyric as a one-line track whose first character sings at ``origin_ms``.

    Readings keep their sampled mora checkpoints, so a renderer wipes the ruby
    the way the preview rhythm describes. Optional display bounds pin the
    line's on-screen window for entry and exit demonstrations.
    """

    chars: list[TimingChar] = []
    rubies: list[RubyAnnotation] = []
    previous_end = 0
    for index, spec in enumerate(ANIMATION_PREVIEW_SING_CHARS):
        start = spec.start_ms if spec.start_ms is not None else previous_end
        chars.append(TimingChar(spec.char, origin_ms + start))
        if spec.end_ms is not None:
            previous_end = spec.end_ms
        if spec.ruby and spec.checkpoints_ms:
            parts = _ruby_parts(spec.ruby, len(spec.checkpoints_ms))
            rubies.append(RubyAnnotation(
                kanji=spec.char,
                reading=spec.ruby,
                reading_part_ms=[at - spec.checkpoints_ms[0] for at in spec.checkpoints_ms[1:len(parts)]],
                pos_start_ms=origin_ms + spec.checkpoints_ms[0],
                pos_end_ms=origin_ms + (spec.end_ms if spec.end_ms is not None else spec.checkpoints_ms[0]),
                reading_parts=parts,
                target_line_index=0,
                target_char_start=index,
                target_char_end=index + 1,
            ))
    line = TimingLine(
        chars=chars,
        end_ms=origin_ms + ANIMATION_PREVIEW_SING_DURATION_MS,
        track_line_index=0,
        display_start_override_ms=display_start_ms,
        display_end_override_ms=display_end_ms,
    )
    return TimingTrack(lines=[line], rubies=rubies)


def _ruby_parts(reading: str, checkpoints: int) -> list[str]:
    """Split a reading into one part per checkpoint; the last part keeps the rest."""

    count = max(1, min(checkpoints, len(reading)))
    return [*reading[:count - 1], reading[count - 1:]]
