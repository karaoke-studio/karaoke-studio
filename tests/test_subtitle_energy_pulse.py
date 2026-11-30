"""校验扫字线脉冲的独立设置、正文局部变形和注音稳定性。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict
from krok_helper.subtitle_render.native.protocol import gpu_unsupported_features
from krok_helper.subtitle_render.settings.property_controllers import normalize_scanline_shape
from test_subtitle_skia_print_filters import application, binary, frames, print_font
from test_subtitle_skia_turbulence import annotated_lyric, ruby_split


def test_energy_pulse_style_round_trip():
    """工程保存独立形态，缺少该字段的工程继续加载普通高亮。"""
    style = Style(scanline_shape="energy_pulse", scanline_width_px=19)
    loaded = style_from_dict(style_to_dict(style))
    assert normalize_scanline_shape(loaded.scanline_shape) == "energy_pulse"
    assert loaded.scanline_width_px == 19
    assert style_from_dict({}).scanline_shape == "band"


def test_legacy_backend_uses_painter_only_when_pulse_is_enabled():
    """普通带保持旧 GPU 行为；旧 Direct2D 对已启用的脉冲走完整 Qt 绘制。"""
    track, style = annotated_lyric("Meiryo", "海", [(0, "うみ")])
    pulse = replace(style, scanline_shape="energy_pulse")
    assert "scanline_energy_pulse" in gpu_unsupported_features(track, pulse)
    assert "scanline_energy_pulse" not in gpu_unsupported_features(track, style)
    assert "scanline_energy_pulse" not in gpu_unsupported_features(track, replace(pulse, scanline_enabled=False))


@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_pulse_moves_ink_only_at_current_wipe(binary, print_font, target):
    """同一段带注音的歌词，脉冲只改变当前锋面的正文轮廓，回拖和结束帧可复现。"""
    track, style = annotated_lyric("Print Filter Test", "字A字W字i", [(0, "aA"), (2, "Wi"), (4, "fi")])
    normal = frames(binary, (track, style), target, (1500, 3600))
    pulse = frames(binary, (track, replace(style, scanline_shape="energy_pulse")), target, (1500, 3600, 1500))
    split = ruby_split(normal[0])
    assert np.array_equal(normal[0][:split], pulse[0][:split])
    assert np.array_equal(normal[1], pulse[1])
    assert np.array_equal(pulse[0], pulse[2])
    # Alpha 轮廓变化能区分真正的笔画鼓起和仅换色的高亮条。
    body = normal[0][split:, :, 3]
    moved = np.abs(body.astype(np.int16) - pulse[0][split:, :, 3]) > 20
    assert moved.sum() > 4
    columns = np.flatnonzero(moved.any(axis=0))
    ink = np.flatnonzero((body > 100).any(axis=0))
    assert columns[-1] - columns[0] < (ink[-1] - ink[0]) / 2
