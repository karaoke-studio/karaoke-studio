"""横排正文、假名与罗马音的阴影在每个字唱完时必须完全切换到后态。"""
from dataclasses import replace
import sys

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.native.backend import NativeRendererProcess
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_horizontal_ruby_glow import role_sample
from test_subtitle_skia_protocol import application, binary, collect, selection
from test_subtitle_skia_resolved import ir_for


def shadow_sample(animated):
    """两个阶段使用异侧偏移和半透明阴影，保证残留前态的像素可观测。"""
    track, style = role_sample(animated)
    colors = style.karaoke_colors
    colors = replace(colors, before=replace(colors.before, shadow=PaintFill(color="#B0BD476E")),
                     after=replace(colors.after, shadow=PaintFill(color="#907C8DD7")))
    decoration = {"decoration_before_sync": False}
    for prefix in ("", "ruby_"):
        for field, value in (("decoration_kind", "shadow"), ("decoration_kind_before", "shadow"),
                             ("shadow_offset_x", 5), ("shadow_offset_y", 4),
                             ("shadow_before_offset_x", -6), ("shadow_before_offset_y", 3),
                             ("shadow_blur_px", 1)):
            decoration[prefix + field] = value
    roles = {name: replace(role, karaoke_colors=colors, ruby_karaoke_colors=colors, **decoration)
             for name, role in style.custom_style_schemes.items()}
    return track, replace(style, custom_style_schemes=roles, lower_ruby_enabled=True)


def regions_for(line):
    """用原生排版坐标取字形与阴影边缘；样句中的全角空格分隔两个角色。"""
    def region(units):
        edges = []
        for unit in units:
            left, top, right, bottom = unit["metrics"]["ink"]
            x, y = unit["origin_x"], unit["baseline_y"]
            edges.append((x + left, y + top, x + right, y + bottom))
        left, top, right, bottom = zip(*edges)
        return np.s_[max(0, int(min(top)) - 4):int(max(bottom)) + 5,
                     max(0, int(min(left)) - 5):int(max(right)) + 6]

    regions = {("body", i): region([line["cells"][i]]) for i in (0, 2, 4)}
    for group in line["ruby_groups"]:
        lane = "lower" if group.get("lower") else "upper"
        regions[lane, group["style_cell"]] = region(group["units"])
    return regions


@pytest.mark.parametrize("target,change", [
    ("gpu", "color"), ("raster", "color"),
    ("gpu", "material"), ("raster", "material"),
    pytest.param("d2d", "color", marks=pytest.mark.skipif(sys.platform != "win32", reason="Windows Direct2D GPU")),
])
@pytest.mark.parametrize("animated", [False, True], ids=["static", "singing-animation"])
def test_horizontal_shadow_uses_only_the_current_phase(application, binary, target, change, animated):
    """M2 唱完时 Main 下一字仍未开始；此时完全移除 M2 前态，并保留其后态。"""
    track, style = shadow_sample(animated)
    ir = ir_for(binary, (track, style))
    regions = regions_for(ir["skia_layout"]["lines"][0])
    assert set(regions) == {(lane, i) for lane in ("body", "upper", "lower") for i in (0, 2, 4)}
    # M2「空」为 920–1180 ms，最后一个 Main「月」在 1440 ms 才开始。
    clocks = (800, 1180, 1700, 800)

    def frames(appearance):
        if target == "d2d":
            from test_subtitle_render_gpu_backend import _render_g1_frames

            # Direct2D 使用生产 sidecar 的硬件渲染入口，与 Skia 对照使用相同尺寸和时钟。
            with NativeRendererProcess() as renderer:
                _, raw = _render_g1_frames(renderer, appearance, clocks, force_warp=False,
                                           track=track, width=640, height=360)
            result = [np.frombuffer(frame, np.uint8).reshape(360, 640, 4) for frame in raw]
        else:
            with SkiaRendererProcess(binary, selection=selection(target)) as renderer:
                renderer.configure(track, appearance, width=640, height=360, fps=60, duration_ms=2200)
                result, _ = collect(renderer, clocks)
        assert np.array_equal(result[0], result[-1])
        return result[:-1]

    original = frames(style)
    roles = style.custom_style_schemes
    for field, lanes in (("karaoke_colors", ("body",)), ("ruby_karaoke_colors", ("upper", "lower"))):
        palette = getattr(roles["M2"], field)
        for phase in ("before", "after"):
            # 每次只改 M2 某个阶段的一支笔，同一帧的其他参数保持完全相同。
            old = getattr(palette, phase)
            shadow = (replace(old.shadow, mode="material", material_kind="flowing_ice", gradient_space="glyph")
                      if change == "material" else replace(old.shadow, color=old.shadow.color[:3] + "2BE84D"))
            state = replace(old, shadow=shadow)
            modified = replace(roles["M2"], **{field: replace(palette, **{phase: state})})
            actual = frames(replace(style, custom_style_schemes={**roles, "M2": modified}))
            for ms, base, changed in zip(clocks[:-1], original, actual, strict=True):
                diff = np.any(changed != base, axis=2)
                if (phase == "before") != (ms < 1180):
                    assert not diff.any(), (field, phase, ms)
                else:
                    for lane in lanes:
                        assert diff[regions[lane, 2]].any(), (field, phase, ms, lane)
                    for (lane, owner), area in regions.items():
                        if owner != 2:
                            assert not diff[area].any(), (field, phase, ms, lane, owner)
