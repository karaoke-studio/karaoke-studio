"""在真实 Skia 画面上检查标题聚合、碎裂和自定义显示窗的交叠。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import TitleTimeWindow
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_print_filters import application, binary
from test_subtitle_skia_protocol import collect, sample, selection, solid_title
from test_subtitle_skia_resolved import ir_for
from test_subtitle_skia_ruby_groups import configure


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_crystal_title_reverses_exit_and_keeps_window_priority(binary, target):
    """用相同字色验证时间镜像；两端重叠时仍保留晶片透明度和既有的择窗优先级。"""
    track, style = sample()
    track = replace(track, meta=replace(track.meta, artist="Crystal", offset_ms=5000))
    window = TitleTimeWindow(300, 1000, 200, 200)
    crystal = replace(solid_title(style), entry_effect="crystal_shatter",
                      exit_effect="crystal_shatter", custom_windows=[window])

    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        def frames(title, times):
            """经正常标题序列化配置同一渲染器，逐次读回完整的透明帧。"""
            ir = ir_for(binary, (track, replace(style, title_overlays=[title])), roll_shift_ms=800)
            configure(process, ir)
            return collect(process, times)[0]

        start, early, mid, full, late_mid, late, replay, end = frames(
            crystal, [300, 330, 410, 600, 890, 970, 330, 1000])
        assert not start.any() and not end.any()
        assert early.any() and mid.any() and full.any()
        assert np.array_equal(early, late) and np.array_equal(mid, late_mid)
        assert np.array_equal(early, replay) and not np.array_equal(mid, full)
        fade = frames(replace(crystal, entry_effect="fade"), [410])[0]
        assert not np.array_equal(mid, fade)

        # 显示时长短于淡入、淡出之和时，只按当前占主导的一侧绘制一次晶片。
        long_edges = replace(crystal, custom_windows=[TitleTimeWindow(300, 1000, 600, 600)])
        left, center, right = frames(long_edges, [625, 650, 675])
        assert np.array_equal(left, right) and not np.array_equal(left, center)
        assert np.array_equal(left, frames(replace(crystal, custom_windows=[
            TitleTimeWindow(300, 1450, 600, 0)]), [625])[0])
        # 第二个无淡变窗口在交叠区完全可见，应该决定标题的最终画面。
        priority = replace(long_edges, custom_windows=[*long_edges.custom_windows, TitleTimeWindow(580, 900, 0, 0)])
        assert np.array_equal(frames(priority, [650])[0], full)
