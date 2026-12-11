from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import pickle

from krok_helper.subtitle_render.engine.layout.page.plan import (
    build_legacy_page_plan,
    build_page_plan,
    delete_boundary,
    insert_boundary,
    move_page_boundary,
    normalize_page_plan,
    page_plan_has_manual_changes,
    project_page_plan_to_legacy_fields,
    reflow_pages_for_layout_capacity,
    resolve_page_plan,
    section_edge_page_line_indices,
)
from krok_helper.subtitle_render.engine.layout.line.style import (
    lane_count,
    style_for_line,
)
from krok_helper.subtitle_render.engine.timing.timeline import compute_display_lines
from krok_helper.subtitle_render.domain.models import (
    DEFAULT_LAYOUT_BY_ROW_COUNT,
    LyricsLayout,
    Style,
    SubtitleLoadingSettings,
    TimingChar,
    TimingLine,
    TimingTrack,
    TrackPage,
    TrackPagePlan,
    TrackSection,
    ensure_page_layout_defaults,
    layout_capacity,
    layout_display_name,
    track_page_plan_from_dict,
    track_page_plan_to_dict,
)


def _line(index: int, *, start: int | None = None, end: int | None = None):
    start = index * 1000 if start is None else start
    return TimingLine(
        chars=[TimingChar(str(index), start)],
        end_ms=start + 500 if end is None else end,
    )


def _track(count: int) -> TimingTrack:
    return TimingTrack(lines=[_line(index) for index in range(count)])


def test_default_style_has_stable_one_to_eight_row_layouts():
    style = ensure_page_layout_defaults(Style())
    assert set(style.default_layout_by_row_count) == set(range(1, 9))
    assert all(
        layout_capacity(style, layout_id) == rows
        for rows, layout_id in style.default_layout_by_row_count.items()
    )
    edited = ensure_page_layout_defaults(
        replace(style, line_alignments=["left", "center", "right"])
    )
    assert layout_capacity(
        edited, edited.default_layout_by_row_count[2]
    ) == 2
    assert layout_display_name(style, "default") == "2 行布局（默认）"
    assert {
        layout.layout_id: layout.name
        for layout in style.layouts
        if layout.layout_id.startswith("builtin-")
    } == {
        "builtin-1": "1 行布局",
        "builtin-3": "3 行布局",
        "builtin-4": "4 行布局",
        "builtin-5": "5 行布局",
        "builtin-6": "6 行布局",
        "builtin-7": "7 行布局",
        "builtin-8": "8 行布局",
    }


def test_legacy_builtin_layout_names_are_normalized_without_renaming_custom_layouts():
    style = ensure_page_layout_defaults(
        Style(
            layouts=[
                LyricsLayout(
                    name="默认 4 行",
                    layout_id="builtin-4",
                    line_alignments=["left"] * 4,
                ),
                LyricsLayout(
                    name="默认 6 行",
                    layout_id="custom-six",
                    line_alignments=["left"] * 6,
                ),
            ]
        )
    )

    names = {layout.layout_id: layout.name for layout in style.layouts}
    assert names["builtin-4"] == "4 行布局"
    assert names["custom-six"] == "默认 6 行"


def test_ensure_page_layout_defaults_keeps_default_for_matching_row_count():
    """默认布局为 N 行时，N 行页的自动映射可以指向 "default"（保存为软件
    默认布局的关键路径）；容量不匹配的行数仍指向容量一致的内置预设。"""
    style = ensure_page_layout_defaults(
        replace(
            Style(),
            line_alignments=["left", "center", "right"],
            default_layout_by_row_count={
                **DEFAULT_LAYOUT_BY_ROW_COUNT,
                3: "default",
            },
        )
    )

    assert style.default_layout_by_row_count[3] == "default"
    assert layout_capacity(style, "default") == 3
    assert style.default_layout_by_row_count[2] == "builtin-2"
    assert style.default_layout_by_row_count[4] == "builtin-4"


def test_ensure_page_layout_defaults_reseeds_deleted_preset_when_unhidden():
    deleted = ensure_page_layout_defaults(
        replace(
            Style(),
            line_alignments=["left", "center", "right"],
            layouts=[
                layout for layout in Style().layouts
                if layout.layout_id != "builtin-3"
            ],
            hidden_builtin_layout_ids=["builtin-3"],
        )
    )

    assert not any(
        layout.layout_id == "builtin-3" for layout in deleted.layouts
    )
    # 预设被删时，3 行页回落到同为 3 行容量的默认布局，而不是容量不足项。
    assert deleted.default_layout_by_row_count[3] == "default"

    restored = ensure_page_layout_defaults(
        replace(deleted, hidden_builtin_layout_ids=[])
    )
    assert any(
        layout.layout_id == "builtin-3" and layout.name == "3 行布局"
        for layout in restored.layouts
    )
    assert (
        layout_capacity(restored, restored.default_layout_by_row_count[3]) == 3
    )


def test_time_gap_is_strictly_greater_than_threshold():
    style = Style()
    settings = SubtitleLoadingSettings(
        time_gap_section_enabled=True,
        section_gap_ms=3100,
        blank_line_section_enabled=False,
        rows_per_page=4,
    )
    exact = TimingTrack(
        lines=[_line(0, start=0, end=1000), _line(1, start=4100, end=4500)]
    )
    over = deepcopy(exact)
    over.lines[1].chars[0].start_ms = 4101
    assert len(build_page_plan(exact, settings, style).sections) == 1
    assert len(build_page_plan(over, settings, style).sections) == 2


def test_blank_lines_collapse_to_one_section_boundary():
    style = Style()
    track = TimingTrack(
        lines=[
            _line(0),
            TimingLine(is_blank=True),
            TimingLine(is_blank=True),
            _line(1),
        ]
    )
    plan = build_page_plan(
        track,
        SubtitleLoadingSettings(
            time_gap_section_enabled=False,
            blank_line_section_enabled=True,
            rows_per_page=4,
        ),
        style,
    )
    assert [[page.line_count for page in section.pages] for section in plan.sections] == [
        [1],
        [1],
    ]


def test_blank_lines_can_start_a_page_without_starting_a_section():
    style = Style()
    track = TimingTrack(
        lines=[
            _line(0),
            TimingLine(is_blank=True),
            TimingLine(is_blank=True),
            _line(1),
        ]
    )
    plan = build_page_plan(
        track,
        SubtitleLoadingSettings(
            time_gap_section_enabled=False,
            blank_line_section_enabled=False,
            blank_line_page_enabled=True,
            rows_per_page=4,
        ),
        style,
    )
    assert [[page.line_count for page in section.pages] for section in plan.sections] == [
        [1, 1]
    ]


def test_partial_pages_keep_the_base_row_default_layout():
    base = Style()
    custom_three = LyricsLayout(
        name="三行加载布局",
        layout_id="custom-three",
        line_alignments=["left", "center", "right"],
    )
    style = ensure_page_layout_defaults(
        replace(
            base,
            layouts=base.layouts + [custom_three],
            default_layout_by_row_count={
                **base.default_layout_by_row_count,
                3: "custom-three",
            },
        )
    )
    track = _track(5)
    plan = build_page_plan(
        track,
        SubtitleLoadingSettings(
            time_gap_section_enabled=False,
            blank_line_section_enabled=False,
            rows_per_page=3,
        ),
        style,
    )

    assert [
        (page.line_count, page.layout_id)
        for section in plan.sections
        for page in section.pages
    ] == [(3, "custom-three"), (2, "custom-three")]


def test_partial_pages_can_use_actual_row_default_layout():
    base = Style()
    custom_three = LyricsLayout(
        name="三行加载布局",
        layout_id="custom-three",
        line_alignments=["left", "center", "right"],
    )
    style = ensure_page_layout_defaults(
        replace(
            base,
            layouts=base.layouts + [custom_three],
            default_layout_by_row_count={
                **base.default_layout_by_row_count,
                3: "custom-three",
            },
        )
    )

    plan = build_page_plan(
        _track(5),
        SubtitleLoadingSettings(
            time_gap_section_enabled=False,
            blank_line_section_enabled=False,
            rows_per_page=3,
            allocate_layout_by_actual_rows=True,
        ),
        style,
    )

    assert [
        (page.line_count, page.layout_id)
        for section in plan.sections
        for page in section.pages
    ] == [(3, "custom-three"), (2, "default")]


def test_partial_pages_before_explicit_boundaries_keep_base_row_layout():
    track = _track(4)
    track.lines[1].break_before = "page"
    track.lines[3].break_before = "paragraph"
    style = ensure_page_layout_defaults(Style())

    plan = build_page_plan(
        track,
        SubtitleLoadingSettings(
            time_gap_section_enabled=False,
            blank_line_section_enabled=False,
            rows_per_page=3,
        ),
        style,
    )

    assert [
        [(page.line_count, page.layout_id) for page in section.pages]
        for section in plan.sections
    ] == [
        [(1, "builtin-3"), (2, "builtin-3")],
        [(1, "builtin-3")],
    ]


def test_page_plan_round_trip_has_no_layout_source_state():
    plan = TrackPagePlan(
        [TrackSection([TrackPage(2, "default"), TrackPage(1, "builtin-1")])]
    )
    payload = track_page_plan_to_dict(plan)
    assert "layout_origin" not in repr(payload)
    assert "manual" not in repr(payload)
    assert track_page_plan_from_dict(payload) == plan


def test_legacy_migration_preserves_breaks_and_layout_changes():
    style = Style()
    track = _track(5)
    track.lines[2].break_before = "page"
    track.lines[3].break_before = "paragraph"
    track.lines[3].layout_index = next(
        index
        for index, layout in enumerate(style.layouts, start=1)
        if layout.layout_id == "builtin-1"
    )
    plan = build_legacy_page_plan(track, style, section_gap_ms=0)
    assert [[page.line_count for page in section.pages] for section in plan.sections] == [
        [2, 1],
        [1, 1],
    ]


def test_normalize_repairs_unknown_layout_and_total_line_count():
    style = Style()
    track = _track(5)
    malformed = TrackPagePlan(
        [TrackSection([TrackPage(3, "missing"), TrackPage(99, "missing")])]
    )
    plan = normalize_page_plan(track, style, malformed)
    assert sum(
        page.line_count for section in plan.sections for page in section.pages
    ) == 5
    assert all(
        layout_capacity(style, page.layout_id) >= page.line_count
        for section in plan.sections
        for page in section.pages
    )


def _without_builtin_three(style: Style) -> Style:
    """Delete the 3-row preset from the project like the property panel does."""
    return ensure_page_layout_defaults(
        replace(
            style,
            layouts=[
                layout for layout in style.layouts
                if layout.layout_id != "builtin-3"
            ],
            hidden_builtin_layout_ids=["builtin-3"],
        )
    )


def _page_shape(plan: TrackPagePlan) -> list[tuple[int, str]]:
    return [
        (page.line_count, page.layout_id)
        for section in plan.sections
        for page in section.pages
    ]


def test_deleted_preset_splits_pages_the_default_layout_cannot_hold():
    style = ensure_page_layout_defaults(
        replace(Style(), line_alignments=["left", "right"])
    )
    track = _track(6)
    track.page_plan = TrackPagePlan(
        [TrackSection([TrackPage(3, "builtin-3"), TrackPage(3, "builtin-3")])]
    )
    project_page_plan_to_legacy_fields(track, style)
    deleted = _without_builtin_three(style)
    # 删除预设后 3 行页的默认映射回落到只有 2 行的全局默认布局。
    assert deleted.default_layout_by_row_count[3] == "default"

    track.page_plan = normalize_page_plan(track, deleted)
    project_page_plan_to_legacy_fields(track, deleted)

    assert _page_shape(track.page_plan) == [
        (2, "default"), (1, "builtin-1"), (2, "default"), (1, "builtin-1"),
    ]
    resolved = resolve_page_plan(track, deleted)
    assert all(
        line.lane < layout_capacity(deleted, line.layout_id)
        for line in resolved.lines
    )
    lanes = compute_display_lines(
        track, lead_in_ms=0, tail_ms=0, lane_gap_ms=0, lane_count=2,
    )
    assert all(
        item.lane < lane_count(style_for_line(deleted, item.line))
        for item in lanes
    )


def test_untracked_trailing_lines_use_pages_their_layout_can_hold():
    style = _without_builtin_three(
        ensure_page_layout_defaults(
            replace(Style(), line_alignments=["left", "right"])
        )
    )
    track = _track(5)
    truncated = TrackPagePlan([TrackSection([TrackPage(2, "default")])])

    plan = normalize_page_plan(track, style, truncated)

    assert _page_shape(plan) == [(2, "default"), (2, "default"), (1, "builtin-1")]


def test_projection_and_resolution_share_sections_pages_lanes():
    style = Style()
    track = _track(5)
    track.page_plan = TrackPagePlan(
        [
            TrackSection([TrackPage(2, "default")]),
            TrackSection([TrackPage(3, "builtin-3")]),
        ]
    )
    project_page_plan_to_legacy_fields(track, style)
    assert [line.break_before for line in track.lines] == [
        "none",
        "none",
        "paragraph",
        "none",
        "none",
    ]
    resolved = resolve_page_plan(track, style)
    assert [(line.section_index, line.global_page_index, line.lane) for line in resolved.lines] == [
        (0, 0, 0),
        (0, 0, 1),
        (1, 1, 0),
        (1, 1, 1),
        (1, 1, 2),
    ]


def test_move_boundary_uses_instant_capacity_rule_and_forward_flow():
    base = Style()
    four = LyricsLayout(
        name="四行留白",
        layout_id="custom-four",
        line_alignments=["left", "right", "left", "right"],
    )
    style = ensure_page_layout_defaults(replace(base, layouts=base.layouts + [four]))
    track = _track(6)
    track.page_plan = TrackPagePlan(
        [
            TrackSection(
                [
                    TrackPage(2, "custom-four"),
                    TrackPage(2, "default"),
                    TrackPage(2, "default"),
                ]
            )
        ]
    )
    assert move_page_boundary(track, style, 0, 0, direction=1)
    pages = track.page_plan.sections[0].pages
    assert [(page.line_count, page.layout_id) for page in pages] == [
        (3, "custom-four"),
        (2, "default"),
        (1, "builtin-1"),
    ]
    assert [char.text for line in track.lines for char in line.chars] == list("012345")


def test_move_boundary_crosses_section_and_removes_empty_section():
    style = ensure_page_layout_defaults(Style())
    track = _track(4)
    track.page_plan = TrackPagePlan(
        [
            TrackSection([TrackPage(1, "builtin-1")]),
            TrackSection([TrackPage(1, "builtin-1")]),
            TrackSection([TrackPage(2, "builtin-2")]),
        ]
    )

    assert move_page_boundary(track, style, 0, 0, direction=1)

    # 合并后的 2 行页按实际行数取默认布局；默认样式的 2 行映射是
    # "default"（"builtin-2" 不在默认布局列表里，normalize 会重映射）。
    assert [
        [(page.line_count, page.layout_id) for page in section.pages]
        for section in track.page_plan.sections
    ] == [
        [(2, "default")],
        [(2, "default")],
    ]
    resolved = resolve_page_plan(track, style)
    assert [line.section_index for line in resolved.lines] == [0, 0, 1, 1]
    assert track.lines[2].break_before == "paragraph"


def test_move_last_line_into_next_section_removes_empty_source_section():
    style = ensure_page_layout_defaults(Style())
    track = _track(3)
    track.page_plan = TrackPagePlan(
        [
            TrackSection([TrackPage(1, "builtin-1")]),
            TrackSection([TrackPage(2, "builtin-2")]),
        ]
    )

    assert move_page_boundary(track, style, 0, 0, direction=-1)

    assert len(track.page_plan.sections) == 1
    assert [
        (page.line_count, page.layout_id)
        for page in track.page_plan.sections[0].pages
    ] == [(3, "builtin-3")]
    assert [line.section_index for line in resolve_page_plan(track, style).lines] == [
        0,
        0,
        0,
    ]


def test_all_five_instant_layout_examples():
    base = Style()
    examples = [
        (2, 2, 3, "builtin-3"),
        (2, 4, 3, "custom"),
        (2, 4, 5, "builtin-5"),
        (3, 3, 2, "default"),
        (3, 4, 2, "custom"),
    ]
    from krok_helper.subtitle_render.engine.layout.page.plan import (
        _resize_page_with_instant_layout_rule,
    )

    for old_count, capacity, new_count, expected in examples:
        custom = LyricsLayout(
            name="测试",
            layout_id="custom",
            line_alignments=["left"] * capacity,
        )
        style = ensure_page_layout_defaults(
            replace(base, layouts=base.layouts + [custom])
        )
        page = TrackPage(old_count, "custom")
        _resize_page_with_instant_layout_rule(page, new_count, style)
        assert page.layout_id == expected


def test_timeline_consumes_page_plan_instead_of_legacy_breaks_and_gap():
    track = _track(4)
    track.lines[1].break_before = "paragraph"
    track.page_plan = TrackPagePlan([TrackSection([TrackPage(3), TrackPage(1)])])
    result = compute_display_lines(
        track,
        lead_in_ms=0,
        tail_ms=0,
        lane_gap_ms=0,
        section_gap_ms=1,
        lane_count=2,
    )
    assert [(item.page_index, item.section_index, item.lane) for item in result] == [
        (0, 0, 0),
        (0, 0, 1),
        (0, 0, 2),
        (1, 0, 0),
    ]


def test_manual_change_is_derived_instead_of_stored():
    style = Style()
    track = _track(4)
    settings = SubtitleLoadingSettings(
        time_gap_section_enabled=False,
        blank_line_section_enabled=False,
        rows_per_page=2,
    )
    track.loading_settings_snapshot = settings
    track.page_plan = build_page_plan(track, settings, style)
    project_page_plan_to_legacy_fields(track, style)

    assert not hasattr(track, "page_plan_manual")
    assert page_plan_has_manual_changes(track, style) is False

    track.page_plan.sections[0].pages[0].layout_id = "builtin-3"
    project_page_plan_to_legacy_fields(track, style)
    assert page_plan_has_manual_changes(track, style) is True


def test_timeline_offsets_short_bottom_and_center_pages():
    track = _track(2)
    track.page_plan = TrackPagePlan([TrackSection([TrackPage(2)])])
    base = dict(
        lead_in_ms=0,
        tail_ms=0,
        lane_gap_ms=0,
        lane_count=4,
        row_count_of=lambda _line: 4,
    )
    bottom = compute_display_lines(
        track,
        **base,
        bottom_align_of=lambda _line: True,
        vertical_position_of=lambda _line: "bottom",
    )
    center = compute_display_lines(
        track,
        **base,
        bottom_align_of=lambda _line: False,
        vertical_position_of=lambda _line: "center",
    )
    assert [item.lane for item in bottom] == [2, 3]
    assert [item.lane for item in center] == [1, 2]


def test_static_plan_keeps_single_line_bottom_page_at_natural_lane():
    # 单行页的静态行位恒为天然 T1；强制占最下行是渲染期 N3 ForceBottom
    # 机制，不写进 resolve_page_plan 的 lane（歌词列表 T 标签同源）。
    style = Style()
    track = _track(3)
    track.page_plan = TrackPagePlan(
        [
            TrackSection([TrackPage(2, "default")]),
            TrackSection([TrackPage(1, "default")]),
        ]
    )

    resolved = resolve_page_plan(track, style)
    assert [line.lane for line in resolved.lines] == [0, 1, 0]


def test_disabled_force_bottom_renders_single_page_at_natural_lane():
    track = TimingTrack(
        lines=[
            _line(0, start=10_000, end=13_000),
            _line(1, start=14_000, end=17_000),
            _line(2, start=40_000, end=43_000),
        ]
    )
    track.page_plan = TrackPagePlan(
        [TrackSection([TrackPage(2, "default"), TrackPage(1, "default")])]
    )
    base = dict(
        lead_in_ms=0,
        tail_ms=0,
        lane_gap_ms=0,
        lane_count=2,
        vertical_position_of=lambda _line: "bottom",
    )

    enabled = compute_display_lines(track, **base, force_bottom_of=lambda _line: True)
    disabled = compute_display_lines(track, **base, force_bottom_of=lambda _line: False)

    # 开（N3 机制）：无重叠的孤行被强制到最下行（T2）。
    assert [item.lane for item in enabled] == [0, 1, 1]
    # 关：孤行不做任何偏移，直接显示在天然行位（T1）。
    assert [item.lane for item in disabled] == [0, 1, 0]


def test_layout_shrink_reflows_before_normalizing_the_old_reference():
    custom = LyricsLayout(
        name="四行",
        layout_id="custom-four",
        line_alignments=["left"] * 4,
    )
    old_style = ensure_page_layout_defaults(
        replace(Style(), layouts=Style().layouts + [custom])
    )
    new_style = replace(
        old_style,
        layouts=[
            replace(layout, line_alignments=["left", "right"])
            if layout.layout_id == "custom-four"
            else layout
            for layout in old_style.layouts
        ],
    )
    track = _track(3)
    track.page_plan = TrackPagePlan(
        [TrackSection([TrackPage(3, "custom-four")])]
    )

    assert reflow_pages_for_layout_capacity(
        track, new_style, "custom-four"
    ) == (1, 1)
    assert [
        (page.line_count, page.layout_id)
        for page in track.page_plan.sections[0].pages
    ] == [(2, "custom-four"), (1, "builtin-1")]


def test_page_plan_is_spawn_pickle_safe():
    track = _track(2)
    track.page_plan = TrackPagePlan([TrackSection([TrackPage(2)])])
    assert pickle.loads(pickle.dumps(track)) == track


def test_subtitle_loading_settings_round_trips_sug_export_compensation_flag() -> None:
    from krok_helper.subtitle_render.domain.models import (
        subtitle_loading_settings_from_dict,
        subtitle_loading_settings_to_dict,
    )

    payload = subtitle_loading_settings_to_dict(
        SubtitleLoadingSettings(apply_sug_export_compensation=False)
    )
    assert payload["apply_sug_export_compensation"] is False
    assert subtitle_loading_settings_from_dict(payload) == SubtitleLoadingSettings(
        apply_sug_export_compensation=False
    )

    # 旧项目 / 旧 settings.json 没有该字段时回落默认值「应用」，
    # 保证升级后既有行为不变。
    legacy = dict(payload)
    legacy.pop("apply_sug_export_compensation")
    assert (
        subtitle_loading_settings_from_dict(
            legacy
        ).apply_sug_export_compensation
        is True
    )


def test_subtitle_loading_settings_round_trips_blank_line_page_flag() -> None:
    from krok_helper.subtitle_render.domain.models import (
        subtitle_loading_settings_from_dict,
        subtitle_loading_settings_to_dict,
    )

    settings = SubtitleLoadingSettings(
        blank_line_section_enabled=False,
        blank_line_page_enabled=True,
    )
    payload = subtitle_loading_settings_to_dict(settings)
    assert payload["blank_line_page_enabled"] is True
    assert subtitle_loading_settings_from_dict(payload) == settings

    payload.pop("blank_line_page_enabled")
    assert subtitle_loading_settings_from_dict(payload).blank_line_page_enabled is True


def test_insert_section_at_page_head_splits_before_whole_page():
    """段内非首页的页首行前插分段：不拆页，整页前切段，该页成为新段首页。"""

    style = ensure_page_layout_defaults(Style())
    track = _track(10)
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(
                pages=[
                    TrackPage(2, "default"),
                    TrackPage(2, "default"),
                    TrackPage(2, "default"),
                    TrackPage(2, "default"),
                ]
            ),
            TrackSection(pages=[TrackPage(2, "default")]),
        ]
    )

    # 行 6 = S1P4T1：插入分段后该页起整体开新段，原 S2 顺延为 S3。
    assert insert_boundary(track, style, 6, kind="paragraph")

    assert [
        (line.section_index, line.global_page_index) for line in resolve_page_plan(track, style).lines
    ] == [
        (0, 0), (0, 0),
        (0, 1), (0, 1),
        (0, 2), (0, 2),
        (1, 3), (1, 3),
        (2, 4), (2, 4),
    ]
    # 整页平移进新段，页面行数与布局保持不变。
    assert [
        [(page.line_count, page.layout_id) for page in section.pages]
        for section in track.page_plan.sections
    ] == [
        [(2, "default"), (2, "default"), (2, "default")],
        [(2, "default")],
        [(2, "default")],
    ]
    assert track.lines[6].break_before == "paragraph"


def test_insert_boundary_at_existing_boundaries_is_rejected():
    style = ensure_page_layout_defaults(Style())
    track = _track(4)
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(
                pages=[TrackPage(2, "default"), TrackPage(2, "default")]
            ),
            TrackSection(pages=[TrackPage(2, "default")]),
        ]
    )

    # 页首行前已有页边界：插分页无意义。
    assert not insert_boundary(track, style, 2, kind="page")
    # 段首页的页首前已有段边界：插分段同样无意义。
    assert not insert_boundary(track, style, 4, kind="paragraph")
    # 全曲第一行前什么都插不了。
    assert not insert_boundary(track, style, 0, kind="paragraph")
    assert not insert_boundary(track, style, 0, kind="page")


def test_insert_section_mid_page_splits_page_and_shifts_following_sections():
    style = ensure_page_layout_defaults(Style())
    track = _track(4)
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(
                pages=[TrackPage(2, "default"), TrackPage(2, "default")]
            ),
        ]
    )

    # 行 1 在页中间：页在它前拆开，左页留在 S1，它起开新段。
    assert insert_boundary(track, style, 1, kind="paragraph")

    assert [
        [(page.line_count, page.layout_id) for page in section.pages]
        for section in track.page_plan.sections
    ] == [
        [(1, "builtin-1")],
        [(1, "builtin-1"), (2, "default")],
    ]
    assert [line.break_before for line in track.lines] == [
        "none",
        "paragraph",
        "page",
        "none",
    ]


def test_insert_section_at_page_head_round_trips_with_delete():
    style = ensure_page_layout_defaults(Style())
    track = _track(4)
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(
                pages=[TrackPage(2, "default"), TrackPage(2, "default")]
            ),
        ]
    )

    assert insert_boundary(track, style, 2, kind="paragraph")
    assert len(track.page_plan.sections) == 2
    # 新段首页页首的行可再删除分段，恢复单段结构。
    assert delete_boundary(track, style, 2, kind="paragraph")
    assert [
        [(page.line_count, page.layout_id) for page in section.pages]
        for section in track.page_plan.sections
    ] == [[(2, "default"), (2, "default")]]


def test_section_edge_page_line_indices_skip_middle_pages():
    """段首页/段尾页之间的中页不属于任何一侧。"""

    track = _track(4)
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(
                pages=[
                    TrackPage(1, "default"),
                    TrackPage(1, "default"),
                    TrackPage(1, "default"),
                ]
            ),
            TrackSection(pages=[TrackPage(1, "default")]),
        ]
    )
    assert section_edge_page_line_indices(track, Style()) == (
        frozenset({0, 3}),
        frozenset({2, 3}),
    )


def test_section_edge_page_line_indices_cover_every_row_of_edge_pages():
    """段首页/段尾页的「所有行」都在对应集合里，不只是首末行。"""

    track = _track(5)
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(
                pages=[
                    TrackPage(2, "default"),
                    TrackPage(2, "default"),
                    TrackPage(1, "default"),
                ]
            ),
        ]
    )
    assert section_edge_page_line_indices(track, Style()) == (
        frozenset({0, 1}),
        frozenset({4}),
    )


def test_single_page_section_is_both_head_and_tail():
    """单页段既是首又是尾：其行同时进入首、尾两个集合。"""

    track = _track(2)
    track.page_plan = TrackPagePlan(
        sections=[TrackSection(pages=[TrackPage(2, "default")])]
    )
    assert section_edge_page_line_indices(track, Style()) == (
        frozenset({0, 1}),
        frozenset({0, 1}),
    )


def test_section_edge_page_line_indices_fall_back_to_legacy_plan():
    """无 page_plan 的 track 用 legacy 行字段加间奏口径推导同一规则。"""

    track = TimingTrack(
        lines=[
            _line(0, start=0),
            _line(1, start=1000),
            _line(2, start=2000),
            _line(3, start=3000),
            _line(4, start=4000),
            _line(5, start=30000),
        ]
    )
    # 段A（0-4 行）按容量 2 分三页：首 {0,1}、中 {2,3}、尾 {4}；段B 单页
    # 的行 {5} 既是首又是尾。
    assert section_edge_page_line_indices(
        track, Style(), section_gap_ms=4000
    ) == (frozenset({0, 1, 5}), frozenset({4, 5}))
