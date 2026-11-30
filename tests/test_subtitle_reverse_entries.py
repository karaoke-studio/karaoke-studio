"""对照真实歌词入场与倒放退场，覆盖整行画面、唱字时钟和压缩时间窗。"""
from dataclasses import replace

import numpy as np
import pytest
from PyQt6.QtGui import QImage

from krok_helper.subtitle_render.domain.timing import LineAnimationOverride, VISUAL_EXIT_LABELS
from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
from krok_helper.subtitle_render.engine.painter import paint_frame
from krok_helper.subtitle_render.engine.render.effects.visual_exit import entry_reverse_phase, exit_progress
from krok_helper.subtitle_render.native.protocol import gpu_unsupported_features
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_outline_ruby import upper_ir
from test_subtitle_skia_print_filters import application, binary
from test_subtitle_skia_protocol import collect, sample, selection
from test_subtitle_skia_ruby_groups import configure
from test_subtitle_skia_turbulence import annotated_lyric


def test_reverse_phase_handles_clipped_and_missing_entry_margins():
    """只有一百毫秒的入场留白时应在首音归位；无留白与零时长均直接显示。"""
    for t_ms in range(0, 101):
        assert entry_reverse_phase(t_ms, 0, 100, 300) == exit_progress(900 - t_ms, 800, 900, 300)
    assert entry_reverse_phase(200, 200, 200, 300) == 0
    assert entry_reverse_phase(0, 0, 100, 0) == 0
    assert entry_reverse_phase(250, 0, 800, 200) == 0


def test_reverse_wind_keeps_line_direction_and_legacy_fallback():
    """逐行相反风向不能串用布局缓存，旧 Direct2D 在段首覆盖时也需回退。"""
    track, style = sample()
    base = LineAnimationOverride(entry_anim="wind_dissolve", entry_duration_ms=350)
    with layout_pass():
        for direction in ("left", "right", "up"):
            line = replace(track.lines[0], animation_override=replace(base, wind_exit_direction=direction))
            assert style_for_line(style, line).wind_exit_direction == direction
    assert 'line_animation' in gpu_unsupported_features(track, replace(
        style, section_edge_anim_enabled=True, section_head_anim="crystal_shatter"))


# 成对时刻取相同的离散相位；最后一帧再次回拖到 100ms。
TIMES = (0, 40, 100, 160, 200, 4300, 4340, 4400, 4460, 4500, 100)


def mirror_source():
    """固定唱前唱后填色，避免把合法的逐字颜色变化算进入退场像素差异。"""
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "Wind", [(0, "wi"), (2, "nd")])
    return track, replace(style, entry_lead_ms=200, exit_fade_ms=200, scanline_enabled=False,
                          karaoke_colors=replace(style.karaoke_colors, after=style.karaoke_colors.before))


def assert_left_reveals_first(mid, full):
    """只在完整字形的实心区计数，按屏幕左右两侧各自的笔画面积归一化。"""
    ink = full[..., 3] > 128
    _, xs = np.nonzero(ink)
    assert xs.size
    left, right = int(xs.min()), int(xs.max()) + 1
    third = max(1, (right - left) // 3)
    visible = mid[..., 3] > 128
    ratios = []
    for part in (slice(left, left + third), slice(right - third, right)):
        mask = ink[:, part]
        assert mask.any()
        ratios.append(visible[:, part][mask].mean())
    assert ratios[0] > ratios[1] + .30, ratios


def assert_transition_frames(frames, kind):
    """风化、燃烧固定从左显字，另外两种动画仍逐帧核对入退场镜像。"""
    assert not frames[0].any() and not frames[9].any()
    assert frames[2][..., 3].any() and np.any(frames[2] != frames[4])
    assert np.array_equal(frames[2], frames[-1])
    if kind in ("wind_dissolve", "burn_erosion"):
        assert_left_reveals_first(frames[2], frames[4])
    else:
        for index in range(1, 5):
            assert np.array_equal(frames[index], frames[9 - index]), index


@pytest.mark.parametrize("kind", tuple(VISUAL_EXIT_LABELS))
def test_painter_entry_directions_and_mirrored_shapes(qapp, kind):
    """经实际 Painter 入口确认两种定向显字与两种碎片倒放。"""
    track, style = mirror_source()
    style = replace(style, entry_anim=kind, exit_anim=kind, wind_exit_direction="up")
    frames = []
    for t_ms in TIMES:
        canvas = QImage(640, 360, QImage.Format.Format_RGBA8888_Premultiplied)
        canvas.fill(0)
        paint_frame(canvas, track, t_ms, style, duration_ms=5000)
        data = canvas.constBits().asstring(canvas.sizeInBytes())
        frames.append(np.frombuffer(data, dtype=np.uint8).reshape(360, 640, 4))
    assert_transition_frames(frames, kind)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_skia_entry_directions_and_mirrored_shapes(binary, target):
    """两个真实 Skia 后端按同一时间序列出帧，项目可同时指定入场和退场。"""
    track, base = mirror_source()
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, kind in enumerate(VISUAL_EXIT_LABELS, 1):
            style = replace(base, entry_anim=kind, exit_anim=kind, wind_exit_direction="up")
            scene = upper_ir(binary, (track, style), 1)
            line = scene["skia_layout"]["lines"][0]
            expected = {"kind": kind, "duration_ms": 200}
            assert line["visual_entry"] == expected
            if kind == "wind_dissolve":
                expected["direction"] = "up"
            assert line["visual_exit"] == expected
            configure(process, scene)
            frames, _ = collect(process, TIMES, generation=generation)
            assert_transition_frames(frames, kind)


@pytest.mark.parametrize(("layout", "rotation"), (
    ("rtl", 0), ("vertical", 0), ("horizontal", 90), ("horizontal", 180)
))
def test_screen_direction_is_independent_of_writing_axis(binary, layout, rotation):
    """换书写方向或旋转视图后，仍按最终画面横坐标检查左侧先显。"""
    track, base = mirror_source()
    base = replace(base, vertical=layout == "vertical", right_to_left=layout == "rtl",
                   viewport_offset_x=-180 if layout == "vertical" else 0,
                   viewport_rotation_deg=rotation, wind_exit_direction="down")
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        for gen, kind in enumerate(("wind_dissolve", "burn_erosion"), 1):
            configure(process, upper_ir(binary, (track, replace(base, entry_anim=kind)), 1))
            mid, full, replay = collect(process, (100, 200, 100), generation=gen)[0]
            assert_left_reveals_first(mid, full)
            assert np.array_equal(mid, replay)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_mixed_entry_and_exit_keep_original_singing_clock(binary, target):
    """混搭时入场与退场各有自己的时长，实际唱字时仍显示原扫色和注音。"""
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "Wave", [(0, "wa"), (2, "ve")])
    times = [0, 125, 250, 615, 4000, 4300, 615]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        original, _ = collect(process, times)
        mixed = replace(style, entry_anim="burn_erosion", entry_lead_ms=900,
                        exit_anim="digital_dissolve", exit_fade_ms=400)
        scene = upper_ir(binary, (track, mixed), 1)
        line = scene["skia_layout"]["lines"][0]
        assert line["visual_entry"] == {"kind": "burn_erosion", "duration_ms": 250}
        assert line["visual_exit"] == {"kind": "digital_dissolve", "duration_ms": 400}
        configure(process, scene)
        frames, _ = collect(process, times, generation=2)
    assert not frames[0].any() and frames[1].any() and np.any(frames[1] != original[1])
    for index in (2, 3, 4, 6):
        assert np.array_equal(frames[index], original[index])
    assert np.any(frames[5] != original[5])
