"""猫爪点拍的目录、落点时钟、竖排位置及原生透明帧回归。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.effect_catalog import effect_family, effect_options
from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict
from krok_helper.subtitle_render.engine.render.effects.particles import burst_particles_at, plan_line_bursts
from krok_helper.subtitle_render.serialization.timing import line_animation_override_from_dict, line_animation_override_to_dict
from test_subtitle_skia_print_filters import application, binary, frames
from test_subtitle_skia_turbulence import annotated_lyric


def test_paw_stamp_is_a_standalone_singing_decoration():
    """入退场、扫字线仍各用原目录；全局和逐行保存相同的唱字 ID。"""
    assert ("猫爪点拍", "paw_stamp") in effect_options("sing_fx")
    assert effect_family("sing_fx", "paw_stamp") is None
    assert all(k != "paw_stamp" for scope in ("entry", "exit", "scanline_effect")
               for _, k in effect_options(scope))
    assert style_from_dict(style_to_dict(Style(sing_fx="paw_stamp"))).sing_fx == "paw_stamp"
    row = line_animation_override_from_dict({"entry_anim": "none", "exit_anim": "none", "sing_fx": "paw_stamp"})
    assert line_animation_override_to_dict(row)["sing_fx"] == "paw_stamp"


def test_fast_paw_stamps_are_spaced_and_long_notes_stamp_once():
    """逐字唱完才落印，快句自动限密度、空白不盖、慢长音留下一个静止印记。"""
    style = Style(sing_fx="paw_stamp", entry_anim="none", exit_anim="none", fx_particle_count=14)
    windows = [(i * 80, (i + 1) * 80) for i in range(8)] + [(640, 1700)]
    visible = [True, True, True, True, True, False, True, True, True]
    bursts = plan_line_bursts(style, 0, 0, 2400, 1700, windows, char_visible=visible)
    assert [(b["start_ms"], b["char_index"]) for b in bursts] == [(80, 0), (560, 6), (1700, 8)]
    reverse = plan_line_bursts(style, 0, 0, 2400, 1700, windows[::-1], char_visible=visible[::-1])
    assert [(b["start_ms"], b["char_index"]) for b in reverse] == [(80, 8), (560, 2), (1700, 0)]
    assert all(b["count"] == 1 for b in bursts)
    last = bursts[-1]
    def at(t):
        return burst_particles_at(last, t, 25, 40, 32, 46)
    assert not at(1699) and not at(2141)
    first, held, fading = (at(t)[0] for t in (1780, 1890, 2080))
    assert first == held and (held.x, held.y) == (fading.x, fading.y) == (25, 40)
    assert 0 < fading.alpha < held.alpha == 1 and held == at(1890)[0]


@pytest.mark.parametrize("vertical", (False, True))
def test_paw_stamp_visible_after_word_and_stable_on_seek(application, binary, vertical):
    """用 Skia 真帧验证唱完前没有足迹、盖印后在正文外缘、回拖逐像素相等。"""
    track, style = annotated_lyric("Arial", "ABCD", [] if vertical else [(0, "ab"), (2, "cd")])
    style = replace(style, vertical=vertical, sing_fx="paw_stamp", scanline_enabled=False,
                    fx_particle_color="#0000FF", fx_particle_color2="#0000FF", fx_particle_size_em=.60)
    clean = frames(binary, (track, replace(style, sing_fx="none")), times=(855,))[0]
    stamped, before, replay = frames(binary, (track, style), times=(855, 700, 855))
    def blue(frame):
        return (frame[..., 2] > 200) & (frame[..., :2].max(axis=2) < 40) & (frame[..., 3] > 100)
    assert not blue(before).any()
    y, x = np.nonzero(blue(stamped))
    assert len(x) > 4 and np.array_equal(stamped, replay)
    ink_y, ink_x = np.nonzero(clean[..., 3] > 100)
    if vertical:
        assert x.mean() < ink_x.min()
    else:
        assert y.mean() > ink_y.max()
