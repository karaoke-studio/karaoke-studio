"""Prepare explicitly selected lyric groups with independent page layouts."""

from __future__ import annotations

from dataclasses import dataclass, replace

from krok_helper.subtitle_render.domain.models import LyricsLayout, Style
from krok_helper.subtitle_render.domain.timing import (
    SourceLineGroup, SubtitleLoadingSettings, TimingTrack,
)
from krok_helper.subtitle_render.engine.layout.page.plan import (
    build_page_plan, project_page_plan_to_legacy_fields,
)
from krok_helper.subtitle_render.engine.layout.line.style import layout_style_for_line
from krok_helper.subtitle_render.engine.style.style_semantics import (
    materialize_independent_layout,
)
from krok_helper.subtitle_render.settings.layout_presets import make_layout_id
from krok_helper.subtitle_render.sources.line_groups import select_source_line_group


@dataclass(frozen=True)
class LineGroupImport:
    tracks: tuple[TimingTrack, ...]
    layouts: tuple[LyricsLayout, ...]


def prepare_line_group_import(
    source: TimingTrack,
    groups: tuple[SourceLineGroup, ...],
    style: Style,
    settings: SubtitleLoadingSettings,
) -> LineGroupImport:
    """Preserve the first group's layout; give later groups separate rows.

    The usual two-group case places the second group at the opposite vertical
    edge. Additional groups get individually editable rows towards the center.
    """
    tracks = tuple(select_source_line_group(source, group) for group in groups)
    primary = tracks[0]
    primary.page_plan = build_page_plan(primary, settings, style)
    project_page_plan_to_legacy_fields(primary, style)
    first_line = next(line for line in primary.lines if line.chars)
    primary_style = layout_style_for_line(style, first_line)
    layouts = []
    used_ids = {layout.layout_id for layout in style.layouts}
    opposite = "bottom" if primary_style.line_y_position == "top" else "top"
    for index in range(1, len(tracks)):
        layout_id = make_layout_id("", used_ids)
        used_ids.add(layout_id)
        layouts.append(materialize_independent_layout(style, replace(
            primary_style.default_layout,
            name=f"时间分组 {index + 1}（独立行）",
            layout_id=layout_id,
            line_y_position=opposite,
            line_y_margin_px=(
                primary_style.line_y_margin_px
                + (index - 1) * max(style.layout_reference_height // len(tracks), 1)
            ),
            line_alignments=["center"],
            line_offsets_x=[],
            line_offsets_y=[],
        )))
    grouped_style = replace(style, layouts=[*style.layouts, *layouts])
    for index, track in enumerate(tracks):
        track_settings = settings if index == 0 else replace(settings, rows_per_page=1)
        track.loading_settings_mode = "global" if index == 0 else "custom"
        track.loading_settings = None if index == 0 else track_settings
        track.loading_settings_snapshot = track_settings
        track.page_plan = build_page_plan(track, track_settings, grouped_style)
        if index:
            for section in track.page_plan.sections:
                for page in section.pages:
                    page.layout_id = layouts[index - 1].layout_id
        project_page_plan_to_legacy_fields(track, grouped_style)
    return LineGroupImport(tracks=tracks, layouts=tuple(layouts))
