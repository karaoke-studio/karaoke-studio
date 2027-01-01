"""Pure model semantics for resolving and scheduling title overlays."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import replace
from typing import Optional

from krok_helper.subtitle_render.engine.style.style_semantics import (
    effective_karaoke_colors,
    style_for_role,
)
from krok_helper.subtitle_render.engine.timing.timeline import track_duration_ms
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.domain.models import (
    LYRICS_LAYOUT_FIELDS,
    LYRICS_LAYOUT_GEOMETRY_FIELDS,
    TITLE_GLOBAL_SCHEME,
    TITLE_SCHEME_NAME,
    TITLE_TIMING_FIELDS,
    LyricsLayout,
    Style,
    before_stroke_style,
    glow_level_for_phase,
    glow_strength_for_phase,
    shadow_size_px,
    TitleOverlay,
    migrate_title_char_role_labels,
    migrate_title_guide_symbols,
    title_anchor_fields,
    title_fallback_layout,
    title_line_units,
    with_title_rows,
)
from krok_helper.subtitle_render.domain.title_rows import pick_title_rows


def title_layout_source(style: Style, index: Optional[int]):
    """Resolve a title layout reference with a factory fallback for dangling refs.

    ``0`` / ``None`` 的语义不变（全局默认布局 / 旧工程显式锚点字段）；悬空
    的整数引用回退出厂「タイトル左上」——库里有就取库里的同名条目，没有
    则取代码内置定义（:func:`title_fallback_layout`），渲染与 UI 下拉同口径。
    """
    if index is None:
        return None
    index = int(index)
    if index == 0:
        return style
    if 1 <= index <= len(style.layouts):
        return style.layouts[index - 1]
    return title_fallback_layout(style)


def title_layout(style: Style, title: TitleOverlay):
    """标题实际使用的位置：自己的优先，其次是引用的布局方案。"""
    if title.own_layout is not None:
        return title.own_layout
    return title_layout_source(style, title.layout_index)


def title_place(style: Style, title: TitleOverlay) -> LyricsLayout:
    """标题当前位置的一份拷贝，可以作为 ``own_layout`` 单独修改。"""
    source = title_layout(style, title) or title_fallback_layout(style)
    # 全局默认布局就是 ``Style`` 本身；字符排版不抄，留空继续继承它。
    names = LYRICS_LAYOUT_FIELDS if isinstance(source, LyricsLayout) else LYRICS_LAYOUT_GEOMETRY_FIELDS
    return LyricsLayout(**{name: deepcopy(getattr(source, name)) for name in names})


def title_layout_char_value(style: Style, title: TitleOverlay, field_name: str):
    """Resolve one layout-owned character-typography field for a title.

    空格宽度 / 字间距 / 允许咬合自 v3 起归布局所有：标题引用某套布局时，
    其字符排版必须与歌词同源（布局显式值优先，``None`` 继承全局
    ``Style``）。``layout_index`` 为 ``None``（旧工程显式锚点字段）时没有
    布局来源，退回全局样式，保持迁移前行为。
    """
    source = title_layout(style, title)
    if source is not None:
        value = getattr(source, field_name, None)
        if value is not None:
            return value
    return getattr(style, field_name)


def title_space_width_percent(style: Style, title: TitleOverlay) -> int:
    """Effective N3 ``SpaceWidth`` for one title's referenced layout."""
    return max(
        10,
        min(int(title_layout_char_value(style, title, "space_width_percent")), 100),
    )


def title_allow_biting(style: Style, title: TitleOverlay) -> bool:
    """Effective ``AllowBiting`` for one title's referenced layout."""
    return bool(title_layout_char_value(style, title, "allow_biting"))


def title_timing_source(style: Style, title: TitleOverlay) -> TitleOverlay:
    """沿 ``time_source_id`` 找到实际提供出入场时间的条目。

    来源本身也在跟随别人时继续向上解析；引用悬空或成环时停在最后一个
    可解析的条目（成环时退回 ``title`` 自身），保证渲染总有确定结果。
    """
    by_id = {
        overlay.title_id: overlay
        for overlay in style.title_overlays
        if overlay.title_id
    }
    current = title
    visited: set[int] = {id(title)}
    while current.time_source_id:
        source = by_id.get(current.time_source_id)
        if source is None:
            return current
        if id(source) in visited:
            return title
        visited.add(id(source))
        current = source
    return current


def title_timing_changes(style: Style, title: TitleOverlay) -> dict[str, object]:
    """跟随时需要替换进 ``title`` 的时间字段；独立或来源缺失时为空。"""
    source = title_timing_source(style, title)
    if source is title:
        return {}
    return {
        name: (
            list(getattr(source, name))
            if name == "custom_windows"
            else getattr(source, name)
        )
        for name in TITLE_TIMING_FIELDS
    }


def resolve_title_timing(style: Style, title: TitleOverlay) -> TitleOverlay:
    """Return ``title`` with its show timing taken from its time source."""
    changes = title_timing_changes(style, title)
    return replace(title, **changes) if changes else title


def title_scheme_name(style: Style, title: TitleOverlay) -> str:
    """The title editor, preview and renderer must agree on missing references."""
    name = title.scheme_name
    if name == TITLE_GLOBAL_SCHEME or (name and name in style.custom_style_schemes):
        return name
    return TITLE_SCHEME_NAME


def resolve_title_overlay(
    style: Style, overlay: Optional[TitleOverlay] = None
) -> Optional[TitleOverlay]:
    """Resolve the title scheme and layout reference into an effective overlay.

    ``overlay`` 缺省时取第一条（兼容单标题时期的调用方）；条目 ``scheme_name``
    引用的方案不存在时回落内置「标题」方案。
    """
    if overlay is None:
        overlays = style.title_overlays
        if not overlays:
            return None
        overlay = overlays[0]
    title = overlay
    scheme_name = title_scheme_name(style, title)
    changes: dict[str, object] = title_timing_changes(style, title)
    if scheme_name == TITLE_GLOBAL_SCHEME or scheme_name in style.custom_style_schemes:
        source = style if scheme_name == TITLE_GLOBAL_SCHEME else style_for_role(style, scheme_name)
        merged = before_stroke_style(source)
        colors = effective_karaoke_colors(merged).before
        changes.update(
            font_family=merged.font_family,
            font_family_latin=merged.font_family_latin,
            font_size_px=int(merged.font_size_px),
            font_weight=int(merged.font_weight),
            latin_font_stretch_pct=int(merged.latin_font_stretch_pct),
            italic=bool(merged.italic),
            letter_spacing_px=int(merged.letter_spacing_px),
            fill=colors.text,
            stroke=colors.stroke,
            stroke_width_px=int(merged.stroke_width_px),
            stroke_blur_px=int(merged.stroke_blur_px),
            stroke2_blur_px=int(merged.stroke2_blur_px),
            stroke2=colors.stroke2,
            stroke2_width_px=(
                int(merged.stroke2_width_px) if merged.stroke2_enabled else 0
            ),
            decoration_kind=(
                merged.decoration_kind_before or merged.decoration_kind
            ),
            glow_radius_px=int(merged.glow_before_radius_px),
            glow_concentration_level=glow_level_for_phase(merged, after=False),
            glow_strength=glow_strength_for_phase(merged, after=False),
            shadow=colors.shadow,
            glow=colors.glow,
            shadow_blur_px=shadow_size_px(merged, "shadow_blur", after=False),
            shadow_spread_px=shadow_size_px(merged, "shadow_spread", after=False),
            shadow_offset_x=int(
                merged.shadow_before_offset_x
                if merged.shadow_before_offset_x is not None
                else merged.shadow_offset_x
            ),
            shadow_offset_y=int(
                merged.shadow_before_offset_y
                if merged.shadow_before_offset_y is not None
                else merged.shadow_offset_y
            ),
        )
    source = title_layout(style, title)
    if source is not None:
        letter_spacing = getattr(source, "letter_spacing_px", None)
        if letter_spacing is None:
            letter_spacing = style.letter_spacing_px
        changes.update(title_anchor_fields(source), letter_spacing_px=int(letter_spacing))
    if changes:
        title = replace(title, **changes)
    return scale_title(title, title.scale_pct)


_SCALED_TITLE_FIELDS = (
    "stroke_blur_px", "stroke2_blur_px",
    "font_size_px", "letter_spacing_px", "stroke_width_px", "stroke2_width_px", "glow_radius_px",
    "shadow_offset_x", "shadow_offset_y", "shadow_blur_px", "shadow_spread_px",
)


def scale_title(title: TitleOverlay, percent: float, *, keep: tuple[str, ...] = ()) -> TitleOverlay:
    if percent == 100:
        return title
    return replace(title, **{
        name: scale_title_px(getattr(title, name), percent)
        for name in _SCALED_TITLE_FIELDS if name not in keep
    })


def scale_title_px(value: int, percent: float) -> int:
    """缩小时不会把细描边和小字缩没。"""
    if percent == 100 or not value:
        return int(value)
    scaled = round(value * percent / 100)
    return scaled or (1 if value > 0 else -1)


def title_row_alignments(
    style: Optional[Style], title: TitleOverlay, row_count: int
) -> list[str]:
    """Resolve per-row horizontal alignments for a title block seen as one page.

    标题模块整体视为一页：各行自上而下取引用布局的 ``line_alignments``
    （与歌词页 ``lane_alignment`` 同一套槽位语义），布局行数不足时多余行
    跟随末行。布局引用缺失（``None`` / 悬空）时退回 ``title.align`` 统一
    对齐，保持旧工程显式字段语义不变。
    """
    count = max(int(row_count), 0)
    if style is not None:
        source = title_layout(style, title)
        if source is not None:
            alignments = list(source.line_alignments) or ["left"]
            last = len(alignments) - 1
            return [alignments[min(index, last)] for index in range(count)]
    return [title.align] * count


def title_row_offsets(
    style: Optional[Style], title: TitleOverlay, row_count: int, *, vertical: bool = False,
) -> list[int]:
    """Titles consume layout slots top-down, just like their row alignments."""
    source = title_layout(style, title) if style is not None else None
    if source is None:
        return [0] * row_count
    offsets = source.line_offsets_y if vertical else source.line_offsets_x
    last = max(len(source.line_alignments) - 1, 0)
    return [
        int(offsets[min(index, last)]) if min(index, last) < len(offsets) else 0
        for index in range(row_count)
    ]


def resolve_title_role_overlay(
    style: Style, base: TitleOverlay, role_label: Optional[str]
) -> TitleOverlay:
    """Resolve a title character role into its static title appearance."""
    if not role_label or role_label not in style.custom_style_schemes:
        return base
    merged = before_stroke_style(style_for_role(style, role_label))
    colors = effective_karaoke_colors(merged).before
    layout_source = title_layout(style, base)
    role = replace(
        base,
        font_family=merged.font_family,
        font_family_latin=merged.font_family_latin,
        font_size_px=int(merged.font_size_px),
        font_weight=int(merged.font_weight),
        latin_font_stretch_pct=int(merged.latin_font_stretch_pct),
        italic=bool(merged.italic),
        letter_spacing_px=(
            int(base.letter_spacing_px)
            if layout_source is not None
            else int(merged.letter_spacing_px)
        ),
        fill=colors.text,
        stroke=colors.stroke,
        stroke_width_px=int(merged.stroke_width_px),
        stroke_blur_px=int(merged.stroke_blur_px),
        stroke2_blur_px=int(merged.stroke2_blur_px),
        stroke2=colors.stroke2,
        stroke2_width_px=(
            int(merged.stroke2_width_px) if merged.stroke2_enabled else 0
        ),
        decoration_kind=(
            merged.decoration_kind_before or merged.decoration_kind
        ),
        glow_radius_px=int(merged.glow_before_radius_px),
        glow_concentration_level=glow_level_for_phase(merged, after=False),
        glow_strength=glow_strength_for_phase(merged, after=False),
        shadow=colors.shadow,
        glow=colors.glow,
        shadow_blur_px=shadow_size_px(merged, "shadow_blur", after=False),
        shadow_spread_px=shadow_size_px(merged, "shadow_spread", after=False),
        shadow_offset_x=int(
            merged.shadow_before_offset_x
            if merged.shadow_before_offset_x is not None
            else merged.shadow_offset_x
        ),
        shadow_offset_y=int(
            merged.shadow_before_offset_y
            if merged.shadow_before_offset_y is not None
            else merged.shadow_offset_y
        ),
    )
    # ``base`` 已经按标题大小缩放过，这里只缩放换成角色方案的那些值。
    return scale_title(role, base.scale_pct, keep=("letter_spacing_px",) if layout_source is not None else ())


_TITLE_SEPARATOR_CHARS = " \t/|・-–—~　"

_CUSTOM_TAG_RE = re.compile(r"^@([^\s=]+)\s*=\s*(.*)$")
_PLACEHOLDER_RE = re.compile(r"\{([^{}\s]+)\}")
# 渲染器拒绝控制字符；制表符等按一个空格处理，单元格数量不变。
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def title_available_tags(track: TimingTrack) -> list[tuple[str, str]]:
    """列出当前字幕源可用于 ``{占位符}`` 的标签，``(名称, 值)`` 有序去重。

    覆盖具名字段（Title / Artist / Album / TaggingBy）与尾部自定义
    ``@Key=Value`` 行（功能性 / 信息性 / 用户自定义一视同仁）；排除
    ``@Emoji*`` 图片标签与 ``@RubyN`` 注音（非文字信息，无可读值）。
    """
    return [(name, value) for name, value in _title_tags(track) if value]


def _title_tags(track: TimingTrack) -> list[tuple[str, str]]:
    """保留空标签供模板识别，同名标签取第一个非空值。"""
    tags: list[tuple[str, str]] = []
    populated: set[str] = set()

    def add(name: str, value: object) -> None:
        key = name.lower()
        if not name or key in populated:
            return
        text = str(value or "").strip()
        if text:
            populated.add(key)
        tags.append((name, text))

    meta = track.meta
    add("title", meta.title)
    add("artist", meta.artist)
    add("album", meta.album)
    add("tagging_by", meta.tagging_by)
    for raw in meta.custom:
        match = _CUSTOM_TAG_RE.match(str(raw).strip())
        if match is None:
            continue
        name = match.group(1)
        lowered = name.lower()
        if lowered.startswith("emoji") or lowered.startswith("ruby"):
            continue
        add(name, match.group(2))
    return tags


def resolve_title_text(title: TitleOverlay, track: TimingTrack) -> str:
    """按标签名替换占位符，忽略大小写，未知标签保留原文。

    手写的空格和空行原样保留，行首行尾和整段首尾也不例外：它们是排版的一部分，
    逐字角色和导唱符也按这些位置对位。只清理占位符之间的模板分隔符，以及空标签
    与文字之间留下的空白。整段没有可见文字时返回空串。
    """
    return "\n".join(text for _, text in _resolve_title_rows(title, track))


def title_template_rows(title: TitleOverlay, track: TimingTrack) -> list[int]:
    """显示出来的每一行对应模板的第几行；首尾被去掉的空标签行不在其中。"""
    return [row for row, _ in _resolve_title_rows(title, track)]


def drop_hidden_title_rows(title: TitleOverlay, track: TimingTrack) -> TitleOverlay:
    """去掉不显示的模板行，连同它的角色和导唱符，使行号与显示文字一致。"""
    rows = title_template_rows(title, track)
    template = (title.text_template or "").split("\n")
    if len(rows) == len(template):
        return title
    labels = title.char_role_labels
    shown = {row: index for index, row in enumerate(rows)}
    text = "\n".join(template[row] for row in rows)
    if title.row_styles:
        title = with_title_rows(
            replace(title, text_template=text), pick_title_rows(title.row_styles, rows, len(template))
        )
    return replace(
        title,
        text_template=text,
        char_role_labels=[labels[row] if row < len(labels) else [] for row in rows],
        guide_symbols={
            shown[row]: symbol
            for row, symbol in title.guide_symbols.items()
            if row in shown
        },
        inline_guide_symbols={
            (shown[row], index): symbol
            for (row, index), symbol in title.inline_guide_symbols.items()
            if row in shown
        },
    )


def freeze_title_text(title: TitleOverlay, track: TimingTrack) -> TitleOverlay:
    """把占位符换成当前显示的文字，逐字角色和导唱符跟着显示文字对位。"""
    resolved = resolve_title_text(title, track)
    if resolved == title.text_template:
        return title
    title = drop_hidden_title_rows(title, track)
    row_symbols, inline_symbols = migrate_title_guide_symbols(
        title.text_template, title.guide_symbols, title.inline_guide_symbols, resolved
    )
    return replace(
        title,
        text_template=resolved,
        char_role_labels=migrate_title_char_role_labels(
            title.text_template, title.char_role_labels, resolved
        ),
        guide_symbols=row_symbols,
        inline_guide_symbols=inline_symbols,
    )


def _resolve_title_rows(
    title: TitleOverlay, track: TimingTrack
) -> list[tuple[int, str]]:
    """逐行返回 ``(模板行号, 显示文字)``；没有可见文字时只有一个空行。"""
    lookup = {name.lower(): value for name, value in _title_tags(track)}
    rows = [
        _resolve_title_line(_CONTROL_CHAR_RE.sub(" ", line), lookup)
        for line in (title.text_template or "").split("\n")
    ]
    visible = [index for index, (text, _) in enumerate(rows) if text.strip()]
    if not visible:
        return [(0, "")]
    first, last = visible[0], visible[-1]
    # 首尾的空标签行连同它与文字之间的空行一起去掉，外侧手写的空行保留。
    head_end = next((i for i in range(first) if rows[i][1]), first)
    tail_start = next(
        (i + 1 for i in range(len(rows) - 1, last, -1) if rows[i][1]), last + 1
    )
    kept = [*range(head_end), *range(first, last + 1), *range(tail_start, len(rows))]
    return [(row, "".join(title_line_units(rows[row][0]))) for row in kept]


def _resolve_title_line(line: str, lookup: dict[str, str]) -> tuple[str, bool]:
    """替换一行里的占位符，并返回这一行是否因标签为空而没有文字。"""
    matches = list(_PLACEHOLDER_RE.finditer(line))
    if not matches:
        return line, False
    parts: list[str] = []
    end = matches[0].start()
    group_has_value = False
    for match in matches:
        literal = line[end : match.start()]
        value = lookup.get(match.group(1).lower(), match.group(0))
        # 普通文字隔开不同组。每组从第二个非空值起，保留它前面的分隔符。
        if literal.strip(_TITLE_SEPARATOR_CHARS):
            parts.append(literal)
            group_has_value = False
        elif group_has_value and value:
            parts.append(literal)
        if value:
            parts.append(value)
            group_has_value = True
        end = match.end()
    head, body, tail = line[: matches[0].start()], "".join(parts), line[end:]
    if not (head + body + tail).strip():
        return "", True
    # 占位符外侧的空白是手写缩进；内侧贴着行边的空白只可能来自空标签。
    if not head.strip():
        if body:
            body = body.lstrip()
        else:
            tail = tail.lstrip()
    if not tail.strip():
        if body:
            body = body.rstrip()
        else:
            head = head.rstrip()
    return head + body + tail, False


def title_show_window(
    title: TitleOverlay,
    track: TimingTrack,
    *,
    duration_ms: Optional[int] = None,
) -> list[tuple[int, int]]:
    """Return title visibility windows on the project timeline."""
    total = max(
        (
            int(duration_ms)
            if duration_ms is not None and int(duration_ms) > 0
            else track_duration_ms(track)
        ),
        0,
    )
    head_start = max(int(title.head_offset_ms), 0)
    duration = max(int(title.duration_ms), 0)
    tail_duration = max(
        int(title.tail_duration_ms)
        if title.tail_duration_ms is not None
        else duration,
        0,
    )
    tail_off = max(int(title.tail_offset_ms), 0)
    tail_base_end = max(total - tail_off, 0)
    tail_end = tail_base_end + (10 if total > 0 and tail_off == 0 else 0)
    if title.show_mode == "custom":
        rows = [
            (window.begin_ms, window.end_ms)
            for window in (item.normalized() for item in title.custom_windows)
            if window.end_ms > window.begin_ms
        ]
        if rows:
            return rows
        # 空「自定义」窗口 = 全程显示：新默认条目（custom + 空）不配静态
        # 0-10s 窗口，避免标题在媒体中途凭空消失。
        return [(0, tail_end)]
    if title.show_mode == "whole":
        return [(0, tail_end)]
    if title.show_mode == "head":
        return [(head_start, head_start + duration)]
    if title.show_mode == "tail":
        return [(max(tail_base_end - tail_duration, 0), tail_end)]
    return [
        (head_start, head_start + duration),
        (max(tail_base_end - tail_duration, 0), tail_end),
    ]


def title_show_specs(
    title: TitleOverlay,
    track: TimingTrack,
    *,
    duration_ms: Optional[int] = None,
) -> list[tuple[int, int, int, int]]:
    """Return visibility windows with independent head/tail transitions."""
    windows = title_show_window(title, track, duration_ms=duration_ms)
    head_fade_in = max(int(title.fade_in_ms), 0)
    head_fade_out = max(int(title.fade_out_ms), 0)
    tail_fade_in = max(
        int(title.tail_fade_in_ms)
        if title.tail_fade_in_ms is not None
        else head_fade_in,
        0,
    )
    tail_fade_out = max(
        int(title.tail_fade_out_ms)
        if title.tail_fade_out_ms is not None
        else head_fade_out,
        0,
    )
    if title.show_mode == "custom":
        rows = [
            (window.begin_ms, window.end_ms, window.fade_in_ms, window.fade_out_ms)
            for window in (item.normalized() for item in title.custom_windows)
            if window.end_ms > window.begin_ms
        ]
        if rows:
            return rows
        # 无自定义窗口时，仅为主动选了动画的那一端启用时长。
        empty_entry = head_fade_in if title.entry_effect != "fade" else 0
        empty_exit = head_fade_out if title.exit_effect != "fade" else 0
        return [
            (begin, end, empty_entry, empty_exit)
            for begin, end in title_show_window(title, track, duration_ms=duration_ms)
        ]
    if title.show_mode == "tail":
        return [(begin, end, tail_fade_in, tail_fade_out) for begin, end in windows]
    if title.show_mode == "head_tail" and len(windows) > 1:
        return [
            (*windows[0], head_fade_in, head_fade_out),
            (*windows[1], tail_fade_in, tail_fade_out),
        ]
    return [(begin, end, head_fade_in, head_fade_out) for begin, end in windows]


def title_overlay_phase(
    title: Optional[TitleOverlay],
    track: TimingTrack,
    t_ms: int,
    *,
    duration_ms: Optional[int] = None,
) -> tuple[float, float, float]:
    """选中可见度最高的窗口，分别返回实际可见度、入场透明度和退场进度。"""
    if title is None or not title.enabled:
        return 0.0, 0.0, 0.0
    best = (0.0, 0.0, 0.0)
    for begin, end, fade_in, fade_out in title_show_specs(
        title, track, duration_ms=duration_ms
    ):
        if end <= begin or t_ms < begin or t_ms > end:
            continue
        enter = min(1.0, (t_ms - begin) / fade_in) if fade_in > 0 else 1.0
        leave = min(1.0, (end - t_ms) / fade_out) if fade_out > 0 else 1.0
        alpha = min(enter, leave)
        if alpha > best[0]:
            best = (alpha, enter, 1.0 - leave)
    return best


