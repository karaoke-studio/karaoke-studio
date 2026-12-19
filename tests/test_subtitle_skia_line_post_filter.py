"""用真正的字幕帧核对同行覆盖、相邻行继承和独立的触发时钟。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride, PostFilterEntry, TimingChar
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_outline_ruby import upper_ir
from test_subtitle_skia_protocol import application, binary, collect, sample, selection
from test_subtitle_skia_resolved import ir_for
from test_subtitle_skia_ruby_groups import configure
from post_filter_fixture import edit_line_filter, line_filter, with_post_filter


@pytest.mark.parametrize("target", ["raster", "gpu"])
@pytest.mark.parametrize("appearance", ["auto", "role", "custom"])
def test_volume_bars_share_the_line_filter_stack(binary, application, target, appearance):
    """拉开音量柱与正文的距离，分别检查逐行描边、波纹和全局叠加效果。"""
    track, style = sample()
    boil = PostFilterEntry("line_boil", strength_pct=100)
    wave = PostFilterEntry("wave", strength_pct=100)
    style = replace(style, volume_enabled=True, volume_appearance_mode=appearance,
                    volume_role_name="signal", custom_style_schemes={"signal": SubtitleStyleScheme(font_size_px=48)},
                    volume_column_count=3, volume_offset_x=-66, volume_size=55, volume_flash_times=0,
                    post_filter_enabled=True, post_filters=(boil, wave))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(generation, override):
            line = replace(track.lines[0], post_filter_override=override)
            ir = ir_for(binary, (replace(track, lines=[line]), style))
            split = round(ir["skia_layout"]["lines"][0]["volume_signal_anchor"][0]) - 33
            configure(process, ir)
            frames, _ = collect(process, [300, 1000, 300], generation)
            assert np.array_equal(frames[0], frames[2])
            return np.stack(frames[:2])[:, :, :split]

        plain = render(1, LinePostFilterOverride())
        outlined = render(2, LinePostFilterOverride(filters=(boil,)))
        warped = render(3, LinePostFilterOverride(filters=(wave,)))
        combined = render(4, None)

    for base, edge, moved, both in zip(plain, outlined, warped, combined, strict=True):
        alpha = base[..., 3]
        assert np.any(alpha > 128)
        assert np.any((alpha == 0) & (edge[..., 3] > 0))
        # 原位不能再叠一份未变形的柱子。
        assert np.any(moved[..., 3] < alpha)
        assert not np.array_equal(both, moved)
        assert not np.array_equal(both, edge)


def test_filter_edits_reuse_geometry_with_current_settings(binary, monkeypatch):
    """重复使用同一布局缓存时，逐行开关、改预设、恢复继承仍立即反映在完整场景。"""
    from krok_helper.subtitle_render.engine.layout.plan import skia_plan
    from krok_helper.subtitle_render.engine.layout.plan.skia_cache import SkiaLayoutCache
    from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsSession
    from test_subtitle_skia_layout_cache import prepare

    track, style = two_lines()
    turbulence = line_filter(kind="turbulence", strength_pct=75)
    cache, metrics = SkiaLayoutCache(), SkiaTextMetricsSession(binary)
    try:
        prepare(binary, track, style, cache=cache, metrics=metrics)
        for choice in (turbulence, edit_line_filter(turbulence, turbulence_preset="heat_haze"),
                       line_filter(kind="starburst", starburst_mode="twinkle"),
                       LinePostFilterOverride(), None):
            edited = replace(track, lines=[replace(track.lines[0], post_filter_override=choice), track.lines[1]])
            fresh = prepare(binary, edited, style)
            with monkeypatch.context() as patch:
                patch.setattr(skia_plan, "measure_track", lambda *a, **k: pytest.fail("滤镜编辑不应重新测量字形"))
                patch.setattr(skia_plan, "build_track_layout_plan", lambda *a, **k: pytest.fail("滤镜编辑不应重新排版"))
                assert prepare(binary, edited, style, cache=cache, metrics=metrics) == fresh
    finally:
        metrics.close()


def two_lines():
    """两行同时留在画面中，行间距足够宽，使两半画面可以独立对照。"""
    track, style = sample()
    lines = [
        replace(track.lines[0], chars=[TimingChar(c, 550 + i * 200) for i, c in enumerate(text)],
                track_line_index=row, display_start_override_ms=0, display_end_override_ms=3000, end_ms=2000)
        for row, text in enumerate(("Wind", "Wave"))
    ]
    return replace(track, lines=lines), replace(
        style, dual_line_layout=True, line_alignments=["center", "center"],
        line_y_position="center", font_size_px=112, line_gap_px=200,
        sync_entry=False, auto_fill_section_time=False, allow_inter_page_line_overlap=True)


@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_independent_filter_frames_and_inheritance(binary, target):
    """在两行中分别开启和关闭热浪，逐像素对照全局效果，并回拖重取同一帧。"""
    track, style = two_lines()
    heat = line_filter(kind="turbulence", strength_pct=86, param_pct=32, turbulence_preset="heat_haze")
    disabled = LinePostFilterOverride()
    global_heat = with_post_filter(style, post_filter_enabled=True, post_filter_kind="turbulence",
                          post_filter_strength_pct=86, post_filter_param_pct=32,
                          post_filter_turbulence_preset="heat_haze")
    times = [300, 1000, 1000, 300]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def render(generation, look, first, second):
            # 同一进程依次配置多份场景，也能检出上一轮覆盖泄漏到下一次预览。
            lines = [replace(line, post_filter_override=override)
                     for line, override in zip(track.lines, (first, second), strict=True)]
            ir = upper_ir(binary, (replace(track, lines=lines), look), 1)
            encoded = ir["skia_layout"]["lines"]
            for item, expected in zip(encoded, (first, second), strict=True):
                if expected is None:
                    assert "post_filters" not in item
                else:
                    # 覆盖行只携带实际参与渲染的滤镜；明确关闭的行是空列表。
                    assert [(f["kind"], f["trigger"], f["strength_pct"]) for f in item["post_filters"]] == [
                        (f.kind, f.trigger, f.strength_pct) for f in expected.filters]
            configure(process, ir)
            frames, _ = collect(process, times, generation)
            assert np.array_equal(frames[0], frames[-1])
            return frames

        plain = render(1, style, None, None)
        filtered = render(2, global_heat, None, None)
        only_top = render(3, style, heat, None)
        only_bottom = render(4, global_heat, disabled, None)
        during_singing = render(5, style, edit_line_filter(heat, trigger="singing"), None)

    # 按完整歌词的两条墨迹带分割图像，而非假设字号、字体或基线所在像素。
    rows = np.flatnonzero(np.any(plain[1][..., 3] > 24, axis=1))
    gap = np.argmax(np.diff(rows))
    assert rows[gap + 1] - rows[gap] > 10
    split = (rows[gap + 1] + rows[gap]) // 2
    for i in (0, 1):
        assert not np.array_equal(plain[i][:split], filtered[i][:split])
        assert not np.array_equal(plain[i][split:], filtered[i][split:])
        assert np.array_equal(only_top[i][:split], filtered[i][:split])
        assert np.array_equal(only_top[i][split:], plain[i][split:])
        assert np.array_equal(only_bottom[i][:split], plain[i][:split])
        assert np.array_equal(only_bottom[i][split:], filtered[i][split:])
    assert np.array_equal(during_singing[0], plain[0])
    assert np.array_equal(during_singing[1], only_top[1])
