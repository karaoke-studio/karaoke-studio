"""时间 → 活跃行 / 字符级演唱区间查询。

字符级时间区间约定（与 :class:`paint_frame` 共用语义）：

- 每个字符的 ``start_ms`` 是 ``[ts]<char>`` 中的前导或兼容合成时间戳；如果同一个
  ``[ts]`` 后面跟多个字符（如 ``[00:38:05]どう[00:38:32]``），解析器还会保留
  ``source_span_*`` 共享块。Painter 传入字符布局宽度后，区间按像素宽度重新分配；
  无宽度的消费者继续使用兼容合成时间
- 字符 i 的 ``end_ms`` = 字符 i+1 的 ``start_ms``（行内）；行末字符 = ``line.end_ms``
- 如果某字符设了 ``pause_release_ms``（行内呼吸），它的 ``end_ms`` 取释放点；
  下一字起始前的空白段会保持填色不变，避免"呼吸期还在涨色"

无活跃行的 ``find_active_line`` 返回 ``None``。无字符 / 空行不参与查找。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Sequence

from krok_helper.subtitle_render.engine.timing.show_time import (
    ShowTimePage,
    compute_show_times,
    protect_time_ms,
)
from krok_helper.subtitle_render.domain.timing import (
    TimingChar,
    TimingLine,
    TimingTrack,
    timing_line_start_ms,
)


@dataclass(frozen=True)
class DisplayLine:
    """A line with its computed display window and two-line lane."""

    line: TimingLine
    lane: int
    display_start_ms: int
    display_end_ms: int
    section_index: int = 0
    page_index: int = 0
    page_line_count: int = 1
    takeover_end_ms: int | None = None
    """「吃掉走字时长」的渲染期顶掉时刻。

    手工拖过消失时间的句子不参与自动压缩（``display_end_ms`` 保持原值），
    但被下一句顶掉时在此记录渲染侧的可见终点；显示调度投影
    （``display_schedule_from_items``）按本字段截断渲染窗口，CPU 布局
    计划与 GPU IR 同源生效，轨道视图与时间数据不受影响。
    """

    takeover_exit_ms: int | None = None
    """被顶掉句子的退场动画时长（= 其「出场动画保护时间」）。

    顶掉边界 = 下一句最终上屏时刻 ``takeover_end_ms``；退场动画恰好在
    边界结束，走字显示到边界减去本值为止。计划组装据此覆写该行的
    ``exit_fade_ms``，CPU 与 GPU 共用同一份逐行动画样式。
    """

    volume_prefix_ms: int = 0

    @property
    def entry_anchor_ms(self) -> int:
        return timing_line_start_ms(self.line) - self.volume_prefix_ms


def assign_lanes(
    render_lines: list[TimingLine],
    default_rows: int,
    row_count_of: Optional[Callable[[TimingLine], int]] = None,
    *,
    section_gap_ms: int = 0,
) -> tuple[list[int], list[int], list[int]]:
    """按页分配 lane（N3 页级布局联动）。

    页从页首行的布局行数决定：最多连续 ``rows`` 条可渲染行组成一页；若后续行
    带 ``break_before``（N3 PageBreak / ParagraphBreak），或演唱间隔超过
    ``section_gap_ms``，则提前结束当前页。页内行依次占 lane ``0..rows-1``。
    返回与 ``render_lines`` 对齐的 ``(lanes, page_starts, page_rows)``。
    """
    lanes: list[int] = []
    page_starts: list[int] = []
    page_rows: list[int] = []
    index = 0
    total = len(render_lines)
    has_explicit_breaks = any(
        getattr(line, "break_before", "none") != "none"
        for line in render_lines[1:]
    )
    section_ids = _compute_section_ids(
        render_lines, max(int(section_gap_ms), 0)
    )
    while index < total:
        rows = max(int(default_rows), 1)
        if row_count_of is not None:
            rows = max(int(row_count_of(render_lines[index])), 1)
        page_end = total if has_explicit_breaks else min(index + rows, total)
        for candidate in range(index + 1, page_end):
            if (
                getattr(render_lines[candidate], "break_before", "none") != "none"
                or section_ids[candidate] != section_ids[index]
            ):
                page_end = candidate
                break
        page_size = max(page_end - index, 1)
        for offset in range(page_size):
            lanes.append(offset)
            page_starts.append(index)
            page_rows.append(page_size)
        index = page_end
    return lanes, page_starts, page_rows


def find_active_line(
    track: TimingTrack,
    t_ms: int,
    *,
    lead_in_ms: int = 0,
) -> Optional[TimingLine]:
    """返回 ``t_ms`` 时刻正在演唱的行；无则返回 ``None``。

    判定区间 = ``[行内首个可唱元素 - lead_in_ms, line_end_ms]``，闭区间；存在
    导唱符时，它的开始时刻优先于首个歌词字符。
    ``line_end_ms`` 取 ``line.end_ms`` 或末字符 ``start_ms`` + 1000 ms 作为安全兜底。
    ``lead_in_ms`` 只影响显示时机，不改变字符填充时间。
    """
    best_live: Optional[TimingLine] = None
    for line in track.lines:
        if line.is_blank or not line.chars:
            continue
        start = timing_line_start_ms(line)
        end = _line_end_ms(line)
        if start <= t_ms <= end:
            # 多行重叠时取最靠后开始的（合唱叠唱场景，更贴近"刚发声"那条）
            if best_live is None or start >= timing_line_start_ms(best_live):
                best_live = line
    if best_live is not None:
        return best_live

    best: Optional[TimingLine] = None
    lead = max(lead_in_ms, 0)
    for line in track.lines:
        if line.is_blank or not line.chars:
            continue
        start = timing_line_start_ms(line) - lead
        end = _line_end_ms(line)
        if start <= t_ms <= end:
            # 多行重叠时取最靠后开始的（合唱叠唱场景，更贴近"刚发声"那条）
            if best is None or timing_line_start_ms(line) >= timing_line_start_ms(best):
                best = line
    return best


def visible_display_lines(
    track: TimingTrack,
    t_ms: int,
    *,
    lead_in_ms: int,
    tail_ms: int,
    lane_gap_ms: int,
    section_gap_ms: int = 0,
    sync_entry: bool = False,
    sync_ending: bool = False,
    sync_each_page: bool = False,
    auto_fill_section_time: bool = True,
    section_ending_mode: str = "hold",
    protect_ms: int = 0,
    lane_count: int = 2,
    row_count_of: Optional[Callable[[TimingLine], int]] = None,
    bottom_align_of: Optional[Callable[[TimingLine], bool]] = None,
    vertical_position_of: Optional[Callable[[TimingLine], str]] = None,
    force_bottom_of: Optional[Callable[[TimingLine], bool]] = None,
    auto_entry_reserve_ms_of: Optional[Callable[[TimingLine], int]] = None,
    auto_exit_reserve_ms_of: Optional[Callable[[TimingLine], int]] = None,
    entry_animation_ms_of: Optional[Callable[[TimingLine], int]] = None,
    exit_animation_ms_of: Optional[Callable[[TimingLine], int]] = None,
    adjust_same_position: bool = True,
) -> list[DisplayLine]:
    """Return lines whose display window contains ``t_ms``.

    See :func:`compute_display_lines` for the window semantics (N3
    ``TopLongAdjuster``).
    """
    layouts = compute_display_lines(
        track,
        lead_in_ms=lead_in_ms,
        tail_ms=tail_ms,
        protect_ms=protect_ms,
        lane_gap_ms=lane_gap_ms,
        section_gap_ms=section_gap_ms,
        sync_entry=sync_entry,
        sync_ending=sync_ending,
        sync_each_page=sync_each_page,
        auto_fill_section_time=auto_fill_section_time,
        section_ending_mode=section_ending_mode,
        lane_count=lane_count,
        row_count_of=row_count_of,
        bottom_align_of=bottom_align_of,
        vertical_position_of=vertical_position_of,
        force_bottom_of=force_bottom_of,
        auto_entry_reserve_ms_of=auto_entry_reserve_ms_of,
        auto_exit_reserve_ms_of=auto_exit_reserve_ms_of,
        entry_animation_ms_of=entry_animation_ms_of,
        exit_animation_ms_of=exit_animation_ms_of,
        adjust_same_position=adjust_same_position,
    )
    return [
        item
        for item in layouts
        if item.display_start_ms <= t_ms < item.display_end_ms
    ]


def compute_display_lines(
    track: TimingTrack,
    *,
    lead_in_ms: int,
    tail_ms: int,
    lane_gap_ms: int,
    section_gap_ms: int = 0,
    signal_head_indexes: Optional[set[int]] = None,
    signal_lead_ms: int | Mapping[int, int] = 0,
    volume_prefixes_ms: Mapping[int, int] | None = None,
    sync_entry: bool = False,
    sync_ending: bool = False,
    sync_each_page: bool = False,
    auto_fill_section_time: bool = True,
    section_ending_mode: str = "hold",
    protect_ms: int = 0,
    lane_count: int = 2,
    row_count_of: Optional[Callable[[TimingLine], int]] = None,
    bottom_align_of: Optional[Callable[[TimingLine], bool]] = None,
    vertical_position_of: Optional[Callable[[TimingLine], str]] = None,
    force_bottom_of: Optional[Callable[[TimingLine], bool]] = None,
    auto_entry_reserve_ms_of: Optional[Callable[[TimingLine], int]] = None,
    auto_exit_reserve_ms_of: Optional[Callable[[TimingLine], int]] = None,
    entry_animation_ms_of: Optional[Callable[[TimingLine], int]] = None,
    exit_animation_ms_of: Optional[Callable[[TimingLine], int]] = None,
    adjust_same_position: bool = True,
    squeeze_pairs: Optional[Sequence[tuple[int, int]]] = None,
    force_bottom_pairs: Optional[Sequence[tuple[int, int]]] = None,
    dynamic_single_page_reflow: bool = True,
    independent_line_entry: bool = False,
) -> list[DisplayLine]:
    """Compute NicoKara display windows for all renderable lines.

    窗口由 :mod:`krok_helper.subtitle_render.engine.timing.show_time` 里的 N3
    ``TopLongAdjuster`` 移植算出：``lead_in_ms`` = ``PreTime``、``tail_ms`` =
    ``PostTime``、``lane_gap_ms`` = ``IntervalTime``、``protect_ms`` =
    ``ProtectTime``。页由页计划（或按 ``lane_count`` / ``row_count_of`` 自动
    分页）决定，段（section）等价于 N3 的 ParagraphBreak 分组：页只与同段内相邻
    的页产生联动。

    ``protect_ms`` 传 0 表示按 N3 规则自动推导（``min(PreTime, PostTime) / 2``）。

    挂有行内音量柱的行以倒计时起点作为进场和自动压缩的基准，其余行以
    原走字起点为基准。形状灯只扩展理想显示窗，仍从原走字起点倒推。
    各行独立取实际挂载模块的时长；全局保护时间由字幕自身的提前量推导。

    ``sync_entry`` / ``sync_ending`` 是同步页内各个自动 T 的最长单向延长候选；
    默认只作用于段首页入场和段尾页退场，``sync_each_page`` 开启后作用于每页；
    带实际画布的渲染路径随后按「先压前句退场、再压后句入场」逐对消除碰撞，
    不会把一行的压缩结果传播给未参与碰撞的页内兄弟行。
    ``section_ending_mode`` 仍是段落级清屏选项；逐行手动覆盖（字幕轨道拖动）
    优先于全部自动结果。
    """
    render_lines = [line for line in track.lines if not line.is_blank and line.chars]
    if not render_lines:
        return []

    tail = max(tail_ms, 0)
    section_gap = max(section_gap_ms, 0)
    base_pre = max(lead_in_ms, 0)
    prefixes = []
    pre_argument = []
    volume_prefixes_ms = volume_prefixes_ms or {}
    for index, line in enumerate(track.lines):
        if line.is_blank or not line.chars:
            continue
        prefix = volume_prefixes_ms.get(index, 0)
        prefixes.append(prefix)
        signal_lead = 0
        if signal_head_indexes and index in signal_head_indexes:
            signal_lead = signal_lead_ms.get(index, 0) if isinstance(signal_lead_ms, Mapping) else signal_lead_ms
        # Shape lights count back from singing; PreTime counts back from
        # the first active element, which may be the inline volume bars.
        pre_argument.append(max(base_pre, signal_lead - prefix))
    explicit_structure = _assign_lanes_from_page_plan(track, render_lines)
    if explicit_structure is None:
        section_ids = _compute_section_ids(render_lines, section_gap)
        lanes, page_starts, page_rows = assign_lanes(
            render_lines,
            max(int(lane_count), 1),
            row_count_of,
            section_gap_ms=section_gap,
        )
        page_ids = _page_ids_from_starts(page_starts)
    else:
        lanes, page_starts, page_rows, section_ids, page_ids = explicit_structure
    section_end = _compute_section_ends(render_lines, section_ids, tail)

    pages = _show_time_pages(
        render_lines,
        page_rows,
        section_ids,
        max(int(lane_count), 1),
        row_count_of,
        bottom_align_of,
        vertical_position_of,
        force_bottom_of,
    )
    show_times = compute_show_times(
        [timing_line_start_ms(line) - prefix for line, prefix in zip(render_lines, prefixes, strict=True)],
        [_line_end_ms(line) for line in render_lines],
        pages,
        pre_time_ms=pre_argument,
        post_time_ms=tail,
        interval_ms=max(lane_gap_ms, 0),
        # ``protect_ms`` 0 = 按 N3 规则自动推导（min(pre, post) / 2）。
        protect_ms=protect_time_ms(lead_in_ms, tail, protect_ms),
        # 手动时刻要参与本趟计算：N3 的 ForceBottom / 下行入场都读模型里的
        # ShowBegin / ShowEnd，用户改过就该被下游页看见。
        overrides=[_effective_override(line) for line in render_lines],
        squeeze_begins=[timing_line_start_ms(line) for line in render_lines],
        auto_entry_reserve_ms=[
            max(int(auto_entry_reserve_ms_of(line)), 0)
            if auto_entry_reserve_ms_of is not None
            else 0
            for line in render_lines
        ],
        auto_exit_reserve_ms=[
            max(int(auto_exit_reserve_ms_of(line)), 0)
            if auto_exit_reserve_ms_of is not None
            else 0
            for line in render_lines
        ],
        entry_animation_ms=(
            [
                max(int(entry_animation_ms_of(line)), 0)
                for line in render_lines
            ]
            if entry_animation_ms_of is not None
            else None
        ),
        exit_animation_ms=(
            [
                max(int(exit_animation_ms_of(line)), 0)
                for line in render_lines
            ]
            if exit_animation_ms_of is not None
            else None
        ),
        adjust_same_position=adjust_same_position,
        squeeze_pairs=squeeze_pairs,
        force_bottom_pairs=force_bottom_pairs,
        dynamic_single_page_reflow=dynamic_single_page_reflow,
        independent_line_entry=independent_line_entry,
        auto_fill_section_time=auto_fill_section_time,
    )
    starts = show_times.starts
    display_ends = show_times.ends
    _synchronize_page_boundaries(
        starts,
        display_ends,
        pages,
        render_lines,
        sync_entry=sync_entry,
        sync_ending=sync_ending,
        sync_each_page=sync_each_page,
    )

    _apply_page_lane_offsets(pages, lanes, show_times.force_bottom)

    result: list[DisplayLine] = []
    for index, line in enumerate(render_lines):
        display_end = display_ends[index]
        # 段末清屏仍是 section 级；同步入退场已在 show-time 页级求解中完成。
        sid = section_ids[index]
        if section_ending_mode == "clear":
            display_end = min(display_end, section_end[sid])
        # 逐行手动覆盖（字幕轨道拖动写入）优先于所有自动布局调整
        display_start, display_end = apply_display_overrides(
            line, starts[index], display_end
        )
        if display_end < display_start:
            display_end = display_start
        result.append(
            DisplayLine(
                line=line,
                lane=lanes[index],
                display_start_ms=display_start,
                display_end_ms=display_end,
                section_index=section_ids[index],
                page_index=page_ids[index],
                page_line_count=page_rows[index],
                volume_prefix_ms=prefixes[index],
            )
        )
    return result


def _show_time_pages(
    render_lines: list[TimingLine],
    page_rows: list[int],
    section_ids: list[int],
    default_rows: int,
    row_count_of: Optional[Callable[[TimingLine], int]],
    bottom_align_of: Optional[Callable[[TimingLine], bool]],
    vertical_position_of: Optional[Callable[[TimingLine], str]],
    force_bottom_of: Optional[Callable[[TimingLine], bool]] = None,
) -> list[ShowTimePage]:
    """把 lane 结构折叠成 :class:`ShowTimePage` 序列（渲染行索引空间）。

    页的垂直配置取页首行的布局；两个解析回调都缺席时（竖排 / 纯时间学单测）
    按顶部对齐处理，此时 N3 的下行 / ForceBottom 分支不参与。
    """

    pages: list[ShowTimePage] = []
    total = len(render_lines)
    index = 0
    while index < total:
        page_size = max(int(page_rows[index]), 1)
        page_end = min(index + page_size, total)
        first = render_lines[index]
        configured_rows = max(
            int(row_count_of(first)) if row_count_of is not None else int(default_rows),
            1,
        )
        if vertical_position_of is not None:
            position = str(vertical_position_of(first))
        elif bottom_align_of is not None:
            position = "bottom" if bottom_align_of(first) else "top"
        else:
            position = "top"
        force_bottom_enabled = (
            bool(force_bottom_of(first)) if force_bottom_of is not None else True
        )
        pages.append(
            ShowTimePage(
                lines=tuple(range(index, page_end)),
                section=section_ids[index],
                configured_rows=configured_rows,
                vertical_position=position,
                force_bottom_enabled=force_bottom_enabled,
            )
        )
        index = page_end
    return pages


def _apply_page_lane_offsets(
    pages: Sequence[ShowTimePage],
    lanes: list[int],
    force_bottom: Sequence[bool],
) -> None:
    """把不满页映射到布局的底部 / 居中位置，并复现 N3 ForceBottom 的上移。

    单行底部页正常占最下行；若上一页与它按稳定时间和最终二维行盒确认冲突
    （``force_bottom`` 为 False），N3 把它上移一行，后面再重叠的单行页又能用回
    最下行。「强制顶底(N3)」关闭的页不走该机制，孤行保持天然行位（T1）。
    """

    for page in pages:
        page_size = len(page.lines)
        if page_size <= 0 or page_size >= max(int(page.configured_rows), 1):
            continue
        configured_rows = max(int(page.configured_rows), 1)
        single_bottom = (
            page.vertical_position == "bottom"
            and page_size == 1
            and configured_rows > 1
        )
        if single_bottom and not page.force_bottom_enabled:
            continue
        if page.vertical_position == "bottom":
            shift = configured_rows - page_size
        elif page.vertical_position == "center":
            shift = max((configured_rows - page_size + 1) // 2, 0)
        else:
            continue
        for line in page.lines:
            lanes[line] += shift
        if single_bottom and not force_bottom[page.lines[0]]:
            first = page.lines[0]
            lanes[first] = max(lanes[first] - 1, 0)


def _page_ids_from_starts(page_starts: list[int]) -> list[int]:
    page_ids: list[int] = []
    previous: Optional[int] = None
    page_id = -1
    for start in page_starts:
        if previous is None or start != previous:
            page_id += 1
            previous = start
        page_ids.append(page_id)
    return page_ids


def _assign_lanes_from_page_plan(
    track: TimingTrack,
    render_lines: list[TimingLine],
) -> Optional[tuple[list[int], list[int], list[int], list[int], list[int]]]:
    """Resolve the authoritative page counts without re-running legacy breaks."""

    plan = getattr(track, "page_plan", None)
    if plan is None:
        return None
    total = len(render_lines)
    if total == 0:
        return ([], [], [], [], [])
    lanes: list[int] = []
    page_starts: list[int] = []
    page_rows: list[int] = []
    section_ids: list[int] = []
    page_ids: list[int] = []
    cursor = 0
    global_page = 0
    for section_index, section in enumerate(plan.sections):
        for page in section.pages:
            if cursor >= total:
                break
            count = max(0, min(int(page.line_count), 8, total - cursor))
            if count <= 0:
                continue
            for offset in range(count):
                lanes.append(offset)
                page_starts.append(cursor)
                page_rows.append(count)
                section_ids.append(section_index)
                page_ids.append(global_page)
            cursor += count
            global_page += 1
        if cursor >= total:
            break
    # Corrupt/truncated plans must not drop lyrics.  Keep the recovery local to
    # this read path; project normalization will persist the repaired shape.
    while cursor < total:
        count = min(max(1, total - cursor), 8)
        section_index = section_ids[-1] if section_ids else 0
        for offset in range(count):
            lanes.append(offset)
            page_starts.append(cursor)
            page_rows.append(count)
            section_ids.append(section_index)
            page_ids.append(global_page)
        cursor += count
        global_page += 1
    return lanes, page_starts, page_rows, section_ids, page_ids


def apply_display_overrides(
    line: TimingLine, display_start: int, display_end: int
) -> tuple[int, int]:
    """应用逐行「上屏 / 消失时刻」手动覆盖。

    上屏覆盖不晚于开始走字（首字符起点），消失覆盖不早于走字结束——
    两个虚线把手只编辑演唱区间外侧的余量，不会吃进演唱本体。
    """
    start_override = getattr(line, "display_start_override_ms", None)
    if start_override is not None:
        display_start = max(0, min(int(start_override), _line_start_ms(line)))
    end_override = getattr(line, "display_end_override_ms", None)
    if end_override is not None:
        display_end = max(int(end_override), _line_end_ms(line))
    return display_start, display_end


def _effective_override(line: TimingLine) -> tuple[Optional[int], Optional[int]]:
    """该行手动覆盖后的 ``(上屏, 消失)``；未覆盖的一侧为 ``None``。

    钳制规则必须与 :func:`apply_display_overrides` 完全一致——N3 pass 用这个值
    参与计算，最终结果又由 ``apply_display_overrides`` 再盖一次。
    """
    start_override = getattr(line, "display_start_override_ms", None)
    end_override = getattr(line, "display_end_override_ms", None)
    return (
        None
        if start_override is None
        else max(0, min(int(start_override), _line_start_ms(line))),
        None if end_override is None else max(int(end_override), _line_end_ms(line)),
    )


def _compute_section_ids(render_lines: list[TimingLine], section_gap: int) -> list[int]:
    """按间奏间隔给每行分配段落号（间隔 > section_gap 即开新段；阈值 0 = 单段）。"""
    section_ids: list[int] = []
    current = 0
    for index, line in enumerate(render_lines):
        if index > 0 and section_gap > 0:
            gap = timing_line_start_ms(line) - _line_end_ms(render_lines[index - 1])
            if gap > section_gap:
                current += 1
        section_ids.append(current)
    return section_ids


def _compute_section_ends(
    render_lines: list[TimingLine],
    section_ids: list[int],
    tail: int,
) -> dict[int, int]:
    """每段落的统一结束点 = 段内最晚演唱结束 + tail。"""
    ends: dict[int, int] = {}
    for index, line in enumerate(render_lines):
        sid = section_ids[index]
        end = _line_end_ms(line) + tail
        ends[sid] = max(ends.get(sid, end), end)
    return ends


def _synchronize_page_boundaries(
    starts: list[int],
    ends: list[int],
    pages: Sequence[ShowTimePage],
    render_lines: Sequence[TimingLine],
    *,
    sync_entry: bool,
    sync_ending: bool,
    sync_each_page: bool,
) -> None:
    """Apply raw page-level sync candidates without crossing manual overrides.

    Pixel-aware callers intentionally compute their ordinary schedule with
    both flags disabled, then constrain these candidates against other pages'
    already resolved bands.
    """

    first_page_by_section: dict[int, ShowTimePage] = {}
    last_page_by_section: dict[int, ShowTimePage] = {}
    for page in pages:
        first_page_by_section.setdefault(page.section, page)
        last_page_by_section[page.section] = page

    for page in pages:
        if not page.lines:
            continue
        if sync_entry and (
            sync_each_page
            or first_page_by_section.get(page.section) is page
        ):
            common_start = min(starts[line] for line in page.lines)
            for line in page.lines:
                if render_lines[line].display_start_override_ms is None:
                    starts[line] = common_start
        if sync_ending and (
            sync_each_page
            or last_page_by_section.get(page.section) is page
        ):
            common_end = max(ends[line] for line in page.lines)
            for line in page.lines:
                if render_lines[line].display_end_override_ms is None:
                    ends[line] = common_end


def paragraph_last_line_flags(
    track: TimingTrack,
    *,
    threshold_ms: int,
) -> list[bool]:
    """标记每行是否是"段落"的最后一行（与 ``track.lines`` 等长）。

    段落划分逆向自 NicoKaraMaker3（EmptyLineBreaker + LineBreaker.SetParagraphBreaks）：

    1. **页**：歌词文件的空行是页边界（NKM3 在空行处插 PageBreak）；
    2. **段落**：页内从段落起点扫描，若「后续行的最早演唱开始」与「段落内已扫描行的
       最晚演唱结束」之差 ≥ ``threshold_ms``，则在此处开新段落
       （NKM3 阈值 = PreTime2 + PostTime2 + IntervalTime2，默认 1800+1000+300）；
    3. 每个段落（含单行段落）的最后一行标 True。空行恒为 False。

    本函数只描述段落边界；N3 的 SmartHorizon 单行页居中必须按页内行数另行判断，
    不能把段落最后一行等同于单行页。
    """
    flags = [False] * len(track.lines)
    threshold = max(int(threshold_ms), 0)

    def close_page(page: list[int]) -> None:
        if not page:
            return
        start = 0  # 当前段落在 page 内的起点
        for i in range(1, len(page)):
            prev_end = max(
                _line_end_ms(track.lines[page[j]]) for j in range(start, i)
            )
            next_begin = min(
                _line_start_ms(track.lines[page[j]]) for j in range(i, len(page))
            )
            if next_begin - prev_end >= threshold:
                flags[page[i - 1]] = True
                start = i
        flags[page[-1]] = True

    page: list[int] = []
    for index, line in enumerate(track.lines):
        if line.is_blank or not line.chars:
            close_page(page)
            page = []
        else:
            page.append(index)
    close_page(page)
    return flags


def apply_n3_seq_line_breaks(
    track: TimingTrack,
    *,
    seq: int = 2,
    pre_time_ms: int = 1800,
    post_time_ms: int = 1000,
    interval_time_ms: int = 300,
) -> list[str]:
    """按 N3 ``SeqLinesBreaker.SetBreaks`` 生成分页与段落分隔。

    N3 默认每 2 行分页。处理每个候选新行时，它先看从该行起最多 ``seq`` 行的
    最早演唱开始，与上一页当前已收集行的最晚演唱结束之差：若达到
    ``PreTime2 + PostTime2 + IntervalTime2``，优先插入 ``ParagraphBreak``；
    否则累计行数达到 ``seq`` 时插入 ``PageBreak``。

    返回值与 ``track.lines`` 对齐，值为 ``none/page/paragraph``；同时写回每行
    ``break_before``，供 lane、SmartHorizon、预览与导出统一消费。
    """
    page_size = max(1, min(int(seq), 10))
    threshold = (
        max(int(pre_time_ms), 0)
        + max(int(post_time_ms), 0)
        + max(int(interval_time_ms), 0)
    )
    result = ["none"] * len(track.lines)
    indexed = [
        (index, line)
        for index, line in enumerate(track.lines)
        if not line.is_blank and line.chars
    ]
    for line in track.lines:
        line.break_before = "none"
    if not indexed:
        return result

    count_in_page = 0
    page_start = 0
    render_lines = [line for _, line in indexed]
    for render_index, (track_index, line) in enumerate(indexed):
        kind = "none"
        if render_index == 0:
            count_in_page = 1
        else:
            lookahead_end = min(render_index + page_size, len(render_lines))
            next_begin = min(
                _line_start_ms(item)
                for item in render_lines[render_index:lookahead_end]
            )
            previous_end = max(
                _line_end_ms(item)
                for item in render_lines[page_start:render_index]
            )
            if next_begin - previous_end >= threshold:
                kind = "paragraph"
                count_in_page = 1
                page_start = render_index
            elif count_in_page >= page_size:
                kind = "page"
                count_in_page = 1
                page_start = render_index
            else:
                count_in_page += 1
        line.break_before = kind
        result[track_index] = kind
    return result


def find_upcoming_line(track: TimingTrack, t_ms: int) -> Optional[TimingLine]:
    """返回 ``t_ms`` 之后即将开始的最近一行。"""
    candidate: Optional[TimingLine] = None
    candidate_start: Optional[int] = None
    for line in track.lines:
        if line.is_blank or not line.chars:
            continue
        start = timing_line_start_ms(line)
        if start <= t_ms:
            continue
        if candidate_start is None or start < candidate_start:
            candidate = line
            candidate_start = start
    return candidate


def _char_has_no_wipe_ink(ch: TimingChar) -> bool:
    """零墨水字符判定（空格 / 全角空格 / NBSP 等无渲染字符）。

    与 Painter 的 ``_char_ink_x_ranges`` / ``_role_char_ink_ranges_by_index``
    同口径：空白字符的墨水边界是零宽 ``(left, left)``，走字扫光在其上没有可见
    推进；``\\uFFFC`` 虚拟图片字符有真实墨水（且非空白），不在此列。
    """
    return ch.vector_glyph is None and (not ch.text or ch.text.isspace())


def compute_char_intervals(
    line: TimingLine,
    char_widths: Optional[Sequence[int | float]] = None,
    ink_widths: Optional[Sequence[int | float]] = None,
) -> list[tuple[int, int]]:
    """返回 ``line`` 中每个字符的 ``(start_ms, end_ms)`` 区间序列。

    长度 == ``len(line.chars)``；末字符 ``end_ms`` 取 ``line.end_ms``，若 None
    则用末字 ``start_ms + 500`` 兜底。

    若传入与字符数等长的 ``char_widths``，解析器标记的
    ``[start]多字[next]`` 共享时间块会按正布局宽度加权切分。算法与 SUG
    ``KaraokePreview`` 一致：边界使用 ``int(start + duration * 累计宽度 / 总宽度)``。
    空格等零墨水字符权重为 0（零时长窗口、瞬时跨过），时长由可见字符瓜分——
    否则空格凭排版宽度分走一段真实走字时间，绘制层却因无墨水跳过它，表现为走字
    停顿、后续字符窗口被压缩；整段全空白时回退布局宽度加权。
    块首是**多 checkpoint leader**（``checkpoint_ms`` 带 mora 级时间戳）且宽度
    加权切点早于最后一个 checkpoint 时，``[最后checkpoint, 块尾]`` 在「leader
    末段」与后随字符之间按**墨水宽度**分摊（``ink_widths`` 缺省时回退布局宽度）：
    末段假名先走、唱完后随字符接棒到块尾，避免末段假名被钳成零时长、或与后随
    字符同时起笔，也避免全角标点（advance=1em 但墨水极窄）按布局宽度把末段
    假名挤压到比标点还短。保底候选只取**严格落在块内**的 checkpoint：恰好落在
    块尾的 checkpoint 就是块边界本身（词级 ``@Ruby`` 的段边界常与正文下一个
    显式时间戳同源同值，如 ``セン``/``ロー`` 共享块），不携带块内分时信息，
    不得据此让 leader 独占整块、把后随字符压成零时长（走字跳过）。
    元数据不完整、区间无效或总宽度为 0 时保留兼容的 ``start_ms`` 区间。

    **区间可以重叠。** 源里显式写了释放点（``pause_release_ms``）时就以它为准，
    哪怕它晚于下一个字的起点 —— 一行里同时有两处在走字是合法的打轴，SUG 的
    预览一直是这么放的（它逐字独立算比例，没有"夹到下一字"这一步）。这里原先
    会 ``min(..., next_start)`` 把它压掉，表现是前一段瞬间跳满：比如
    ``で``（20880 → 释放 21230）被压成 40ms，后面的和声段接着开始。

    没有 ``pause_release_ms`` 时仍然接到下一字起点，因此**只有源数据真的重叠**
    才会与从前不同；LRC 来源在结构上不可能重叠（``[t1]字[t2]`` 里释放点必早于
    下一字起点），所以那条路径一帧都不会变。

    整行时间戳逆序的行在源加载入口已被 :func:`normalize_reversed_wipe_lines`
    镜像理顺为顺序，本函数无需感知逆序。
    """
    chars = line.chars
    n = len(chars)
    if n == 0:
        return []
    result: list[tuple[int, int]] = []
    for i, ch in enumerate(chars):
        if i + 1 < n:
            next_start = chars[i + 1].start_ms
            if ch.pause_release_ms is not None:
                end = max(ch.pause_release_ms, ch.start_ms)
            else:
                end = next_start
        elif line.end_ms is not None:
            if ch.pause_release_ms is not None:
                end = min(max(ch.pause_release_ms, ch.start_ms), line.end_ms)
            else:
                end = line.end_ms
        else:
            end = ch.start_ms + 500
        # 多 checkpoint 字符（mora 级打轴）的区间至少覆盖最后一个 checkpoint：
        # 区间尾被下一字符的兼容起点压到末 checkpoint 之前时，末段假名会被
        # 钳成零时长（扫光瞬跳到后随字符）。与共享块重切的保底同语义；行尾
        # 字符钳到 ``line.end_ms``，非行尾允许与后随区间重叠（重叠本就合法）。
        if ch.checkpoint_ms and len(ch.checkpoint_ms) >= 2:
            last_cp = max(int(cp) for cp in ch.checkpoint_ms)
            if i + 1 == n and line.end_ms is not None:
                last_cp = min(last_cp, line.end_ms)
            if last_cp > end:
                end = last_cp
        # 容错：end 不应早于 start
        if end < ch.start_ms:
            end = ch.start_ms
        result.append((ch.start_ms, end))
    if char_widths is None or len(char_widths) != n:
        return result

    index = 0
    while index < n:
        first = chars[index]
        count = int(first.source_span_count)
        span_start = first.source_span_start_ms
        span_end = first.source_span_end_ms
        if (
            count <= 1
            or first.source_span_index != 0
            or span_start is None
            or span_end is None
            or span_end <= span_start
            or index + count > n
        ):
            index += 1
            continue

        group = chars[index : index + count]
        valid_group = all(
            ch.source_span_start_ms == span_start
            and ch.source_span_end_ms == span_end
            and ch.source_span_index == offset
            and ch.source_span_count == count
            for offset, ch in enumerate(group)
        )
        if not valid_group:
            index += 1
            continue

        # 零墨水字符（空格 / 全角空格 / NBSP 等无渲染字符）权重为 0：得到零时长
        # 窗口、瞬时跨过，整段时长由可见字符按宽度瓜分。整段全空白时回退布局
        # 宽度加权，保证各字符仍有有限时间窗口。
        weights = [
            0.0
            if _char_has_no_wipe_ink(group[offset])
            else max(float(char_widths[index + offset]), 0.0)
            for offset in range(count)
        ]
        total_width = sum(weights)
        if total_width <= 0.0:
            weights = [
                max(float(char_widths[index + offset]), 0.0) for offset in range(count)
            ]
            total_width = sum(weights)
        if total_width <= 0.0:
            index += count
            continue

        duration = span_end - span_start

        # 多 checkpoint leader 的切点保底：leader 打到 mora 级的轴时，它的
        # 演唱区间必须覆盖最后一个 checkpoint。宽度加权的切点落在最后
        # checkpoint 之前时（后随无时间戳字符较宽 / checkpoint 偏晚），
        # leader 区间直接延伸到块尾（与 SUG 合并组轴同语义：末段假名与
        # 后随字符共赏 [last_cp, span_end]），后随字符从 last_cp 起按宽度
        # 加权分剩余时长。否则 ``effective_ruby_for_target`` 会把 ruby 钳到
        # leader 区间，最后一个假名被压成零时长——扫光瞬跳到后随字符。
        # 候选必须是**块内** checkpoint（严格小于 span_end）：等于块尾的
        # checkpoint 是块边界本身（词级 @Ruby 段边界与正文下一显式时间戳
        # 同源同值），不携带块内分时信息；把它当保底会让 leader 独占整块、
        # 后随字符全拿 (span_end, span_end) 零时长——走字直接跳过后随字符
        # （2026-10 修复：`センセーション` 的 `セン`、`ローテーション` 的
        # `ロー` 第二字被跳过即此因）。
        leader_cut = int(span_start + duration * weights[0] / total_width)
        leader_last_cp: Optional[int] = None
        checkpoints = first.checkpoint_ms
        if checkpoints and len(checkpoints) >= 2:
            candidates = [
                int(cp)
                for cp in checkpoints
                if leader_cut < cp < span_end
            ]
            if candidates:
                leader_last_cp = max(candidates)

        if leader_last_cp is not None:
            # 保底分支：[last_cp, span_end] 在「leader 末段」与后随字符之间按
            # 墨水宽度分摊（ink_widths 缺省/全零时回退布局宽度），而不是让两
            # 者同时起步同时收尾——ま（末段假名）先走，唱完后随字符接棒到块
            # 尾（SUG 合并组轴的空间推进语义）。leader 末段的墨水份额 = leader
            # 墨水 / 锚点段数，与主文字按锚点段等分推进的 checkpoint 语义一致。
            # 墨水口径还避免全角标点（布局宽度 1em、墨水极窄）凭排版宽度把
            # 末段假名挤压到比标点还短。
            ink_available = (
                ink_widths is not None
                and len(ink_widths) == n
                and any(
                    float(ink_widths[index + offset]) > 0.0
                    for offset in range(count)
                    if not _char_has_no_wipe_ink(group[offset])
                )
            )
            if ink_available:
                leader_weight = max(
                    float(ink_widths[index]) if not _char_has_no_wipe_ink(group[0]) else 0.0,
                    0.0,
                )
                follower_weights = [
                    max(float(ink_widths[index + offset]), 0.0)
                    for offset in range(1, count)
                ]
            else:
                leader_weight = weights[0]
                follower_weights = weights[1:]
            follower_total = sum(follower_weights)
            if follower_total <= 0.0 and not ink_available:
                follower_weights = [
                    max(float(char_widths[index + offset]), 0.0)
                    for offset in range(1, count)
                ]
                follower_total = sum(follower_weights)
            remaining = span_end - leader_last_cp
            anchor_count = len(
                [cp for cp in checkpoints if span_start <= cp <= span_end]
            )
            tail_weight = leader_weight / max(anchor_count, 1)
            tail_total = tail_weight + follower_total
            if tail_total <= 0.0 or remaining <= 0:
                result[index] = (int(span_start), span_end)
                for offset in range(1, count):
                    result[index + offset] = (leader_last_cp, leader_last_cp)
                index += count
                continue
            split = int(leader_last_cp + remaining * tail_weight / tail_total)
            split = max(leader_last_cp, min(span_end, split))
            result[index] = (int(span_start), max(int(span_start), split))
            cumulative = 0.0
            for offset, width in enumerate(follower_weights, start=1):
                char_start = (
                    split
                    if cumulative == 0.0
                    else int(split + (span_end - split) * cumulative / follower_total)
                )
                cumulative += width
                char_end = (
                    span_end
                    if offset == count - 1
                    else int(split + (span_end - split) * cumulative / follower_total)
                )
                result[index + offset] = (char_start, max(char_start, char_end))
            index += count
            continue

        cumulative = 0.0
        for offset, width in enumerate(weights):
            char_start = int(span_start + duration * cumulative / total_width)
            cumulative += width
            char_end = (
                span_end
                if offset == count - 1
                else int(span_start + duration * cumulative / total_width)
            )
            result[index + offset] = (char_start, max(char_start, char_end))
        index += count

    return result


def char_fill_ratio(char_start_ms: int, char_end_ms: int, t_ms: int) -> float:
    """计算字符的演唱进度比例（0.0 完全未唱、1.0 完全已唱）。"""
    if t_ms <= char_start_ms:
        return 0.0
    if t_ms >= char_end_ms:
        return 1.0
    duration = max(char_end_ms - char_start_ms, 1)
    return (t_ms - char_start_ms) / duration


def track_duration_ms(track: TimingTrack) -> int:
    """估算字幕轨整体时长（毫秒），用于时间轴 / 滑块上限。"""
    best = 0
    for line in track.lines:
        if line.is_blank or not line.chars:
            continue
        end = _line_end_ms(line)
        if end > best:
            best = end
    return best


def _line_end_ms(line: TimingLine) -> int:
    if line.end_ms is not None:
        return line.end_ms
    if line.chars:
        return line.chars[-1].start_ms + 1000
    return 0


def _line_start_ms(line: TimingLine) -> int:
    return timing_line_start_ms(line)


def source_char_intervals(
    line: TimingLine,
    end_ms: int,
) -> tuple[tuple[int, int], ...]:
    """Project authored character timing into passive timeline cells."""

    # 整行逆序的行在源加载入口已被镜像理顺为顺序（见
    # normalize_reversed_wipe_lines），这里按普通行投影即可。
    intervals: list[tuple[int, int]] = []
    for index, char in enumerate(line.chars):
        next_ms = (
            line.chars[index + 1].start_ms
            if index + 1 < len(line.chars)
            else end_ms
        )
        if char.pause_release_ms is not None:
            next_ms = min(next_ms, char.pause_release_ms)
        intervals.append((char.start_ms, max(next_ms, char.start_ms)))
    return tuple(intervals)
