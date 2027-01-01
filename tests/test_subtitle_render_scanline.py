"""Karaoke scan-line（扫字线）model/serialization/painter/GPU contracts."""

from __future__ import annotations

import os
from dataclasses import replace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import (  # noqa: E402
    QColor,
    QImage,
)

from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    Style,
    SubtitleStyleScheme,
    effective_karaoke_animation,
    effective_karaoke_scanline,
    rescale_font_sizes,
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


def _scanline_style(**changes) -> Style:
    base = dict(
        entry_anim="none",
        exit_anim="none",
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        line_lead_in_ms=0,
        line_tail_ms=200,
        scanline_width_px=18,
        scanline_color="#40E0FF",
        scanline_glow_px=6,
    )
    base.update(changes)
    return Style(**base)


def _wiping_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 0),
                    TimingChar("詞", 400),
                    TimingChar("測", 800),
                ],
                end_ms=1200,
            )
        ]
    )


# ---------------------------------------------------------------------------
# 模型与序列化
# ---------------------------------------------------------------------------


def test_scanline_modes_resolve_to_base_karaoke_animation() -> None:
    assert (
        effective_karaoke_animation(_scanline_style(karaoke_anim="scanline")) == "none"
    )
    assert (
        effective_karaoke_animation(_scanline_style(karaoke_anim="utopia_scanline"))
        == "utopia"
    )
    assert effective_karaoke_animation(_scanline_style(karaoke_anim="none")) == "none"
    assert (
        effective_karaoke_animation(_scanline_style(karaoke_anim="utopia")) == "utopia"
    )


def test_effective_karaoke_scanline_only_accepts_explicit_modes() -> None:
    assert effective_karaoke_scanline(_scanline_style(karaoke_anim="scanline"))
    assert effective_karaoke_scanline(_scanline_style(karaoke_anim="utopia_scanline"))
    assert not effective_karaoke_scanline(_scanline_style(karaoke_anim="utopia"))
    assert not effective_karaoke_scanline(_scanline_style(karaoke_anim="none"))
    # inherit 的旧推导（入退场含 utopia）不产生扫字线。
    assert not effective_karaoke_scanline(
        _scanline_style(karaoke_anim="inherit", entry_anim="utopia")
    )


def test_per_line_override_controls_scanline_enablement() -> None:
    style = _scanline_style(karaoke_anim="utopia_scanline")
    line = TimingLine(
        chars=[TimingChar("歌", 0)],
        end_ms=500,
        animation_override=LineAnimationOverride(karaoke_anim="none"),
    )
    assert effective_karaoke_scanline(style_with_line_animation(style, line)) is False
    line_keep = TimingLine(chars=[TimingChar("歌", 0)], end_ms=500)
    assert effective_karaoke_scanline(style_with_line_animation(style, line_keep))


def test_scanline_style_fields_round_trip() -> None:
    style = _scanline_style(
        karaoke_anim="utopia",
        scanline_enabled=True,
        scanline_width_px=33,
        scanline_mode="brighten",
        scanline_color="#123456",
        scanline_brightness_pct=45,
        scanline_glow_px=12,
    )
    restored = style_from_dict(style_to_dict(style))
    assert restored.karaoke_anim == "utopia"
    assert restored.scanline_enabled is True
    assert restored.scanline_reverse_enabled is False
    assert restored.scanline_forward_enabled is True
    assert restored.scanline_width_px == 33
    assert restored.scanline_mode == "brighten"
    assert restored.scanline_color == "#123456"
    assert restored.scanline_brightness_pct == 45
    assert restored.scanline_glow_px == 12
    legacy_payload = dict(style_to_dict(style))
    legacy_payload["karaoke_anim"] = "utopia_scanline"
    legacy_payload.pop("scanline_enabled", None)
    legacy_payload.pop("scanline_reverse_enabled", None)
    legacy_payload.pop("scanline_forward_enabled", None)
    legacy = style_from_dict(legacy_payload)
    assert legacy.karaoke_anim == "utopia"
    assert legacy.scanline_enabled is True
    assert legacy.scanline_reverse_enabled is True
    # 旧项目只有反向档位时，迁移后普通行不应被顺带打开。
    reverse_only_payload = style_to_dict(_scanline_style(karaoke_anim="utopia"))
    reverse_only_payload["reverse_karaoke_anim"] = "scanline"
    reverse_only_payload.pop("scanline_enabled", None)
    reverse_only_payload.pop("scanline_forward_enabled", None)
    reverse_only_payload.pop("scanline_reverse_enabled", None)
    reverse_only = style_from_dict(reverse_only_payload)
    assert reverse_only.scanline_enabled is True
    assert reverse_only.scanline_forward_enabled is False
    assert reverse_only.scanline_reverse_enabled is True
    # 旧项目正向开、反向明确关：迁移后反向保持关闭。
    forward_only_payload = dict(style_to_dict(style))
    forward_only_payload["karaoke_anim"] = "utopia_scanline"
    forward_only_payload["reverse_karaoke_anim"] = "none"
    forward_only_payload.pop("scanline_enabled", None)
    forward_only_payload.pop("scanline_forward_enabled", None)
    forward_only_payload.pop("scanline_reverse_enabled", None)
    forward_only = style_from_dict(forward_only_payload)
    assert forward_only.scanline_enabled is True
    assert forward_only.scanline_forward_enabled is True
    assert forward_only.scanline_reverse_enabled is False
    # 非法模式回落 color，亮度越界钳制在 style 层由参数面板/渲染端兜底。
    assert style_from_dict({"scanline_mode": "wat"}).scanline_mode == "color"


def test_scanline_effect_fields_round_trip_and_normalize() -> None:
    style = _scanline_style(
        karaoke_anim="scanline",
        scanline_effect="snow_solid",
        scanline_effect_size_pct=42,
        scanline_effect_count=12,
        scanline_shape="flame",
    )
    restored = style_from_dict(style_to_dict(style))
    assert restored.scanline_effect == "snow_solid"
    assert restored.scanline_effect_size_pct == 42
    assert restored.scanline_effect_count == 12
    assert restored.scanline_shape == "flame"
    assert restored.scanline_effect_color_mode == "theme"
    assert restored.anim_fx_color_mode == "sakura"
    # 非法档位回落「无」/普通高亮，不把未知字符串带进渲染端。
    assert style_from_dict({"scanline_effect": "wat"}).scanline_effect == "none"
    assert style_from_dict({"scanline_shape": "wat"}).scanline_shape == "band"
    assert Style().scanline_effect == "none"
    assert Style().scanline_shape == "band"
    # 上一版试行的粒子火焰/气泡档位：读入时升级为「形态」，不丢设定。
    legacy_flame = style_from_dict(
        {"scanline_effect": "flame", "scanline_shape": "flame"}
    )
    assert legacy_flame.scanline_effect == "none"
    assert legacy_flame.scanline_shape == "flame"
    legacy_bubble = style_from_dict({"scanline_effect": "bubble"})
    assert legacy_bubble.scanline_effect == "none"
    assert legacy_bubble.scanline_shape == "bubble"


def test_scanline_effect_plans_front_tracking_bursts() -> None:
    from krok_helper.subtitle_render.engine.fx.particles import (
        burst_particles_at,
        plan_line_bursts,
        scanline_particles_per_char,
    )

    style = _scanline_style(
        karaoke_anim="scanline",
        scanline_effect="sakura",
        scanline_effect_count=4,
    )
    windows = [(0, 400), (400, 800)]
    bursts = plan_line_bursts(
        style, 0, 0, 2000, 1200, windows, char_visible=[True, True]
    )
    # 每个字符拆双色变体：2 字符 × 2 色。
    assert len(bursts) == 4
    assert {burst["kind"] for burst in bursts} == {"scanline"}
    assert {burst["sprite"] for burst in bursts} == {"petal"}
    # 出生窗口 = 唱字窗；窗口尾部 = 拖尾寿命（樱花 620ms）。
    assert {burst["emit_ms"] for burst in bursts} == {400}
    assert {burst["end_ms"] for burst in bursts} == {1020, 1420}
    assert all(burst["reverse"] is False for burst in bursts)
    assert all(burst["front"] is True for burst in bursts)
    # 双色变体的颗数对半：总颗数 = 按 400ms 折算出的单字颗数（5）。
    per_char = sum(
        int(burst["count"]) for burst in bursts if burst["char_index"] == 0
    )
    assert per_char == scanline_particles_per_char(4, 400) == 5

    # 雪花两档都走同一套锋面拖尾，只是 sprite 不同。
    for effect, sprite in (
        ("snow", "snow"),
        ("snow_solid", "snow_solid"),
    ):
        snow_bursts = plan_line_bursts(
            replace(style, scanline_effect=effect),
            0, 0, 2000, 1200, windows, char_visible=[True, True],
        )
        assert {burst["sprite"] for burst in snow_bursts} == {sprite}

    # 只有扫字线档位才发射：utopia / 竖排都不产生粒子 burst。
    assert plan_line_bursts(
        replace(style, karaoke_anim="utopia"),
        0, 0, 2000, 1200, windows, char_visible=[True, True],
    ) == []
    assert plan_line_bursts(
        replace(style, vertical=True),
        0, 0, 2000, 1200, windows, char_visible=[True, True],
    ) == []

    # RTL：锋面自右向左，reverse 标记随行方向下发。
    reversed_bursts = plan_line_bursts(
        style, 0, 0, 2000, 1200, windows,
        char_visible=[True, True], reverse=True,
    )
    assert all(burst["reverse"] is True for burst in reversed_bursts)

    # 求值器：出生点跟随锋面——窗口末尾时 LTR 的最新粒子靠近字框右缘，
    # RTL 的最新粒子靠近左缘；同一 t 的求值结果确定可复现。
    burst = {
        "kind": "scanline", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 1020, "emit_ms": 400,
        "count": 12, "seed": 1234, "size_px": 40.0, "travel_px": 90.0,
        "front": True, "sweep": 0, "sprite": "star4", "reverse": False,
    }
    late = burst_particles_at(burst, 395, 100.0, 200.0, 100.0, 80.0)
    assert late
    assert max(particle.x for particle in late) > 130.0
    assert late == burst_particles_at(burst, 395, 100.0, 200.0, 100.0, 80.0)
    mirrored = burst_particles_at(
        {**burst, "reverse": True}, 395, 100.0, 200.0, 100.0, 80.0
    )
    assert mirrored
    assert min(particle.x for particle in mirrored) < 70.0
    # 窗口外不产生粒子（拖尾到 end_ms 为止）。
    assert burst_particles_at(burst, 1021, 100.0, 200.0, 100.0, 80.0) == []


@pytest.mark.parametrize("sprite", ["petal", "feather", "snow", "snow_solid"])
def test_scanline_falling_effects_fly_upper_left(sprite) -> None:
    """樱花/羽毛/雪花与星光同向：随走字速度朝左上飞（y 递减）。"""

    from krok_helper.subtitle_render.engine.fx.particles import (
        burst_particles_at,
        fx_unit_hash,
    )

    emit = 400
    burst = {
        "kind": "scanline", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 1020, "emit_ms": emit,
        "count": 1, "seed": 7, "size_px": 40.0, "travel_px": 90.0,
        "front": True, "sweep": 0, "sprite": sprite, "reverse": False,
    }
    birth = (0.15 + 0.70 * fx_unit_hash(7, 4)) * emit
    early = burst_particles_at(burst, int(birth) + 10, 100.0, 200.0, 100.0, 80.0)
    late = burst_particles_at(burst, int(birth) + 200, 100.0, 200.0, 100.0, 80.0)
    assert early and late
    assert late[0].y < early[0].y
    assert late[0].x < early[0].x


def test_scanline_particles_per_char_scales_with_duration() -> None:
    from krok_helper.subtitle_render.engine.fx.particles import (
        scanline_particles_per_char,
    )

    assert scanline_particles_per_char(4, 300) == 4
    assert scanline_particles_per_char(4, 110) == 1
    # 长音符按比例加密，但最多到基准的 2 倍。
    assert scanline_particles_per_char(4, 1000) == 8
    assert scanline_particles_per_char(1, 100) == 1


def test_scanline_pixel_fields_use_fixed_1080_base() -> None:
    """扫字线像素字段固定 1080 基准:渲染按画布映射,存储不随高度重写。"""
    from krok_helper.subtitle_render.domain.models import (
        SCANLINE_BASE_HEIGHT,
        scanline_base_px_from_output,
        scanline_px_for_output,
        style_with_output_scanline,
    )

    style = _scanline_style(
        karaoke_anim="utopia_scanline",
        scanline_width_px=25,
        scanline_glow_px=8,
        scanline_mode="brighten",
        scanline_brightness_pct=60,
    )

    # 双向换算:4K(高 2160)实画 100px → 基准 50;基准 25 → 2K(1440) 实画 33。
    assert scanline_base_px_from_output(100, 2160) == 50
    assert scanline_px_for_output(25, 1440) == 33
    assert scanline_px_for_output(25, 1080) == 25
    # 0 在任何高度保持 0。
    assert scanline_px_for_output(0, 2160) == 0

    # 输出高度重算(字号走 SizeAndRatio)不再改写扫字线:任何画布切换后
    # 扫字线都从同一基准重新推导,与切换历史无关。
    up = rescale_font_sizes(style, 2160)
    assert up.font_reference_height == 2160
    assert up.scanline_width_px == 25
    assert up.scanline_glow_px == 8

    # 渲染入口把基准值换算为输出高度下的实画值;1080/非法高度原对象返回。
    scaled = style_with_output_scanline(up, 1440)
    assert scaled.scanline_width_px == 33
    assert scaled.scanline_glow_px == 11
    assert style_with_output_scanline(scaled, 1080) is scaled
    assert style_with_output_scanline(scaled, 0) is scaled

    # 幂等:同一基准在 4K↔2K 间任意切换,实画值只由(基准,画布)决定。
    assert style_with_output_scanline(up, 2160).scanline_width_px == 50
    back = rescale_font_sizes(up, 1440)
    assert style_with_output_scanline(back, 2160).scanline_width_px == 50
    assert SCANLINE_BASE_HEIGHT == 1080


def test_scanline_px_base_migration_on_load() -> None:
    """旧 payload(无基准标记)按工程 font_reference_height 一次性折算到 1080。"""
    legacy = style_from_dict(
        {
            "font_reference_height": 2160,
            "scanline_width_px": 100,
            "scanline_glow_px": 16,
        }
    )
    # 4K 工程里的实画值 100/16 迁移为 1080 基准 50/8。
    assert legacy.scanline_width_px == 50
    assert legacy.scanline_glow_px == 8

    # 新格式(带标记)原样采用,即使工程基准不是 1080。
    current = style_from_dict(
        {
            "font_reference_height": 2160,
            "scanline_width_px": 25,
            "scanline_glow_px": 8,
            "scanline_px_base": 1080,
        }
    )
    assert current.scanline_width_px == 25
    assert current.scanline_glow_px == 8

    # 存盘往返:写出端带基准标记,值保持 1080 语义。
    payload = style_to_dict(Style(scanline_width_px=33, scanline_glow_px=9))
    assert payload["scanline_px_base"] == 1080
    restored = style_from_dict(payload)
    assert restored.scanline_width_px == 33
    assert restored.scanline_glow_px == 9


def test_project_load_unlocks_legacy_line_override_for_new_scanline() -> None:
    from krok_helper.subtitle_render.project.load import apply_track_project_data

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("歌", 0)], end_ms=500)]
    )
    style = _scanline_style(
        karaoke_anim="utopia",
        scanline_enabled=True,
        scanline_forward_enabled=True,
    )
    apply_track_project_data(
        track,
        style,
        {
            "line_animation_overrides": [
                {
                    "entry_anim": "snow",
                    "exit_anim": "snow",
                    "karaoke_anim": "utopia",
                }
            ]
        },
    )
    assert track.lines[0].animation_override is not None
    assert track.lines[0].animation_override.scanline_enabled is None
    assert effective_karaoke_scanline(
        style_with_line_animation(style, track.lines[0])
    )

    legacy_style = style_from_dict(
        {
            "karaoke_anim": "utopia_scanline",
            "scanline_forward_enabled": True,
        }
    )
    legacy_track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("歌", 0)], end_ms=500)]
    )
    apply_track_project_data(
        legacy_track,
        legacy_style,
        {
            "line_animation_overrides": [
                {
                    "entry_anim": "snow",
                    "exit_anim": "snow",
                    "karaoke_anim": "utopia",
                }
            ]
        },
    )
    assert legacy_track.lines[0].animation_override.scanline_enabled is False


def test_legacy_line_override_migrates_explicit_scanline_off() -> None:
    from krok_helper.subtitle_render.serialization.timing import (
        line_animation_override_from_dict,
        line_animation_override_to_dict,
    )

    old_none = line_animation_override_from_dict(
        {"entry_anim": "none", "exit_anim": "none", "karaoke_anim": "none"}
    )
    assert old_none is not None
    assert old_none.scanline_enabled is False
    assert line_animation_override_to_dict(old_none)["scanline_enabled"] is False
    # 新格式显式继承不会被误判成旧格式强制关闭。
    modern = line_animation_override_from_dict(
        {
            "entry_anim": "none",
            "exit_anim": "none",
            "karaoke_anim": "none",
            "scanline_enabled": None,
        }
    )
    assert modern is not None and modern.scanline_enabled is None


def test_legacy_line_scanline_respects_explicit_reverse_animation() -> None:
    from krok_helper.subtitle_render.project.load import apply_track_project_data

    payload = dict(
        style_to_dict(
            _scanline_style(
                karaoke_anim="utopia",
                scanline_enabled=True,
                reverse_karaoke_anim="none",
                scanline_reverse_enabled=False,
            )
        )
    )
    payload["karaoke_anim"] = "utopia_scanline"
    payload.pop("scanline_enabled", None)
    payload.pop("scanline_forward_enabled", None)
    payload.pop("scanline_reverse_enabled", None)
    style = style_from_dict(payload)
    reverse = TimingLine(
        chars=[TimingChar("歌", 0)],
        end_ms=500,
    )
    apply_track_project_data(
        TimingTrack(lines=[reverse]), style, {
            "line_animation_overrides": [{
                "entry_anim": "none", "exit_anim": "none", "karaoke_anim": "scanline",
            }],
            "line_wipe_reverse_overrides": [True],
        },
    )
    assert not effective_karaoke_scanline(
        style_with_line_animation(style, reverse)
    )


def test_line_scanline_override_can_disable_global(qapp=None) -> None:
    from krok_helper.subtitle_render.engine.layout.layout_context import (
        layout_pass,
    )
    from krok_helper.subtitle_render.engine.layout.line.style import style_for_line

    style = _scanline_style(
        karaoke_anim="utopia",
        scanline_enabled=True,
        scanline_forward_enabled=True,
        scanline_reverse_enabled=True,
    )
    line = TimingLine(
        chars=[TimingChar("歌", 0)],
        end_ms=500,
        animation_override=LineAnimationOverride(scanline_enabled=False),
    )
    assert not effective_karaoke_scanline(style_with_line_animation(style, line))
    forced = TimingLine(
        chars=[TimingChar("歌", 0)],
        end_ms=500,
        animation_override=LineAnimationOverride(scanline_enabled=True),
    )
    disabled_global = replace(style, scanline_enabled=False)
    assert effective_karaoke_scanline(
        style_with_line_animation(disabled_global, forced)
    )
    # 同一 layout pass 内两行仅扫字线覆盖不同，不能串用行样式缓存。
    other = TimingLine(
        chars=[TimingChar("词", 0)],
        end_ms=500,
        animation_override=LineAnimationOverride(scanline_enabled=False),
    )
    with layout_pass():
        first = style_for_line(style, forced)
        second = style_for_line(style, other)
    assert effective_karaoke_scanline(first)
    assert not effective_karaoke_scanline(second)


def test_reverse_karaoke_scanline_bakes_per_line() -> None:
    style = _scanline_style(
        karaoke_anim="utopia",
        scanline_enabled=True,
        scanline_reverse_enabled=False,
    )
    forward = TimingLine(chars=[TimingChar("歌", 0)], end_ms=500)
    reverse = TimingLine(chars=[TimingChar("歌", 0)], end_ms=500, wipe_reverse=True)
    assert effective_karaoke_scanline(style_with_line_animation(style, forward))
    assert not effective_karaoke_scanline(style_with_line_animation(style, reverse))
    enabled_reverse = _scanline_style(
        karaoke_anim="utopia",
        scanline_enabled=True,
        scanline_reverse_enabled=True,
    )
    assert effective_karaoke_scanline(
        style_with_line_animation(enabled_reverse, reverse)
    )
    # inherit 沿用正向档位。
    follow = _scanline_style(
        karaoke_anim="utopia",
        scanline_enabled=True,
        scanline_reverse_enabled=True,
        reverse_karaoke_anim="inherit",
    )
    assert effective_karaoke_scanline(style_with_line_animation(follow, reverse))


def test_scanline_line_override_serialization_round_trip() -> None:
    override = LineAnimationOverride(karaoke_anim="utopia_scanline")
    data = line_animation_override_to_dict(override)
    assert data["karaoke_anim"] == "utopia"
    assert data["scanline_enabled"] is True
    restored = line_animation_override_from_dict(
        {"entry_anim": "none", "exit_anim": "none", "karaoke_anim": "scanline"}
    )
    assert restored is not None and restored.karaoke_anim == "none"
    assert restored.scanline_enabled is True
    legacy = line_animation_override_from_dict(
        {"entry_anim": "none", "exit_anim": "none"}
    )
    assert legacy is not None and legacy.karaoke_anim == "inherit"
    assert legacy.scanline_enabled is None
    invalid = line_animation_override_from_dict(
        {"entry_anim": "none", "exit_anim": "none", "karaoke_anim": "wat"}
    )
    assert invalid is not None and invalid.karaoke_anim == "inherit"


def test_render_only_anim_fields_leave_layout_signature_intact() -> None:
    from krok_helper.subtitle_render.engine.value_signature import (
        lyric_layout_style_signature,
    )

    base = lyric_layout_style_signature(_scanline_style())
    assert base == lyric_layout_style_signature(
        _scanline_style(
            karaoke_anim="scanline",
            reverse_karaoke_anim="utopia_scanline",
            scanline_mode="brighten",
            scanline_width_px=99,
            scanline_color="#123456",
            scanline_brightness_pct=20,
            scanline_glow_px=30,
            scanline_flame_color_mode="color",
            scanline_flame_color="#012345",
            scanline_guiding_star_band_enabled=False,
        )
    )
    # 出入场类型仍参与签名（跨 none 会移动显示窗口，必须重建计划）。
    assert base != lyric_layout_style_signature(_scanline_style(entry_anim="fade"))


def test_anim_type_delta_window_check() -> None:
    from krok_helper.subtitle_render.frontend.main_window import (
        _ANIM_TYPE_STYLE_FIELDS,
        _RENDER_ONLY_ANIM_STYLE_FIELDS,
        _animation_windows_unchanged,
        _style_delta_only_in,
    )

    base = _scanline_style(entry_anim="fade", exit_anim="fade")
    # 类型等价切换（fade→slide，时长不变）：逐行有效动画时长不变 → 窗口不动。
    changed = replace(base, entry_anim="slide_in", exit_anim="slide_out")
    assert _style_delta_only_in(base, changed, _ANIM_TYPE_STYLE_FIELDS)
    track = _wiping_track()
    assert _animation_windows_unchanged(base, changed, (track,))
    # 跨 none 边界：有效时长 250ms→0，窗口会缩。
    assert not _animation_windows_unchanged(
        base, replace(base, entry_anim="none"), (track,)
    )
    # 唱字/扫字线字段属于渲染专属集合；混入非动画字段则不成立。
    scan = replace(base, karaoke_anim="scanline", scanline_width_px=40)
    assert _style_delta_only_in(base, scan, _RENDER_ONLY_ANIM_STYLE_FIELDS)
    scan_effect = replace(
        base,
        scanline_effect="sakura",
        scanline_effect_size_pct=48,
        scanline_effect_count=16,
        scanline_shape="flame",
    )
    assert _style_delta_only_in(
        base, scan_effect, _RENDER_ONLY_ANIM_STYLE_FIELDS
    )
    # 整字放大的两个纯绘制参数（缓动档位 + 峰值倍数，2026-11 开放）都在
    # 渲染专属集合里：拖倍数滑条走 paint 差分，不触发全量重排。
    zoom_pulse = replace(
        base, zoom_pulse_curve_level=3, zoom_pulse_peak_pct=160
    )
    assert _style_delta_only_in(
        base, zoom_pulse, _RENDER_ONLY_ANIM_STYLE_FIELDS
    )
    mixed = replace(base, karaoke_anim="scanline", font_size_px=80)
    assert not _style_delta_only_in(base, mixed, _RENDER_ONLY_ANIM_STYLE_FIELDS)


# ---------------------------------------------------------------------------
# CPU Painter
# ---------------------------------------------------------------------------


def _visible_diff(left: bytes, right: bytes) -> int:
    a = np.frombuffer(left, dtype=np.uint8).reshape(-1, 4).astype(np.int16)
    b = np.frombuffer(right, dtype=np.uint8).reshape(-1, 4).astype(np.int16)
    return int(np.count_nonzero(np.abs(a - b).max(axis=1) > 2))


def _scanline_color_stats(
    image: QImage, color: QColor
) -> tuple[int, tuple[int, int, int, int] | None]:
    """Count scan-line-coloured pixels and return their bounding box."""

    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    target = (color.red(), color.green(), color.blue())
    points: list[tuple[int, int]] = []
    for y in range(image.height()):
        for x in range(image.width()):
            pixel = image.pixelColor(x, y)
            if pixel.alpha() < 128:
                continue
            if max(
                abs(pixel.red() - target[0]),
                abs(pixel.green() - target[1]),
                abs(pixel.blue() - target[2]),
            ) <= 24:
                points.append((x, y))
    if not points:
        return 0, None
    return len(points), (
        min(x for x, _ in points),
        min(y for _, y in points),
        max(x for x, _ in points),
        max(y for _, y in points),
    )


def test_scanline_particle_colors_are_independent_from_other_particles() -> None:
    """扫字线粒子颜色独立于唱字装饰 / 入退场粒子设置。"""

    from krok_helper.subtitle_render.engine.fx.particles import (
        plan_line_bursts,
    )

    style = _scanline_style(
        karaoke_anim="scanline",
        scanline_effect="snow",
        scanline_effect_color_mode="color",
        scanline_effect_color="#123456",
        scanline_effect_color2="#ABCDEF",
        fx_particle_color_mode="color",
        fx_particle_color="#111111",
        fx_particle_color2="#222222",
        anim_fx_color_mode="color",
        anim_fx_color="#333333",
        anim_fx_color2="#444444",
    )
    bursts = plan_line_bursts(
        style, 0, 0, 2000, 1200, [(0, 400)], char_visible=[True]
    )
    assert {b["color"] for b in bursts} == {"#123456", "#ABCDEF"}

    # 默认「特效主题色」：雪花使用雪白/冰蓝主题色。
    themed = plan_line_bursts(
        replace(style, scanline_effect_color_mode="theme"),
        0, 0, 2000, 1200, [(0, 400)], char_visible=[True],
    )
    assert {b["color"] for b in themed} == {"#F2F8FF", "#BFDFFF"}


def test_scanline_shape_allows_separate_effect_particles() -> None:
    """烈焰棒/水泡本体不发射粒子，但「扫字线特效」仍可独立叠加。"""

    from krok_helper.subtitle_render.engine.fx.particles import (
        plan_line_bursts,
    )

    style = _scanline_style(
        karaoke_anim="scanline",
        scanline_shape="flame",
        scanline_effect="note",
    )
    bursts = plan_line_bursts(
        style, 0, 0, 2000, 1200, [(0, 400)], char_visible=[True]
    )
    assert [b for b in bursts if b["kind"] == "scanline"]


# ---------------------------------------------------------------------------
# GPU sidecar（Direct2D）
# ---------------------------------------------------------------------------

_IS_WINDOWS = os.name == "nt"


# ---------------------------------------------------------------------------
# 复用角色配色（role 模式）
# ---------------------------------------------------------------------------

from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    remap_scanline_role_reference,
)
from krok_helper.subtitle_render.domain.paint import (  # noqa: E402
    KaraokeColorState,
    KaraokeColors,
    _paint_fill,
)


def _gradient_fill() -> "object":
    return _paint_fill("#FF0040", mode="gradient_horizontal", end="#0040FF")


def _role_scheme_style(**changes) -> Style:
    """带一个「锋面」角色的样式：走字后-主文字为横向渐变。"""

    gradient = _gradient_fill()
    scheme = SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=_paint_fill("#303030")),
            after=KaraokeColorState(text=gradient),
        )
    )
    base = dict(
        karaoke_anim="scanline",
        scanline_mode="role",
        scanline_role_name="锋面",
        custom_style_schemes={
            "锋面": scheme,
            "标题": SubtitleStyleScheme(),
        },
    )
    base.update(changes)
    return _scanline_style(**base)


def test_scanline_role_mode_round_trip() -> None:
    style = _role_scheme_style()
    restored = style_from_dict(style_to_dict(style))
    assert restored.scanline_mode == "role"
    assert restored.scanline_role_name == "锋面"
    # 跟随字体两档同样进出序列化。
    for mode in ("follow_before", "follow_after"):
        follow = style_from_dict(style_to_dict(_scanline_style(scanline_mode=mode)))
        assert follow.scanline_mode == mode
    # 非法模式回落 color；空串/缺失名字归 None。
    assert style_from_dict({"scanline_mode": "wat"}).scanline_mode == "color"
    assert style_from_dict({"scanline_role_name": ""}).scanline_role_name is None
    assert style_from_dict({"scanline_role_name": "  "}).scanline_role_name is None
    # 悬空名字（历史项目/手工 JSON）原样保留：清洗交给渲染端回退与
    # remap 维护链，加载端不静默改数据。
    assert (
        style_from_dict({"scanline_mode": "role", "scanline_role_name": "幽灵"})
        .scanline_role_name
        == "幽灵"
    )
    # 全局默认保留键原样保留。
    assert (
        style_from_dict(
            {"scanline_mode": "role", "scanline_role_name": "__global__"}
        ).scanline_role_name
        == "__global__"
    )


def test_scanline_shape_settings_round_trip_with_presets_and_role_changes() -> None:
    from krok_helper.subtitle_render.settings.effect_presets import (
        EffectPreset, apply_effect_blocks, capture_effect_blocks,
    )

    legacy = style_from_dict({"scanline_shape": "flame", "scanline_mode": "follow_before"})
    for key in ("flame", "bubble", "guiding_star"):
        assert getattr(legacy, f"scanline_{key}_color_mode") == "inherit"
        assert getattr(legacy, f"scanline_{key}_band_enabled")
    options = dict(
        scanline_flame_color_mode="color", scanline_flame_color="#EF7320", scanline_flame_band_enabled=False,
        scanline_bubble_color_mode="follow_after", scanline_bubble_band_enabled=True,
        scanline_bubble_role_name="锋面",
        scanline_guiding_star_color_mode="role", scanline_guiding_star_role_name="锋面",
        scanline_guiding_star_band_enabled=False,
    )
    style = _scanline_style(**options)
    restored = style_from_dict(style_to_dict(style))
    preset = EffectPreset(name="三种形态", blocks=capture_effect_blocks(restored, ["scanline"]))
    applied = replace(Style(), **apply_effect_blocks(Style(), preset, ["scanline"], ["锋面"]))
    for key, value in options.items():
        assert getattr(restored, key) == getattr(applied, key) == value
    renamed = remap_scanline_role_reference(restored, {"锋面": "新名"})
    assert renamed.scanline_guiding_star_role_name == "新名"
    deleted = remap_scanline_role_reference(renamed, {"新名": None})
    assert deleted.scanline_guiding_star_role_name is None
    assert deleted.scanline_guiding_star_color_mode == "color"
    assert deleted.scanline_flame_color == "#EF7320"
    assert deleted.scanline_bubble_role_name is None
    assert deleted.scanline_bubble_color_mode == "follow_after"
    invalid = style_from_dict({"scanline_flame_band_enabled": "bad", "scanline_flame_color": "#zzzzzz",
                               "scanline_guiding_star_color_mode": "unknown"})
    assert invalid.scanline_flame_band_enabled
    assert invalid.scanline_flame_color == Style().scanline_flame_color
    assert invalid.scanline_guiding_star_color_mode == "inherit"


def test_remap_scanline_role_reference_follows_rename_and_delete() -> None:
    style = _role_scheme_style()

    # 未引用被改名的角色：不动。
    assert remap_scanline_role_reference(style, {"别人": "新名"}) is None

    # 改名：只改名字，模式保持 role。
    renamed = remap_scanline_role_reference(style, {"锋面": "新锋面"})
    assert renamed is not None
    assert renamed.scanline_mode == "role"
    assert renamed.scanline_role_name == "新锋面"

    # 删除：名字与模式一起回退单独颜色，不留悬空 role 模式。
    deleted = remap_scanline_role_reference(style, {"锋面": None})
    assert deleted is not None
    assert deleted.scanline_mode == "color"
    assert deleted.scanline_role_name is None

    # 名字为空（历史悬空）时删除映射同样清干净模式。
    dangling = _role_scheme_style(scanline_role_name=None)
    assert remap_scanline_role_reference(dangling, {"锋面": None}) is None

    # 扫字线粒子特效的独立来源引用同样维护；删除回退特效主题色档。
    effect_style = _role_scheme_style(
        scanline_effect_color_mode="role",
        scanline_effect_role_name="锋面",
    )
    effect_renamed = remap_scanline_role_reference(
        effect_style, {"锋面": "新锋面"}
    )
    assert effect_renamed is not None
    assert effect_renamed.scanline_effect_role_name == "新锋面"
    assert effect_renamed.scanline_effect_color_mode == "role"
    effect_deleted = remap_scanline_role_reference(
        effect_style, {"锋面": None}
    )
    assert effect_deleted is not None
    assert effect_deleted.scanline_effect_color_mode == "theme"
    assert effect_deleted.scanline_effect_role_name is None


def test_remap_appearance_role_references_follow_rename_and_delete() -> None:
    from krok_helper.subtitle_render.domain.models import remap_appearance_role_references

    style = Style(
        volume_appearance_mode="role",
        volume_role_name="锋面",
        lit_appearance_mode="role",
        lit_role_name="标题",
    )

    # 未引用被改名的角色：不动；「标题」不在映射里也不动。
    assert remap_appearance_role_references(style, {"别人": "新名"}) is None

    # 改名：只改音量柱引用的名字，指示灯引用与模式保持 role。
    renamed = remap_appearance_role_references(style, {"锋面": "新锋面"})
    assert renamed is not None
    assert renamed.volume_appearance_mode == "role"
    assert renamed.volume_role_name == "新锋面"
    assert renamed.lit_appearance_mode == "role"
    assert renamed.lit_role_name == "标题"

    # 删除：保留悬空引用（UI 下拉幽灵条目展示原名、渲染回退 auto 口径，
    # 角色重建同名方案后自动接回），模式与名字都不动。
    deleted = remap_appearance_role_references(style, {"锋面": None})
    assert deleted is None
    assert style.volume_appearance_mode == "role"
    assert style.volume_role_name == "锋面"

    # 两字段独立改写：同一次映射里被改名者连写、被删除者保留悬空。
    both = remap_appearance_role_references(
        style, {"锋面": "新锋面", "标题": None}
    )
    assert both is not None
    assert both.volume_role_name == "新锋面"
    assert both.lit_appearance_mode == "role"
    assert both.lit_role_name == "标题"

    # 名字为空（历史悬空）时删除映射不动。
    dangling = Style(volume_appearance_mode="role", volume_role_name=None)
    assert remap_appearance_role_references(dangling, {"锋面": None}) is None


