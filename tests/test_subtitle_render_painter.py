
from __future__ import annotations

import os
from dataclasses import replace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPointF, QRectF  # noqa: E402
from PyQt6.QtGui import (  # noqa: E402
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QTransform,
)
from PyQt6.QtWidgets import QApplication  # noqa: E402

import krok_helper.subtitle_render.engine.ruby.layout as ruby_layout  # noqa: E402
import krok_helper.subtitle_render.engine.ruby.style as ruby_style  # noqa: E402
import krok_helper.subtitle_render.engine.ruby.timing as ruby_timing  # noqa: E402
import krok_helper.subtitle_render.engine.text.metrics as text_metrics  # noqa: E402
from krok_helper.subtitle_render.engine.layout.page.placement import (  # noqa: E402
    LineVisualBand,
)
from krok_helper.subtitle_render.engine.timing.timeline import DisplayLine  # noqa: E402
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    GuideSymbol,
    KaraokeColors,
    KaraokeColorState,
    LyricsLayout,
    LineAnimationOverride,
    PaintFill,
    RubyAnnotation,
    SubtitleStyleScheme,
    Style,
    TITLE_SCHEME_NAME,
    TimingChar,
    TimingLine,
    TimingTrack,
    TimingTrackMeta,
    TrackPage,
    TrackPagePlan,
    TrackSection,
    TitleOverlay,
)
from krok_helper.subtitle_render.domain.timing import (  # noqa: E402
    normalize_reversed_wipe_lines,
)
from krok_helper.subtitle_render.sources.subtitles import parse_nicokara_lrc  # noqa: E402


def test_lyric_layout_signature_ignores_scheme_decoration_fields() -> None:
    """角色颜色页的全部属性都不影响排版，编辑不得作废布局缓存。

    碰撞避让包络按纯主字形 path 测量——Ruby、描边、阴影、发光全部刻意
    排除（``_display_line_horizontal_ink_rect``；行为由
    ``test_n3_collision_box_uses_only_main_glyph_ink`` 锁定）——装饰参数
    因此是纯绘制字段。几何字段（字号）仍必须使签名失效。
    """
    from krok_helper.subtitle_render.engine.value_signature import (
        lyric_layout_style_signature,
    )

    scheme = SubtitleStyleScheme()
    style = Style(custom_style_schemes={"角色A": scheme})

    def signature_with(changed: SubtitleStyleScheme):
        return lyric_layout_style_signature(
            Style(custom_style_schemes={"角色A": changed})
        )

    base = lyric_layout_style_signature(style)
    assert base == signature_with(
        replace(
            scheme,
            decoration_kind="shadow",
            shadow_offset_x=12,
            shadow_offset_y=-6,
            glow_radius_px=40,
            glow_before_radius_px=40,
            glow_after_radius_px=60,
            glow_concentration_level=2,
        )
    )
    assert base == signature_with(
        replace(
            scheme,
            ruby_decoration_kind="glow",
            ruby_shadow_offset_x=9,
            ruby_shadow_offset_y=4,
            ruby_glow_radius_px=50,
            ruby_glow_before_radius_px=50,
            ruby_glow_after_radius_px=70,
            ruby_glow_concentration_level=0,
        )
    )
    assert base == signature_with(
        replace(scheme, ruby_horizontal_gradient_with_main=False)
    )

    # 字号仍是几何字段，必须使布局签名失效。
    assert base != signature_with(replace(scheme, font_size_px=64))


def test_lyric_layout_signature_ignores_lit_volume_visual_fields() -> None:
    """指示灯/音量柱的纯绘制参数不作废布局缓存，时序字段仍必须作废。

    灯组是行首叠加层，位置/大小/闪烁/过渡/对齐只在渲染期消费
    （render/elements/signal.py），碰撞包络只测纯主字形 path
    （``_display_line_horizontal_ink_rect``）。参与排版的只有时序字段：
    ``lit_enabled`` / ``volume_enabled`` 决定段首行是否有信号窗口
    （``lit_signal_active``），duration / waiting / time_offset 决定窗口
    提前量（``signal_lead_in_ms`` → 显示窗口与分页输入）。
    """
    from krok_helper.subtitle_render.engine.value_signature import (
        lyric_layout_style_signature,
    )

    base = lyric_layout_style_signature(Style(lit_enabled=True, volume_enabled=True))

    visual_only = Style(
        lit_enabled=True,
        volume_enabled=True,
        lit_style="image",
        lit_number=8,
        lit_size=99,
        lit_offset_x=-120,
        lit_offset_y=40,
        lit_tracking=6,
        lit_stroke_width=9,
        lit_stroke_soften=5,
        lit_opacity_pct=42,
        lit_edge_brightness_pct=11,
        lit_shadow=False,
        lit_transition_mode="slide",
        lit_transition_ratio_pct=20,
        lit_transition_angle_deg=45,
        lit_transition_distance=64,
        volume_appearance_mode="auto",
        volume_auto_size_ratio_pct=70,
        volume_auto_column_ratio_pct=30,
        volume_size=120,
        volume_offset_x=-30,
        volume_offset_y=12,
        volume_column_width=20,
        volume_column_count=8,
        volume_column_spacing=7,
        volume_align=0,
        volume_ratio=5.5,
        volume_stroke_width=6,
        volume_opacity_pct=80,
        volume_flash_times=9,
        volume_flash_duration_ratio=0.5,
        volume_transition_ratio_pct=40,
        volume_fill_color="#101010",
        volume_stroke_color="#202020",
        volume_overlay_fill_color="#303030",
        volume_overlay_stroke_color="#404040",
    )
    assert base == lyric_layout_style_signature(visual_only)

    # 时序字段改变显示窗口 / 分页输入，签名必须失效。
    for timing_change in (
        {"lit_enabled": False},
        {"volume_enabled": False},
        {"signals_duration_ms": 8000},
        {"lit_waiting_time_ms": 500},
        {"lit_time_offset_ms": -300},
        {"volume_duration_ms": 9000},
        {"volume_waiting_time_ms": 600},
        {"volume_time_offset_ms": -400},
    ):
        assert base != lyric_layout_style_signature(
            replace(Style(lit_enabled=True, volume_enabled=True), **timing_change)
        ), timing_change


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _blank(w=800, h=450) -> QImage:
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor("#101010"))
    return img


def _pixel_hash(img: QImage) -> int:
    """Bits 的 hash 近似可比对，足够做 diff 断言。"""
    bits = img.constBits()
    bits.setsize(img.sizeInBytes())
    return hash(bytes(bits))


def _ink_bounds(img: QImage, bg: QColor = QColor("#101010")) -> tuple[int, int, int, int]:
    left = img.width()
    top = img.height()
    right = -1
    bottom = -1
    bg_rgb = bg.rgb()
    for y in range(img.height()):
        for x in range(img.width()):
            if img.pixel(x, y) == bg_rgb:
                continue
            left = min(left, x)
            top = min(top, y)
            right = max(right, x)
            bottom = max(bottom, y)
    return left, top, right, bottom


def _bounds_size(bounds: tuple[int, int, int, int]) -> tuple[int, int]:
    left, top, right, bottom = bounds
    if right < left or bottom < top:
        return 0, 0
    return right - left + 1, bottom - top + 1


def _solid_fill(color: str) -> PaintFill:
    return PaintFill(
        mode="solid",
        color=color,
        start_color=color,
        end_color=color,
        gradient_stops=[(0, color), (100, color)],
        split_top_color=color,
        split_bottom_color=color,
    )


def _dominant_bounds(
    img: QImage,
    *,
    channel: str,
    left: int = 0,
    right: int | None = None,
    margin: int = 25,
) -> tuple[int, int, int, int]:
    channel_index = {"red": 0, "green": 1, "blue": 2}[channel]
    right = img.width() - 1 if right is None else right
    bounds = [img.width(), img.height(), -1, -1]
    for y in range(img.height()):
        for x in range(max(left, 0), min(right, img.width() - 1) + 1):
            color = QColor(img.pixel(x, y))
            values = (color.red(), color.green(), color.blue())
            value = values[channel_index]
            if value < 80 or any(
                value <= other + margin
                for index, other in enumerate(values)
                if index != channel_index
            ):
                continue
            bounds[0] = min(bounds[0], x)
            bounds[1] = min(bounds[1], y)
            bounds[2] = max(bounds[2], x)
            bounds[3] = max(bounds[3], y)
    return tuple(bounds)  # type: ignore[return-value]


def _assert_blue_pixels_in(
    img: QImage,
    *,
    left: int,
    right: int,
    top: int = 0,
    bottom: int | None = None,
) -> None:
    bottom = img.height() - 1 if bottom is None else bottom
    for y in range(max(top, 0), min(bottom, img.height() - 1) + 1):
        for x in range(max(left, 0), min(right, img.width() - 1) + 1):
            color = QColor(img.pixel(x, y))
            if (
                color.blue() >= 160
                and color.blue() > color.red() + 40
                and color.blue() > color.green() + 40
            ):
                return
    pytest.fail("expected blue signal pixels in region")


def _assert_light_pixels_in(
    img: QImage,
    *,
    left: int,
    right: int,
    top: int = 0,
    bottom: int | None = None,
) -> None:
    bottom = img.height() - 1 if bottom is None else bottom
    for y in range(max(top, 0), min(bottom, img.height() - 1) + 1):
        for x in range(max(left, 0), min(right, img.width() - 1) + 1):
            color = QColor(img.pixel(x, y))
            if color.red() >= 180 and color.green() >= 180 and color.blue() >= 180:
                return
    pytest.fail("expected light text pixels in region")


def _track() -> TimingTrack:
    line = TimingLine(
        chars=[
            TimingChar(text="あ", start_ms=1000),
            TimingChar(text="い", start_ms=1500),
            TimingChar(text="う", start_ms=2000),
        ],
        end_ms=2500,
    )
    return TimingTrack(lines=[line])


def _two_line_track() -> TimingTrack:
    line1 = TimingLine(
        chars=[
            TimingChar(text="あ", start_ms=1000),
            TimingChar(text="い", start_ms=1500),
        ],
        end_ms=2000,
    )
    line2 = TimingLine(
        chars=[
            TimingChar(text="う", start_ms=3000),
            TimingChar(text="え", start_ms=3500),
        ],
        end_ms=4000,
    )
    return TimingTrack(lines=[line1, line2])


def _track_with_ruby() -> TimingTrack:
    line = TimingLine(
        chars=[
            TimingChar(text="漢", start_ms=1000),
            TimingChar(text="字", start_ms=1500),
        ],
        end_ms=2000,
    )
    return TimingTrack(
        lines=[line],
        rubies=[
            RubyAnnotation(
                kanji="漢字",
                reading="かんじ",
                pos_start_ms=1000,
                pos_end_ms=2000,
            )
        ],
    )


def _track_with_timed_ruby() -> TimingTrack:
    line = TimingLine(
        chars=[
            TimingChar(text="漢", start_ms=1000),
            TimingChar(text="字", start_ms=1500),
        ],
        end_ms=2500,
    )
    return TimingTrack(
        lines=[line],
        rubies=[
            RubyAnnotation(
                kanji="漢字",
                reading="かんじ",
                reading_part_ms=[500, 1000],
                pos_start_ms=1000,
                pos_end_ms=2500,
            )
        ],
    )


def _singer_track(singer_id: int = 1) -> TimingTrack:
    line = TimingLine(
        chars=[TimingChar(text="A", start_ms=1000)],
        end_ms=2000,
        singer_label=f"S{singer_id}",
        singer_id=singer_id,
    )
    return TimingTrack(lines=[line])


def _gradient_karaoke(stops=((0, "#FF0000"), (100, "#0000FF"))) -> KaraokeColors:
    paint = PaintFill(
        mode="gradient_horizontal",
        gradient_stops=tuple((position, color) for position, color in stops),
    )
    return KaraokeColors(
        before=KaraokeColorState(text=paint),
        after=KaraokeColorState(text=paint),
    )


def test_lit_auto_appearance_derives_size_and_colors_from_font():
    # auto 模式（出厂默认）：灯边长 = 字号 × 50%，描边宽 = 文字描边 ×
    # 灯尺寸/字号（上限半个灯宽）；颜色跟随主文字走字后填充/描边。
    # 工程字段不被改写。
    from krok_helper.subtitle_render.domain.models import resolve_lit_appearance

    style = Style(
        lit_enabled=True,
        font_size_px=100,
        stroke_width_px=8,
        base_color="#010203",
        fill_color="#040506",
        stroke_color="#070809",
    )
    assert Style().lit_appearance_mode == "auto"
    projected = resolve_lit_appearance(style)
    assert (projected.lit_size, projected.lit_stroke_width) == (50, 4)
    assert projected.lit_fill_color == "#040506"
    assert projected.lit_stroke_color == "#070809"
    # 原始样式保持手动字段原值（渲染期解析，不回写工程）。
    assert style.lit_size == 45
    assert style.lit_fill_color == "#0000FF"
    # custom 模式与未启用模块时原样返回。
    custom = resolve_lit_appearance(
        replace(style, lit_appearance_mode="custom")
    )
    assert custom.lit_size == 45
    assert custom.lit_fill_color == "#0000FF"
    disabled = resolve_lit_appearance(replace(style, lit_enabled=False))
    assert disabled.lit_size == 45
    legacy = replace(style, lit_style="volume")
    assert resolve_lit_appearance(legacy) is legacy
    smaller = resolve_lit_appearance(replace(style, font_size_px=40))
    assert (smaller.lit_size, smaller.lit_stroke_width) == (20, 4)


def test_auto_appearance_basis_counts_signal_host_lines():
    # 「跟随字体」大小推导基准的统计口径：只统计信号宿主行（段首行），
    # 每行按第一个非空白字符的角色投一票——与 auto 档装饰源（段首行
    # 第一个角色）同构；非宿主行的角色分布不参与。
    from krok_helper.subtitle_render.engine.style.style_semantics import (
        auto_appearance_basis,
    )

    style = Style(
        volume_enabled=True,
        section_gap_ms=1000,
        custom_style_schemes={
            "主": SubtitleStyleScheme(font_size_px=200),
            "副": SubtitleStyleScheme(font_size_px=40),
        },
    )

    def mkline(pairs, start, end):
        return TimingLine(
            chars=[
                TimingChar(text=text, start_ms=start, role_label=role)
                for text, role in pairs
            ],
            end_ms=end,
        )

    # L1/L3/L4 是段首行（行间奏 > section_gap），分别投 主/副/主；
    # L2 是段内行，三个「副」字符不参与——「主」仍以 2:1 胜出。
    track = TimingTrack(
        lines=[
            mkline([("あ", "主"), ("い", None)], 0, 1000),
            mkline([("あ", "副")] * 3, 1100, 2000),
            mkline([("あ", "副"), ("い", None)], 5000, 6000),
            mkline([("あ", "主")], 9000, 10_000),
        ]
    )
    assert auto_appearance_basis(style, track).font_size_px == 200

    # 段首行首字无标签 → 全局默认桶胜出，返回原对象（旧口径零开销路径）。
    plain = TimingTrack(
        lines=[
            mkline([("あ", None)], 0, 1000),
            mkline([("あ", None)], 5000, 6000),
        ]
    )
    assert auto_appearance_basis(style, plain) is style

    # 段首行首字空白（如前导空格）→ 跳过空白取第一个非空白字符的角色；
    # 段内行的「主」再多也不投票。
    space_leading = TimingTrack(
        lines=[
            mkline([(" ", "主"), ("あ", "副")], 0, 1000),
            mkline([("あ", "主"), ("あ", "主")], 1100, 2000),
        ]
    )
    assert auto_appearance_basis(style, space_leading).font_size_px == 40

    # 未知标签（方案表悬空）计入全局默认桶；平票取先出现的段首行。
    ghost_then_role = TimingTrack(
        lines=[
            mkline([("あ", "幽灵")], 0, 1000),
            mkline([("あ", "主")], 5000, 6000),
        ]
    )
    assert auto_appearance_basis(style, ghost_then_role) is style
    tie_first_wins = TimingTrack(
        lines=[
            mkline([("あ", "副")], 0, 1000),
            mkline([("あ", "主")], 5000, 6000),
        ]
    )
    assert auto_appearance_basis(style, tie_first_wins).font_size_px == 40

    # 被导唱符替代的行首单元不显示，不投票：取替代后第一个可见字符。
    from krok_helper.subtitle_render.domain.timing import GuideSymbol

    replaced = mkline([("h", "副"), ("あ", "主")], 0, 1000)
    replaced.guide_symbol = GuideSymbol(
        kind="bitmap", bitmap_before_path="avatar.png", replacement_prefix=("h",)
    )
    assert (
        auto_appearance_basis(style, TimingTrack(lines=[replaced])).font_size_px
        == 200
    )

    # 信号模块全关（无宿主行）/竖排/无轨道：回退全局主样式。
    disabled = Style(custom_style_schemes=style.custom_style_schemes)
    assert auto_appearance_basis(disabled, track) is disabled
    vertical = replace(style, vertical=True)
    assert auto_appearance_basis(vertical, track) is vertical
    assert auto_appearance_basis(style, None) is style


def test_signal_head_overrides_per_module():
    # 挂载行开关（特效行开关）：音量柱/指示灯各自的宿主行 = 段首基线
    # ∪ 强制开 − 强制关；并集供显示过滤；逐行 lead 只算该行实际挂载的模块。
    from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
    from krok_helper.subtitle_render.engine.layout.display.signal import (
        lit_signal_head_context,
        signal_head_context,
        signal_host_context,
        signal_host_lead_map,
        volume_signal_head_context,
    )

    def mk(start, end, vol=None, lit=None):
        line = TimingLine(chars=[TimingChar(text="あ", start_ms=start)], end_ms=end)
        line.volume_head_override = vol
        line.lit_head_override = lit
        return line

    # 三段（段间奏 > section_gap）：段首 = 行 0/2/4。
    style = Style(
        volume_enabled=True,
        lit_enabled=True,
        lit_style="circle",
        section_gap_ms=1000,
        volume_duration_ms=2000,
        signals_duration_ms=1000,
    )
    track = TimingTrack(
        lines=[
            mk(0, 1000, vol=False),  # 段首柱强制关
            mk(1100, 2000),
            mk(5000, 6000),
            mk(6100, 7000, lit=True),  # 段内灯强制开
            mk(9000, 10_000, lit=False),  # 段首灯强制关
        ]
    )
    with layout_pass():
        assert sorted(signal_head_context(track, style)) == [0, 2, 4]
        assert sorted(volume_signal_head_context(track, style)) == [2, 4]
        assert sorted(lit_signal_head_context(track, style)) == [0, 2, 3]
        assert sorted(signal_host_context(track, style)) == [0, 2, 3, 4]
        leads = signal_host_lead_map(track, style)
    # 行0 柱关灯开 → 只算灯提前量；行2 双模块 → 取最大；行3 仅灯；行4 仅柱。
    assert leads == {0: 1000, 2: 2000, 3: 1000, 4: 2000}

    # legacy lit_style="volume" 工程的柱组走 volume 覆盖口径（同一个开关）。
    legacy = replace(style, volume_enabled=False, lit_style="volume")
    with layout_pass():
        assert sorted(volume_signal_head_context(track, legacy)) == [2, 4]
        assert lit_signal_head_context(track, legacy) is None
    # 信号模块全关 / 竖排：无宿主。
    disabled = replace(style, volume_enabled=False, lit_enabled=False)
    vertical = replace(style, vertical=True)
    with layout_pass():
        assert signal_host_context(track, disabled) is None
        assert signal_host_context(track, vertical) is None


def _lit_auto_pixel_base(**overrides) -> dict:
    base = dict(
        font_size_px=32,
        line_y_margin_px=10,
        dual_line_layout=False,
        line_lead_in_ms=2000,
        entry_anim="none",
        exit_anim="none",
        section_head_anim="none",
        lit_enabled=True,
        signals_duration_ms=1000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_number=4,
        # 偏移字段存储恒为 1080 基准（同扫字线）：小画布测试（h=90）下
        # -24 会被折算成 -2、灯贴上正文，采样分区重叠；基准取 -240 让
        # 90 画布下仍有 ~20px 间隔。
        lit_offset_y=-240,
        # 颜色/几何类取样用 none：激活灯满亮到窗口终点，避免采到淡出尾帧。
        lit_transition_mode="none",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
    )
    base.update(overrides)
    return base


def _lit_role_scheme_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar(text="あ", start_ms=1000, role_label="赤"),
                    TimingChar(text="い", start_ms=1300),
                ],
                end_ms=2000,
            )
        ]
    )


def test_lit_role_appearance_sizing_matches_auto(qapp):
    # role 档灯大小推导与 auto 一致；custom 仍用独立字段。
    from krok_helper.subtitle_render.domain.models import resolve_lit_appearance

    base = Style(lit_enabled=True, font_size_px=64, stroke_width_px=8)
    auto = resolve_lit_appearance(base)
    role = resolve_lit_appearance(
        replace(base, lit_appearance_mode="role", lit_role_name="__global__")
    )
    assert (role.lit_size, role.lit_stroke_width) == (
        auto.lit_size,
        auto.lit_stroke_width,
    )
    custom = resolve_lit_appearance(replace(base, lit_appearance_mode="custom"))
    assert custom.lit_size == 45


def _tmp_lamp_sprite():
    import tempfile
    from pathlib import Path

    sprite = QImage(24, 16, QImage.Format.Format_ARGB32)
    sprite.fill(QColor("#FF0000"))
    path = Path(tempfile.gettempdir()) / "krok_lit_auto_lamp.png"
    assert sprite.save(str(path))
    return path


def _region_color_weight(
    img: QImage,
    left: int,
    right: int,
    bg: QColor = QColor("#101010"),
    threshold: int = 9,
) -> int:
    """Sum per-pixel channel distance from ``bg`` inside the region.

    与背景色距之和与不透明度成正比，可区分「淡出中」与「满亮度」——
    纯墨迹计数会把 2% 透明度的残影也当成完全可见。
    """
    total = 0
    for y in range(img.height()):
        for x in range(max(left, 0), min(right, img.width() - 1) + 1):
            color = QColor(img.pixel(x, y))
            distance = (
                abs(color.red() - bg.red())
                + abs(color.green() - bg.green())
                + abs(color.blue() - bg.blue())
            )
            if distance >= threshold:
                total += distance
    return total


def _volume_exit_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar(text="あ", start_ms=1000),
                    TimingChar(text="い", start_ms=1300),
                ],
                end_ms=2000,
            )
        ]
    )


def _two_section_track() -> TimingTrack:
    """S1 = 两页（每页 2 行），S2 = 一页；行 0 / 4 是各段第一页第一行。"""

    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("あ", 10_000)], end_ms=11_000),
            TimingLine(chars=[TimingChar("い", 12_000)], end_ms=13_000),
            TimingLine(chars=[TimingChar("う", 14_000)], end_ms=15_000),
            TimingLine(chars=[TimingChar("え", 16_000)], end_ms=17_000),
            TimingLine(chars=[TimingChar("お", 30_000)], end_ms=31_000),
            TimingLine(chars=[TimingChar("か", 32_000)], end_ms=33_000),
        ]
    )
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(pages=[TrackPage(2), TrackPage(2)]),
            TrackSection(pages=[TrackPage(2)]),
        ]
    )
    return track


def _volume_style(**overrides) -> Style:
    values = {
        "font_size_px": 20,
        "line_y_margin_px": 10,
        "dual_line_layout": True,
        "line_lead_in_ms": 200,
        "line_tail_ms": 100,
        "lit_enabled": True,
        "lit_shadow": False,
        "signals_duration_ms": 4_000,
    }
    # 出厂默认 auto 会切到装饰管线；这些测试钉的是既有 custom 行为。
    values.setdefault("lit_appearance_mode", "custom")
    values.update(overrides)
    return Style(**values)


def _reversed_timing_track() -> TimingTrack:
    """整行时间戳严格逆序：文字仍从左到右排，但行尾字符最先唱。"""
    line = TimingLine(
        chars=[
            TimingChar(text="A", start_ms=4000),
            TimingChar(text="B", start_ms=3000),
            TimingChar(text="C", start_ms=2000),
        ],
        end_ms=1000,
    )
    track = TimingTrack(lines=[line])
    normalize_reversed_wipe_lines(track)
    return track


def _glow_after_style() -> Style:
    # before/after 发光色不同 → 已唱发光需要单独的 after-glow 层
    return Style(
        decoration_kind="glow",
        glow_radius_px=12,
        glow_before_radius_px=12,
        glow_after_radius_px=12,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(shadow=PaintFill(color="#000000")),
            after=KaraokeColorState(shadow=PaintFill(color="#FF8800")),
        ),
    )


def _solid_color_pixel_count(img: QImage, *, r: int, g: int, b: int) -> int:
    """统计接近指定纯色（且不透明）的像素数，用于区分 before/after 着色层。"""
    rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
    bits = rgba.constBits()
    bits.setsize(rgba.sizeInBytes())
    arr = np.frombuffer(bytes(bits), dtype=np.uint8).reshape(rgba.height(), rgba.width(), 4)
    mask = (
        (np.abs(arr[:, :, 0].astype(int) - r) < 50)
        & (np.abs(arr[:, :, 1].astype(int) - g) < 50)
        & (np.abs(arr[:, :, 2].astype(int) - b) < 50)
        & (arr[:, :, 3] > 180)
    )
    return int(np.count_nonzero(mask))


def test_ruby_unit_layouts_measures_latin_units_with_script_font(qapp, monkeypatch):
    """拉丁注音单元必须用拉丁字体测量（GPU 对齐，2026-09 英数注音挤压修复）。

    用假字体 + 不同 pixelSize 保证在 offscreen 退化字体环境下也可区分：
    旧逻辑在 stretch==100 时用日文 ruby 字体的墨水宽 + 调用方 metrics 的
    advance 混合测量，宽度会矮于拉丁字体自身口径。
    """
    def fake_font(family: str, size: int) -> QFont:
        font = QFont(family)
        font.setPixelSize(size)
        return font

    jp_font = fake_font("FakeRubyJP", 30)
    latin_font = fake_font("FakeRubyLatin", 45)

    def fake_build_ruby_font(style):
        return QFont(jp_font)

    def fake_build_for_text(style, text):
        return QFont(latin_font if text.strip() == "O" else jp_font)

    monkeypatch.setattr(ruby_layout, "build_ruby_font", fake_build_ruby_font)
    monkeypatch.setattr(ruby_layout, "build_ruby_font_for_text", fake_build_for_text)
    style = Style(font_family="FakeRubyMeasureKeyJP")
    measure_style = replace(
        style,
        font_size_px=ruby_style.ruby_font_size(style),
        stroke_width_px=ruby_style.ruby_stroke_width(style),
        stroke2_width_px=ruby_style.ruby_stroke2_width(style),
    )

    layouts = ruby_layout.ruby_unit_layouts(
        ["O"], QFontMetrics(jp_font), style
    )

    latin_metrics = QFontMetrics(latin_font)
    expected = float(
        text_metrics.char_layout_width(
            "O", latin_font, latin_metrics, latin_metrics, None, measure_style
        )
    )
    assert layouts[0][1] == expected


def test_ruby_pair_gap_floors_math(qapp):
    """净空 = 两层描边需要量 − 该对单元 gap=0 时的墨迹间距。"""
    style = Style(
        ruby_stroke_width_px=10,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=3,
    )
    fakes = [
        ("a", 20.0, 0.0, 5.0, 15.0),
        ("b", 20.0, 0.0, 5.0, 15.0),
        ("c", 30.0, 0.0, 2.0, 26.0),
    ]
    # needed = 13；ab 对余量 = (20-15)+5 = 10 → 下限 3；
    # bc 对余量 = (20-15)+2 = 7 → 下限 6。
    assert ruby_layout.ruby_pair_gap_floors(fakes, style) == [3.0, 6.0]

    # 二重描边关闭时需要量降到一重：ab 对描边预留恰好覆盖 → 0；
    # bc 对的右单元墨迹距盒左缘仅 2px（< 预留的一半描边），一重仍缺 3。
    no_edge2 = replace(style, ruby_stroke2_enabled=False)
    assert ruby_layout.ruby_pair_gap_floors(fakes, no_edge2) == [0.0, 3.0]

    # 余量充足（假名典型形态）→ 全 0，布局不受影响。
    roomy = [("あ", 40.0, 0.0, 10.0, 30.0), ("い", 40.0, 0.0, 10.0, 30.0)]
    assert ruby_layout.ruby_pair_gap_floors(roomy, style) == [0.0]


def test_ruby_pair_gap_floors_negative_interval_disables_guard(qapp):
    """注音字间距为负 = 用户主动压紧，净空整体停用。"""
    style = Style(
        ruby_stroke_width_px=10,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=3,
        ruby_interval_px=-1,
    )
    fakes = [
        ("a", 20.0, 0.0, 5.0, 15.0),
        ("b", 20.0, 0.0, 5.0, 15.0),
    ]
    assert ruby_layout.ruby_pair_gap_floors(fakes, style) == [0.0]
    assert ruby_layout.ruby_pair_gap_floors(fakes, None) == [0.0]


def test_build_ruby_font_for_text_matches_gpu_latin_fallback_chain(qapp, monkeypatch):
    monkeypatch.setattr(ruby_style, "resolve_qt_font_family", lambda name: name)

    follow_main = Style(
        font_family="JP",
        font_family_latin="LATIN",
        font_weight=400,
        latin_font_weight=600,
    )
    font = ruby_style.build_ruby_font_for_text(follow_main, "LOVE")
    assert font.family() == "LATIN"
    # GPU：follow-main 拉丁注音继承主文字字重（gpu_scene_projection 的
    # rubyLatinFontWeight 对 rubyFontWeight 取回退），不是主拉丁字重。
    assert int(font.weight()) == 400
    assert ruby_style.build_ruby_font_for_text(follow_main, "かな").family() == "JP"

    explicit = Style(
        font_family="JP",
        font_family_latin="LATIN",
        ruby_font_follow_main=False,
        ruby_font_family="RUBY_JP",
        ruby_font_size_px=30,
        ruby_font_weight=400,
    )
    font = ruby_style.build_ruby_font_for_text(explicit, "LOVE")
    # GPU：ruby 拉丁族未设时，主拉丁族优先于 ruby 族。
    assert font.family() == "LATIN"
    assert int(font.weight()) == 400

    explicit_latin = replace(
        explicit, ruby_font_family_latin="RUBY_LATIN", ruby_latin_font_weight=800
    )
    font = ruby_style.build_ruby_font_for_text(explicit_latin, "LOVE")
    assert font.family() == "RUBY_LATIN"
    assert int(font.weight()) == 800


def test_ruby_measure_key_tracks_per_unit_font_fields():
    base = Style(font_family="JP", font_family_latin="LATIN")
    base_key = ruby_layout._ruby_measure_key(base)
    for field, value in [
        ("font_family_latin", "OTHER"),
        ("ruby_font_family", "RUBY"),
        ("ruby_font_family_latin", "RUBY_LATIN"),
        ("ruby_latin_font_size_px", 20),
        ("ruby_latin_font_weight", 700),
        ("ruby_font_follow_main", False),
    ]:
        assert ruby_layout._ruby_measure_key(replace(base, **{field: value})) != (
            base_key
        )


def _equal_glow_style(**kwargs) -> Style:
    # 前后光同色同半径（等态）：光晕由编组层整幅供给的唯一档位。
    return Style(
        decoration_kind="glow",
        glow_radius_px=18,
        glow_before_radius_px=18,
        glow_after_radius_px=18,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(shadow=PaintFill(color="#3366FF")),
            after=KaraokeColorState(shadow=PaintFill(color="#3366FF")),
        ),
        **kwargs,
    )


def _image_rgba_array(img: QImage) -> np.ndarray:
    rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
    bits = rgba.constBits()
    bits.setsize(rgba.sizeInBytes())
    return (
        np.frombuffer(bytes(bits), dtype=np.uint8)
        .reshape(rgba.height(), rgba.width(), 4)
        .copy()
    )


def _glow_split_style(*, before_radius: int = 12, after_radius: int = 12) -> Style:
    colors = KaraokeColors(
        before=KaraokeColorState(
            text=_solid_fill("#FFFFFF"),
            stroke=_solid_fill("#FFFFFF"),
            shadow=_solid_fill("#FF0000"),
        ),
        after=KaraokeColorState(
            text=_solid_fill("#FFFFFF"),
            stroke=_solid_fill("#FFFFFF"),
            shadow=_solid_fill("#0000FF"),
        ),
    )
    return Style(
        decoration_kind="glow",
        glow_before_radius_px=before_radius,
        glow_after_radius_px=after_radius,
        karaoke_colors=colors,
        stroke_width_px=0,
        line_y_position="center",
        entry_anim="utopia",
        exit_anim="none",
    )


# ---------------------------------------------------------------------------
# 标题字幕 overlay（B7）
# ---------------------------------------------------------------------------


def _title_track() -> TimingTrack:
    line = TimingLine(
        chars=[TimingChar(text="あ", start_ms=2000), TimingChar(text="い", start_ms=2500)],
        end_ms=30000,
    )
    return TimingTrack(meta=TimingTrackMeta(title="曲名", artist="歌手"), lines=[line])


def _core_pixels(img: QImage, rgb: int) -> set[tuple[int, int]]:
    """严格等于 ``rgb`` 的像素，即被该图层完全覆盖、没混进抗锯齿的核心。"""
    return {
        (x, y)
        for y in range(img.height())
        for x in range(img.width())
        if img.pixel(x, y) & 0xFFFFFF == rgb
    }


def test_title_overlay_defaults_match_nicokara(qapp):
    # 指定 N3 项目「情報小」走字前外观（标题永不走字）
    t = TitleOverlay()
    assert t.font_family == "UD デジタル 教科書体 N-B"
    assert t.font_family_latin == "Comic Sans MS"
    assert t.font_size_px == 40 and t.font_weight == 700
    assert t.fill.color == "#EBEBEB"
    assert t.stroke.color == "#000000" and t.stroke_width_px == 5
    assert t.stroke2.color == "#FFFFFF" and t.stroke2_width_px == 0
    assert t.decoration_kind == "glow" and t.glow_radius_px == 2
    assert t.shadow.color == "#FFFFFF"


def test_title_decoration_uses_before_snapshot(qapp):
    """标题不走字：颜色和装饰全部取走字前快照，不混用走字后槽。"""
    from krok_helper.subtitle_render.engine.style.title_semantics import (
        resolve_title_overlay,
        resolve_title_role_overlay,
    )

    schemes = dict(Style().custom_style_schemes)
    schemes["标题"] = replace(
        schemes["标题"],
        decoration_kind="glow",
        decoration_kind_before="shadow",
        glow_before_radius_px=2,
        glow_after_radius_px=17,
        glow_before_concentration_level=-1,
        glow_concentration_level=1,
        shadow_before_offset_x=-4,
        shadow_before_offset_y=6,
        shadow_offset_x=8,
        shadow_offset_y=9,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(
                text=_solid_fill("#112233"),
                stroke=_solid_fill("#223344"),
                stroke2=_solid_fill("#334455"),
                shadow=_solid_fill("#445566"),
            ),
            after=KaraokeColorState(
                text=_solid_fill("#AABBCC"),
                stroke=_solid_fill("#BBCCDD"),
                stroke2=_solid_fill("#CCDDEE"),
                shadow=_solid_fill("#DDEEFF"),
            ),
        ),
    )
    schemes["角色A"] = SubtitleStyleScheme(
        decoration_kind="glow",
        decoration_kind_before="shadow",
        glow_before_radius_px=3,
        glow_after_radius_px=19,
        glow_before_concentration_level=2,
        glow_concentration_level=0,
        shadow_before_offset_x=-5,
        shadow_before_offset_y=7,
        shadow_offset_x=10,
        shadow_offset_y=11,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(
                text=_solid_fill("#010203"),
                shadow=_solid_fill("#040506"),
            ),
            after=KaraokeColorState(
                text=_solid_fill("#F0E0D0"),
                shadow=_solid_fill("#D0C0B0"),
            ),
        ),
    )
    style = Style(
        title_overlays=[TitleOverlay(enabled=True, scheme_name="标题")],
        custom_style_schemes=schemes,
    )
    resolved = resolve_title_overlay(style)
    assert resolved.decoration_kind == "shadow"
    assert resolved.glow_radius_px == 2
    assert resolved.glow_concentration_level == -1
    assert resolved.shadow_offset_x == -4
    assert resolved.shadow_offset_y == 6
    # 标题一直用走字前配色；装饰色与文字色同源，不能取走字后的值。
    assert resolved.fill.color == "#112233"
    assert resolved.shadow.color == "#445566"

    role_title = resolve_title_role_overlay(style, resolved, "角色A")
    assert role_title.decoration_kind == "shadow"
    assert role_title.glow_radius_px == 3
    assert role_title.glow_concentration_level == 2
    assert role_title.shadow_offset_x == -5
    assert role_title.shadow_offset_y == 7
    assert role_title.fill.color == "#010203"
    assert role_title.shadow.color == "#040506"


def test_old_project_title_fields_migrate_to_scheme_and_layout():
    """旧工程（标题带显式外观、无布局引用）加载后外观折算进方案与布局。"""
    payload = {
        "title_overlay": {
            "enabled": True,
            "text_template": "T",
            "font_family": "Custom Font",
            "font_size_px": 77,
            "anchor": "bottom_right",
            "align": "right",
            "offset_x": 30,
            "offset_y": 40,
            "line_gap_px": 22,
        },
        "custom_style_schemes": {},
        "layouts": [],
    }
    restored = style_from_dict(payload)
    scheme = restored.custom_style_schemes["标题"]
    assert scheme.font_family == "Custom Font"
    assert scheme.font_size_px == 77
    assert scheme.karaoke_colors.before.text.color == "#EBEBEB"
    # 位置折算成新布局并被标题引用
    assert restored.title_overlays[0].layout_index == 1
    layout = restored.layouts[0]
    assert layout.line_y_position == "bottom"
    assert layout.line_alignments == ["right"]
    assert layout.horizontal_margin_px == 30
    assert layout.line_y_margin_px == 40
    assert layout.line_gap_px == 22


# ---------------------------------------------------------------------------
# 竖排（縦書き）整条路径迁入 LayerCompositor（主文本 + ruby），与直绘像素一致
# ---------------------------------------------------------------------------


def _img_rows_rgba(image: QImage) -> np.ndarray:
    img = image.convertToFormat(QImage.Format.Format_RGBA8888)
    h, w = img.height(), img.width()
    bpl = img.bytesPerLine()
    ptr = img.constBits()
    ptr.setsize(img.sizeInBytes())
    arr = np.frombuffer(ptr, dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return arr[:, : w * 4].copy()


# ---------------------------------------------------------------------------
# P1：N3 布局对齐（负值间距 / ルビ間隔 / ルビ配置 / 余白警告）
# ---------------------------------------------------------------------------

from krok_helper.subtitle_render.engine.layout.display.diagnostics import (  # noqa: E402
    LayoutMarginWarning,
)
from krok_helper.subtitle_render.engine.layout.display.schedule import (  # noqa: E402
    apply_constrained_page_sync,
)
from krok_helper.subtitle_render.engine.layout.display.resolver import (  # noqa: E402
    apply_animation_time_guard,
)
from krok_helper.subtitle_render.engine.layout.display import (  # noqa: E402
    resolver as display_resolver,
)
from krok_helper.subtitle_render.engine.layout.line.style import (  # noqa: E402
    auto_entry_reserve_ms,
    auto_exit_reserve_ms,
)
from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict  # noqa: E402


def test_style_dict_roundtrip_keeps_n3_layout_fields():
    style = Style(
        line_gap_px=-30,
        letter_spacing_px=-8,
        ruby_gap_px=-4,
        ruby_interval_px=-6,
        ruby_alignment="center",
    )
    restored = style_from_dict(style_to_dict(style))

    assert restored.line_gap_px == -30
    assert restored.letter_spacing_px == -8
    assert restored.ruby_gap_px == -4
    assert restored.ruby_interval_px == -6
    assert restored.ruby_alignment == "center"
    # 非法值回退默认
    assert style_from_dict({"ruby_alignment": "bogus"}).ruby_alignment == "auto"


def test_style_dict_roundtrip_keeps_glow_concentration_levels():
    style = Style(
        glow_concentration_level=2,
        ruby_glow_concentration_level=1,
        custom_style_schemes={
            "B": SubtitleStyleScheme(
                glow_concentration_level=1,
                ruby_glow_concentration_level=2,
            )
        },
        title_overlays=[TitleOverlay(glow_concentration_level=2)],
    )

    restored = style_from_dict(style_to_dict(style))

    assert restored.glow_concentration_level == 2
    assert restored.ruby_glow_concentration_level == 1
    assert restored.custom_style_schemes["B"].glow_concentration_level == 1
    assert restored.custom_style_schemes["B"].ruby_glow_concentration_level == 2
    assert restored.title_overlays
    assert restored.title_overlays[0].glow_concentration_level == 2

    disabled = style_from_dict(style_to_dict(Style(glow_concentration_level=-1)))
    assert disabled.glow_concentration_level == -1


def test_glow_concentration_payloads_are_clamped():
    assert style_from_dict({"glow_concentration_level": -1}).glow_concentration_level == -1
    assert style_from_dict({"glow_concentration_level": -2}).glow_concentration_level == -1
    assert style_from_dict({"glow_concentration_level": 8}).glow_concentration_level == 2
    assert style_from_dict({}).ruby_glow_concentration_level is None
    restored = style_from_dict(
        {
            "ruby_glow_concentration_level": 9,
            "custom_style_schemes": {
                "B": {
                    "glow_concentration_level": -2,
                    "ruby_glow_concentration_level": 5,
                }
            },
            "title_overlay": {"glow_concentration_level": 99},
        }
    )
    assert restored.ruby_glow_concentration_level == 2
    assert restored.custom_style_schemes["B"].glow_concentration_level == -1
    assert restored.custom_style_schemes["B"].ruby_glow_concentration_level == 2
    assert restored.title_overlays
    assert restored.title_overlays[0].glow_concentration_level == 2


def test_style_migration_materializes_ruby_decoration_when_independent():
    """follow=False 的旧工程：None 装饰槽按主文字值 × 注音字号比物化冻结，
    不再在渲染期实时跟随主文字（阴影 X/Y 的旧 BUG）。"""
    restored = style_from_dict(
        style_to_dict(
            Style(
                font_size_px=100,
                ruby_font_size_px=50,
                decoration_kind="shadow",
                shadow_offset_x=10,
                shadow_offset_y=-6,
                glow_before_radius_px=20,
                glow_after_radius_px=30,
                glow_concentration_level=1,
                ruby_colors_follow_main=False,
            )
        )
    )
    assert restored.ruby_colors_follow_main is False
    assert restored.ruby_decoration_kind == "shadow"
    assert restored.ruby_shadow_offset_x == 5
    assert restored.ruby_shadow_offset_y == -3
    assert restored.ruby_glow_before_radius_px == 10
    assert restored.ruby_glow_after_radius_px == 15
    assert restored.ruby_glow_concentration_level == 1

    # 物化后再往返：值保持稳定。
    again = style_from_dict(style_to_dict(restored))
    assert again.ruby_shadow_offset_x == 5
    assert again.ruby_glow_after_radius_px == 15


def test_style_migration_flips_follow_only_for_decoration_overrides():
    """follow=True + 装饰覆盖（旧渲染本就按字段优先）→ 翻转为关保外观；
    只有矩阵副本（N3 导入映射）不参与翻转。"""
    restored = style_from_dict(
        style_to_dict(
            Style(
                font_size_px=100,
                ruby_font_size_px=50,
                ruby_colors_follow_main=True,
                ruby_shadow_offset_x=7,
            )
        )
    )
    assert restored.ruby_colors_follow_main is False
    assert restored.ruby_shadow_offset_x == 7  # 已设槽原样保留
    assert restored.ruby_decoration_kind == "shadow"  # None 槽物化

    matrix_only = style_from_dict(
        style_to_dict(
            Style(ruby_colors_follow_main=True, ruby_karaoke_colors=KaraokeColors())
        )
    )
    assert matrix_only.ruby_colors_follow_main is True
    assert matrix_only.ruby_karaoke_colors is not None

    # 干净的跟随态：装饰槽保持 None（渲染实时回退主文字）。
    clean = style_from_dict(style_to_dict(Style()))
    assert clean.ruby_colors_follow_main is True
    assert clean.ruby_decoration_kind is None
    assert clean.ruby_shadow_offset_x is None
    assert clean.ruby_glow_concentration_level is None


def test_scheme_migration_flips_follow_only_for_decoration_overrides():
    style = Style(
        custom_style_schemes={
            "A": SubtitleStyleScheme(
                ruby_colors_follow_main=True,
                ruby_shadow_offset_x=7,
            ),
            "B": SubtitleStyleScheme(
                ruby_colors_follow_main=True,
                ruby_karaoke_colors=KaraokeColors(),
            ),
        }
    )
    restored = style_from_dict(style_to_dict(style))

    assert restored.custom_style_schemes["A"].ruby_colors_follow_main is False
    assert restored.custom_style_schemes["A"].ruby_shadow_offset_x == 7
    assert restored.custom_style_schemes["B"].ruby_colors_follow_main is True
    assert restored.custom_style_schemes["B"].ruby_karaoke_colors is not None


def _margin_track(text: str) -> TimingTrack:
    chars = [TimingChar(text=ch, start_ms=index * 500) for index, ch in enumerate(text)]
    return TimingTrack(lines=[TimingLine(chars=chars, end_ms=len(text) * 500)])


# ---------------------------------------------------------------------------
# P2：SmartHorizon（N3 スマート水平配置）
# ---------------------------------------------------------------------------


def _continuous_track(texts: list[str]) -> TimingTrack:
    """无间隙连续演唱的多行 track。"""
    lines = []
    t = 0
    for text in texts:
        chars = [
            TimingChar(text=ch, start_ms=t + index * 300)
            for index, ch in enumerate(text)
        ]
        lines.append(TimingLine(chars=chars, end_ms=t + len(text) * 300))
        t += len(text) * 300
    return TimingTrack(lines=lines)


def test_style_dict_roundtrip_keeps_smart_horizontal():
    restored = style_from_dict(style_to_dict(Style(smart_horizontal="center_position")))
    assert restored.smart_horizontal == "center_position"
    assert style_from_dict({"smart_horizontal": "bogus"}).smart_horizontal == "equal_margins"


# ---------------------------------------------------------------------------
# P3：任意行数布局列表（N3 行ごとの左右レイアウト）
# ---------------------------------------------------------------------------

from krok_helper.subtitle_render.engine.timing.timeline import compute_display_lines  # noqa: E402


def test_timeline_rotates_three_lanes(qapp):
    track = _continuous_track(["あい", "うえ", "おか", "きく", "けこ", "さし"])
    display = compute_display_lines(
        track,
        lead_in_ms=0,
        tail_ms=0,
        lane_gap_ms=0,
        lane_count=3,
    )
    assert [item.lane for item in display] == [0, 1, 2, 0, 1, 2]


def test_style_dict_roundtrip_keeps_line_alignments_and_margin():
    style = Style(
        line_alignments=["center", "left", "right"],
        horizontal_margin_px=72,
    )
    restored = style_from_dict(style_to_dict(style))
    assert restored.line_alignments == ["center", "left", "right"]
    assert restored.horizontal_margin_px == 72
    # 非法项回退 left；空列表回退默认
    assert style_from_dict({"line_alignments": ["left", "bogus"]}).line_alignments == [
        "left",
        "left",
    ]
    assert style_from_dict({"line_alignments": []}).line_alignments == ["left", "right"]


def test_style_dict_roundtrip_keeps_sync_entry():
    restored = style_from_dict(
        style_to_dict(
            Style(
                sync_entry=True,
                sync_ending=True,
                allow_entry_exit_animation_overlap=False,
                sync_each_page=True,
                auto_fill_section_time=False,
            )
        )
    )

    assert restored.sync_entry is True
    assert restored.sync_ending is True
    assert restored.allow_entry_exit_animation_overlap is False
    assert restored.sync_each_page is True
    assert restored.auto_fill_section_time is False
    assert style_from_dict({}).sync_entry is True
    assert style_from_dict({}).allow_entry_exit_animation_overlap is False
    assert style_from_dict({}).sync_each_page is False
    assert style_from_dict({}).auto_fill_section_time is True


def test_style_dict_migrates_legacy_margin_when_new_key_missing():
    payload = style_to_dict(Style())
    del payload["horizontal_margin_px"]
    payload["upper_line_left_margin_px"] = 80
    restored = style_from_dict(payload)
    assert restored.horizontal_margin_px == 80


# ---------------------------------------------------------------------------
# P4：多布局定义 + 页级应用 + 自动选择器 + SizeAndRatio
# ---------------------------------------------------------------------------

from krok_helper.subtitle_render.engine.layout.page.assignment import (  # noqa: E402
    apply_layout_to_page,
    assign_layout_to_all,
    auto_assign_layouts_by_page,
)
from krok_helper.subtitle_render.engine.timing.timeline import assign_lanes  # noqa: E402
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    LyricsLayout,
    rescale_font_sizes,
    rescale_layout_sizes,
)


def _three_row_layout(name: str = "三行") -> LyricsLayout:
    return LyricsLayout(
        name=name,
        line_y_position="top",
        line_y_margin_px=40,
        line_gap_px=30,
        horizontal_margin_px=60,
        line_alignments=["left", "center", "right"],
        letter_spacing_px=-6,
        allow_biting=True,
        ruby_interval_px=3,
        ruby_alignment="center",
        ruby_gap_px=-2,
    )


def test_auto_entry_reserve_preserves_user_configured_short_duration(qapp):
    line = TimingLine(chars=[TimingChar("歌", 1_000)], end_ms=2_000)

    assert auto_entry_reserve_ms(
        Style(entry_anim="fade", entry_lead_ms=900),
        line,
    ) == 250
    assert auto_entry_reserve_ms(
        Style(entry_anim="fade", entry_lead_ms=100),
        line,
    ) == 100
    assert auto_entry_reserve_ms(
        Style(entry_anim="none", entry_lead_ms=900),
        line,
    ) == 0
    # 「入场动画保护时间」抬升储备下限；0 = 不设下限（动画可完全压掉）。
    assert auto_entry_reserve_ms(
        Style(
            entry_anim="fade",
            entry_lead_ms=900,
            entry_anim_protect_ms=600,
        ),
        line,
    ) == 600
    assert auto_entry_reserve_ms(
        Style(
            entry_anim="fade",
            entry_lead_ms=900,
            entry_anim_protect_ms=0,
        ),
        line,
    ) == 0


def test_auto_exit_reserve_preserves_user_configured_short_duration(qapp):
    line = TimingLine(chars=[TimingChar("歌", 1_000)], end_ms=2_000)

    assert auto_exit_reserve_ms(
        Style(exit_anim="fade", exit_fade_ms=900),
        line,
    ) == 100
    assert auto_exit_reserve_ms(
        Style(exit_anim="fade", exit_fade_ms=60),
        line,
    ) == 60
    assert auto_exit_reserve_ms(
        Style(exit_anim="none", exit_fade_ms=900),
        line,
    ) == 0
    assert auto_exit_reserve_ms(
        Style(
            exit_anim="fade",
            exit_fade_ms=900,
            exit_anim_protect_ms=140,
        ),
        line,
    ) == 140
    assert auto_exit_reserve_ms(
        Style(
            exit_anim="fade",
            exit_fade_ms=900,
            exit_anim_protect_ms=0,
        ),
        line,
    ) == 0


def test_apply_layout_to_page_links_whole_page(qapp):
    track = _continuous_track(["あい", "うえ", "おか", "きく"])
    style = Style(layouts=[_three_row_layout()])

    affected = apply_layout_to_page(track, style, 1, 1)  # 第 2 行 → 页 (0,1)

    assert affected == [0, 1]
    assert [line.layout_index for line in track.lines] == [1, 1, 0, 0]


def test_assign_layout_to_all_and_auto_assign(qapp):
    # 两页：显式 break 前 3 行 + 后 2 行。
    lines = []
    t = 0
    for count, texts in ((3, ["あい", "うえ", "おか"]), (2, ["きく", "けこ"])):
        for text in texts:
            chars = [
                TimingChar(text=ch, start_ms=t + i * 300) for i, ch in enumerate(text)
            ]
            lines.append(TimingLine(chars=chars, end_ms=t + len(text) * 300))
            t += len(text) * 300
        lines.append(TimingLine(is_blank=True))
        t += 10_000
    track = TimingTrack(lines=lines)
    renderable = [l for l in track.lines if not l.is_blank and l.chars]
    renderable[3].break_before = "paragraph"
    style = Style(layouts=[_three_row_layout()])

    assert auto_assign_layouts_by_page(track, style) is True
    # 3 行页命中三行布局（index 1），2 行页命中默认布局（行数 2）
    assert [l.layout_index for l in renderable] == [1, 1, 1, 0, 0]

    assert assign_layout_to_all(track, 1) is True
    assert all(l.layout_index == 1 for l in renderable)
    assert assign_layout_to_all(track, 1) is False  # 无变化


def test_rescale_layout_sizes_matches_n3_size_and_ratio():
    style = Style(
        line_y_margin_px=80,
        line_gap_px=90,
        horizontal_margin_px=50,
        layout_reference_height=1080,
        layouts=[_three_row_layout()],
    )
    scaled = rescale_layout_sizes(style, 720)

    assert scaled.layout_reference_height == 720
    assert scaled.line_y_margin_px == int(720 * 80 / 1080)
    assert scaled.line_gap_px == int(720 * 90 / 1080)
    assert scaled.horizontal_margin_px == int(720 * 50 / 1080)
    assert scaled.upper_line_left_margin_px == scaled.horizontal_margin_px
    layout = scaled.layouts[0]
    assert layout.line_y_margin_px == int(720 * 40 / 1080)
    assert layout.line_gap_px == int(720 * 30 / 1080)
    assert layout.horizontal_margin_px == int(720 * 60 / 1080)
    assert layout.letter_spacing_px == int(720 * -6 / 1080)
    assert layout.ruby_interval_px == int(720 * 3 / 1080)
    assert layout.ruby_gap_px == int(720 * -2 / 1080)
    assert scaled.letter_spacing_px == int(720 * style.letter_spacing_px / 1080)
    # 高度不变 → 原对象返回；0 保持 0
    assert rescale_layout_sizes(scaled, 720) is scaled
    zero = rescale_layout_sizes(replace(style, line_gap_px=0), 720)
    assert zero.line_gap_px == 0


def test_rescale_font_sizes_scales_all_visual_font_slots():
    scheme = SubtitleStyleScheme(
        font_size_px=80,
        latin_font_size_px=None,
        stroke_width_px=12,
        ruby_font_size_px=36,
        ruby_shadow_offset_x=-4,
    )
    style = Style(
        font_size_px=100,
        latin_font_size_px=90,
        stroke_width_px=15,
        glow_radius_px=10,
        shadow_offset_x=-8,
        ruby_font_size_px=45,
        letter_spacing_px=7,
        ruby_gap_px=3,
        scanline_width_px=16,
        scanline_glow_px=8,
        font_reference_height=1080,
        custom_style_schemes={"角色": scheme},
        singer_style_overrides={1: scheme},
        title_overlays=[TitleOverlay(font_size_px=40, stroke_width_px=5)],
    )

    scaled = rescale_font_sizes(style, 2160)

    assert scaled.font_reference_height == 2160
    assert scaled.font_size_px == 200
    assert scaled.latin_font_size_px == 180
    assert scaled.stroke_width_px == 30
    assert scaled.glow_radius_px == 20
    assert scaled.shadow_offset_x == -16
    assert scaled.ruby_font_size_px == 90
    assert scaled.letter_spacing_px == 7
    assert scaled.ruby_gap_px == 3
    # 扫字线像素字段固定 1080 基准存储,不随输出高度 rescale
    # (渲染期由 style_with_output_scanline 按画布映射)。
    assert scaled.scanline_width_px == 16
    assert scaled.scanline_glow_px == 8
    assert scaled.custom_style_schemes["角色"].font_size_px == 160
    assert scaled.custom_style_schemes["角色"].latin_font_size_px is None
    assert scaled.custom_style_schemes["角色"].ruby_shadow_offset_x == -8
    assert scaled.singer_style_overrides[1].stroke_width_px == 24
    assert scaled.title_overlays
    assert scaled.title_overlays[0].font_size_px == 80
    assert scaled.title_overlays[0].stroke_width_px == 10
    assert rescale_font_sizes(scaled, 2160) is scaled


def test_rescale_scheme_font_sizes_matches_font_rescale_semantics():
    from krok_helper.subtitle_render.domain.models import rescale_scheme_font_sizes

    scheme = SubtitleStyleScheme(
        font_size_px=48,
        latin_font_size_px=None,
        stroke_width_px=6,
        ruby_font_size_px=24,
        shadow_offset_x=-5,
    )

    up = rescale_scheme_font_sizes(scheme, 1080, 2160)
    assert up.font_size_px == 96
    assert up.latin_font_size_px is None
    assert up.stroke_width_px == 12
    assert up.ruby_font_size_px == 48
    assert up.shadow_offset_x == -10
    # 原方案不被就地修改（预设库存值不能被应用/换算污染）。
    assert scheme.font_size_px == 48

    down = rescale_scheme_font_sizes(scheme, 1080, 720)
    assert down.font_size_px == 32
    # 高度一致或非法目标高度时原样返回同一对象。
    assert rescale_scheme_font_sizes(scheme, 1080, 1080) is scheme
    assert rescale_scheme_font_sizes(scheme, 1080, 0) is scheme


# ---------------------------------------------------------------------------
# 像素级规则：相邻 ruby 避让（N3 无条件）+ 行缘 ruby 溢出
# ---------------------------------------------------------------------------


def _wide_ruby_line() -> tuple[TimingLine, list[RubyAnnotation]]:
    line = TimingLine(
        chars=[TimingChar(text="星", start_ms=0), TimingChar(text="空", start_ms=500)],
        end_ms=1000,
    )
    rubies = [
        RubyAnnotation(kanji="星", reading="きらきらぼし", pos_start_ms=0, pos_end_ms=500),
        RubyAnnotation(kanji="空", reading="おおぞらさま", pos_start_ms=500, pos_end_ms=1000),
    ]
    return line, rubies


def test_layout_semantics_defaults_to_legacy_and_round_trips():
    assert style_from_dict({}).layout_semantics == "legacy"
    assert style_from_dict({"layout_semantics": "unknown"}).layout_semantics == "legacy"
    restored = style_from_dict(style_to_dict(Style(layout_semantics="n3_1074")))
    assert restored.layout_semantics == "n3_1074"


def test_ruby_anchor_participation_round_trips_for_global_and_role():
    style = Style(
        affects_ruby_anchor=False,
        custom_style_schemes={
            "导唱符": SubtitleStyleScheme(affects_ruby_anchor=False),
        },
    )

    restored = style_from_dict(style_to_dict(style))

    assert restored.affects_ruby_anchor is False
    assert restored.custom_style_schemes["导唱符"].affects_ruby_anchor is False


def _timing_scope_track(text: str, start: int) -> TimingTrack:
    return TimingTrack(
        lines=[TimingLine(chars=[TimingChar(text, start)], end_ms=start + 1000)]
    )


def _shrinking_page_style(*layouts: LyricsLayout, **changes) -> Style:
    """底部对齐、无动画的缩页切换测试样式（默认同步全开，可覆盖）。"""
    defaults = dict(
        sync_entry=True,
        sync_ending=True,
        sync_each_page=True,
        entry_anim="none",
        exit_anim="none",
        auto_fill_section_time=True,
        line_lead_in_ms=1_800,
        line_tail_ms=1_000,
        line_lane_gap_ms=300,
    )
    defaults.update(changes)
    return replace(
        Style(font_family="Arial", font_family_latin="Arial"),
        layouts=list(layouts),
        **defaults,
    )


def test_page_sync_defaults_to_section_edges_and_can_run_on_every_page():
    lines = [
        TimingLine(chars=[TimingChar(text, 1_000 + index * 100)], end_ms=2_000)
        for index, text in enumerate(("A", "B", "C", "D", "E", "F"))
    ]
    display_lines = [
        DisplayLine(
            line,
            index % 2,
            100 + index * 100,
            1_000 + index * 100,
            0,
            index // 2,
            2,
        )
        for index, line in enumerate(lines)
    ]
    # These synthetic windows overlap wholesale, so the entry clamp would mask
    # the scoping behaviour under test.  Overlap mode switches the clamp off and
    # leaves only the section-edge / every-page distinction visible.
    section_edges = apply_constrained_page_sync(
        display_lines,
        Style(
        sync_each_page=False,
            sync_entry=True,
            sync_ending=True,
            allow_inter_page_line_overlap=True,
        ),
    )
    every_page = apply_constrained_page_sync(
        display_lines,
        Style(
            sync_entry=True,
            sync_ending=True,
            sync_each_page=True,
            allow_inter_page_line_overlap=True,
        ),
    )

    assert [item.display_start_ms for item in section_edges] == [
        100, 100, 300, 400, 500, 600
    ]
    assert [item.display_end_ms for item in section_edges] == [
        1_000, 1_100, 1_200, 1_300, 1_500, 1_500
    ]
    assert [item.display_start_ms for item in every_page] == [
        100, 100, 300, 300, 500, 500
    ]
    assert [item.display_end_ms for item in every_page] == [
        1_100, 1_100, 1_300, 1_300, 1_500, 1_500
    ]


def _protect_time_track():
    lines = [
        TimingLine(chars=[TimingChar(text, start)], end_ms=end)
        for text, start, end in (
            ("A", 10_000, 11_000),
            ("B", 12_000, 13_500),
            ("C", 14_000, 15_000),
            ("D", 16_000, 17_000),
        )
    ]
    track = TimingTrack(
        lines=lines,
        page_plan=TrackPagePlan(
            [TrackSection([TrackPage(2, "default"), TrackPage(2, "default")])]
        ),
    )
    style = replace(
        Style(
            entry_anim="none",
        exit_anim="none",
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        ),
        auto_fill_section_time=False,
        line_lead_in_ms=1_800,
        line_tail_ms=1_000,
        line_lane_gap_ms=300,
    )
    return lines, track, style


def test_page_sync_entry_clamps_to_previous_page_exit_plus_lane_gap(qapp):
    lines = [
        TimingLine(chars=[TimingChar(text, start)], end_ms=end)
        for text, start, end in (
            ("previous lower line", 24_320, 27_310),
            ("incoming upper line", 27_680, 29_340),
            ("incoming lower line", 29_710, 30_900),
        )
    ]
    style = replace(
        Style(),
        sync_entry=True,
        sync_each_page=True,
        entry_anim="spin_flip",
        entry_lead_ms=250,
        exit_anim="char_fade",
        exit_fade_ms=250,
        line_lane_gap_ms=300,
    )
    display_lines = [
        DisplayLine(lines[0], 1, 21_490, 27_560, 0, 1, 2),
        DisplayLine(lines[1], 0, 24_680, 29_590, 0, 2, 2),
        DisplayLine(lines[2], 1, 27_860, 31_900, 0, 2, 2),
    ]

    synchronized = apply_constrained_page_sync(
        display_lines,
        style,
    )

    # The upper line has no measured counterpart on the previous page and
    # therefore reaches the page's shared entry.  The lower line shares a lane
    # with the outgoing line, so it stops at that line's exit plus the lane gap
    # rather than trading the difference for part of that exit.
    assert synchronized[1].display_start_ms == 24_680
    assert synchronized[2].display_start_ms == 27_860
    assert synchronized[0].display_end_ms == 27_560


def _tight_handoff_lines():
    """前句刚唱完（2_000）后句马上开唱（2_050）：缓冲压光后仍差 250ms。"""

    return [
        TimingLine(chars=[TimingChar("前句", 1_000)], end_ms=2_000),
        TimingLine(chars=[TimingChar("后句", 2_050)], end_ms=5_000),
    ]


def _tight_handoff_display_lines(lines):
    # A 显示窗 500–3_000（退场余量 1000ms），B 显示窗 250–6_000
    # （提前入场余量 1800ms）；需要的起点 = 3_000 + 300 = 3_300，
    # 重叠 3_050ms，两侧缓冲合计只有 2_800ms。
    return [
        DisplayLine(lines[0], 0, 500, 3_000, 0, 1, 1),
        DisplayLine(lines[1], 0, 250, 6_000, 0, 2, 1),
    ]


def test_layout_plan_overrides_displaced_exit_duration():
    """被顶掉行的退场时长覆写：动画恰好在顶掉边界结束，CPU/GPU 同源。"""

    from krok_helper.subtitle_render.engine.layout.plan.builder import (
        assemble_track_layout_plan,
    )

    lines = _tight_handoff_lines()
    track = TimingTrack(lines=lines)
    base = _tight_handoff_display_lines(lines)
    # style_for_line_display_window 会把被吃进走字的行 exit_fade 钳成 0
    # （模拟其输出），计划组装必须在其后覆写为顶掉退场时长。
    animation_styles = [
        replace(Style(), exit_fade_ms=0),
        replace(Style(), exit_fade_ms=300),
    ]
    display_items = [
        replace(
            base[0],
            takeover_end_ms=1_500,
            takeover_exit_ms=250,
        ),
        base[1],
    ]

    plan = assemble_track_layout_plan(
        track,
        Style(),
        logical_w=1_280,
        logical_h=720,
        display_items=display_items,
        schedule={0: (0, 500, 1_500), 1: (0, 1_600, 5_000)},
        page_offset_windows={},
        render_lines=list(track.lines),
        layout_styles=[Style(), Style()],
        animation_styles=animation_styles,
        resolved_intervals=[(), ()],
    )

    displaced = plan.lines[0]
    assert displaced.displace_exit_ms == 250
    assert displaced.animation_style.exit_fade_ms == 250
    assert displaced.animation_style.exit_anim == Style().exit_anim
    # 未被顶掉的行不受影响。
    assert plan.lines[1].displace_exit_ms is None
    assert plan.lines[1].animation_style.exit_fade_ms == 300


def test_display_schedule_clamps_takeover_but_windows_keep_manual_end():
    """渲染调度按顶掉时刻截断（CPU 计划与 GPU IR 同源），轨道视图不变。"""

    from krok_helper.subtitle_render.engine.layout.display.schedule import (
        display_schedule_from_items,
        display_windows_from_items,
    )

    lines = _tight_handoff_lines()
    lines[0].display_end_override_ms = 3_000
    track = TimingTrack(lines=lines)
    items = [
        replace(
            _tight_handoff_display_lines(lines)[0],
            takeover_end_ms=1_750,
        ),
        _tight_handoff_display_lines(lines)[1],
    ]

    # 渲染调度：可见终点被顶掉时刻钳制，走字重叠部分不再渲染。
    assert display_schedule_from_items(track, items)[0] == (0, 500, 1_750)
    # 轨道视图 / 时间数据：手工消失时刻原样展示。
    assert display_windows_from_items(track, items)[0] == (500, 3_000)


def test_overlap_fallback_mode_roundtrip_and_validation():
    style = Style(overlap_fallback_mode="lift")

    restored = style_from_dict(style_to_dict(style))

    assert restored.overlap_fallback_mode == "lift"
    assert Style().overlap_fallback_mode == "displace"
    assert style_from_dict({"overlap_fallback_mode": "bogus"}).overlap_fallback_mode == "displace"


def _line_fade_style(**changes) -> Style:
    """White body over a wide red edge: any bleed-through is unmistakable."""

    white = _solid_fill("#FFFFFF")
    red = _solid_fill("#FF0000")
    colors = KaraokeColors(
        before=KaraokeColorState(text=white, stroke=red, stroke2=red, shadow=red),
        after=KaraokeColorState(text=white, stroke=red, stroke2=red, shadow=red),
    )
    style = replace(
        Style(),
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=160,
        font_reference_height=450,
        layout_reference_height=450,
        stroke_width_px=24,
        stroke2_enabled=True,
        stroke2_width_px=8,
        decoration_kind="glow",
        glow_radius_px=6,
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_y_position="center",
        karaoke_colors=colors,
        line_lead_in_ms=0,
        line_tail_ms=0,
        entry_anim="none",
        exit_anim="fade",
        exit_fade_ms=400,
        # utopia keeps the wipe per-character, so the line cannot collapse into
        # one baked blit -- the same dynamic path every real project uses.
        karaoke_anim="utopia",
    )
    return replace(style, **changes)


def _body_core_pixels(img: QImage) -> list[tuple[int, int]]:
    """Fully opaque pure-white pixels: the glyph body away from its edge."""

    out = []
    for y in range(img.height()):
        for x in range(img.width()):
            color = QColor(img.pixelColor(x, y))
            if (
                color.alpha() == 255
                and color.red() > 245
                and color.green() > 245
                and color.blue() > 245
            ):
                out.append((x, y))
    return out


def _mean_rgb(img: QImage, pixels: list[tuple[int, int]]) -> tuple[int, int, int]:
    total = [0, 0, 0]
    for x, y in pixels:
        color = QColor(img.pixelColor(x, y))
        total[0] += color.red()
        total[1] += color.green()
        total[2] += color.blue()
    count = max(len(pixels), 1)
    return tuple(value // count for value in total)


# ---------------------------------------------------------------------------
# 半透明配色的走字互斥回归（2026-10 用户反馈）
# ---------------------------------------------------------------------------

def _alpha_karaoke(color: str) -> KaraokeColors:
    """前后同色、带 Alpha 的单色矩阵（用户在配色页设透明度后的形态）。"""
    paint = _solid_fill(color)
    state = KaraokeColorState(
        text=paint,
        stroke=_solid_fill("#00000000"),
        stroke2=_solid_fill("#00000000"),
        shadow=_solid_fill("#00000000"),
    )
    return KaraokeColors(before=state, after=state)


def _max_gray(img: QImage, bg: QColor = QColor("#101010")) -> int:
    result = 0
    for y in range(img.height()):
        for x in range(img.width()):
            color = QColor(img.pixel(x, y))
            if color.rgb() == bg.rgb():
                continue
            result = max(result, color.red(), color.green(), color.blue())
    return result


def _squared_tint_pixels(img: QImage) -> int:
    """统计彩色 α² 双层像素：单层 50% 的主通道 ≤136，双层 ≈195。"""
    squared = 0
    for y in range(img.height()):
        for x in range(img.width()):
            color = QColor(img.pixel(x, y))
            channels = (color.red(), color.green(), color.blue())
            peak = max(channels)
            floor = min(channels)
            if peak - floor < 60:
                continue
            if peak >= 170:
                squared += 1
    return squared


# Left dot of 心 in A-SK Nakafree Min2 B at 100px.  The cubic starting at
# (24.5, 106.4) has a 0.1px first handle pointing right while the curve heads
# down; Qt's analytic cubic offsetting cut that corner and left a hole in the
# wide stroke (D2D flattens before widening and was unaffected).
_DEGENERATE_HANDLE_DOT = [
    ("M", 27.0, 112.8),
    ("C", 28.7, 112.8, 38.1, 101.9, 39.5, 100.1),
    ("C", 40.5, 98.8, 42.0, 97.0, 42.0, 95.2),
    ("C", 42.0, 94.2, 41.6, 93.1, 41.4, 92.1),
    ("C", 41.2, 91.4, 41.1, 89.7, 40.2, 89.7),
    ("C", 39.5, 89.7, 39.0, 90.2, 38.7, 90.8),
    ("C", 36.2, 94.5, 32.7, 97.6, 29.4, 100.6),
    ("C", 27.9, 101.9, 24.5, 104.4, 24.5, 106.4),
    ("C", 24.6, 106.4, 25.3, 108.9, 25.5, 110.2),
    ("C", 25.5, 110.8, 25.8, 111.4, 26.1, 111.9),
    ("C", 26.3, 112.2, 26.6, 112.8, 27.0, 112.8),
]


def _degenerate_handle_dot_path() -> QPainterPath:
    path = QPainterPath()
    for command, *values in _DEGENERATE_HANDLE_DOT:
        if command == "M":
            path.moveTo(*values)
        else:
            path.cubicTo(*values)
    path.closeSubpath()
    return path


