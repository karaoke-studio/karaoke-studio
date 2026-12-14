"""Pure model semantics for resolving subtitle style schemes."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import replace

from krok_helper.subtitle_render.engine.layout.layout_context import cache_style_variant

from krok_helper.subtitle_render.domain.paint import (
    KaraokeColors,
    KaraokeColorState,
    PaintFill,
)
from krok_helper.subtitle_render.domain.models import (
    LYRICS_LAYOUT_CHAR_FIELDS,
    LYRICS_LAYOUT_FIELDS,
    LyricsLayout,
    N3_FONT_INHERITANCE_FIELDS,
    RUBY_DECORATION_OVERRIDE_FIELDS,
    SCANLINE_GLOBAL_ROLE_KEY,
    Style,
    SubtitleStyleScheme,
    materialize_ruby_decoration_changes,
)


SUBTITLE_SCHEME_STYLE_FIELDS: tuple[str, ...] = (
    "font_family",
    "font_family_latin",
    "font_size_px",
    "letter_spacing_px",
    "space_width_percent",
    "latin_font_size_px",
    "latin_font_weight",
    "latin_font_stretch_pct",
    "latin_stroke_width_px",
    "latin_stroke2_enabled",
    "latin_stroke2_width_px",
    "allow_biting",
    "font_weight",
    "italic",
    "latin_italic",
    "ruby_italic",
    "ruby_latin_italic",
    "affects_ruby_anchor",
    "base_color",
    "fill_color",
    "fill_gradient_enabled",
    "fill_gradient_start_color",
    "fill_gradient_end_color",
    "fill_gradient_angle_deg",
    "stroke_color",
    "stroke_width_px",
    "stroke2_enabled",
    "stroke2_width_px",
    "decoration_kind",
    "decoration_kind_before",
    "decoration_before_sync",
    "glow_radius_px",
    "glow_before_radius_px",
    "glow_after_radius_px",
    "glow_concentration_level",
    "glow_before_concentration_level",
    "glow_strength",
    "shadow_color",
    "shadow_offset_x",
    "shadow_offset_y",
    "shadow_before_offset_x",
    "shadow_before_offset_y",
    "shadow_blur_px",
    "shadow_spread_px",
    "ruby_font_size_px",
    "ruby_font_size_pct",
    "ruby_font_family",
    "ruby_font_family_latin",
    "ruby_font_weight",
    "ruby_latin_font_size_px",
    "ruby_latin_font_size_pct",
    "ruby_latin_font_weight",
    "ruby_latin_font_stretch_pct",
    "ruby_font_follow_main",
    "ruby_color",
    "ruby_gap_px",
    "ruby_stroke_width_px",
    "ruby_stroke2_enabled",
    "ruby_stroke2_width_px",
    "ruby_latin_stroke_width_px",
    "ruby_latin_stroke2_enabled",
    "ruby_latin_stroke2_width_px",
    "ruby_decoration_kind",
    "ruby_decoration_kind_before",
    "ruby_glow_radius_px",
    "ruby_glow_before_radius_px",
    "ruby_glow_after_radius_px",
    "ruby_glow_concentration_level",
    "ruby_glow_before_concentration_level",
    "ruby_shadow_offset_x",
    "ruby_shadow_offset_y",
    "ruby_shadow_before_offset_x",
    "ruby_shadow_before_offset_y",
    "ruby_shadow_blur_px",
    "ruby_shadow_spread_px",
    "ruby_colors_follow_main",
    "ruby_horizontal_gradient_with_main",
    "karaoke_colors",
    "ruby_karaoke_colors",
)


def style_scheme_changes(scheme: SubtitleStyleScheme) -> dict[str, object]:
    return {
        field: value
        for field in SUBTITLE_SCHEME_STYLE_FIELDS
        if (value := getattr(scheme, field)) is not None
    }


def style_for_role(style: Style, role_label: str | None) -> Style:
    if not role_label:
        return style
    return _role_style(style, role_label)


@cache_style_variant
def _role_style(style: Style, role_label: str) -> Style:
    scheme = style.custom_style_schemes.get(role_label)
    if scheme is None:
        return style
    changes = style_scheme_changes(scheme)
    if scheme.n3_font_inheritance:
        changes.update(
            {field: getattr(scheme, field) for field in N3_FONT_INHERITANCE_FIELDS}
        )
    has_legacy_color_changes = any(
        getattr(scheme, field) is not None
        for field in (
            "base_color",
            "fill_color",
            "fill_gradient_enabled",
            "fill_gradient_start_color",
            "fill_gradient_end_color",
            "fill_gradient_angle_deg",
            "stroke_color",
            "shadow_color",
        )
    )
    if scheme.karaoke_colors is None and has_legacy_color_changes:
        changes["karaoke_colors"] = None
    if scheme.ruby_font_size_px is not None and scheme.ruby_font_size_pct is None:
        # 角色自己定过注音固定字号（含旧工程、N3 导入）：不吃全局比例。
        changes["ruby_font_size_pct"] = 0
    if scheme.ruby_latin_font_size_pct is None and (
        scheme.ruby_latin_font_size_px is not None or scheme.n3_font_inheritance
    ):
        # 英数注音同理；N3 继承的角色空槽表示跟随本角色注音日文，也不吃全局比例。
        changes["ruby_latin_font_size_pct"] = 0
    if scheme.ruby_karaoke_colors is None and (
        scheme.karaoke_colors is not None or has_legacy_color_changes
    ):
        changes["ruby_karaoke_colors"] = None
    # 方案显式「默认跟随主文字」时注音整体同步本方案主文字。方案侧的
    # None 槽在上面会被 ``style_scheme_changes`` 过滤掉、合并后落到全局的
    # 独立值上，必须显式清空注音覆盖槽（配色矩阵 + 装饰参数），否则全局
    # 的独立注音外观会顶掉角色自己的跟随语义。只看方案自己的表态：全局
    # follow=True 时全局槽位按迁移不变量本就为 None，无需在这里代劳。
    if changes.get("ruby_colors_follow_main") is True:
        changes["ruby_karaoke_colors"] = None
        changes.update(
            {field_name: None for field_name in RUBY_DECORATION_OVERRIDE_FIELDS}
        )
    if not changes:
        return style
    return replace(style, **changes)


def materialize_independent_scheme(
    style: Style, scheme: SubtitleStyleScheme,
) -> SubtitleStyleScheme:
    """Freeze external defaults while retaining same-scheme font/ruby following."""
    key = "\0independent-scheme"
    merged = style_for_role(
        replace(style, custom_style_schemes={key: scheme}), key
    )
    values = {
        field: deepcopy(value)
        for field in SUBTITLE_SCHEME_STYLE_FIELDS
        if field not in LYRICS_LAYOUT_CHAR_FIELDS
        and getattr(scheme, field) is None
        and (value := getattr(merged, field)) is not None
        and not (scheme.n3_font_inheritance and field in N3_FONT_INHERITANCE_FIELDS)
    }
    # Empty before-state slots must follow this scheme, never a later edit to
    # the global before state.
    for before, after in (
        ("decoration_kind_before", "decoration_kind"),
        ("glow_before_concentration_level", "glow_concentration_level"),
        ("shadow_before_offset_x", "shadow_offset_x"),
        ("shadow_before_offset_y", "shadow_offset_y"),
    ):
        if getattr(scheme, before) is None and before not in values:
            values[before] = deepcopy(getattr(merged, after))
    if (
        scheme.ruby_latin_font_stretch_pct is None
        and merged.ruby_latin_font_stretch_pct is None
    ):
        values["ruby_latin_font_stretch_pct"] = merged.latin_font_stretch_pct
    # Keep legacy colors as legacy fields when the role already resolves them
    # that way.  Turning them into a matrix would hide later same-role edits.
    # Explicit/global matrices are copied by the field loop above.
    if not merged.ruby_colors_follow_main:
        for field, value in materialize_ruby_decoration_changes(merged).items():
            if getattr(scheme, field) is None:
                values[field] = value
    # N3's child-slot None means "follow this scheme's main font".  Also use
    # that meaning when the old global child slot was empty at migration time.
    if not scheme.n3_font_inheritance and any(
        getattr(scheme, field) is None and getattr(merged, field) is None
        for field in N3_FONT_INHERITANCE_FIELDS
    ):
        values["n3_font_inheritance"] = True
    return replace(scheme, **values) if values else scheme


def materialize_independent_layout(style: Style, layout: LyricsLayout) -> LyricsLayout:
    """Resolve a named layout's empty slots once against the current default."""
    values = {
        field: deepcopy(getattr(style, field))
        for field in LYRICS_LAYOUT_FIELDS
        if getattr(layout, field) is None
    }
    return replace(layout, **values) if values else layout


def materialize_independent_styles(style: Style) -> Style:
    """Detach all named project appearances and layouts from live globals."""
    schemes = {
        name: materialize_independent_scheme(style, scheme)
        for name, scheme in style.custom_style_schemes.items()
    }
    singer_schemes = {
        singer: materialize_independent_scheme(style, scheme)
        for singer, scheme in style.singer_style_overrides.items()
    }
    layouts = [materialize_independent_layout(style, item) for item in style.layouts]
    return replace(
        style, custom_style_schemes=schemes,
        singer_style_overrides=singer_schemes, layouts=layouts,
    )


def uses_authored_decoration(style: Style, kind: str) -> bool:
    """Report the configured karaoke decoration before width and paint projection."""
    return style.decoration_kind in {kind, "both"} or (
        not style.decoration_before_sync and style.decoration_kind_before in {kind, "both"}
    )


def style_for_role_in_layout(style: Style, role_label: str | None) -> Style:
    """Apply role visuals while retaining the active layout's spacing fields."""
    return _layout_role_style(style, role_label)


@cache_style_variant
def _layout_role_style(style: Style, role_label: str | None) -> Style:
    role_style = style_for_role(style, role_label)
    return replace(
        role_style,
        **{name: getattr(style, name) for name in LYRICS_LAYOUT_CHAR_FIELDS},
    )


def auto_appearance_basis(style: Style, track: object) -> Style:
    """「跟随字体」（auto/role 外观档）大小推导的基准样式。

    统计口径与装饰源同构：信号（灯/柱）只挂段首行，auto 档配色取**所在
    段首行第一个非空白字符**的角色方案——大小的推导基准同样只统计
    **信号宿主行**：每个段首行按其第一个非空白字符的 ``role_label`` 投
    一票（未命中 ``custom_style_schemes``/无标签计入全局默认桶），最高频
    票命中真实角色方案时返回 ``style_for_role(style, name)`` 叠加后的完整
    样式，否则原样返回全局样式。平票取先出现的段首行（首遇序），对同一
    轨道稳定。非宿主行的角色分布不参与——段内其他行挂什么角色不影响
    灯/柱该配的字号。

    为什么只数主轨：auto 档大小是场景级单值（native IR 只物化一份、所有
    字幕源共用），副字幕源的角色分布不该劫持主歌词的画面口径。信号模块
    全关、竖排或无宿主行时返回全局样式（旧口径）。
    """
    if track is None:
        return style
    # 函数内导入：display.signal → page.plan 一侧导入面更宽，顶层互引容易
    # 成环（同 horizontal.layout 的 in-function import 处理）。宿主行判定
    # 复用渲染热路径同一入口——排版区间内命中 ``signal_heads`` 缓存；
    # 宿主 = 任一模块（音量柱/指示灯）挂载行并集（含行级覆盖）。
    from krok_helper.subtitle_render.engine.layout.display.signal import (
        signal_host_context,
    )

    from krok_helper.subtitle_render.domain.timing import line_visible_chars

    heads = signal_host_context(track, style)
    if not heads:
        return style
    schemes = style.custom_style_schemes
    counts: Counter = Counter()
    for index in sorted(heads):
        line = track.lines[index]
        # 被导唱符替代的行首单元不显示，不参与投票。
        chars = (
            line_visible_chars(line)
            if hasattr(line, "guide_symbol")
            else getattr(line, "chars", None) or ()
        )
        first_role = next(
            (
                char.role_label
                for char in chars
                if getattr(char, "text", "") and not char.text.isspace()
            ),
            None,
        )
        counts[first_role if first_role in schemes else None] += 1
    dominant, _ = counts.most_common(1)[0]
    if dominant is None:
        return style
    return style_for_role(style, dominant)


def appearance_role_source(style: Style, role_name: str | None) -> Style | None:
    """Resolve the ``role``-appearance decoration source (global merge).

    与扫字线 ``scanline_role_fill`` 同一套来源口径：保留键
    ``__global__`` 取主样式自身（返回原 style），其余名字必须是
    ``custom_style_schemes`` 的键，返回方案叠加到全局样式后的完整 Style
    （指示灯/音量柱装饰管线消费它：配色矩阵、描边/二重描边宽、发光/
    阴影、整字放大与缩放基准字号）。名字悬空（历史项目/手工 JSON/空串）
    返回 ``None``，调用方回退 auto 档口径（段首行第一个角色）。
    """

    name = str(role_name or "").strip()
    if not name:
        return None
    if name == SCANLINE_GLOBAL_ROLE_KEY:
        return style
    if name not in style.custom_style_schemes:
        return None
    return style_for_role(style, name)


def solid_fill(color: str) -> PaintFill:
    return PaintFill(
        mode="solid",
        color=color,
        start_color=color,
        end_color=color,
        gradient_stops=[(0, color), (100, color)],
        split_top_color=color,
        split_bottom_color=color,
    )


def legacy_after_text_fill(style: Style) -> PaintFill:
    if not style.fill_gradient_enabled:
        return solid_fill(style.fill_color)
    mode = (
        "gradient_vertical"
        if style.fill_gradient_angle_deg in {90, 270}
        else "gradient_horizontal"
    )
    return PaintFill(
        mode=mode,
        color=style.fill_color,
        start_color=style.fill_gradient_start_color,
        end_color=style.fill_gradient_end_color,
        gradient_stops=[
            (0, style.fill_gradient_start_color),
            (100, style.fill_gradient_end_color),
        ],
        split_top_color=style.fill_gradient_start_color,
        split_bottom_color=style.fill_gradient_end_color,
    )


def effective_karaoke_colors(style: Style) -> KaraokeColors:
    if style.karaoke_colors is not None:
        return style.karaoke_colors

    before = KaraokeColorState(
        text=solid_fill(style.base_color),
        stroke=solid_fill(style.stroke_color),
        stroke2=solid_fill("#000000"),
        shadow=solid_fill(style.shadow_color),
    )
    after = KaraokeColorState(
        text=legacy_after_text_fill(style),
        stroke=solid_fill(style.stroke_color),
        stroke2=solid_fill("#000000"),
        shadow=solid_fill(style.shadow_color),
    )
    return KaraokeColors(before=before, after=after)


def effective_ruby_karaoke_colors(style: Style) -> KaraokeColors:
    if style.ruby_karaoke_colors is not None:
        return style.ruby_karaoke_colors
    if style.karaoke_colors is not None:
        return style.karaoke_colors
    before = KaraokeColorState(
        text=solid_fill(style.base_color),
        stroke=solid_fill(style.stroke_color),
        stroke2=solid_fill("#000000"),
        shadow=solid_fill(style.shadow_color),
    )
    after = KaraokeColorState(
        text=solid_fill(style.ruby_color),
        stroke=solid_fill(style.stroke_color),
        stroke2=solid_fill("#000000"),
        shadow=solid_fill(style.shadow_color),
    )
    return KaraokeColors(before=before, after=after)
