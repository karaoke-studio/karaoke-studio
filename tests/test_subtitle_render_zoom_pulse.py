"""整字放大（zoom_pulse）model/serialization/curve/painter contracts."""

from __future__ import annotations

import os

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    Style,
    effective_karaoke_animation,
    effective_karaoke_zoom_pulse,
    style_from_dict,
    style_to_dict,
    style_with_line_animation,
)
from krok_helper.subtitle_render.domain.timing import (  # noqa: E402
    LineAnimationOverride,
    TimingChar,
    TimingLine,
    TimingTrack,
)
from krok_helper.subtitle_render.serialization.timing import (  # noqa: E402
    line_animation_override_from_dict,
    line_animation_override_to_dict,
)


def _zoom_pulse_style(**changes) -> Style:
    base = dict(
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="zoom_pulse",
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        line_lead_in_ms=0,
        line_tail_ms=200,
    )
    base.update(changes)
    return Style(**base)


def _single_char_track() -> TimingTrack:
    return TimingTrack(
        lines=[TimingLine(chars=[TimingChar("歌", 0)], end_ms=1000)]
    )


# ---------------------------------------------------------------------------
# 模型与序列化
# ---------------------------------------------------------------------------


def test_zoom_pulse_resolves_to_utopia_base_animation() -> None:
    assert effective_karaoke_animation(_zoom_pulse_style()) == "utopia"
    # 组合档同样按 utopia 本体渲染。
    assert (
        effective_karaoke_animation(_zoom_pulse_style(karaoke_anim="zoom_pulse_scanline"))
        == "utopia"
    )
    # 其它档位不受影响。
    assert effective_karaoke_animation(_zoom_pulse_style(karaoke_anim="none")) == "none"
    assert effective_karaoke_animation(_zoom_pulse_style(karaoke_anim="utopia")) == "utopia"


def test_effective_karaoke_zoom_pulse_only_accepts_explicit_mode() -> None:
    assert effective_karaoke_zoom_pulse(_zoom_pulse_style())
    assert effective_karaoke_zoom_pulse(
        _zoom_pulse_style(karaoke_anim="zoom_pulse_scanline")
    )
    assert not effective_karaoke_zoom_pulse(_zoom_pulse_style(karaoke_anim="utopia"))
    assert not effective_karaoke_zoom_pulse(
        _zoom_pulse_style(karaoke_anim="utopia_scanline")
    )
    assert not effective_karaoke_zoom_pulse(_zoom_pulse_style(karaoke_anim="none"))
    # inherit 的旧推导（入退场含 utopia）不产生整字放大。
    assert not effective_karaoke_zoom_pulse(
        _zoom_pulse_style(karaoke_anim="inherit", entry_anim="utopia")
    )


def test_zoom_pulse_scanline_combines_both_overlays() -> None:
    from krok_helper.subtitle_render.domain.models import effective_karaoke_scanline

    combo = _zoom_pulse_style(karaoke_anim="zoom_pulse_scanline")
    assert effective_karaoke_scanline(combo)
    assert effective_karaoke_zoom_pulse(combo)
    # 纯整字放大档不点亮扫字线。
    assert not effective_karaoke_scanline(_zoom_pulse_style())


def test_zoom_pulse_scanline_serializes_and_bakes_per_line() -> None:
    style = _zoom_pulse_style(karaoke_anim="zoom_pulse_scanline")
    restored = style_from_dict(style_to_dict(style))
    assert restored.karaoke_anim == "zoom_pulse"
    assert restored.scanline_enabled is True
    override = line_animation_override_from_dict(
        {"entry_anim": "none", "exit_anim": "none", "karaoke_anim": "zoom_pulse_scanline"}
    )
    assert override is not None and override.karaoke_anim == "zoom_pulse"
    assert override.scanline_enabled is True
    reverse = TimingLine(
        chars=[TimingChar("歌", 0)], end_ms=500, wipe_reverse=True
    )
    assert effective_karaoke_zoom_pulse(style_with_line_animation(style, reverse))


def test_per_line_override_controls_zoom_pulse() -> None:
    style = _zoom_pulse_style()
    off = TimingLine(
        chars=[TimingChar("歌", 0)],
        end_ms=500,
        animation_override=LineAnimationOverride(karaoke_anim="none"),
    )
    assert not effective_karaoke_zoom_pulse(style_with_line_animation(style, off))
    keep = TimingLine(chars=[TimingChar("歌", 0)], end_ms=500)
    assert effective_karaoke_zoom_pulse(style_with_line_animation(style, keep))


def test_reverse_karaoke_zoom_pulse_bakes_per_line() -> None:
    style = _zoom_pulse_style(karaoke_anim="utopia", reverse_karaoke_anim="zoom_pulse")
    forward = TimingLine(chars=[TimingChar("歌", 0)], end_ms=500)
    reverse = TimingLine(chars=[TimingChar("歌", 0)], end_ms=500, wipe_reverse=True)
    assert not effective_karaoke_zoom_pulse(style_with_line_animation(style, forward))
    assert effective_karaoke_zoom_pulse(style_with_line_animation(style, reverse))


def test_zoom_pulse_style_round_trip() -> None:
    style = _zoom_pulse_style()
    restored = style_from_dict(style_to_dict(style))
    assert restored.karaoke_anim == "zoom_pulse"
    assert restored.reverse_karaoke_anim == "inherit"


def test_zoom_pulse_line_override_serialization_round_trip() -> None:
    override = LineAnimationOverride(karaoke_anim="zoom_pulse")
    data = line_animation_override_to_dict(override)
    assert data["karaoke_anim"] == "zoom_pulse"
    restored = line_animation_override_from_dict(
        {"entry_anim": "none", "exit_anim": "none", "karaoke_anim": "zoom_pulse"}
    )
    assert restored is not None and restored.karaoke_anim == "zoom_pulse"
    invalid = line_animation_override_from_dict(
        {"entry_anim": "none", "exit_anim": "none", "karaoke_anim": "wat"}
    )
    assert invalid is not None and invalid.karaoke_anim == "inherit"


# ---------------------------------------------------------------------------
# 缩放曲线
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 缓动档位（zoom_pulse_curve_level）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 峰值倍数（zoom_pulse_peak_pct，2026-11 开放 100%~200% 可调）
# ---------------------------------------------------------------------------


def test_zoom_pulse_peak_pct_load_clamps_out_of_range() -> None:
    # 装载专用分支（与粒子速度同口径）：非法值回落默认 125，越界值装载
    # 即钳到 [100, 200]——手改 settings.json / 工程文件的 999 不会原样
    # 留在存储里。
    assert style_from_dict({"zoom_pulse_peak_pct": "bad"}).zoom_pulse_peak_pct == 125
    assert style_from_dict({"zoom_pulse_peak_pct": None}).zoom_pulse_peak_pct == 125
    assert style_from_dict({}).zoom_pulse_peak_pct == 125
    assert style_from_dict({"zoom_pulse_peak_pct": 999}).zoom_pulse_peak_pct == 200
    assert style_from_dict({"zoom_pulse_peak_pct": -5}).zoom_pulse_peak_pct == 100


# ---------------------------------------------------------------------------
# transition_char_state 集成
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Painter 像素
# ---------------------------------------------------------------------------


def _visible_diff(left: bytes, right: bytes) -> int:
    a = np.frombuffer(left, dtype=np.uint8).reshape(-1, 4).astype(np.int16)
    b = np.frombuffer(right, dtype=np.uint8).reshape(-1, 4).astype(np.int16)
    return int(np.count_nonzero(np.abs(a - b).max(axis=1) > 2))


