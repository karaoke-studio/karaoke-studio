"""Animated GIF guide symbols: decode, anchor, frame pick, decor cache, GPU parity.

动图导唱符（GIF）按「行显示窗口起点」为锚点循环选帧；帧上限 60、帧延时钳
≥10ms、累积延时表线性查找是 Python QPainter 与 D2D sidecar 的共同契约
（见 :mod:`krok_helper.subtitle_render.engine.guide.metrics` 与
``d2d_paint_resources.cpp`` 的 ``loadWicAnimatedBitmaps``）。
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from PyQt6.QtGui import QImage  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    Style,
    TimingChar,
    TimingLine,
    TimingTrack,
)
from krok_helper.subtitle_render.domain.timing import GuideSymbol  # noqa: E402
from krok_helper.subtitle_render.engine.guide.metrics import (  # noqa: E402
    GUIDE_ANIM_MAX_FRAMES,
    animated_bitmap_guide,
    bitmap_guide_frame_at,
    bitmap_guide_image,
)
from krok_helper.subtitle_render.domain.paint import (  # noqa: E402
    KaraokeColorState,
    KaraokeColors,
    PaintFill,
)
from krok_helper.subtitle_render.engine.guide.semantics import (  # noqa: E402
    render_line_with_guide_symbols,
)
from krok_helper.subtitle_render.native.protocol import (  # noqa: E402
    bitmap_guide_to_ir,
    timing_line_to_ir,
)

_GIF_3 = Path(__file__).parent / "data" / "guide_anim_3frames.gif"
_GIF_70 = Path(__file__).parent / "data" / "guide_anim_70frames.gif"


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _animated_symbol(path: Path, **overrides) -> GuideSymbol:
    kwargs = dict(
        name="anim",
        kind="bitmap",
        bitmap_before_path=str(path),
        bitmap_after_path=str(path),
        duration_ms=400,
        count=1,
    )
    kwargs.update(overrides)
    return GuideSymbol(**kwargs)


def _animated_track(path: Path) -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(" ", 1000), TimingChar("GPU", 1100)],
                end_ms=1600,
                inline_guide_symbols={0: _animated_symbol(path)},
            )
        ]
    )


def _saturated_buckets(image: QImage) -> Counter:
    """Count saturated colour buckets (R/G/B dominance) in a rendered frame."""
    counts: Counter = Counter()
    for y in range(0, image.height(), 2):
        for x in range(0, image.width(), 2):
            color = image.pixelColor(x, y)
            red, green, blue = color.red(), color.green(), color.blue()
            if color.alpha() < 30:
                continue
            if max(red, green, blue) - min(red, green, blue) < 80:
                continue
            bucket = (
                "R" if red > 150 else "-",
                "G" if green > 150 else "-",
                "B" if blue > 150 else "-",
            )
            counts[bucket] += 1
    return counts


def _dominant_avatar_color(image: QImage) -> str:
    """The avatar's dominant saturated colour ('R' / 'G' / 'B')."""
    buckets = _saturated_buckets(image)
    ranked = [item for item in buckets.most_common() if set(item[0]) != {"-"}]
    assert ranked, "no saturated avatar colour found in frame"
    return "".join(ranked[0][0]).replace("-", "")


# ---------------------------------------------------------------------------
# 解码层：合成帧 / 延时 / 限帧 / 选帧规则
# ---------------------------------------------------------------------------


def test_animated_guide_decodes_composited_frames_and_delays(qapp):
    animated = animated_bitmap_guide(str(_GIF_3))
    assert animated is not None
    assert len(animated.frames) == 3
    assert animated.delays_ms == (100, 100, 100)
    assert animated.total_ms == 300
    assert animated.frames[0].pixelColor(0, 0).name() == "#ff0000"
    assert animated.frames[1].pixelColor(0, 0).name() == "#00ff00"
    assert animated.frames[2].pixelColor(0, 0).name() == "#0000ff"


def test_animated_guide_caps_frames_at_shared_limit(qapp):
    animated = animated_bitmap_guide(str(_GIF_70))
    assert animated is not None
    assert len(animated.frames) == GUIDE_ANIM_MAX_FRAMES == 60
    assert all(delay == 20 for delay in animated.delays_ms)
    assert animated.total_ms == 1200


def test_animated_guide_frame_selection_loops_from_zero(qapp):
    animated = animated_bitmap_guide(str(_GIF_3))
    assert animated is not None
    expectations = {
        0: 0,
        99: 0,
        100: 1,
        250: 2,
        299: 2,
        300: 0,  # 循环回到第 0 帧
        450: 1,
        -5: 0,  # 锚点前钳到 0
    }
    for anim_ms, expected in expectations.items():
        assert animated.frame_at(anim_ms) == expected, anim_ms


def test_bitmap_guide_frame_at_static_image_keeps_first_frame(qapp, tmp_path):
    static = tmp_path / "static.png"
    image = QImage(8, 8, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0xFF20DD20)
    image.save(str(static), "PNG")
    for anim_ms in (None, 0, 12345):
        frame = bitmap_guide_frame_at(str(static), anim_ms)
        assert frame is not None
        assert frame.index == 0
        assert not frame.image.isNull()


def test_bitmap_guide_frame_at_missing_file_returns_none(qapp, tmp_path):
    assert bitmap_guide_frame_at(str(tmp_path / "missing.gif"), 100) is None


def test_static_png_still_uses_plain_bitmap_cache(qapp, tmp_path):
    static = tmp_path / "plain.png"
    image = QImage(4, 4, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0xFF102030)
    image.save(str(static), "PNG")
    assert animated_bitmap_guide(str(static)) is None
    assert bitmap_guide_image(str(static)) is not None


# ---------------------------------------------------------------------------
# 锚点：IR 字段 + 行级回退口径
# ---------------------------------------------------------------------------


def test_bitmap_guide_ir_carries_anim_anchor():
    ir = bitmap_guide_to_ir(_animated_symbol(_GIF_3), anim_anchor_ms=1234)
    assert ir is not None
    assert ir["anim_anchor_ms"] == 1234
    legacy = bitmap_guide_to_ir(_animated_symbol(_GIF_3))
    assert legacy is not None
    assert legacy["anim_anchor_ms"] == 0


def test_timing_line_ir_anchor_uses_display_window_start():
    track = _animated_track(_GIF_3)
    render_line = render_line_with_guide_symbols(track.lines[0])
    ir = timing_line_to_ir(
        render_line,
        display_start_ms=770,
        display_end_ms=1900,
    )
    guide = ir["chars"][0]["bitmap_guide"]
    assert guide is not None
    assert guide["anim_anchor_ms"] == 770


def test_timing_line_ir_anchor_falls_back_to_line_start():
    track = _animated_track(_GIF_3)
    render_line = render_line_with_guide_symbols(track.lines[0])
    ir = timing_line_to_ir(render_line)
    guide = ir["chars"][0]["bitmap_guide"]
    assert guide is not None
    # 回退口径 = 行起点（导唱符占位字符本身最早）。
    assert guide["anim_anchor_ms"] == 1000


# ---------------------------------------------------------------------------
# CPU painter：锚点选帧 + 装饰剪影按帧缓存
# ---------------------------------------------------------------------------


def _avatar_only_style(**overrides) -> Style:
    """Style whose text stays non-saturated so colour buckets isolate the avatar."""
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFF2F2F2"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    kwargs = dict(
        font_size_px=48,
        line_y_position="center",
        dual_line_layout=False,
        line_lead_in_ms=300,
        line_tail_ms=300,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    kwargs.update(overrides)
    return Style(**kwargs)


# ---------------------------------------------------------------------------
# GPU parity：D2D sidecar 与 painter 同锚点同帧
# ---------------------------------------------------------------------------


