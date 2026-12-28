"""特效舞台上唱的那一行：固定样句，或者歌词里真实的一行。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Hashable

from krok_helper.subtitle_render.domain.line_effects import LineEffects, style_with_line_effects
from krok_helper.subtitle_render.domain.models import Style, style_for_track
from krok_helper.subtitle_render.domain.timing import (
    TimingLine, TimingTrack, line_visible_chars, timing_line_start_ms,
)
from krok_helper.subtitle_render.engine.role_effects import decoration_context_for_row, role_effects_for_line
from krok_helper.subtitle_render.engine.layout.display.section_edges import (
    apply_section_edge_animation, section_edge_line_flags,
)
from krok_helper.subtitle_render.engine.layout.display.signal import signal_head_context
from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
from krok_helper.subtitle_render.engine.layout.line.style import line_end_ms, look_style_for_line
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role_in_layout
from .preview_samples import sample_lyric_track


@dataclass(frozen=True)
class StageLyric:
    """一行歌词，以及它实际套用的样式。逐行设置和布局都已经并进样式。"""

    key: Hashable
    """换成另一行时舞台从头播放，只改样式时接着播放。"""
    style: Style
    track: TimingTrack
    """只有一行，时间沿用原来的。"""

    @property
    def line(self) -> TimingLine:
        return self.track.lines[0]

    @property
    def start_ms(self) -> int:
        return timing_line_start_ms(self.line)

    @property
    def duration_ms(self) -> int:
        return max(line_end_ms(self.line) - self.start_ms, 1)

    def font_size_px(self) -> float:
        """这一行里最大的字号；多角色时各角色可以不同。"""
        roles = {char.role_label for char in self.line.chars}
        return max(float(style_for_role_in_layout(self.style, role).font_size_px or 0) for role in roles)

    def placed(self, sing_ms: int, *, shown_ms: int, gone_ms: int) -> TimingTrack:
        """移到舞台的时间轴上：从 ``sing_ms`` 开始唱，按给定时刻上屏和消失。"""
        delta = sing_ms - self.start_ms

        def moved(value):
            return None if value is None else value + delta

        line = replace(
            self.line,
            chars=[replace(
                char, start_ms=char.start_ms + delta, pause_release_ms=moved(char.pause_release_ms),
                source_span_start_ms=moved(char.source_span_start_ms),
                source_span_end_ms=moved(char.source_span_end_ms),
                checkpoint_ms=char.checkpoint_ms and [at + delta for at in char.checkpoint_ms],
            ) for char in self.line.chars],
            end_ms=moved(self.line.end_ms),
            display_start_override_ms=shown_ms, display_end_override_ms=gone_ms,
        )
        rubies = [
            # 起止都是 0 表示不限时间，不能移。
            replace(ruby, pos_start_ms=ruby.pos_start_ms + delta, pos_end_ms=ruby.pos_end_ms + delta)
            if ruby.pos_start_ms or ruby.pos_end_ms else ruby
            for ruby in self.track.rubies
        ]
        return TimingTrack(lines=[line], rubies=rubies)


def sample_lyric(style: Style, role: str = "", *, reverse: bool = False) -> StageLyric:
    """固定的样句，可以套用一个角色的样式。"""
    track = sample_lyric_track(0)
    for char in track.lines[0].chars:
        char.role_label = role or None
    track.lines[0].wipe_reverse = reverse
    return StageLyric("sample", style, track)


def has_lyric(track: TimingTrack, row: int) -> bool:
    return 0 <= row < len(track.lines) and bool(line_text(track, row))


def line_text(track: TimingTrack, row: int) -> str:
    return "".join(char.text for char in line_visible_chars(track.lines[row])).strip()


def line_lyric(style: Style, track: TimingTrack, row: int, effects: LineEffects) -> StageLyric:
    """歌词里的一行。``effects`` 取正在编辑的值，可以比写回工程的更新。"""
    source = track.lines[row]
    style = style_for_track(style, track)
    with layout_pass():
        signal_heads = signal_head_context(track, style) or ()
        first_page, last_page = section_edge_line_flags(track, style) or ((), ())
    look = apply_section_edge_animation(look_style_for_line(style, source), row in first_page, row in last_page)
    look = style_with_line_effects(look, effects)
    # 舞台把行设置并入样式后会清空行上的覆盖标记。先按成片的优先级处理对应角色。
    if effects.animation is not None:
        schemes = dict(look.custom_style_schemes)
        for name in {char.role_label for char in source.chars}:
            scheme = schemes.get(name)
            if scheme and scheme.role_effects is not None:
                schemes[name] = replace(scheme, role_effects=role_effects_for_line(scheme.role_effects, effects.animation))
        look = replace(look, custom_style_schemes=schemes)
    # 音量柱和指示灯只挂在段首或单独打开的行上，其余的行成片里也看不到。
    volume = row in signal_heads if effects.volume is None else effects.volume
    lit = row in signal_heads if effects.lit is None else effects.lit
    look = replace(
        look, volume_enabled=look.volume_enabled and volume,
        lit_enabled=look.lit_enabled and (volume if look.lit_style == "volume" else lit),
    )
    line = replace(
        source, track_line_index=0, layout_index=0, singer_id=None, wipe_reverse=effects.wipe_reverse,
        decoration_context=decoration_context_for_row(track, look, row),
        animation_override=None, post_filter_override=None, volume_head_override=None, lit_head_override=None,
    )
    index = row if source.track_line_index is None else source.track_line_index
    start, end = timing_line_start_ms(source), line_end_ms(source)
    rubies = [
        ruby if ruby.target_line_index is None else replace(ruby, target_line_index=0) for ruby in track.rubies
        if (ruby.target_line_index == index if ruby.target_line_index is not None
            else ruby.pos_start_ms == ruby.pos_end_ms == 0 or (ruby.pos_start_ms < end and ruby.pos_end_ms > start))
    ]
    return StageLyric(("line", row), look, TimingTrack(lines=[line], rubies=rubies))


__all__ = ["StageLyric", "has_lyric", "line_lyric", "line_text", "sample_lyric"]
