"""gpu_configure_style 差分协议：段等价、行级字段零漂移、端到端帧一致。

改色/改装饰参数的预览更新走「样式差分重放」：Python 只发
style/titles/fx_sprites/逐行样式字段，sidecar 在既有行数据上重放。
本文件把三条正确性底线钉死：
1. 差分载荷的各段与全量 IR 逐字节同源（同一序列化口径）；
2. 行级样式字段（动画/信号旗标/粒子 bursts）与 track_to_ir 零漂移；
3. 真实 sidecar 上「差分重配后渲染的帧」==「全量重配后渲染的帧」。
"""

from __future__ import annotations

from dataclasses import replace


from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import (
    TimingChar,
    TimingLine,
    TimingTrack,
)

_WIDTH, _HEIGHT, _FPS = 640, 360, 60


def _patch_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("K", 0),
                    TimingChar("a", 400),
                    TimingChar("歌", 800),
                ],
                end_ms=1500,
            ),
            TimingLine(
                chars=[TimingChar("咏", 2000), TimingChar("唱", 600)],
                end_ms=3000,
            ),
        ]
    )


def _extra_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("副", 0), TimingChar("轨", 500)],
                end_ms=1200,
            )
        ]
    )


def _wait_for_realization_prewarm(
    renderer,
    *,
    force_warp: bool = False,
    timeout_s: float = 10.0,
) -> None:
    """字节金标准比较点须两侧同烘焙状态（2026-10 拆门后的口径）。

    等预热完成再渲染：差分与全量两侧都是「全 realization」帧，比较才
    与预热时序无关。
    """
    import time as _time

    deadline = _time.monotonic() + timeout_s
    diagnostics = renderer.gpu_diagnostics(force_warp=force_warp)
    while (
        not diagnostics.get("realization_prewarm_complete", True)
        and _time.monotonic() < deadline
    ):
        _time.sleep(0.02)
        diagnostics = renderer.gpu_diagnostics(force_warp=force_warp)
    assert diagnostics["realization_prewarm_complete"] is True


def _patch_style(**changes) -> Style:
    style = Style(
        font_family="Arial",
        font_size_px=64,
        font_reference_height=_HEIGHT,
        base_color="#FFFFFF",
        fill_color="#FF2030",
        stroke_color="#101010",
        stroke_width_px=3,
        decoration_kind="shadow",
        shadow_color="#00FF40",
        line_y_position="center",
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
        fx_particle_count=8,
    )
    return replace(style, **changes)


_LINE_STYLE_FIELDS = (
    "signal_head",
    "signal_band_join",
    "entry_anim",
    "entry_duration_ms",
    "exit_anim",
    "exit_duration_ms",
    "karaoke_anim",
    "scanline",
    "zoom_pulse",
    "stroke_flash",
    "fx_bursts",
)


# ── 表化（schema 3 开发期）等价测试：展开 == 内联 ──────────────────────


def _expand_bursts(bursts, colors, paints):
    out = []
    for burst in bursts:
        expanded = {
            key: value
            for key, value in burst.items()
            if key not in ("color_id", "paint_id", "char_color_ids")
        }
        expanded["color"] = colors[burst["color_id"]]
        if "paint_id" in burst:
            expanded["paint"] = paints[burst["paint_id"]]
        if "char_color_ids" in burst:
            expanded["char_colors"] = [
                colors[index] for index in burst["char_color_ids"]
            ]
        out.append(expanded)
    return out


def test_char_ir_omits_default_fields_keeps_explicit(qapp):
    """字符级「缺省即空」：默认值整个键不发，显式值保留。"""
    from krok_helper.subtitle_render.native.protocol import timing_char_to_ir

    plain = timing_char_to_ir(TimingChar("歌", 100))
    assert "explicit_start" not in plain
    assert "explicit_end" not in plain
    assert "pause_release_ms" not in plain
    assert "role_label" not in plain
    assert "bitmap_guide" not in plain

    full = timing_char_to_ir(
        TimingChar(
            "歌", 100, explicit_start=True, explicit_end=True,
            pause_release_ms=450, role_label="A",
        )
    )
    assert full["explicit_start"] is True
    assert full["explicit_end"] is True
    assert full["pause_release_ms"] == 450
    assert full["role_label"] == "A"


