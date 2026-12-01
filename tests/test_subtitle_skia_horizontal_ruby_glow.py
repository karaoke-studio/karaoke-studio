"""横排多角色的注音发光必须按每个读音的走字阶段独立取样。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import RubyAnnotation, SubtitleStyleScheme, TimingChar
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from skia_cute_fixture import cute_lyric_sample
from test_subtitle_skia_font_slots import application, binary
from test_subtitle_skia_protocol import collect, selection
from test_subtitle_skia_resolved import ir_for


def role_sample(animated):
    """三个带注音的字按 Main、M2、Main 排列；空格隔开相邻笔画和光晕。"""
    track, style = cute_lyric_sample(False)
    labels = ("Main", None, "M2", None, "Main")
    chars = [TimingChar(text, 400 + i * 260, role_label=labels[i])
             for i, text in enumerate("星　空　月")]
    line = replace(track.lines[0], chars=chars, end_ms=1700, display_end_override_ms=2200)
    readings = [RubyAnnotation(chars[i].text, kana, pos_start_ms=chars[i].start_ms,
                               pos_end_ms=chars[i].start_ms + 260, target_line_index=0,
                               target_char_start=i, target_char_end=i + 1)
                for i, kana in ((0, "ほし"), (2, "そら"), (4, "つき"))]
    colors = style.karaoke_colors
    role = SubtitleStyleScheme(
        ruby_colors_follow_main=False, ruby_decoration_kind="glow", ruby_decoration_kind_before="glow",
        ruby_glow_before_radius_px=3, ruby_glow_after_radius_px=4,
        ruby_karaoke_colors=replace(colors,
                                    before=replace(colors.before, glow=PaintFill(color="#A0428F")),
                                    after=replace(colors.after, glow=PaintFill(color="#3489D0"))),
    )
    style = replace(style, font_size_px=76, ruby_font_size_px=28, ruby_gap_px=12,
                    sing_fx="none", scanline_enabled=False, post_filter_enabled=False,
                    custom_style_schemes={"Main": role, "M2": role},
                    ruby_decoration_kind="glow", ruby_decoration_kind_before="glow",
                    entry_anim="char_fade" if animated else "none",
                    exit_anim="spin_flip" if animated else "none",
                    karaoke_anim="utopia" if animated else "none",
                    lower_ruby_enabled=not animated, lower_ruby_follow_upper=True, lower_ruby_gap_px=20,
                    _lower_romaji_options=(False, False, False, False))
    return replace(track, lines=[line], rubies=readings), style


def change_glow(style, role_name, phase, parameter):
    """每次只改一个角色、一个阶段的一项参数，另一阶段作为负对照。"""
    roles = dict(style.custom_style_schemes)
    role = roles[role_name]
    if parameter == "color":
        colors = role.ruby_karaoke_colors
        state = replace(getattr(colors, phase), glow=PaintFill(color="#00F638"))
        roles[role_name] = replace(role, ruby_karaoke_colors=replace(colors, **{phase: state}))
    else:
        roles[role_name] = replace(role, **{f"ruby_glow_{phase}_radius_px": 8})
    return replace(style, custom_style_schemes=roles)


def reading_regions(binary, track, style):
    """按原生布局的墨迹外框截取三条注音，在上、下两个通道各自比较。"""
    groups = ir_for(binary, (track, style))["skia_layout"]["lines"][0]["ruby_groups"]
    regions = {}
    for group in groups:
        owner = group["style_cell"]
        if owner not in (0, 2, 4):
            continue
        boxes = []
        for unit in group["units"]:
            x, y = unit["origin_x"], unit["baseline_y"]
            left, top, right, bottom = unit["metrics"]["ink"]
            boxes.append((x + left, y + top, x + right, y + bottom))
        left, top, right, bottom = zip(*boxes)
        region = np.s_[max(0, int(min(top)) - 3):int(max(bottom)) + 4,
                       max(0, int(min(left)) - 3):int(max(right)) + 4]
        regions[bool(group.get("lower")), owner] = region
    return regions


@pytest.mark.parametrize("target", ["gpu", "raster"])
@pytest.mark.parametrize("animated", [True, False], ids=["animated-upper", "static-upper-and-lower"])
def test_horizontal_role_glows_are_independent_by_phase(application, binary, target, animated):
    """验证改色和改半径都只影响对应注音；回拖后另一阶段和两侧角色逐像素不变。"""
    track, style = role_sample(animated)
    regions = reading_regions(binary, track, style)
    channels = [False] if animated else [False, True]
    assert set(regions) == {(lower, owner) for lower in channels for owner in (0, 2, 4)}

    def frames(appearance):
        # 800 ms 在 M2 开唱前，1500 ms 已唱完；逆序回拖应精确复现走字前一帧。
        with SkiaRendererProcess(binary, selection=selection(target)) as renderer:
            renderer.configure(track, appearance, width=640, height=360, fps=60, duration_ms=2200)
            result, _ = collect(renderer, [800, 1500, 800])
        assert np.array_equal(result[0], result[2])
        return result[:2]

    baseline = frames(style)
    for region in regions.values():
        assert all(image[region][..., 3].max() > 32 for image in baseline)
    for phase_index, phase in enumerate(("before", "after")):
        for parameter in ("color", "radius"):
            changed = frames(change_glow(style, "M2", phase, parameter))
            for index, (original, actual) in enumerate(zip(baseline, changed)):
                for key, region in regions.items():
                    differs = not np.array_equal(original[region], actual[region])
                    assert differs == (key[1] == 2 and index == phase_index), (phase, parameter, key, index)
