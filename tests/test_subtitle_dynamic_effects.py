"""用正文、注音和独立标题验证新退场与扫字线在真正的 Skia 帧中生效。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import (
    TitleTimeWindow, style_from_dict, style_to_dict, title_overlay_from_dict,
)
from krok_helper.subtitle_render.engine.style.title_semantics import title_overlay_phase
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_outline_ruby import upper_ir
from test_subtitle_skia_print_filters import binary
from test_subtitle_skia_protocol import collect, sample, selection, solid_title
from test_subtitle_skia_ruby_groups import configure
from test_subtitle_skia_turbulence import annotated_lyric, assert_wipe_visible, ruby_split
from test_subtitle_skia_print_filters import print_font  # noqa: F401 - pytest fixtures
from test_subtitle_skia_print_filters import application  # noqa: F401 - pytest fixtures


EXITS = ("wind_dissolve", "burn_erosion", "digital_dissolve", "crystal_shatter")


def test_title_crystal_control_and_overlapping_windows(qapp):
    """存档仅改变所选标题；重叠窗口仍由可见度最高的窗口决定碎裂进度。"""
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    track, style = sample()
    base = solid_title(style)
    older = title_overlay_from_dict({"enabled": True})
    assert older.entry_effect == older.exit_effect == "fade"
    title = replace(base, exit_effect="crystal_shatter", custom_windows=[
        TitleTimeWindow(0, 1000, 0, 400), TitleTimeWindow(700, 1200, 0, 200),
    ])
    panel = PropertyPanel()
    try:
        panel.set_style(replace(style, title_overlays=[title, base]))
        board = panel._title_board
        combo = board.time.exit.effect
        assert combo.currentData() == "crystal_shatter"
        board.select(1)
        assert panel.subtitle_style.title_overlays[1].exit_effect == "fade"
        board.select(0)
        combo.setCurrentIndex(combo.findData("fade"))
        assert panel.subtitle_style.title_overlays[0].exit_effect == "fade"
        combo.setCurrentIndex(combo.findData("crystal_shatter"))
        saved = style_from_dict(style_to_dict(panel.subtitle_style))
        assert [t.exit_effect for t in saved.title_overlays] == ["crystal_shatter", "fade"]
        # 只给第二个标题启用倒放，读回后两个标题仍各自保留出入场。
        board.select(1)
        entry = board.time.entry.effect
        entry.setCurrentIndex(entry.findData("crystal_shatter"))
        saved = style_from_dict(style_to_dict(panel.subtitle_style))
        assert [(t.entry_effect, t.exit_effect) for t in saved.title_overlays] == [
            ("fade", "crystal_shatter"), ("crystal_shatter", "fade")
        ]
        from krok_helper.subtitle_render.engine.style.title_semantics import title_show_specs
        implicit = replace(saved.title_overlays[1], show_mode="custom", custom_windows=[], fade_in_ms=640)
        assert title_show_specs(implicit, track, duration_ms=3000)[0][2:] == (640, 0)
    finally:
        panel.close()
        panel.deleteLater()
    assert title_overlay_phase(title, track, 800) == (1., 1., 0.)
    assert title_overlay_phase(title, track, 1100) == (.5, 1., .5)
    empty = replace(title, custom_windows=[], fade_out_ms=400)
    assert title_overlay_phase(empty, track, 1010, duration_ms=1200) == (.5, 1., .5)
    assert title_overlay_phase(replace(empty, exit_effect="fade"), track, 1010, duration_ms=1200)[0] == 1.


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_dynamic_exits_preserve_wipe_and_animate_after_singing(binary, print_font, target):
    """检查四种退场互异、唱字和注音不提前消失、方块留在原位、回拖结果一致。"""
    track, base = annotated_lyric("Print Filter Test", "字A字W字i", [(0, "aA"), (2, "Wi"), (4, "fi")])
    base = replace(base, exit_fade_ms=1000)
    times = [1500, 3500, 3950, 4501, 3950]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, base), 1))
        bare, _ = collect(process, times)
        split = ruby_split(bare[0])
        assert_wipe_visible(bare[0], split)
        before = bare[2][..., 3]
        assert before.max() == 255
        mids = []
        for gen, effect in enumerate(EXITS, 2):
            look = replace(base, exit_anim=effect)
            ir = upper_ir(binary, (track, look), 1)
            assert ir["skia_layout"]["lines"][0]["visual_exit"]["kind"] == effect
            configure(process, ir)
            result, _ = collect(process, times, generation=gen)
            assert np.array_equal(result[0], bare[0]), effect
            assert np.array_equal(result[1], bare[1]), effect
            assert not result[3].any() and np.array_equal(result[2], result[4])
            frame = result[2]
            ink = frame[..., 3]
            assert ink.max() > 0 and ((before > 160) & (ink < 80)).sum() > 5, effect
            if effect == "digital_dissolve":
                assert not ((ink > 32) & (before < 5)).any()
                assert np.any((ink > 200) & (before > 200))
            elif effect == "crystal_shatter":
                assert ((ink > 32) & (before < 5)).sum() > 5
            elif effect == "burn_erosion":
                hot = (frame[..., 0] > 220) & (frame[..., 2] < 95) & (ink > 120)
                assert hot.any()
            assert all(np.any(frame != earlier) for earlier in mids)
            mids.append(frame)


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_star_drop_and_candles_respect_the_singing_window(binary, print_font, target):
    """250 毫秒后就要开唱，入场必须让位；退场不能提前盖住歌词或读音。"""
    track, style = annotated_lyric("Print Filter Test", "字A字W", [(0, "aA"), (2, "Wi")])
    style = replace(style, post_filter_enabled=False, karaoke_anim="utopia", scanline_shape="guiding_star",
                    entry_anim="none", exit_anim="none")
    look = replace(style, entry_anim="star_drop", entry_lead_ms=1800, exit_anim="candle_out", exit_fade_ms=2250)
    times = [0, 60, 249, 250, 1500, 2249, 2760, 3770, 4500, 60, 3770]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        plain, _ = collect(process, times)
        configure(process, upper_ir(binary, (track, look), 1))
        actual, _ = collect(process, times, generation=2)
    assert not actual[0].any() and not actual[8].any()
    assert actual[1].any() and not np.array_equal(actual[1], plain[1])
    for i in (2, 3, 4, 5):
        assert plain[i].any() and np.array_equal(actual[i], plain[i]), times[i]
    assert not np.array_equal(actual[6], plain[6])
    assert 0 < actual[7][..., 3].sum() < plain[7][..., 3].sum()
    assert np.array_equal(actual[1], actual[9]) and np.array_equal(actual[7], actual[10])


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_pulse_moves_ink_near_the_sweeping_front(binary, print_font, target):
    """能量脉冲要能改变局部笔画轮廓，保留原有扫色与远离锋面的笔画。"""
    track, base = annotated_lyric("Print Filter Test", "字A字W字i", [(0, "aA"), (2, "Wi"), (4, "fi")])
    times = [1500, 2025, 1500]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, base), 1))
        band, _ = collect(process, times)
        configure(process, upper_ir(binary, (track, replace(base, scanline_shape="energy_pulse")), 1))
        pulse, _ = collect(process, times, generation=2)
    assert np.array_equal(pulse[0], pulse[2])
    for a, b in zip(band[:2], pulse[:2]):
        split = ruby_split(a)
        assert_wipe_visible(b, split)
        main = a[split:]
        cyan = (main[..., 0] < 150) & (main[..., 1] > 190) & (main[..., 2] > 160) & (main[..., 3] > 150)
        xs = np.where(cyan)[1]
        assert xs.size
        change = np.abs(main[..., 3].astype(int) - b[split:, :, 3].astype(int)) > 8
        changed_x = np.where(change)[1]
        assert changed_x.size > 2
        assert changed_x.min() >= xs.min() - 48 and changed_x.max() <= xs.max() + 48


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_crystal_shatter_on_an_actual_title(binary, target):
    """使用真正的标题窗口并在歌词带偏移时渲染，检查标题退场遵守影片时钟。"""
    from test_subtitle_skia_resolved import ir_for

    track, style = sample()
    track = replace(track, meta=replace(track.meta, artist="Crystal", offset_ms=5000))
    title = solid_title(style)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        images = {}
        for gen, effect in enumerate(("fade", "crystal_shatter"), 1):
            look = replace(style, title_overlays=[replace(title, exit_effect=effect)])
            ir = ir_for(binary, (track, look), roll_shift_ms=800)
            assert ir["skia_titles"][0].get("exit_effect", "fade") == effect
            configure(process, ir)
            images[effect], _ = collect(process, [600, 925, 1001, 925], generation=gen)
        plain, crystal = images["fade"], images["crystal_shatter"]
        assert np.array_equal(crystal[0], plain[0])
        assert np.array_equal(crystal[1], crystal[3]) and not crystal[2].any()
        assert ((crystal[1][..., 3] > 32) & (plain[0][..., 3] < 5)).sum() > 3


