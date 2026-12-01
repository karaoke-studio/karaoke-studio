"""验证布丁的整行变形、独立进出、注音和唱词时钟。"""
from dataclasses import replace

import numpy as np
import pytest
from PyQt6.QtGui import QImage

from krok_helper.subtitle_render.domain.effect_catalog import ENTRY_ANIMATION_OPTIONS, EXIT_ANIMATION_OPTIONS
from krok_helper.subtitle_render.domain.models import style_from_dict
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
from krok_helper.subtitle_render.engine.painter import paint_frame
from krok_helper.subtitle_render.engine.render.core.animator import pudding_pose
from krok_helper.subtitle_render.native.protocol import gpu_unsupported_features
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from krok_helper.subtitle_render.serialization.timing import line_animation_override_from_dict, line_animation_override_to_dict
from test_subtitle_skia_outline_ruby import upper_ir
from test_subtitle_skia_print_filters import application, binary
from test_subtitle_skia_protocol import collect, sample, selection
from test_subtitle_skia_ruby_groups import configure
from test_subtitle_skia_turbulence import annotated_lyric


EFFECT = "pudding_bounce"
TIMES = (88, 250, 660, 4380, 88)


def source():
    """保留真实的两态填充和逐字扫色，首字与正文上方的注音同步。"""
    _, template = sample()
    track, style = annotated_lyric(template.font_family, "Wind", [(0, "wi"), (2, "nd")])
    return track, replace(style, entry_lead_ms=200, exit_fade_ms=200)


def test_independent_pudding_ids_and_short_window():
    """目录、段首尾和逐行分别保留两端设置，短预留只减弱位移与形变。"""
    assert ("布丁回弹", EFFECT) in ENTRY_ANIMATION_OPTIONS and ("布丁回弹", EFFECT) in EXIT_ANIMATION_OPTIONS
    for entry, exit_ in ((EFFECT, "none"), ("none", EFFECT), (EFFECT, EFFECT)):
        style = style_from_dict(dict(entry_anim=entry, exit_anim=exit_, section_head_anim=exit_,
                                     section_tail_anim=entry, section_edge_anim_enabled=True))
        assert (style.entry_anim, style.exit_anim, style.section_head_anim, style.section_tail_anim) == (entry, exit_, exit_, entry)
        line = LineAnimationOverride(entry_anim=entry, exit_anim=exit_)
        assert line_animation_override_from_dict(line_animation_override_to_dict(line)) == line
    assert 0 < pudding_pose(.44, 32, 80, entering=True).squash < pudding_pose(.44, 220, 80, entering=True).squash
    assert pudding_pose(.69, 220, 80, entering=True).squash < 0
    assert pudding_pose(.6, 220, 80, entering=False).squash > 0
    assert pudding_pose(1, 220, 80, entering=True).squash == 0
    track, style = source()
    for phase in ("entry_anim", "exit_anim"):
        plain = replace(style, entry_anim="none", exit_anim="none", section_edge_anim_enabled=False)
        assert "line_animation" in gpu_unsupported_features(track, replace(plain, **{phase: EFFECT}))
    assert "line_animation" in gpu_unsupported_features(track, replace(
        style, section_edge_anim_enabled=True, section_head_anim=EFFECT))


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


def test_qpainter_pudding_around_annotated_lyrics(qapp):
    """在实际 QPainter 渲染入口取双层文字，不只核对动画状态参数。"""
    track, style = source()

    def frames(look):
        result = []
        for ms in TIMES:
            image = QImage(640, 360, QImage.Format.Format_RGBA8888_Premultiplied)
            image.fill(0)
            paint_frame(image, track, ms, look, duration_ms=5000)
            result.append(np.frombuffer(image.constBits().asstring(image.sizeInBytes()),
                                        dtype=np.uint8).reshape(360, 640, 4))
        return result

    plain = frames(style)
    check_poses(plain, frames(replace(style, entry_anim=EFFECT, exit_anim=EFFECT)), entering=True, exiting=True)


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
