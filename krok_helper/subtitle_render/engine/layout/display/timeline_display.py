"""Display windows, row badges and wipe takeovers for the editor timeline.

The projection runs the shared render schedule through an injected
``display_lines`` resolver, so the active renderer's measurements decide the
rows; nothing here measures text or imports a renderer.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from krok_helper.subtitle_render.domain.models import (
    Style,
    layout_capacity,
    layout_display_name,
    layout_id_for_index,
    style_for_track,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.engine.layout.display.schedule import (
    DisplayLinesResolver,
    display_windows_from_items,
    single_line_display_windows,
    uses_page_schedule,
)
from krok_helper.subtitle_render.engine.layout.line.style import (
    has_line_transition,
    line_end_ms,
    line_start_ms,
    style_for_line,
)
from krok_helper.subtitle_render.engine.layout.page.plan import resolve_page_plan
from krok_helper.subtitle_render.engine.timing.timeline import DisplayLine


@dataclass(frozen=True)
class TimelineRow:
    """Final display row, not the lyric's source index or source track."""

    row: int  # zero-based, as in DisplayLine.lane
    count: int
    layout_id: str
    layout_name: str

    @property
    def label(self) -> str:
        return f"{self.row + 1}/{self.count}"


@dataclass(frozen=True)
class TimelineWipeWarning:
    """Render takeover for display only; the adapter emits source coordinates."""

    start_ms: int
    end_ms: int
    exit_start_ms: int
    hide_ms: int


@dataclass(frozen=True)
class TimelineDisplay:
    windows: dict[int, tuple[int, int]]
    rows: dict[int, TimelineRow]
    wipe_warnings: dict[int, TimelineWipeWarning] = field(default_factory=dict)
    # Utopia cell windows measured by the active renderer, keyed by line index:
    # ``(timing key, windows)``. ``None`` means not measured here, so the
    # timeline resolves them itself (see ``resolve_utopia_visual_intervals``).
    utopia_windows: dict[int, tuple] | None = None


def timeline_display_for_style(
    track: TimingTrack,
    style: Style,
    *,
    display_lines: DisplayLinesResolver,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> TimelineDisplay:
    """Resolve windows and row badges from the same render schedule once.

    Keep untruncated authored windows for editing; use the final lane (including
    ForceBottom) for colors. No pagination or row assignment happens in the UI.
    """
    style = style_for_track(style, track)
    if not uses_page_schedule(track, style):
        windows = single_line_display_windows(track, style)
        return TimelineDisplay(
            windows,
            {index: TimelineRow(0, 1, "default", "单行布局") for index in windows},
        )
    items = display_lines(track, style, logical_w=logical_w, logical_h=logical_h)
    index_of = {id(line): index for index, line in enumerate(track.lines)}
    authored_layouts = (
        {
            line.track_line_index: line.layout_id
            for line in resolve_page_plan(track, style).lines
        }
        if track.page_plan is not None else {}
    )
    # Page-head layout governs the page, including legacy mixed-layout inputs.
    heads: dict[tuple[int, int], DisplayLine] = {}
    rows: dict[int, TimelineRow] = {}
    warnings: dict[int, TimelineWipeWarning] = {}
    for item in items:
        index = index_of.get(id(item.line))
        if index is None:
            continue
        head = heads.setdefault((item.section_index, item.page_index), item)
        layout_id = authored_layouts.get(
            index, layout_id_for_index(style, head.line.layout_index)
        )
        rows[index] = TimelineRow(
            item.lane, max(layout_capacity(style, layout_id), item.lane + 1),
            layout_id, layout_display_name(style, layout_id),
        )
        if item.takeover_end_ms is not None:
            hide = min(int(item.display_end_ms), int(item.takeover_end_ms))
            effective = style_for_line(style, item.line)
            exit_ms = (
                max(int(item.takeover_exit_ms or 0), 0)
                if has_line_transition(effective, item.line, "exit") else 0
            )
            exit_start = hide - exit_ms
            start = max(line_start_ms(item.line), exit_start)
            end = line_end_ms(item.line)
            if start < end:
                warnings[index] = TimelineWipeWarning(start, end, exit_start, hide)
    return TimelineDisplay(display_windows_from_items(track, items), rows, warnings)


__all__ = ["TimelineDisplay", "TimelineRow", "TimelineWipeWarning", "timeline_display_for_style"]
