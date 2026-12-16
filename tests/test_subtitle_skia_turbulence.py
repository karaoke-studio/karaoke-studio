"""用实际 Skia 字幕图层检查轻强度扰动、热浪预设与回拖。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import TimingChar
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.domain.timing import RubyAnnotation
from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors
from test_subtitle_skia_print_filters import application, binary, frames, print_font
from test_subtitle_skia_protocol import sample
from post_filter_fixture import with_post_filter


def annotated_lyric(font_family, text, readings):
    """每半秒开始一个字，对照各版本始终使用相同的读音区间和扫色时钟。"""
    track, style = sample()
    step_ms = 500
    start_ms = 250
    chars = [TimingChar(char, start_ms + i * step_ms) for i, char in enumerate(text)]
    line = replace(track.lines[0], chars=chars, end_ms=start_ms + len(chars) * step_ms,
                   track_line_index=0, display_start_override_ms=0, display_end_override_ms=4500)
    rubies = [RubyAnnotation(text[i], reading, pos_start_ms=chars[i].start_ms,
                            pos_end_ms=chars[i].start_ms + step_ms, target_line_index=0,
                            target_char_start=i, target_char_end=i + 1)
              for i, reading in readings]
    base = effective_karaoke_colors(style)
    outline = PaintFill(color="#FF243044")
    sung = PaintFill(mode="gradient_vertical", start_color="#FFFFAE81", end_color="#FFF07969",
                     gradient_space="glyph")
    colors = replace(base,
                     before=replace(base.before, text=PaintFill(color="#FFEDF2FC"), stroke=outline),
                     after=replace(base.after, text=sung, stroke=outline))
    style = with_post_filter(style, font_family=font_family, font_size_px=96, font_weight=600,
                    line_y_position="center", stroke_width_px=3, stroke2_enabled=False,
                    ruby_font_family=font_family, ruby_font_size_px=36, ruby_gap_px=18,
                    ruby_stroke_width_px=1, ruby_stroke2_enabled=False, ruby_colors_follow_main=True,
                    karaoke_colors=colors, wipe_feather_px=9, scanline_enabled=True, scanline_mode="color",
                    scanline_color="#69EDE1", scanline_width_px=16, scanline_glow_px=1,
                    post_filter_strength_pct=25, post_filter_param_pct=50,
                    post_filter_trigger="always")
    return replace(track, lines=[line], rubies=rubies), style


def ink_difference(left, right):
    """只统计可见字幕内，预乘 RGB 或 alpha 至少相差 16 级的像素比例。"""
    ink = np.maximum(left[..., 3], right[..., 3]) > 24
    def premultiplied(pixels):
        values = pixels.astype(np.float32)
        values[:, :3] *= values[:, 3:] / 255.0
        return values
    difference = np.abs(premultiplied(left[ink]) - premultiplied(right[ink]))
    return float(np.mean(difference.max(axis=1) >= 16))


def ruby_split(frame):
    """在注音与正文之间的透明行分割两条墨迹带，避免只检查到大字。"""
    rows = np.flatnonzero((frame[..., 3] > 64).any(axis=1))
    gaps = np.diff(rows)
    largest = int(np.argmax(gaps))
    assert gaps[largest] > 1
    return (rows[largest] + rows[largest + 1]) // 2


def assert_wipe_visible(frame, split):
    """逐字唱到中段时，注音和正文都要有位于左侧的已唱色及右侧的待唱色。"""
    scan_pixels = []
    for band in (frame[:split], frame[split:]):
        opaque = band[..., 3] > 160
        sung = opaque & (band[..., 0] > 205) & (band[..., 2] < 158)
        waiting = opaque & (band[..., :3].min(axis=2) > 195)
        scan = opaque & (band[..., 0] < 150) & (band[..., 1] > 190) & (band[..., 2] > 160)
        scan_pixels.append(int(scan.sum()))
        assert sung.sum() > 3 and waiting.sum() > 3
        assert np.where(sung)[1].mean() < np.where(waiting)[1].mean()
    assert sum(scan_pixels) > 2
    return scan_pixels


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_turbulence_presets_are_distinct_and_seekable_on_ruby_wipe(binary, print_font, target):
    """固定强度 25%，分别验证正文与注音上的实际位移、透明边界和绝对时间采样。"""
    track, style = annotated_lyric("Print Filter Test", "字A字W字i", [(0, "aA"), (2, "Wi"), (4, "fi")])
    bare, = frames(binary, (track, style), target, (1500,))
    split = ruby_split(bare)
    wave_style = with_post_filter(style, post_filter_enabled=True, post_filter_kind="wave")
    wave, = frames(binary, (track, wave_style), target, (1500,))
    variants = {}
    for preset in ("standard", "heat_haze"):
        selected = with_post_filter(wave_style, post_filter_kind="turbulence", post_filter_turbulence_preset=preset)
        present, held, later, replay, hidden = frames(
            binary, (track, selected), target, (1500, 3500, 3800, 1500, 4600))
        variants[preset] = present
        assert_wipe_visible(present, split)
        for band in (slice(None, split), slice(split, None)):
            assert ink_difference(present[band], bare[band]) > .025
            assert ink_difference(present[band], wave[band]) > .025
        assert np.array_equal(present, replay)
        # 唱完后字色已稳定；此时的帧差只能来自仍在演进的形变。
        assert ink_difference(held, later) > .01
        assert not hidden.any()
        assert not present[:8].any() and not present[-8:].any()
        assert not present[:, :8].any() and not present[:, -8:].any()
        zero, = frames(binary, (track, with_post_filter(selected, post_filter_strength_pct=0)), target, (1500,))
        assert np.array_equal(zero, bare)
    assert ink_difference(variants["standard"], variants["heat_haze"]) > .025
