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
from test_subtitle_skia_print_filters import application, binary, print_font
from test_subtitle_skia_protocol import collect, sample, selection, solid_title
from test_subtitle_skia_ruby_groups import configure
from test_subtitle_skia_turbulence import annotated_lyric, assert_wipe_visible, ruby_split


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
        combo = panel._title_cards[0].exit_effect_combo
        assert combo.currentData() == "crystal_shatter"
        assert panel._title_cards[1].exit_effect_combo.currentData() == "fade"
        combo.setCurrentIndex(combo.findData("fade"))
        assert panel.subtitle_style.title_overlays[0].exit_effect == "fade"
        combo.setCurrentIndex(combo.findData("crystal_shatter"))
        saved = style_from_dict(style_to_dict(panel.subtitle_style))
        assert [t.exit_effect for t in saved.title_overlays] == ["crystal_shatter", "fade"]
        # 只在第二张标题卡启用倒放，读回后两张卡片仍各自保留出入场。
        entry = panel._title_cards[1].entry_effect_combo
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


def test_crystal_title_fallback_draws_displaced_ink(qapp):
    """旧后端的实际 Painter 路径也要画出飞离标题原位置的碎片。"""
    from PyQt6.QtGui import QImage
    from krok_helper.subtitle_render.engine.painter import paint_frame
    from krok_helper.subtitle_render.native.protocol import gpu_unsupported_features

    track, base = sample()
    track = replace(track, meta=replace(track.meta, artist="Crystal", offset_ms=5000))
    title = solid_title(base)
    ordinary = replace(base, title_overlays=[title])
    crystal = replace(base, title_overlays=[replace(title, exit_effect="crystal_shatter")])
    assert "title_crystal_shatter" in gpu_unsupported_features(track, crystal)
    assert "title_crystal_shatter" not in gpu_unsupported_features(track, ordinary)

    def frame(style, time_ms):
        image = QImage(640, 360, QImage.Format.Format_RGBA8888_Premultiplied)
        image.fill(0)
        paint_frame(image, track, time_ms, style, duration_ms=6000)
        return np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8).reshape(360, 640, 4).copy()

    steady = frame(ordinary, 600)
    assert steady.any() and np.array_equal(frame(crystal, 600), steady)
    middle = frame(crystal, 925)
    assert ((middle[..., 3] > 32) & (steady[..., 3] < 5)).sum() > 3
    assert np.array_equal(middle, frame(crystal, 925)) and not frame(crystal, 1001).any()
