"""验证布丁的整行变形、独立进出、注音和唱词时钟。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_outline_ruby import upper_ir
from test_subtitle_skia_print_filters import binary
from test_subtitle_skia_protocol import collect, sample, selection
from test_subtitle_skia_ruby_groups import configure
from test_subtitle_skia_turbulence import annotated_lyric
from test_subtitle_skia_print_filters import application  # noqa: F401 - pytest fixtures


EFFECT = "pudding_bounce"
TIMES = (88, 250, 660, 4380, 88)


def source():
    """保留真实的两态填充和逐字扫色，首字与正文上方的注音同步。"""
    _, template = sample()
    track, style = annotated_lyric(template.font_family, "Wind", [(0, "wi"), (2, "nd")])
    return track, replace(style, entry_lead_ms=200, exit_fade_ms=200)


def check_poses(reference, animated, *, entering, exiting):
    """对比注音和正文的共同墨迹边界，以及入退窗口之外与同一时刻回拖的完整像素。"""
    for index, enabled in ((0, entering), (3, exiting)):
        if enabled:
            source, target = (np.nonzero(im[..., 3] > 127) for im in (reference[index], animated[index]))
            assert np.ptp(target[0]) < np.ptp(source[0]) - 1
            assert np.ptp(target[1]) > np.ptp(source[1])
        else:
            assert np.array_equal(reference[index], animated[index])
    assert not np.array_equal(reference[1], reference[2])
    assert np.array_equal(reference[1], animated[1]) and np.array_equal(reference[2], animated[2])
    assert np.array_equal(animated[0], animated[-1])


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_native_pudding_does_not_change_singing_frames(binary, target):
    """CPU/GPU 共用场景时入、退可分别关掉；唱字中帧与原图逐像素相同。"""
    track, style = source()
    with SkiaRendererProcess(binary, selection=selection(target)) as renderer:
        configure(renderer, upper_ir(binary, (track, style), 1))
        plain, _ = collect(renderer, TIMES, generation=1)
        for gen, (entry, exit_) in enumerate(((EFFECT, "none"), ("none", EFFECT), (EFFECT, EFFECT)), 2):
            animated = replace(style, entry_anim=entry, exit_anim=exit_)
            scene = upper_ir(binary, (track, animated), 1)
            cfg = scene["skia_layout"]["lines"][0]
            assert cfg.get("pudding_entry_ms", 0) == (200 if entry == EFFECT else 0)
            assert cfg.get("pudding_exit_ms", 0) == (200 if exit_ == EFFECT else 0)
            configure(renderer, scene)
            frames, _ = collect(renderer, TIMES, generation=gen)
            check_poses(plain, frames, entering=entry == EFFECT, exiting=exit_ == EFFECT)
