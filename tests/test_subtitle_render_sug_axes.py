"""SUG 分色分轴（axis_groups）在字幕渲染模块的解析、重载与持久化。"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

import krok_helper  # noqa: F401 - ensures bundled SUG src is importable
from strange_uta_game.backend.domain import (
    AxisGroup,
    Character,
    Project,
    ProjectMetadata,
    Ruby,
    RubyPart,
    Sentence,
    Singer,
)
from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import SubtitleLoadingSettings
from krok_helper.subtitle_render.engine.layout.page.plan import build_page_plan
from krok_helper.subtitle_render.engine.ruby.selection import active_rubies_for_line
from krok_helper.subtitle_render.project.load import ProjectLoadPlan
from krok_helper.subtitle_render.project.session import (
    ExtraSubtitleSource,
    SubtitleProjectDocument,
)
from krok_helper.subtitle_render.sources.sug import (
    load_sug_axis_tracks,
    sug_axis_specs_from_project,
    sug_axis_tracks_from_project,
    timing_track_from_sug_project,
)
from krok_helper.subtitle_render.sources.sug_axes import (
    AxisSlotState,
    combine_axis_reload_plans,
    plan_single_axis_reload,
    plan_split_axis_reload,
)


def _singer(singer_id: str, name: str, *, default: bool = False, enabled: bool = True):
    return Singer(
        id=singer_id,
        name=name,
        color="#123456",
        is_default=default,
        enabled=enabled,
        backend_number=1,
    )


def _timed_char(
    text: str,
    start_ms: int,
    singer_id: str,
    *,
    end_ms: int | None = None,
    ruby_parts: list[str] | None = None,
) -> Character:
    character = Character(
        char=text,
        ruby=Ruby(parts=[RubyPart(part) for part in ruby_parts]) if ruby_parts else None,
        check_count=1 if ruby_parts else 0,
        timestamps=[start_ms],
        sentence_end_ts=end_ms,
        is_sentence_end=end_ms is not None,
        is_line_end=end_ms is not None,
        singer_id=singer_id,
    )
    return character


def test_cross_line_prefix_keeps_clock_when_axis_filters_a_bracket() -> None:
    main = _singer("main", "主唱", default=True)
    chorus = _singer("chorus", "和声")
    project = Project(singers=[main, chorus], sentences=[
        Sentence(singer_id=main.id, characters=[
            Character(char="前", timestamps=[1000], singer_id=main.id),
        ]),
        Sentence(singer_id=main.id, characters=[
            Character(char="（", ruby=Ruby(parts=[RubyPart("カッコ")]),
                      check_count=1, singer_id=main.id),
            Character(char="）", singer_id=chorus.id),
            Character(char="付", timestamps=[2000], singer_id=main.id,
                      is_sentence_end=True, sentence_end_ts=2300),
        ]),
    ])
    whole = timing_track_from_sug_project(project)
    primary = timing_track_from_sug_project(project, singer_filter={main.id})

    assert [(c.text, c.start_ms, c.pause_release_ms) for c in primary.lines[1].chars] == [
        ("（", 1333, 1666), ("付", 2000, 2300),
    ]
    assert primary.lines[0].end_ms == whole.lines[0].end_ms == 1333
    assert [(r.kanji, r.pos_start_ms, r.pos_end_ms) for r in primary.rubies] == [
        ("（", 1333, 1666),
    ]


def _split_project() -> Project:
    """两句主唱、一句和声、一句未入组歌手，穿插空行与混合行。

    行结构（主唱=A / 和声=B / 未入组=C）：

    1. ``A君``       —— 纯 A 行
    2. 空行
    3. ``B酱``       —— 纯 B 行
    4. ``AB``        —— 混合行（句歌手 A，第二个字符属于 B）
    5. 空行
    6. ``C桑``       —— 纯未入组行，任何轴都不该有
    7. 空行
    8. 空行          —— 连续空行：验证分页不会拆出空段
    9. ``君B``       —— 混合行（句歌手 B，第一个字符属于 A）
    """
    main = _singer("a", "主唱", default=True)
    chorus = _singer("b", "和声")
    unassigned = _singer("c", "未入组")
    return Project(
        metadata=ProjectMetadata(title="分轴曲", artist="作者"),
        singers=[main, chorus, unassigned],
        sentences=[
            Sentence(
                singer_id="a",
                characters=[
                    _timed_char("君", 1000, "a", end_ms=1400),
                    _timed_char("A2", 1200, "a"),
                ],
            ),
            Sentence(singer_id="a", characters=[]),
            Sentence(
                singer_id="b",
                characters=[
                    _timed_char("酱", 2000, "b", end_ms=2400),
                    _timed_char("B2", 2200, "b"),
                ],
            ),
            Sentence(
                singer_id="a",
                characters=[
                    _timed_char("A", 3000, "a", end_ms=3200),
                    _timed_char("B", 3100, "b"),
                ],
            ),
            Sentence(singer_id="b", characters=[]),
            Sentence(
                singer_id="c",
                characters=[
                    _timed_char("C", 4000, "c", end_ms=4400),
                    _timed_char("C2", 4200, "c"),
                ],
            ),
            Sentence(singer_id="a", characters=[]),
            Sentence(singer_id="a", characters=[]),
            Sentence(
                singer_id="b",
                characters=[
                    _timed_char("A", 5000, "a"),
                    _timed_char("B", 5200, "b", end_ms=5600),
                ],
            ),
        ],
        audio_duration_ms=6000,
        axis_groups=[
            AxisGroup(name="主轴", singer_ids=["a"], is_primary=True),
            AxisGroup(name="副轴", singer_ids=["b"]),
        ],
    )


def test_axis_specs_normalize_groups() -> None:
    project = _split_project()
    project.singers[2].enabled = False  # 未入组且停用
    project.axis_groups = [
        AxisGroup(name="", singer_ids=["a", "ghost", "a"]),
        AxisGroup(name="副", singer_ids=[]),
    ]

    specs = sug_axis_specs_from_project(project)

    # 空名防御回退、重复/未知 id 去除、无人标记主分组时首组升为主分组
    assert [(spec.name, sorted(spec.singer_ids), spec.is_primary) for spec in specs] == [
        ("轴1", ["a"], True),
        ("副", ["a", "b"], False),
    ]


def test_axis_specs_multiple_primary_flags_keep_first() -> None:
    project = _split_project()
    project.axis_groups = [
        AxisGroup(name="一", singer_ids=["b"], is_primary=True),
        AxisGroup(name="二", singer_ids=["a"], is_primary=True),
    ]
    specs = sug_axis_specs_from_project(project)
    assert [spec.is_primary for spec in specs] == [True, False]


def test_split_axes_primary_first_and_content_filtering() -> None:
    axes = sug_axis_tracks_from_project(_split_project())

    assert [axis.name for axis in axes] == ["主轴", "副轴"]
    assert axes[0].is_split and axes[0].is_primary
    assert axes[0].singer_ids == frozenset({"a"})
    assert axes[1].singer_ids == frozenset({"b"})

    main_texts = [
        "".join(ch.text for ch in line.chars) if not line.is_blank else ""
        for line in axes[0].track.lines
    ]
    chorus_texts = [
        "".join(ch.text for ch in line.chars) if not line.is_blank else ""
        for line in axes[1].track.lines
    ]
    # 混合行保留整行、剔除组外字符；未入组行整行消失；空行无条件保留
    assert main_texts == ["君A2", "", "A", "", "", "", "A"]
    assert chorus_texts == ["", "酱B2", "B", "", "", "", "B"]


def test_split_axes_keep_exact_timing_of_kept_chars() -> None:
    full = timing_track_from_sug_project(_split_project())
    axes = sug_axis_tracks_from_project(_split_project())

    full_chars = [
        (ch.text, ch.start_ms, ch.pause_release_ms, ch.source_span_start_ms)
        for line in full.lines
        for ch in line.chars
    ]
    for axis in axes:
        for line in axis.track.lines:
            for ch in line.chars:
                timing = (ch.text, ch.start_ms, ch.pause_release_ms, ch.source_span_start_ms)
                assert timing in full_chars, (
                    f"轴 {axis.name} 的字符 {ch.text} 时间与未拆分轨道不一致: {timing}"
                )


def test_split_axes_drop_and_remap_ruby_targets() -> None:
    project = _split_project()
    # 混合行 3（句歌手 A，字符 A+B）：注音组横跨两轴歌手 → 两轴都丢弃。
    mixed = project.sentences[3]
    mixed.characters[0].ruby = Ruby(parts=[RubyPart("え")])
    mixed.characters[0].linked_to_next = True
    # 混合行 8（句歌手 B，字符 A+B）：注音只挂在 B 上 → 副轴保留，
    # 且目标下标必须重映射到剔除 A 之后的位置（0 而不是源句下标 1）。
    tail = project.sentences[8]
    tail.characters[1].ruby = Ruby(parts=[RubyPart("び")])
    tail.characters[1].check_count = 1

    axes = sug_axis_tracks_from_project(project)
    assert [ruby.kanji for ruby in axes[0].track.rubies] == []
    chorus_rubies = axes[1].track.rubies
    assert [ruby.kanji for ruby in chorus_rubies] == ["B"]
    chorus_line = next(
        line
        for line in axes[1].track.lines
        if line.chars and line.chars[0].text == "B" and line.chars[0].start_ms == 5200
    )
    assert [ruby.target_line_index for ruby in chorus_rubies] == [
        axes[1].track.lines.index(chorus_line)
    ]
    assert [(ruby.target_char_start, ruby.target_char_end) for ruby in chorus_rubies] == [
        (0, 1)
    ]


def _tail_mixed_project(b_pause_ms: int | None) -> Project:
    """『君B』混合行（句歌手 a，B 属和声 b）+ 尾随空行，全曲再无时间戳。

    ``b_pause_ms`` 给行尾的 B 一个停顿点（``sentence_end_ts``）；``None``
    时全曲没有任何停顿点时间戳。行是最后的时间戳来源，行末锚点只能来自
    B 的时间戳或停顿点。
    """
    main = _singer("a", "主唱", default=True)
    chorus = _singer("b", "和声")
    return Project(
        metadata=ProjectMetadata(title="注音分轴", artist="作者"),
        singers=[main, chorus],
        sentences=[
            Sentence(
                singer_id="a",
                characters=[
                    _timed_char("君", 5000, "a", ruby_parts=["きみ"]),
                    _timed_char("B", 5200, "b", end_ms=b_pause_ms),
                ],
            ),
            Sentence(singer_id="a", characters=[]),
        ],
        audio_duration_ms=8000,
        axis_groups=[
            AxisGroup(name="主轴", singer_ids=["a"], is_primary=True),
            AxisGroup(name="副轴", singer_ids=["b"]),
        ],
    )


def test_split_axis_tail_line_without_pause_keeps_ruby_active() -> None:
    """回归：无停顿点时间戳的行在分轴读取下注音不消失。

    主轴剔除行尾的 B 后，被剔除的字符仍须终止本行（end=5200，与未拆分
    轨道里『君』的走字终点一致）。否则渲染层的行末回退塌缩到『君』自己的
    起点，注音窗口 [5000, 5200) 与之相重，きみ 注音整条失效。
    """
    project = _tail_mixed_project(b_pause_ms=None)

    full = timing_track_from_sug_project(project)
    axes = sug_axis_tracks_from_project(project)

    full_line = next(line for line in full.lines if not line.is_blank)
    main_line = next(line for line in axes[0].track.lines if not line.is_blank)

    # 修复只作用于分轴路径：未过滤轨道保持旧行为（end 为 None）。
    assert full_line.end_ms is None
    assert main_line.end_ms == 5200
    assert main_line.chars[0].start_ms == 5000

    assert [
        ruby.reading for ruby in active_rubies_for_line(full.rubies, full_line)
    ] == ["きみ"]
    assert [
        ruby.reading
        for ruby in active_rubies_for_line(axes[0].track.rubies, main_line)
    ] == ["きみ"]


def test_split_axis_tail_line_with_pause_keeps_ruby_active() -> None:
    """对照：行尾 B 带停顿点时行末锚点本就存在，分轴注音不受影响。"""
    project = _tail_mixed_project(b_pause_ms=5600)

    full = timing_track_from_sug_project(project)
    axes = sug_axis_tracks_from_project(project)

    full_line = next(line for line in full.lines if not line.is_blank)
    main_line = next(line for line in axes[0].track.lines if not line.is_blank)

    assert full_line.end_ms == 5600
    assert main_line.end_ms == 5600
    assert [
        ruby.reading
        for ruby in active_rubies_for_line(axes[0].track.rubies, main_line)
    ] == ["きみ"]


def test_split_axes_unknown_singer_normalizes_to_default() -> None:
    project = _split_project()
    # 句歌手缺失 → 归一到默认歌手（主唱），行按主轴保留；字符未知 id 也归一
    sentence = project.sentences[5]
    sentence.singer_id = ""
    sentence.characters[0].singer_id = ""
    sentence.characters[1].singer_id = "ghost-id"

    axes = sug_axis_tracks_from_project(project)
    main_texts = [
        "".join(ch.text for ch in line.chars) if not line.is_blank else ""
        for line in axes[0].track.lines
    ]
    assert main_texts == ["君A2", "", "A", "", "CC2", "", "", "A"]


def test_split_axes_emoji_guides_only_insert_present_singers(tmp_path: Path) -> None:
    axes = sug_axis_tracks_from_project(
        _split_project(),
        nicokara_tags={
            "custom": [
                "@Emoji=【主唱】,lead.png,,NoDecor",
                "@Emoji=【和声】,chorus.png,,NoDecor",
            ]
        },
        base_dir=tmp_path,
    )

    for axis in axes:
        for line in axis.track.lines:
            for symbol in line.inline_guide_symbols.values():
                expected = "lead.png" if axis.name == "主轴" else "chorus.png"
                assert symbol.bitmap_before_path == str(tmp_path / expected)
            inserted = [
                ch.text
                for index, ch in enumerate(line.chars)
                if index in line.inline_guide_symbols
            ]
            assert all(
                f"【{'主唱' if axis.name == '主轴' else '和声'}】" == text
                for text in inserted
            )


def test_consecutive_blank_lines_do_not_create_empty_pages() -> None:
    """过滤后连续空行：分页语义与收敛成单个空行完全一致，不产生空段/空页。"""
    settings = SubtitleLoadingSettings()
    style = Style()

    axes = sug_axis_tracks_from_project(_split_project())
    plan_blanks = build_page_plan(axes[0].track, settings, style)

    collapsed = deepcopy(axes[0].track)
    deduped: list = []
    for line in collapsed.lines:
        if line.is_blank and deduped and deduped[-1].is_blank:
            continue
        deduped.append(line)
    collapsed.lines = deduped
    plan_collapsed = build_page_plan(collapsed, settings, style)

    def _signature(plan) -> tuple:
        return tuple(
            tuple(tuple(page.line_count for page in section.pages) for section in plan.sections)
        )

    assert _signature(plan_blanks) == _signature(plan_collapsed)
    for section in plan_blanks.sections:
        assert section.pages, "过滤产生的连续空行不应制造空段落"
        for page in section.pages:
            assert page.line_count > 0, "过滤产生的连续空行不应制造空页"


def test_split_axes_role_labels_cover_all_rendered_singers() -> None:
    axes = sug_axis_tracks_from_project(_split_project())

    roles_by_axis = {axis.name: axis.track.role_options for axis in axes}
    assert roles_by_axis["主轴"] == ["主唱"]
    assert roles_by_axis["副轴"] == ["和声"]

    union: list[str] = []
    for axis in axes:
        for name in axis.track.role_options:
            if name not in union:
                union.append(name)
    # 未入组歌手（C）不进入任何轴；其余角色在轴并集里都能解析到
    assert union == ["主唱", "和声"]

    # 混合行的保留字符仍带自己的角色标签，逐字配色不受拆轴影响
    chorus_axis = axes[1].track
    mixed = next(line for line in chorus_axis.lines if line.chars and line.chars[0].text == "B")
    assert [ch.role_label for ch in mixed.chars] == ["和声"]


def test_no_axis_groups_yields_single_unfiltered_axis() -> None:
    project = _split_project()
    project.axis_groups = []

    axes = sug_axis_tracks_from_project(project)
    assert len(axes) == 1
    assert not axes[0].is_split
    assert axes[0].singer_ids == frozenset()
    assert axes[0].track == timing_track_from_sug_project(project)


def test_workflow_focus_follows_saved_sug_sentence_across_groups(qapp, tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from krok_helper.gui_qt import KrokHelperQtApp, WORKFLOW_LYRICS_TIMING, WORKFLOW_SUBTITLE_RENDER
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    from strange_uta_game.backend.domain.project import LyricTrack

    path = tmp_path / "split.sug"
    project = _split_project()
    project.tracks.insert(0, LyricTrack(name="另一轴", sentences=[Sentence(singer_id="a")]))
    SugProjectParser.save(project, str(path))
    render = SubtitleRenderWindow(embedded=True)
    assert render.load_or_reload_sug(path) is not None
    timing = SimpleNamespace(
        _store=SimpleNamespace(project=project, save_path=str(path)),
        current_lyric_focus=Mock(return_value=(1, 2)),
        jump_to_lyric_line=Mock(),
    )
    host = SimpleNamespace(
        lyrics_timing_page=timing, subtitle_render_page=render,
        active_module=WORKFLOW_LYRICS_TIMING,
        module_pages={WORKFLOW_LYRICS_TIMING: timing, WORKFLOW_SUBTITLE_RENDER: render, "other": object()},
        page_stack=Mock(), workflow_stepper=Mock(), _sync_page_stack_margins=Mock(),
        _sync_workflow_shortcut_scope=Mock(), _notify_lyrics_timing_host_visibility=Mock(),
    )

    def switch(target):
        KrokHelperQtApp._show_module(host, target)

    switch(WORKFLOW_SUBTITLE_RENDER)
    sentence = project.tracks[1].sentences[2]
    assert render.current_sug_focus(path) == (project.id, project.tracks[1].id, sentence.id)
    assert render._lyrics_panel.current_lyric_row() == 1
    switch(WORKFLOW_SUBTITLE_RENDER)
    timing.current_lyric_focus.assert_called_once()
    project.tracks[1].sentences.insert(0, Sentence(singer_id="a"))
    switch(WORKFLOW_LYRICS_TIMING)
    timing.jump_to_lyric_line.assert_called_once_with(1, 3)

    timing.jump_to_lyric_line.reset_mock()
    timing.current_lyric_focus.return_value = (1, 1)
    for saved in (None, tmp_path / "copy" / path.name):
        timing._store.save_path = saved
        switch(WORKFLOW_SUBTITLE_RENDER)
        assert render.current_sug_focus(path)[2] == sentence.id
        switch(WORKFLOW_LYRICS_TIMING)
    timing._store.save_path = path
    switch("other")
    switch(WORKFLOW_SUBTITLE_RENDER)
    assert render.current_sug_focus(path)[2] == sentence.id
    project.id = "replacement"
    switch(WORKFLOW_LYRICS_TIMING)
    switch(WORKFLOW_SUBTITLE_RENDER)
    assert render.current_sug_focus(path)[2] == sentence.id
    timing.jump_to_lyric_line.assert_not_called()
    render.close()


def test_load_sug_axis_tracks_roundtrip_file(tmp_path: Path) -> None:
    sug_path = tmp_path / "split.sug"
    SugProjectParser.save(_split_project(), str(sug_path))

    axes = load_sug_axis_tracks(sug_path)
    assert [axis.name for axis in axes] == ["主轴", "副轴"]

    from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader

    filtered = SubtitleSourceLoader.load_sug(
        sug_path, software_compensation_ms=0, singer_filter=frozenset({"b"})
    )
    assert [
        "".join(ch.text for ch in line.chars) if not line.is_blank else ""
        for line in filtered.lines
    ] == ["", "酱B2", "B", "", "", "", "B"]


@pytest.mark.parametrize("grouped", [False, True])
def test_legacy_sug_sources_have_stable_ids_on_independent_reads(tmp_path, grouped):
    path = tmp_path / "old.sug"
    project = _split_project()
    if not grouped:
        project.axis_groups.clear()
    SugProjectParser.save(project, str(path))
    original = json.loads(path.read_text(encoding="utf-8-sig"))
    original.pop("track_id")
    for group in original.get("axis_groups", []):
        group.pop("id")
    path.write_text(json.dumps(original), encoding="utf-8")

    first = [axis.track.sug_source_id for axis in load_sug_axis_tracks(path)]
    second = [axis.track.sug_source_id for axis in load_sug_axis_tracks(path)]
    assert first == second
    assert len(set(first)) == (2 if grouped else 1)
    for project_id, track_id, group_id in first:
        assert project_id == project.id and track_id
        assert bool(group_id) == grouped


def test_removed_singers_do_not_widen_a_group_to_all_singers():
    project = _split_project()
    project.axis_groups[1].singer_ids = ["removed"]
    axis = sug_axis_tracks_from_project(project)[1]
    assert not axis.singer_ids
    assert all(line.is_blank for line in axis.track.lines)


@pytest.mark.parametrize("scope", ["project", "track", "group", "ambiguous_legacy"])
def test_same_name_and_singers_do_not_transfer_an_unmatched_edit(scope):
    project = _split_project()
    old = sug_axis_tracks_from_project(project)[1]
    current = deepcopy(old.track)
    current.lines[1].chars[0].role_label = "local"
    if scope == "project":
        project.id = "different"
    elif scope == "track":
        project.tracks[0].id = project.active_track_id = project.primary_track_id = "different"
    elif scope == "group":
        project.axis_groups[1].id = "different"
    else:
        current.sug_source_id = None
        project.axis_groups.append(AxisGroup(name="副轴", singer_ids=["b"]))
    axes = sug_axis_tracks_from_project(project)
    slot = AxisSlotState(track=current, baseline=old.track, name=old.name, singer_ids=old.singer_ids)
    plan = plan_split_axis_reload(
        primary=None, primary_axis=axes[0], axis_extra_slots=[(0, slot)], axes=axes,
    )
    assert plan.removed_extra_indices == (0,)
    assert plan.conflicts and not plan.extra_updates
    assert plan.extra_additions
    assert all(ch.role_label != "local" for addition in plan.extra_additions
               for line in addition.track.lines for ch in line.chars)


def test_split_axis_reload_merges_adds_and_removes() -> None:
    project = _split_project()
    old_axes = sug_axis_tracks_from_project(project)

    # 副轴带上一点本地编辑（角色覆盖）
    current_extra = deepcopy(old_axes[1].track)
    current_extra.lines[1].chars[0].role_label = "自定义角色"
    current_extra.sug_source_id = None  # 旧工程只能按名称或歌手集合匹配
    slot_track = deepcopy(old_axes[1].track)

    # 新解析：副轴改名（按歌手集合回退匹配）、新增「新轴」、源里微调了和声行时间
    new_project = _split_project()
    new_project.sentences[2].characters[0].timestamps = [2100]
    new_project.axis_groups = [
        AxisGroup(name="主轴", singer_ids=["a"], is_primary=True),
        AxisGroup(name="和声轴-改名", singer_ids=["b"]),
        AxisGroup(name="新轴", singer_ids=["c"]),
    ]
    new_axes = sug_axis_tracks_from_project(new_project)

    plan = plan_split_axis_reload(
        primary=AxisSlotState(
            track=deepcopy(old_axes[0].track),
            baseline=deepcopy(old_axes[0].track),
        ),
        primary_axis=new_axes[0],
        axis_extra_slots=[
            (
                0,
                AxisSlotState(
                    track=current_extra,
                    baseline=slot_track,
                    name="副轴",
                    singer_ids=frozenset({"b"}),
                ),
            )
        ],
        axes=new_axes,
    )

    assert plan.changed
    # 改名的副轴按歌手集合匹配上：新时间生效，本地角色覆盖迁移到了新解析
    assert len(plan.extra_updates) == 1
    merged_extra = plan.extra_updates[0].merge.track
    assert merged_extra.lines[1].chars[0].start_ms == 2100
    assert merged_extra.lines[1].chars[0].role_label == "自定义角色"
    # 新轴追加；没有消失的轴
    assert [addition.name for addition in plan.extra_additions] == ["新轴"]
    assert plan.removed_extra_indices == ()


def test_split_axis_reload_drops_removed_group() -> None:
    project = _split_project()
    old_axes = sug_axis_tracks_from_project(project)
    old_axes[1].track.sug_source_id = None  # 只有副组的旧式绑定
    new_project = _split_project()
    new_project.axis_groups = [AxisGroup(name="主轴", singer_ids=["a"], is_primary=True)]
    new_axes = sug_axis_tracks_from_project(new_project)

    plan = plan_split_axis_reload(
        primary=None,
        primary_axis=new_axes[0],
        axis_extra_slots=[
            (
                0,
                AxisSlotState(
                    track=deepcopy(old_axes[1].track),
                    baseline=deepcopy(old_axes[1].track),
                    name="副轴",
                    singer_ids=frozenset({"b"}),
                ),
            )
        ],
        axes=new_axes,
    )
    assert plan.removed_extra_indices == (0,)
    assert plan.extra_additions == ()
    assert plan.structure_changed


def test_sug_id_only_change_is_kept_for_the_next_visibility_edit():
    track = sug_axis_tracks_from_project(_split_project())[0].track
    candidate = deepcopy(track)
    line = next(line for line in candidate.lines if line.sug_line_id)
    line.sug_line_id = (*line.sug_line_id[:2], "replacement")
    plan = plan_single_axis_reload(
        primary=AxisSlotState(track=track, baseline=track),
        candidates={None: candidate}, extra_slots=[],
    )
    assert plan.changed and plan.structure_changed
    assert line.sug_line_id in [row.sug_line_id for row in plan.primary_merge.track.lines]


def test_axis_reload_noop_when_source_unchanged() -> None:
    project = _split_project()
    axes = sug_axis_tracks_from_project(project)

    plan = plan_split_axis_reload(
        primary=AxisSlotState(track=deepcopy(axes[0].track), baseline=deepcopy(axes[0].track)),
        primary_axis=axes[0],
        axis_extra_slots=[
            (
                0,
                AxisSlotState(
                    track=deepcopy(axes[1].track),
                    baseline=deepcopy(axes[1].track),
                    name="副轴",
                    singer_ids=frozenset({"b"}),
                ),
            )
        ],
        axes=axes,
    )
    assert not plan.changed


def test_combine_axis_reload_plans_merges_disjoint_slots() -> None:
    """整份副源的单轴计划并入分轴计划：槽位互不相交时字段各自合并。"""
    project = _split_project()
    axes = sug_axis_tracks_from_project(project)

    axes[1].track.sug_source_id = None  # 旧式分组与整份副源共用同一文件
    # 新解析微调了和声行时间，让分轴计划本身也有变化
    changed_project = _split_project()
    changed_project.sentences[2].characters[0].timestamps = [2100]
    changed_axes = sug_axis_tracks_from_project(changed_project)

    split_plan = plan_split_axis_reload(
        primary=None,
        primary_axis=changed_axes[0],
        axis_extra_slots=[
            (
                0,
                AxisSlotState(
                    track=deepcopy(axes[1].track),
                    baseline=deepcopy(axes[1].track),
                    name="副轴",
                    singer_ids=frozenset({"b"}),
                ),
            )
        ],
        axes=changed_axes,
    )
    changed_candidate = deepcopy(axes[0].track)
    changed_candidate.lines[0].chars[0].start_ms += 500
    plain_plan = plan_single_axis_reload(
        primary=None,
        candidates={None: changed_candidate},
        extra_slots=[
            (
                1,
                AxisSlotState(
                    track=deepcopy(axes[0].track),
                    baseline=deepcopy(axes[0].track),
                ),
            )
        ],
    )
    assert split_plan.changed and plain_plan.changed

    combined = combine_axis_reload_plans(split_plan, plain_plan)
    assert {update.index for update in combined.extra_updates} == {0, 1}
    assert combined.primary_merge is None
    assert not combined.extra_additions
    assert not combined.removed_extra_indices


def test_single_axis_reload_updates_primary_and_plain_extra() -> None:
    project = _split_project()
    project.axis_groups = []
    axes = sug_axis_tracks_from_project(project)
    assert len(axes) == 1 and not axes[0].is_split

    candidate = deepcopy(axes[0].track)
    candidate.lines[0].chars[0].start_ms += 500  # 源里改了一个字的时间
    current = deepcopy(axes[0].track)

    plan = plan_single_axis_reload(
        primary=AxisSlotState(track=current, baseline=deepcopy(axes[0].track)),
        candidates={None: candidate},
        extra_slots=[
            (
                0,
                AxisSlotState(
                    track=deepcopy(axes[0].track),
                    baseline=deepcopy(axes[0].track),
                ),
            )
        ],
    )
    assert plan.changed
    assert plan.timing_only
    assert plan.primary_merge is not None
    assert plan.primary_merge.track.lines[0].chars[0].start_ms == 1500
    assert len(plan.extra_updates) == 1


def test_project_resave_keeps_extensions_and_clears_overrides_by_source_id(tmp_path):
    path = tmp_path / "grouped.sug"
    a, b = sug_axis_tracks_from_project(_split_project())
    doc = SubtitleProjectDocument(extra_sources=[
        ExtraSubtitleSource(s.name, path, s.track, s.singer_ids) for s in (a, b)
    ])
    data = doc.to_project_data(screen={}, selected_scheme_key="", output={})
    for i, item in enumerate(data["extra_subtitle_sources"]):
        item["future_field"] = i
        item["display_timing"] = {"follow_main": False}
    doc.remember_project_data(data)
    doc.extra_sources.reverse()
    doc.extra_sources[1].sug_axis_singer_ids = None
    extras = doc.to_project_data(screen={}, selected_scheme_key="", output={})["extra_subtitle_sources"]
    assert [s["future_field"] for s in extras] == [1, 0]
    assert all("display_timing" not in s for s in extras)
    assert "sug_axis_singer_ids" not in extras[1]
    doc.extra_sources[0].track.sug_source_id = ("new", "track", None)
    result = doc.to_project_data(screen={}, selected_scheme_key="", output={})
    assert "future_field" not in result["extra_subtitle_sources"][0]


def test_project_document_persists_axis_filters() -> None:
    document = SubtitleProjectDocument(
        subtitle_axis_singer_ids=frozenset({"a"}),
        subtitle_axis_name="主轴",
        extra_sources=[
            ExtraSubtitleSource(
                name="副轴",
                path=Path("song.sug"),
                track=timing_track_from_sug_project(_split_project()),
                sug_axis_singer_ids=frozenset({"b"}),
            )
        ],
    )

    payload = document.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60},
        selected_scheme_key="",
        output={},
    )

    assert payload["subtitle_sug_axis_singer_ids"] == ["a"]
    assert payload["subtitle_sug_axis_name"] == "主轴"
    assert payload["extra_subtitle_sources"][0]["sug_axis_singer_ids"] == ["b"]

    plan = ProjectLoadPlan.from_data(payload)
    assert plan.subtitle_sug_axis_singer_ids == frozenset({"a"})
    assert plan.subtitle_sug_axis_name == "主轴"

    # 未分轴（或未命名）时不写 key，重开不会带回旧分组名。
    unsplit = SubtitleProjectDocument(
        subtitle_axis_singer_ids=None,
        subtitle_axis_name=None,
        preserved_project_data={
            "subtitle_sug_axis_singer_ids": ["a"],
            "subtitle_sug_axis_name": "主轴",
        },
    )
    unsplit_payload = unsplit.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60},
        selected_scheme_key="",
        output={},
    )
    assert "subtitle_sug_axis_singer_ids" not in unsplit_payload
    assert "subtitle_sug_axis_name" not in unsplit_payload


def test_project_load_plan_distinguishes_missing_and_empty_axis_filter() -> None:
    assert ProjectLoadPlan.from_data({}).subtitle_sug_axis_singer_ids is None
    assert (
        ProjectLoadPlan.from_data(
            {"subtitle_sug_axis_singer_ids": []}
        ).subtitle_sug_axis_singer_ids
        == frozenset()
    )
