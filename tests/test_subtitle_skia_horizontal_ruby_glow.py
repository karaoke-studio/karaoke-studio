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


def ink_region(units, pad=3):
    boxes = []
    for unit in units:
        x, y = unit["origin_x"], unit["baseline_y"]
        left, top, right, bottom = unit["metrics"]["ink"]
        boxes.append((x + left, y + top, x + right, y + bottom))
    left, top, right, bottom = zip(*boxes)
    return np.s_[max(0, int(min(top)) - pad):int(max(bottom)) + pad + 1,
                 max(0, int(min(left)) - pad):int(max(right)) + pad + 1]


def reading_regions(line):
    """按原生布局的墨迹外框截取三条注音，在上、下两个通道各自比较。"""
    return {(bool(group.get("lower")), group["style_cell"]): ink_region(group["units"])
            for group in line["ruby_groups"] if group["style_cell"] in (0, 2, 4)}


@pytest.mark.parametrize("target", ["gpu", "raster"])
@pytest.mark.parametrize("animated", [True, False], ids=["animated-upper", "static-upper-and-lower"])
def test_horizontal_role_glows_are_independent_by_phase(application, binary, target, animated):
    """验证改色和改半径都只影响对应注音；回拖后另一阶段和两侧角色逐像素不变。"""
    track, style = role_sample(animated)
    regions = reading_regions(ir_for(binary, (track, style))["skia_layout"]["lines"][0])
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


def split_paint(scope, position, angle=90, first="#FF2200", second="#00EE33"):
    return PaintFill(mode="split_vertical", color="#0030FF", gradient_space=scope, gradient_angle_deg=angle,
                     split_stops=[(0, first), (position, second), (100, second)])


def decoration_palette(colors, layer, paint, sung=None):
    return replace(colors, before=replace(colors.before, **{layer: paint}),
                   after=replace(colors.after, **{layer: sung or paint}))


def decoration_frames(renderer, track, style):
    renderer.configure(track, style, width=640, height=360, fps=60, duration_ms=2200)
    frames, _ = collect(renderer, [200, 1800])
    return frames


@pytest.mark.parametrize("layer", ["glow", "shadow"])
def test_split_reading_decoration_uses_glyph_or_role_line_bounds(binary, layer):
    # 两端是同一角色，横向分界在 35% 到 65% 之间移动时不会扫过整行的两端，
    # 但在单字模式会扫过两端每个假名和罗马字的内部。
    track, style = role_sample(False)
    role = replace(style.custom_style_schemes["Main"], ruby_decoration_kind=layer, ruby_decoration_kind_before=layer,
                   ruby_shadow_offset_x=4, ruby_shadow_offset_y=5, ruby_shadow_before_offset_x=4,
                   ruby_shadow_before_offset_y=5)
    regions = reading_regions(ir_for(binary, (track, style))["skia_layout"]["lines"][0])
    with SkiaRendererProcess(binary, selection=selection("raster")) as renderer:
        for scopes in (("glyph", "line"), ("line", "glyph")):
            frames = []
            for position in (35, 65):
                paints = [split_paint(scope, position, angle=0) for scope in scopes]
                colors = decoration_palette(role.ruby_karaoke_colors, layer, *paints)
                roles = {**style.custom_style_schemes, "Main": replace(role, ruby_karaoke_colors=colors)}
                frames.append(decoration_frames(renderer, track, replace(style, custom_style_schemes=roles)))
            for scope, frame35, frame65 in zip(scopes, *frames):
                for (lower, owner), region in regions.items():
                    differs = not np.array_equal(frame35[region], frame65[region])
                    assert differs == (scope == "glyph" and owner != 2), (scope, layer, lower, owner)


@pytest.mark.parametrize("layer", ["glow", "shadow"])
def test_mixed_default_role_body_decoration_splits_short_glyph_independently(binary, layer):
    track, style = role_sample(False)
    # 句号和首字均用默认样式，中间指定角色以覆盖混合行的默认正文路径。
    chars = [replace(c, role_label=None) for c in track.lines[0].chars]
    chars[2] = replace(chars[2], role_label="M2")
    chars[-1] = replace(chars[-1], text="。")
    track = replace(track, lines=[replace(track.lines[0], chars=chars)], rubies=[])
    style = replace(style, decoration_kind=layer, decoration_kind_before=layer, glow_before_radius_px=6,
                    glow_after_radius_px=6, shadow_offset_x=5, shadow_offset_y=4, shadow_before_offset_x=5,
                    shadow_before_offset_y=4, lower_ruby_enabled=False)
    cell = ir_for(binary, (track, style))["skia_layout"]["lines"][0]["cells"][-1]
    region = ink_region([cell], pad=7)
    with SkiaRendererProcess(binary, selection=selection("raster")) as renderer:
        for scope in ("glyph", "line"):
            frames = []
            for position in (35, 55):
                colors = decoration_palette(style.karaoke_colors, layer, split_paint(scope, position))
                frames.append(decoration_frames(renderer, track, replace(style, karaoke_colors=colors)))
            for frame35, frame55 in zip(*frames):
                differs = not np.array_equal(frame35[region], frame55[region])
                assert differs == (scope == "glyph"), (scope, layer)


@pytest.mark.parametrize("layer", ["text", "glow", "shadow"])
def test_shared_vertical_split_spans_body_and_both_reading_lanes(binary, layer):
    track, style = role_sample(False)
    style = replace(style, ruby_gap_px=48, lower_ruby_gap_px=48, ruby_colors_follow_main=True)
    kind = layer if layer != "text" else "none"
    role = SubtitleStyleScheme(decoration_kind=kind, decoration_kind_before=kind, ruby_colors_follow_main=True,
                               glow_before_radius_px=5, glow_after_radius_px=5, shadow_offset_x=5, shadow_offset_y=0,
                               shadow_before_offset_x=5, shadow_before_offset_y=0)
    roles = {**style.custom_style_schemes, "Main": role}
    style = replace(style, custom_style_schemes=roles)
    line = ir_for(binary, (track, style))["skia_layout"]["lines"][0]
    regions = reading_regions(line)
    top_region = regions[False, 0]
    bottom_region = regions[True, 0]
    body = ink_region(line["cells"][:1], pad=6)
    # 移动分界穿过正文的全部笔画，两条注音各自一直留在同一色带里。
    top_y, bottom_y = top_region[0].start, bottom_region[0].stop

    def percent_in_gap(top, bottom):
        return round(100 * ((top + bottom) / 2 - top_y) / (bottom_y - top_y))

    in_upper_gap = percent_in_gap(top_region[0].stop, body[0].start)
    in_lower_gap = percent_in_gap(body[0].stop, bottom_region[0].start)
    with SkiaRendererProcess(binary, selection=selection("raster")) as renderer:
        def render(position, first="#FF2200", second="#00EE33"):
            paint = split_paint("line", position, first=first, second=second)
            colors = decoration_palette(style.karaoke_colors, layer, paint)
            schemes = {**roles, "Main": replace(role, karaoke_colors=colors)}
            return decoration_frames(renderer, track, replace(style, custom_style_schemes=schemes))

        above, below = render(in_upper_gap), render(in_lower_gap)
        all_first, all_second = render(50, second="#FF2200"), render(50, first="#00EE33")
    for a, b, first, second in zip(above, below, all_first, all_second):
        for region in (top_region, body, bottom_region):
            assert not np.array_equal(first[region], second[region]), (layer, region)
        for image in (a, b):
            assert np.array_equal(image[top_region], first[top_region]), layer
            assert np.array_equal(image[bottom_region], second[bottom_region]), layer
        assert np.array_equal(a[body], second[body]), layer
        assert np.array_equal(b[body], first[body]), layer
