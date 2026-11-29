"""Explicit time-sequence grouping must not change ordinary source parsing."""

from copy import deepcopy

import pytest

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import SubtitleLoadingSettings
from krok_helper.subtitle_render.frontend.project.line_group_import import prepare_line_group_import
from krok_helper.subtitle_render.sources.line_groups import (
    SourceLineGroupChanged,
    detect_source_line_groups,
    select_source_line_group,
    source_line_group_from_dict,
    source_line_group_to_dict,
)
from krok_helper.subtitle_render.sources.reload import plan_reloaded_tracks
from krok_helper.subtitle_render.sources.subtitles import parse_nicokara_lrc


def _source():
    return parse_nicokara_lrc(
        "[00:01:00]歌[00:02:00]\n[00:03:00]詞[00:04:00]\n"
        "[00:01:50]声[00:02:50]\n[00:03:50]音[00:04:50]\n"
        "@Ruby1=歌,うた\n@Ruby2=声,こえ\n@Offset=-200\n"
    )


@pytest.mark.parametrize("body", [
    "[00:01:00]あ[00:02:00]\n[00:03:00]い[00:04:00]\n",
    "[00:01:00]あ[00:05:00]\n[00:02:00]い[00:06:00]\n",
    "[00:01:00]あ[00:05:00]\n[00:01:00]い[00:06:00]\n",
    "[00:01:00]あ[00:02:00]\n\n[00:03:00]い[00:04:00]\n",
    "[00:01:00]あ[00:00:50]\n[00:02:00]い[00:03:00]\n",
])
def test_normal_line_order_is_unchanged_including_overlaps_and_equal_starts(body):
    track = parse_nicokara_lrc(body)
    before = deepcopy(track)
    assert detect_source_line_groups(track) == ()
    assert select_source_line_group(track, None) is track
    assert track == before


def test_split_preserves_text_clocks_metadata_and_ruby_targets():
    source = _source()
    before = deepcopy(source)
    groups = detect_source_line_groups(source)
    assert [(g.start, g.end) for g in groups] == [(0, 2), (2, 4)]
    tracks = [select_source_line_group(source, group) for group in groups]
    assert [[line.track_line_index for line in track.lines] for track in tracks] == [[0, 1], [0, 1]]
    assert [[c.start_ms for line in track.lines for c in line.chars] for track in tracks] == [
        [1000, 3000], [1500, 3500],
    ]
    assert [[line.end_ms for line in track.lines] for track in tracks] == [[2000, 4000], [2500, 4500]]
    assert [(track.rubies[0].kanji, track.rubies[0].target_line_index) for track in tracks] == [
        ("歌", 0), ("声", 0),
    ]
    assert all(track.meta == source.meta for track in tracks)
    assert source == before
    for group, track in zip(groups, tracks):
        assert source_line_group_from_dict(source_line_group_to_dict(group)) == group
        assert select_source_line_group(track, group) is track


def test_grouped_reload_preserves_each_tracks_local_edits_and_saved_ranges():
    baseline = _source()
    groups = detect_source_line_groups(baseline)
    first, second = [select_source_line_group(baseline, group) for group in groups]
    first.lines[0].chars[0].role_label = "主唱"
    second.lines[0].layout_index = 2
    second.lines[1].display_end_override_ms = 6000
    second.display_timing.follow_main = False
    second.display_timing.overrides = {"line_lead_in_ms": 500}
    candidate = deepcopy(baseline)
    # Timing edits must never repartition the project, even if a group now
    # contains another backwards start or the original boundary disappears.
    candidate.lines[0].chars[0].start_ms = 2000
    candidate.lines[2].chars[0].start_ms = 3300
    candidate.lines[3].chars[0].start_ms = 3200
    plan = plan_reloaded_tracks(baseline, candidate, primary_track=first, extra_tracks=[(0, second)])
    main = plan.primary_merge.track
    extra = plan.extra_merges[0][1].track
    assert [c.start_ms for line in main.lines for c in line.chars] == [2000, 3000]
    assert [c.start_ms for line in extra.lines for c in line.chars] == [3300, 3200]
    assert main.lines[0].chars[0].role_label == "主唱"
    assert extra.lines[0].layout_index == 2
    assert extra.lines[1].display_end_override_ms == 6000
    assert extra.display_timing == second.display_timing
    assert [track.source_line_group for track in (main, extra)] == list(groups)
    assert plan.conflicts == ()
    assert plan.timing_only


def test_changed_source_structure_rejects_group_matching_without_mutating_tracks():
    source = _source()
    group = detect_source_line_groups(source)[1]
    current = select_source_line_group(source, group)
    candidate = deepcopy(source)
    candidate.lines.insert(0, deepcopy(source.lines[0]))
    before = deepcopy(current)
    with pytest.raises(SourceLineGroupChanged, match="重新导入"):
        plan_reloaded_tracks(source, candidate, primary_track=current)
    assert current == before


@pytest.mark.parametrize("value", [{}, {"start": 0, "end": 1, "structure_digest": "bad"}])
def test_invalid_persisted_selection_is_not_silently_loaded_as_a_whole_file(value):
    with pytest.raises(ValueError, match="分轨信息无效"):
        source_line_group_from_dict(value)


def test_prepared_groups_have_independent_pages_and_opposite_layouts():
    source = _source()
    style = Style()
    before = deepcopy(style)
    result = prepare_line_group_import(source, detect_source_line_groups(source), style, SubtitleLoadingSettings())
    assert style == before
    assert result.layouts[0].line_y_position == "top"
    assert result.layouts[0].line_alignments == ["center"]
    assert result.tracks[0].page_plan.sections[0].pages[0].line_count == 2
    extra = result.tracks[1]
    assert extra.loading_settings_mode == "custom"
    assert extra.loading_settings.rows_per_page == 1
    assert all(page.layout_id == result.layouts[0].layout_id for section in extra.page_plan.sections for page in section.pages)


def test_replacing_a_saved_extra_group_with_a_whole_file_clears_the_selection():
    from krok_helper.subtitle_render.serialization.compat import merge_extensible_value

    group = source_line_group_to_dict(detect_source_line_groups(_source())[1])
    result = merge_extensible_value(
        [{"path": "song.kra", "source_line_group": group}],
        [{"path": "song.kra"}],
        path=("extra_subtitle_sources",),
    )
    assert result == [{"path": "song.kra"}]


def test_secondary_position_uses_the_main_pages_selected_layout():
    from krok_helper.subtitle_render.domain.models import LyricsLayout

    source = _source()
    style = Style(
        line_y_position="bottom",
        layouts=[LyricsLayout(layout_id="main-top", line_y_position="top")],
        default_layout_by_row_count={2: "main-top"},
    )
    result = prepare_line_group_import(source, detect_source_line_groups(source), style, SubtitleLoadingSettings())
    assert result.layouts[0].line_y_position == "bottom"
