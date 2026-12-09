"""Tests for ``krok_helper.subtitle_render.engine.timing.timeline``."""

from __future__ import annotations

from krok_helper.subtitle_render.engine.timing.timeline import (
    _line_end_ms,
    apply_n3_seq_line_breaks,
    assign_lanes,
    char_fill_ratio,
    compute_char_intervals,
    compute_display_lines,
    find_active_line,
    find_upcoming_line,
    paragraph_last_line_flags,
    track_duration_ms,
    visible_display_lines,
)
from krok_helper.subtitle_render.domain.timing import (
    line_time_reversed,
    normalize_reversed_wipe_lines,
    timing_line_start_ms,
)
from krok_helper.subtitle_render.domain.models import (
    TrackPage,
    TrackPagePlan,
    TrackSection,
    TimingChar,
    TimingLine,
    TimingTrack,
)


def _make_line(specs, end_ms, *, blank=False, singer=None):
    """Build a TimingLine from list of (text, start_ms)."""
    chars = [TimingChar(text=t, start_ms=s) for t, s in specs]
    return TimingLine(chars=chars, end_ms=end_ms, is_blank=blank, singer_label=singer)


def _track(*lines):
    return TimingTrack(lines=list(lines))


# ---------------------------------------------------------------------------
# char_fill_ratio
# ---------------------------------------------------------------------------


def test_char_fill_ratio_before_start():
    assert char_fill_ratio(1000, 2000, 999) == 0.0
    assert char_fill_ratio(1000, 2000, 1000) == 0.0


def test_char_fill_ratio_after_end():
    assert char_fill_ratio(1000, 2000, 2000) == 1.0
    assert char_fill_ratio(1000, 2000, 5000) == 1.0


def test_char_fill_ratio_midpoint():
    assert char_fill_ratio(1000, 2000, 1500) == 0.5


def test_char_fill_ratio_zero_duration_clamps_to_one_ms():
    # duration <= 0 不应除零；end <= start 视为 1ms 区间
    assert char_fill_ratio(1000, 1000, 1500) == 1.0


# ---------------------------------------------------------------------------
# compute_char_intervals
# ---------------------------------------------------------------------------


def test_compute_char_intervals_basic():
    line = _make_line([("a", 1000), ("b", 1500), ("c", 2000)], end_ms=2500)
    assert compute_char_intervals(line) == [
        (1000, 1500),
        (1500, 2000),
        (2000, 2500),
    ]


def test_compute_char_intervals_weights_shared_lrc_span_like_sug():
    line = TimingLine(
        chars=[
            TimingChar(
                text="W",
                start_ms=1000,
                source_span_start_ms=1000,
                source_span_end_ms=2000,
                source_span_index=0,
                source_span_count=2,
            ),
            TimingChar(
                text="i",
                start_ms=1500,
                source_span_start_ms=1000,
                source_span_end_ms=2000,
                source_span_index=1,
                source_span_count=2,
            ),
        ],
        end_ms=2000,
    )

    assert compute_char_intervals(line, [30, 10]) == [
        (1000, 1750),
        (1750, 2000),
    ]
    # 没有字体宽度的消费者保持解析阶段兼容区间。
    assert compute_char_intervals(line) == [(1000, 1500), (1500, 2000)]


def test_compute_char_intervals_checkpoint_at_span_end_keeps_auto_fill_split():
    """回归：末 checkpoint 恰好等于块尾时不得让 leader 独占整块。

    词级 ``@Ruby``（如 ``センセーション,Sen[..]s[..]a[..]tion``）的段边界与
    正文下一显式时间戳同源同值，回填出的 leader checkpoint 全部被钳到块尾。
    修复前保底分支把它当成「leader 唱满整块」的信号，后随字符拿到
    ``(span_end, span_end)`` 零时长——走字直接跳过 セン 的 ン（2026-10 修复，
    同型的 ローテーション/ロー 亦然）。块尾 checkpoint 就是块边界本身，不携带
    块内分时信息：回退为与普通自动填充块一致的字宽加权分时。
    """
    line = TimingLine(
        chars=[
            TimingChar(
                text="セ",
                start_ms=26_210,
                checkpoint_ms=[26_210, 26_540, 26_540, 26_540],
                source_span_start_ms=26_210,
                source_span_end_ms=26_540,
                source_span_index=0,
                source_span_count=2,
            ),
            TimingChar(
                text="ン",
                start_ms=26_375,
                source_span_start_ms=26_210,
                source_span_end_ms=26_540,
                source_span_index=1,
                source_span_count=2,
            ),
            TimingChar(text="セ", start_ms=26_540),
        ],
        end_ms=26_720,
    )

    # 等宽下 セ/ン 各分一半、顺序推进；修复前 ン 是 (26_540, 26_540) 零时长。
    assert compute_char_intervals(line, [1, 1, 1])[:2] == [
        (26_210, 26_375),
        (26_375, 26_540),
    ]


def test_compute_char_intervals_interior_checkpoint_wins_over_span_end():
    """块内 checkpoint 仍触发保底分摊；块尾的同值 checkpoint 不参与候选。"""
    line = TimingLine(
        chars=[
            TimingChar(
                text="今",
                start_ms=10_000,
                checkpoint_ms=[10_000, 10_600, 11_000],
                source_span_start_ms=10_000,
                source_span_end_ms=11_000,
                source_span_index=0,
                source_span_count=2,
            ),
            TimingChar(
                text="、",
                start_ms=10_500,
                source_span_start_ms=10_000,
                source_span_end_ms=11_000,
                source_span_index=1,
                source_span_count=2,
            ),
        ],
        end_ms=11_400,
    )

    # 等宽切点 10.5s：块内候选 10.6s 生效，[10.6, 11.0] 在「今末段 : 顿号」
    # 间分摊（anchor_count=3 → 今唱到 10.7s）；块尾候选 11.0s 被排除——修复前
    # 它让 leader 独占整块、顿号拿到 (11_000, 11_000) 零时长。
    assert compute_char_intervals(line, [1, 1]) == [
        (10_000, 10_700),
        (10_700, 11_000),
    ]


def test_compute_char_intervals_space_consumes_no_wipe_time():
    """回归：共享时间块里的无节奏点空格不得占用走字时长。

    ``[1000]あ [2000]い``（"あ " 是一个共享块，空格无独立节奏点，句尾 3000）：
    旧算法把空格的排版宽度计入加权，空格分走一段时间而绘制层又因无墨水跳过
    它——走字在空格处停顿、后续字符窗口被压缩。修复后空格得到零时长窗口，
    あ 的 wipe 一直延伸到 い 的起始时间。与 SUG v1.6.2 ``ba1d6a74`` 同源。
    """
    line = TimingLine(
        chars=[
            TimingChar(
                text="あ",
                start_ms=1000,
                source_span_start_ms=1000,
                source_span_end_ms=2000,
                source_span_index=0,
                source_span_count=2,
            ),
            TimingChar(
                text=" ",
                start_ms=1500,
                source_span_start_ms=1000,
                source_span_end_ms=2000,
                source_span_index=1,
                source_span_count=2,
            ),
            TimingChar(text="い", start_ms=2000),
        ],
        end_ms=3000,
    )

    intervals = compute_char_intervals(line, [100, 50, 100])

    # 空格：零时长窗口，瞬时跨过，不占走字时间
    assert intervals[1][0] == intervals[1][1] == 2000
    # あ：wipe 延伸到 い 的起始（旧算法会提前结束再停顿）
    assert intervals[0] == (1000, 2000)
    # 末段不受影响：い 从 2000 起步、收尾于行末 3000
    assert intervals[2] == (2000, 3000)


def test_compute_char_intervals_all_blank_shared_span_falls_back():
    # 整段全空白的共享块：回退布局宽度加权，保证各字符仍有有限时间窗口
    line = TimingLine(
        chars=[
            TimingChar(
                text=" ",
                start_ms=1000,
                source_span_start_ms=1000,
                source_span_end_ms=2000,
                source_span_index=0,
                source_span_count=2,
            ),
            TimingChar(
                text="　",
                start_ms=1500,
                source_span_start_ms=1000,
                source_span_end_ms=2000,
                source_span_index=1,
                source_span_count=2,
            ),
        ],
        end_ms=2000,
    )

    assert compute_char_intervals(line, [50, 50]) == [
        (1000, 1500),
        (1500, 2000),
    ]


def test_compute_char_intervals_uses_pause_release_as_char_end():
    line = TimingLine(
        chars=[
            TimingChar(text="そ", start_ms=39_010, pause_release_ms=39_410),
            TimingChar(text="れ", start_ms=39_910),
        ],
        end_ms=40_370,
    )

    assert compute_char_intervals(line) == [
        (39_010, 39_410),
        (39_910, 40_370),
    ]


def test_compute_char_intervals_no_line_end_falls_back():
    line = _make_line([("a", 1000)], end_ms=None)
    intervals = compute_char_intervals(line)
    assert intervals == [(1000, 1500)]  # ch.start_ms + 500 fallback


def test_compute_char_intervals_empty_line():
    line = _make_line([], end_ms=None)
    assert compute_char_intervals(line) == []


def test_compute_char_intervals_clamps_when_end_before_start():
    # 异常数据：line.end_ms 比末字 start_ms 还早 → 末字区间退化为零
    line = _make_line([("a", 2000)], end_ms=1000)
    assert compute_char_intervals(line) == [(2000, 2000)]


# ---------------------------------------------------------------------------
# 整行时间戳逆序 → 反向走字
# ---------------------------------------------------------------------------


def _reversed_line(end_ms=0):
    return _make_line([("あ", 4000), ("い", 3000), ("う", 2000), ("え", 1000)], end_ms)


def _normalized_reversed_line(end_ms=0):
    line = _reversed_line(end_ms)
    normalize_reversed_wipe_lines(_track(line))
    return line


def test_line_time_reversed_requires_strict_full_descent_including_end():
    assert line_time_reversed(_reversed_line())
    # 等值不算逆序
    assert not line_time_reversed(
        _make_line([("あ", 3000), ("い", 2000), ("う", 1000)], 1000)
    )
    # 局部乱序不算逆序
    assert not line_time_reversed(
        _make_line([("あ", 3000), ("い", 1000), ("う", 2000)], 0)
    )
    # 字符虽逆序，但行末回到更晚时刻仍是非法输入。
    assert not line_time_reversed(
        _make_line([("あ", 3000), ("い", 2000), ("う", 1000)], 4000)
    )
    assert line_time_reversed(_make_line([("あ", 1000)], 0))
    assert not line_time_reversed(_make_line([], 0))
    assert not line_time_reversed(_make_line([("あ", 1000)], None))


def test_normalize_reversed_line_mirrors_complete_boundary_sequence():
    line = _normalized_reversed_line()
    assert [char.start_ms for char in line.chars] == [0, 1000, 2000, 3000]
    assert line.end_ms == 4000
    assert line.wipe_reverse is True
    assert compute_char_intervals(line) == [
        (0, 1000),
        (1000, 2000),
        (2000, 3000),
        (3000, 4000),
    ]

    invalid_end = _make_line(
        [("A", 3000), ("B", 2000), ("C", 1000)], end_ms=4000
    )
    normalize_reversed_wipe_lines(_track(invalid_end))
    assert [char.start_ms for char in invalid_end.chars] == [3000, 2000, 1000]
    assert invalid_end.end_ms == 4000
    assert invalid_end.wipe_reverse is False


def test_compute_char_intervals_reversed_line_pause_release():
    # 时间窗口字段随反向位置一起归一化，显式释放点仍属于原演唱窗口。
    line = _make_line([("あ", 3000), ("い", 2000)], end_ms=1000)
    line.chars[1].pause_release_ms = 1500
    normalize_reversed_wipe_lines(_track(line))
    assert compute_char_intervals(line) == [(1000, 2000), (2000, 2500)]


def test_reversed_line_start_and_end_cover_actual_singing():
    line = _normalized_reversed_line()
    assert timing_line_start_ms(line) == 0
    assert _line_end_ms(line) == 4000
    # 演唱中段能命中活跃行
    assert find_active_line(_track(line), 500) is line


def test_reversed_line_appears_in_visible_display_lines():
    track = _track(_normalized_reversed_line())
    visible = visible_display_lines(
        track,
        1500,
        lead_in_ms=500,
        tail_ms=500,
        lane_gap_ms=300,
    )
    assert [item.line for item in visible] == [track.lines[0]]


# ---------------------------------------------------------------------------
# find_active_line / find_upcoming_line
# ---------------------------------------------------------------------------


def test_find_active_line_returns_line_in_range():
    line1 = _make_line([("a", 1000), ("b", 1500)], end_ms=2000)
    line2 = _make_line([("c", 3000), ("d", 3500)], end_ms=4000)
    track = _track(line1, line2)

    assert find_active_line(track, 500) is None
    assert find_active_line(track, 1500) is line1
    assert find_active_line(track, 2500) is None
    assert find_active_line(track, 3000) is line2
    assert find_active_line(track, 5000) is None


def test_find_active_line_honors_lead_in_without_changing_default():
    line = _make_line([("a", 1000)], end_ms=2000)
    track = _track(line)

    assert find_active_line(track, 950) is None
    assert find_active_line(track, 950, lead_in_ms=80) is line


def test_find_active_line_prefers_live_line_over_lead_in_line():
    line1 = _make_line([("a", 1000)], end_ms=2000)
    line2 = _make_line([("b", 1500)], end_ms=2500)
    track = _track(line1, line2)

    assert find_active_line(track, 1450, lead_in_ms=80) is line1


def test_find_active_line_skips_blank_lines():
    line1 = _make_line([("a", 1000)], end_ms=2000)
    blank = _make_line([], end_ms=None, blank=True)
    line3 = _make_line([("b", 3000)], end_ms=4000)
    track = _track(line1, blank, line3)
    assert find_active_line(track, 1500) is line1
    assert find_active_line(track, 3500) is line3


def test_find_active_line_overlap_picks_latest_start():
    # 合唱叠唱：两行重叠区间，find_active_line 返回较晚开始的那条
    line1 = _make_line([("a", 1000)], end_ms=3000)
    line2 = _make_line([("b", 2000)], end_ms=4000)
    track = _track(line1, line2)
    assert find_active_line(track, 2500) is line2


def test_find_upcoming_line_returns_next():
    line1 = _make_line([("a", 1000)], end_ms=2000)
    line2 = _make_line([("b", 3000)], end_ms=4000)
    track = _track(line1, line2)
    assert find_upcoming_line(track, 500) is line1
    assert find_upcoming_line(track, 2500) is line2
    assert find_upcoming_line(track, 5000) is None


# ---------------------------------------------------------------------------
# Display layout windows
# ---------------------------------------------------------------------------


def test_compute_display_lines_matches_n3_top_long_two_lane_model():
    line1 = _make_line([("a", 55_490)], end_ms=59_090)
    line2 = _make_line([("b", 59_340)], end_ms=62_470)
    line3 = _make_line([("c", 62_540)], end_ms=66_280)
    line4 = _make_line([("d", 66_650)], end_ms=71_740)
    line5 = _make_line([("e", 71_980)], end_ms=74_910)
    line6 = _make_line([("f", 75_150)], end_ms=79_240)
    track = _track(line1, line2, line3, line4, line5, line6)

    layouts = compute_display_lines(
        track,
        lead_in_ms=1800,
        tail_ms=1000,
        lane_gap_ms=300,
    )

    # N3 TopLongAdjuster：上行挂到下一页上屏前 300ms；下行 = 自身演唱结束 + 1000。
    # 段首页两行同时入场（BottomLineShowBeginTime → 上行的 ShowBeginTime），
    # 之后每页下行 = 上一页下行消失 + IntervalTime。
    assert [(item.lane, item.display_start_ms, item.display_end_ms) for item in layouts] == [
        (0, 53_690, 60_440),
        (1, 53_690, 63_470),
        (0, 60_740, 69_880),
        (1, 63_770, 72_740),
        (0, 70_180, 80_240),
        (1, 73_040, 80_240),
    ]


def test_visible_display_lines_returns_both_lanes_when_windows_overlap():
    line1 = _make_line([("a", 55_490)], end_ms=59_090)
    line2 = _make_line([("b", 59_340)], end_ms=62_470)
    track = _track(line1, line2)

    visible = visible_display_lines(
        track,
        58_000,
        lead_in_ms=1800,
        tail_ms=1000,
        lane_gap_ms=300,
    )

    assert [item.line for item in visible] == [line1, line2]


def test_visible_display_lines_uses_half_open_end_boundary():
    line = _make_line([("a", 1_000)], end_ms=1_500)
    track = _track(line)
    layout = compute_display_lines(
        track,
        lead_in_ms=0,
        tail_ms=0,
        lane_gap_ms=0,
    )[0]

    assert visible_display_lines(
        track,
        layout.display_end_ms - 1,
        lead_in_ms=0,
        tail_ms=0,
        lane_gap_ms=0,
    )
    assert not visible_display_lines(
        track,
        layout.display_end_ms,
        lead_in_ms=0,
        tail_ms=0,
        lane_gap_ms=0,
    )


def test_compute_display_lines_never_cuts_before_own_sing_end():
    line1 = _make_line([("a", 40_530)], end_ms=44_340)
    line2 = _make_line([("b", 44_700)], end_ms=None)
    line3 = _make_line([("c", 45_530)], end_ms=48_040)
    track = _track(line1, line2, line3)

    layouts = compute_display_lines(
        track,
        lead_in_ms=1800,
        tail_ms=1000,
        lane_gap_ms=300,
    )

    assert [(item.display_start_ms, item.display_end_ms) for item in layouts] == [
        (38_730, 44_840),  # 上行：下一页上屏 44_915 − IntervalTime 300 之前被挤压过
        (38_730, 46_700),  # 下行：无 end_ms → 末字 +1000 当演唱结束，再 + PostTime
        (44_915, 49_040),
    ]
    assert layouts[0].display_end_ms >= line1.end_ms


def test_compute_display_lines_preserves_protected_exit_tail():
    line1 = _make_line([("a", 280)], end_ms=3420)
    line2 = _make_line([("b", 1200)], end_ms=3000)
    line3 = _make_line([("c", 5210)], end_ms=6600)
    track = _track(line1, line2, line3)

    layouts = compute_display_lines(
        track,
        lead_in_ms=1800,
        tail_ms=1000,
        lane_gap_ms=300,
        protect_ms=500,
    )

    assert layouts[0].display_end_ms >= line1.end_ms + 500


def test_compute_display_lines_keeps_next_line_protected_lead_in():
    line1 = _make_line([("a", 1000)], end_ms=2000)
    line2 = _make_line([("b", 9000)], end_ms=10_700)
    line3 = _make_line([("c", 10_800)], end_ms=11_500)
    line4 = _make_line([("d", 11_000)], end_ms=12_000)
    track = _track(line1, line2, line3, line4)

    layouts = compute_display_lines(
        track,
        lead_in_ms=1800,
        tail_ms=1000,
        lane_gap_ms=300,
        protect_ms=500,
    )

    assert [(item.display_start_ms, item.display_end_ms) for item in layouts] == [
        (0, 8_700),
        (0, 10_700),
        (9_000, 13_000),
        (10_700, 13_000),
    ]
    # 第 2 页下行紧跟上一页下行消失（IntervalTime 已被挤压吃掉），但仍早于开唱。
    assert layouts[3].display_start_ms <= line4.chars[0].start_ms


def test_compute_display_lines_has_no_max_hold_cap():
    # N3 没有"最长挂屏"的概念：TopLong 的整页都挂到本段最后一页的演唱结束
    # + PostTime，哪怕窗口远超过旧实现那个 12s 上限。
    line1 = _make_line([("a", 24_060), ("b", 25_060)], end_ms=30_300)
    line2 = _make_line([("c", 30_750)], end_ms=35_770)
    track = _track(line1, line2)

    layouts = compute_display_lines(
        track,
        lead_in_ms=1800,
        tail_ms=1000,
        lane_gap_ms=300,
    )

    assert [(item.display_start_ms, item.display_end_ms) for item in layouts] == [
        (22_260, 36_770),
        (22_260, 36_770),
    ]
    assert layouts[0].display_end_ms - layouts[0].display_start_ms > 12_000


# ---------------------------------------------------------------------------
# track_duration_ms
# ---------------------------------------------------------------------------


def test_track_duration_ms_uses_max_line_end():
    line1 = _make_line([("a", 1000)], end_ms=2000)
    line2 = _make_line([("b", 3000)], end_ms=4500)
    track = _track(line1, line2)
    assert track_duration_ms(track) == 4500


def test_track_duration_ms_empty_track():
    assert track_duration_ms(_track()) == 0


def test_track_duration_ms_no_end_ms_falls_back():
    line = _make_line([("a", 1000)], end_ms=None)
    assert track_duration_ms(_track(line)) == 2000  # 1000 + 1000 fallback


def test_assign_lanes_honors_explicit_n3_page_breaks():
    lines = [
        _make_line([("a", 0)], end_ms=1000),
        _make_line([("b", 1000)], end_ms=2000),
        _make_line([("c", 2000)], end_ms=3000),
        _make_line([("d", 3000)], end_ms=4000),
    ]
    lines[2].break_before = "page"
    lines[3].break_before = "paragraph"

    lanes, page_starts, page_rows = assign_lanes(lines, 2)

    assert lanes == [0, 1, 0, 0]
    assert page_starts == [0, 0, 2, 3]
    assert page_rows == [2, 2, 1, 1]


def test_assign_lanes_ends_page_at_auto_section_boundary():
    lines = [
        _make_line([("a", 0)], end_ms=1000),
        _make_line([("b", 1000)], end_ms=2000),
        _make_line([("c", 2000)], end_ms=3000),
        _make_line([("d", 9000)], end_ms=10000),
    ]

    lanes, page_starts, page_rows = assign_lanes(
        lines, 2, section_gap_ms=4000
    )

    assert lanes == [0, 1, 0, 0]
    assert page_starts == [0, 0, 2, 3]
    assert page_rows == [2, 2, 1, 1]


def test_n3_seq_line_breaker_matches_marginality_opening():
    """N3 10.74 SeqLinesBreaker 默认参数的真实项目回归。"""
    times = [
        (9_670, 16_480),
        (16_670, 23_210),
        (32_220, 41_940),
        (43_410, 52_890),
        (55_020, 63_040),
        (63_720, 66_940),
        (67_610, 72_940),
        (76_180, 81_560),
        (81_960, 87_080),
    ]
    track = _track(
        *[
            _make_line([(chr(ord("a") + index), start)], end_ms=end)
            for index, (start, end) in enumerate(times)
        ]
    )

    assert apply_n3_seq_line_breaks(track) == [
        "none",
        "none",
        "paragraph",
        "none",
        "page",
        "none",
        "page",
        "paragraph",
        "none",
    ]


# ---------------------------------------------------------------------------
# 段落 / 同步退场（按间奏间隔自动分段）
# ---------------------------------------------------------------------------


def _sectioned_track():
    # section0: L0,L1,L2（间隔均 0）；L3 与 L2 间隔 6000ms → section1
    l0 = _make_line([("a", 0)], end_ms=1000)
    l1 = _make_line([("b", 1000)], end_ms=2000)
    l2 = _make_line([("c", 2000)], end_ms=3000)
    l3 = _make_line([("d", 9000)], end_ms=10000)
    return _track(l0, l1, l2, l3)


def _compute(track, **kw):
    base = dict(
        lead_in_ms=0, tail_ms=0, lane_gap_ms=0, section_gap_ms=4000,
    )
    base.update(kw)
    return compute_display_lines(track, **base)


def test_section_ending_clear_caps_cross_section_linger():
    track = _sectioned_track()
    hold = _compute(track, section_ending_mode="hold")
    clear = _compute(track, section_ending_mode="clear")
    # An odd final line must end its page instead of pairing with section1.
    assert hold[2].display_end_ms == 3000
    assert clear[2].display_end_ms == 3000


def test_sync_ending_does_not_cross_page_boundary_to_section_end():
    track = _sectioned_track()
    nosync = _compute(track, sync_ending=False)
    sync = _compute(track, sync_ending=True)
    # section0 含一个双行页和一个单行页；同步退场只作用于各自页面，
    # 不能再把第一页延长到整个 section 的末尾。
    assert [item.display_end_ms for item in sync] == [
        item.display_end_ms for item in nosync
    ]


def test_sync_entry_is_noop_when_page_already_enters_together():
    # N3 的段首页下行本来就跟上行同时上屏（BottomLineShowBeginTime → 上行时刻），
    # 所以 page 级“同步入场”在这种结构上无事可做。
    track = _sectioned_track()
    nosync = _compute(track, sync_entry=False)
    sync = _compute(track, sync_entry=True)

    assert [item.display_start_ms for item in nosync] == [0, 0, 2000, 9000]
    assert [item.display_start_ms for item in sync] == [0, 0, 2000, 9000]


def test_sync_entry_keeps_manual_start_override_authoritative():
    track = _sectioned_track()
    track.lines[1].display_start_override_ms = 750

    sync = _compute(track, sync_entry=True)

    assert sync[0].display_start_ms == 0
    assert sync[1].display_start_ms == 750


def test_sync_entry_groups_each_page_instead_of_the_whole_section():
    track = _track(
        _make_line([("a", 10_000)], end_ms=11_000),
        _make_line([("b", 12_000)], end_ms=13_000),
        _make_line([("c", 20_000)], end_ms=21_000),
        _make_line([("d", 23_000)], end_ms=24_000),
    )
    track.page_plan = TrackPagePlan(
        [TrackSection([TrackPage(2, "default"), TrackPage(2, "default")])]
    )

    sync = compute_display_lines(
        track,
        lead_in_ms=1_800,
        tail_ms=1_000,
        lane_gap_ms=300,
        sync_entry=True,
        sync_each_page=True,
        independent_line_entry=True,
    )

    assert [item.display_start_ms for item in sync] == [
        8_200,
        8_200,
        18_200,
        18_200,
    ]


def test_sync_defaults_to_section_edge_pages():
    track = _track(
        _make_line([("a", 10_000)], end_ms=11_000),
        _make_line([("b", 12_000)], end_ms=13_000),
        _make_line([("c", 20_000)], end_ms=21_000),
        _make_line([("d", 23_000)], end_ms=24_000),
    )
    track.page_plan = TrackPagePlan(
        [TrackSection([TrackPage(2, "default"), TrackPage(2, "default")])]
    )
    settings = dict(
        lead_in_ms=1_800,
        tail_ms=1_000,
        lane_gap_ms=300,
        sync_entry=True,
        sync_ending=True,
        independent_line_entry=True,
    )

    section_edges = compute_display_lines(track, **settings)
    every_page = compute_display_lines(track, sync_each_page=True, **settings)

    assert [item.display_start_ms for item in section_edges] == [
        8_200, 8_200, 18_200, 21_200
    ]
    assert section_edges[0].display_end_ms != section_edges[1].display_end_ms
    assert section_edges[2].display_end_ms == section_edges[3].display_end_ms
    assert [item.display_start_ms for item in every_page] == [
        8_200, 8_200, 18_200, 18_200
    ]
    assert every_page[0].display_end_ms == every_page[1].display_end_ms
    assert every_page[2].display_end_ms == every_page[3].display_end_ms


def test_auto_section_boundary_keeps_next_section_from_entering_early():
    # 跨段不联动：section1 的首行按自己的 PreTime 入场，不会被 section0 拉早。
    track = _sectioned_track()
    layouts = _compute(track, section_ending_mode="hold")

    assert layouts[3].display_start_ms == 9000


def test_auto_section_boundary_prevents_cross_section_hold():
    track = _sectioned_track()
    # 单段时 L2/L3 同页，上行挂到页尾（TopLong 的 tail page 分支）。
    single = compute_display_lines(
        track, lead_in_ms=0, tail_ms=0, lane_gap_ms=0,
    )
    sectioned = _compute(track, sync_ending=False, section_ending_mode="hold")

    assert [item.lane for item in single] == [0, 1, 0, 1]
    assert single[2].display_end_ms == 10000
    assert sectioned[2].display_end_ms == 3000
    assert [item.lane for item in sectioned] == [0, 1, 0, 0]


def test_red_fraction_page_sync_does_not_extend_to_section_end():
    track = _track(
        _make_line([("Do what you think", 65_085)], end_ms=66_365),
        _make_line([("Give it with dedication", 66_585)], end_ms=68_315),
        _make_line([("I'll put out your misery", 68_515)], end_ms=72_065),
        _make_line([("Have no prayer", 84_715)], end_ms=86_915),
    )
    settings = dict(
        lead_in_ms=1800,
        tail_ms=1000,
        lane_gap_ms=300,
        section_gap_ms=4000,
        section_ending_mode="hold",
    )

    nosync = compute_display_lines(track, sync_ending=False, **settings)
    sync = compute_display_lines(
        track, sync_ending=True, sync_each_page=True, **settings
    )

    assert [item.lane for item in nosync] == [0, 1, 0, 0]
    assert [item.display_end_ms for item in nosync] == [66_865, 69_315, 73_065, 87_915]
    # 前两行属于第一页，第三行是同 section 的下一页；页级同步不能跨页
    # 把第二行延长到第三行结束。
    assert [item.display_end_ms for item in sync] == [
        69_315,
        69_315,
        73_065,
        87_915,
    ]


# ---------------------------------------------------------------------------
# paragraph_last_line_flags（逆向 NKM3 EmptyLineBreaker + SetParagraphBreaks）
# ---------------------------------------------------------------------------


def test_paragraph_last_blank_lines_split_pages():
    # 空行 = 页边界；每页最后一行标 True
    track = _track(
        _make_line([("a", 1000)], end_ms=2000),
        _make_line([("b", 2100)], end_ms=3000),
        TimingLine(is_blank=True),
        _make_line([("c", 10000)], end_ms=11000),
    )
    assert paragraph_last_line_flags(track, threshold_ms=3100) == [
        False,
        True,
        False,
        True,
    ]


def test_paragraph_last_timing_gap_splits_page():
    # 页内演唱空隙 >= 阈值 → 开新段落；间隔小于阈值不分
    track = _track(
        _make_line([("a", 1000)], end_ms=2000),
        _make_line([("b", 2100)], end_ms=3000),
        # 3000 → 10000 空隙 7000 >= 3100 → b 是段落末行
        _make_line([("c", 10000)], end_ms=11000),
        _make_line([("d", 11100)], end_ms=12000),
    )
    assert paragraph_last_line_flags(track, threshold_ms=3100) == [
        False,
        True,
        False,
        True,
    ]


def test_paragraph_last_gap_below_threshold_keeps_paragraph():
    track = _track(
        _make_line([("a", 1000)], end_ms=2000),
        _make_line([("b", 2100)], end_ms=3000),
        _make_line([("c", 5000)], end_ms=6000),  # 空隙 2000 < 3100
    )
    assert paragraph_last_line_flags(track, threshold_ms=3100) == [
        False,
        False,
        True,
    ]


def test_paragraph_last_single_line_page_is_last():
    track = _track(
        _make_line([("a", 1000)], end_ms=2000),
        TimingLine(is_blank=True),
    )
    assert paragraph_last_line_flags(track, threshold_ms=3100) == [True, False]


def test_paragraph_last_gap_measured_against_max_end_so_far():
    # NKM3 用「段内已扫描行的最晚结束」对比「后续行的最早开始」——
    # 叠唱场景第一行拖得比第二行长时，以第一行的结束为准
    track = _track(
        _make_line([("a", 1000)], end_ms=9000),  # 长行，结束晚
        _make_line([("b", 2000)], end_ms=3000),  # 与 a 重叠
        _make_line([("c", 10000)], end_ms=11000),  # 距 max(9000,3000)=9000 仅 1000
    )
    assert paragraph_last_line_flags(track, threshold_ms=3100) == [
        False,
        False,
        True,
    ]


# ---------------------------------------------------------------------------
# 逐行显示/隐藏时间覆盖（字幕轨道把手）
# ---------------------------------------------------------------------------


def test_compute_display_lines_respects_per_line_overrides():
    line1 = _make_line([("a", 5000), ("b", 5500)], end_ms=6000)
    line2 = _make_line([("c", 9000)], end_ms=9500)
    line1.display_start_override_ms = 3000
    line1.display_end_override_ms = 8000
    track = _track(line1, line2)

    items = compute_display_lines(
        track,
        lead_in_ms=500,
        tail_ms=500,
        lane_gap_ms=0,
    )

    assert items[0].display_start_ms == 3000
    assert items[0].display_end_ms == 8000
    # 手动时刻参与本趟计算：段首页下行跟着上行（已被覆盖的）时刻一起入场。
    assert items[1].display_start_ms == 3000
    assert items[1].display_end_ms == 10_000


def test_display_overrides_clamped_to_singing_interval():
    # 覆盖只编辑演唱区间外侧的余量：上屏不晚于首字符，消失不早于行末
    line = _make_line([("a", 5000), ("b", 5500)], end_ms=6000)
    line.display_start_override_ms = 5800
    line.display_end_override_ms = 5200
    track = _track(line)

    items = compute_display_lines(
        track,
        lead_in_ms=500,
        tail_ms=500,
        lane_gap_ms=0,
    )

    assert items[0].display_start_ms == 5000
    assert items[0].display_end_ms == 6000


def test_n3_bottom_single_pages_alternate_only_against_immediate_page():
    lines = [
        _make_line([("a", 1000)], end_ms=2000),
        _make_line([("b", 4000)], end_ms=5000),
        _make_line([("c", 6000)], end_ms=7000),
    ]
    for line in lines[1:]:
        line.break_before = "page"
    lines[0].display_start_override_ms = 0
    lines[0].display_end_override_ms = 10000
    lines[1].display_start_override_ms = 3000
    lines[1].display_end_override_ms = 8000
    lines[2].display_start_override_ms = 5000
    lines[2].display_end_override_ms = 9000
    settings = dict(
        lead_in_ms=500,
        tail_ms=500,
        lane_gap_ms=0,
        lane_count=2,
        row_count_of=lambda _line: 2,
    )

    top_aligned = compute_display_lines(_track(*lines), **settings)
    n3 = compute_display_lines(
        _track(*lines), bottom_align_of=lambda _line: True, **settings
    )

    assert [item.lane for item in top_aligned] == [0, 0, 0]
    # 手动时刻让三页窗口互相重叠：第 2 页被顶上一行，第 3 页又能用回最下行。
    assert [item.lane for item in n3] == [1, 0, 1]


def test_compute_display_lines_squeezes_volume_countdown_on_short_gap():
    previous = _make_line([("a", 6_000)], end_ms=10_000)
    upcoming = _make_line([("b", 13_000)], end_ms=15_000)
    upcoming.break_before = "page"
    track = _track(previous, upcoming)

    items = compute_display_lines(
        track,
        lead_in_ms=1_800,
        tail_ms=1_000,
        lane_gap_ms=300,
        lane_count=1,
        volume_prefixes_ms={1: 4_000},
        auto_entry_reserve_ms_of=lambda _line: 250,
        auto_exit_reserve_ms_of=lambda _line: 100,
        auto_fill_section_time=False,
    )

    assert items[0].display_end_ms == 10_100
    assert 9_000 < items[1].display_start_ms <= 13_000 - 250
    assert items[0].lane == items[1].lane == 0
    assert items[0].display_end_ms <= items[1].display_start_ms

    # Spacious gap (10 s): full pre-time + countdown preserved unchanged.
    spacious_next = _make_line([("b", 20_000)], end_ms=22_000)
    spacious_next.break_before = "page"
    spacious = compute_display_lines(
        _track(previous, spacious_next),
        lead_in_ms=1_800,
        tail_ms=1_000,
        lane_gap_ms=300,
        lane_count=1,
        volume_prefixes_ms={1: 4_000},
        auto_entry_reserve_ms_of=lambda _line: 250,
        auto_exit_reserve_ms_of=lambda _line: 100,
        auto_fill_section_time=False,
    )
    assert spacious[0].display_end_ms == 11_000
    assert spacious[1].display_start_ms == 14_200
