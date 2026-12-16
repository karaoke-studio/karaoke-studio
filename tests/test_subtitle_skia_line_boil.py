"""手绘跳线对正文轮廓、注音、扫色和确定性换帧的回归。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride
from krok_helper.subtitle_render.serialization.timing import (
    line_post_filter_override_from_dict, line_post_filter_override_to_dict,
)
from test_subtitle_skia_print_filters import (
    binary,
    frames,
)
from test_subtitle_skia_turbulence import annotated_lyric, assert_wipe_visible, ruby_split
from test_subtitle_skia_print_filters import print_font  # noqa: F401 - pytest fixtures
from test_subtitle_skia_print_filters import application  # noqa: F401 - pytest fixtures
from post_filter_fixture import line_filter, with_post_filter


def test_per_line_boil_round_trips():
    """逐行设置能单独保存并恢复强度、换帧节奏与触发时机。"""
    effect = line_filter("line_boil", "singing", 37, 60)
    assert line_post_filter_override_from_dict(line_post_filter_override_to_dict(effect)) == effect


@pytest.mark.parametrize("target", ["gpu", "raster"])
def test_boil_keeps_ruby_and_sung_fill_and_changes_only_at_held_poses(binary, print_font, target):
    """实际绘制带注音的扫色歌词；读音仍清楚，正文外缘可见，回拖与三拍循环均可复现。"""
    track, style = annotated_lyric("Print Filter Test", "字A字W字i", [(0, "aA"), (2, "Wi"), (4, "fi")])
    bare, = frames(binary, (track, style), target, (1500,))
    split = ruby_split(bare)
    style = with_post_filter(style, post_filter_kind="line_boil", post_filter_enabled=True, post_filter_strength_pct=85)
    present, held, same, second, third, cycle, replay = frames(
        binary, (track, style), target, (1500, 3450, 3500, 3650, 3850, 4050, 1500))
    assert np.array_equal(present[:split], bare[:split])
    assert_wipe_visible(present, split)
    core = bare[..., 3] == 255
    assert core[split:].sum() > 50
    assert np.abs(present[core].astype(int) - bare[core]).max() <= 1
    assert np.any((present[split:, :, 3] > 12) & (bare[split:, :, 3] == 0))
    assert np.array_equal(present, replay)
    assert np.array_equal(held, same) and np.array_equal(held, cycle)
    assert not np.array_equal(held, second) and not np.array_equal(second, third)
    assert not present[:8].any() and not present[-8:].any()
    zero, = frames(binary, (track, with_post_filter(style, post_filter_strength_pct=0)), target, (1500,))
    assert np.array_equal(zero, bare)


