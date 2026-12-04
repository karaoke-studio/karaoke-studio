"""Public layout diagnostics contracts consumed by the subtitle editor UI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
from krok_helper.subtitle_render.engine.layout.line.style import (
    line_end_ms,
    line_start_ms,
)
from krok_helper.subtitle_render.engine.layout.line_locator import line_locators
from krok_helper.subtitle_render.engine.layout.page.placement import (
    LineVisualBand,
    bands_require_separation,
    time_windows_overlap,
)
from krok_helper.subtitle_render.engine.timing.timeline import DisplayLine
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import (
    TimingLine,
    TimingTrack,
    line_visible_chars,
)


@dataclass(frozen=True)
class LayoutTimingDiagnostic:
    """One user-facing explanation emitted by the timing/layout solver."""

    kind: str
    line_indices: tuple[int, ...]
    title: str
    summary: str
    detail: str


@dataclass(frozen=True)
class TimingCollisionAdjustment:
    """One automatic display-boundary adjustment made to avoid a collision."""

    previous_index: int
    incoming_index: int
    boundary: str
    before_ms: int
    after_ms: int


@dataclass(frozen=True)
class LayoutMarginWarning:
    """One line whose main-text box violates the configured viewport margin."""

    line_index: int
    text: str
    level: str
    left: int
    right: int
    location: str = ""
    """``S2 P3 T1（第 17 行）``; empty for callers that build the warning by
    hand (tests / previews) — consumers fall back to ``第 N 行`` then."""

    def label(self) -> str:
        """User-facing line reference, always carrying the source line."""
        return self.location or SourceMessage("第 {number} 行", number=self.line_index + 1)


@dataclass(frozen=True)
class LayoutMarginBox:
    """Measured horizontal bounds and authored margins for one display line."""

    left: int
    right: int
    margin_left: int
    margin_right: int


@dataclass(frozen=True)
class LayoutMarginPorts:
    """Renderer measurements required by the layout-owned margin policy."""

    resolve_display_lines: Callable[[TimingTrack, Style, int], list[DisplayLine]]
    measure_line: Callable[[TimingTrack, Style, DisplayLine, int], LayoutMarginBox]


def resolve_layout_margin_warnings(
    track: TimingTrack,
    style: Style,
    img_w: int,
    *,
    ports: LayoutMarginPorts,
) -> list[LayoutMarginWarning]:
    """Classify measured line boxes as viewport overflow or margin intrusion."""

    if style.vertical or not track.lines:
        return []
    if style.dual_line_layout:
        display_lines = ports.resolve_display_lines(track, style, img_w)
    else:
        display_lines = [
            DisplayLine(line=line, lane=0, display_start_ms=0, display_end_ms=0)
            for line in track.lines
            if not line.is_blank and line.chars
        ]
    line_indices = {id(line): index for index, line in enumerate(track.lines)}
    locators = line_locators(track, style)
    warnings: list[LayoutMarginWarning] = []
    for display_line in display_lines:
        line = display_line.line
        if not line.chars:
            continue
        box = ports.measure_line(track, style, display_line, img_w)
        if box.left < 0 or box.right > img_w:
            level = "overflow"
        elif box.left < box.margin_left or box.right > img_w - box.margin_right:
            level = "margin"
        else:
            continue
        line_index = line_indices.get(id(line), -1)
        locator = locators.get(line_index)
        warnings.append(
            LayoutMarginWarning(
                line_index=line_index,
                text="".join(ch.text for ch in line_visible_chars(line)),
                level=level,
                left=box.left,
                right=box.right,
                location=locator.label() if locator is not None else "",
            )
        )
    return warnings


def format_diagnostic_ms(value: int) -> str:
    total = max(int(value), 0)
    return f"{total // 60_000:02d}:{(total % 60_000) // 1_000:02d}.{total % 1_000:03d}"


def diagnostic_line_text(line: TimingLine) -> str:
    return " ".join("".join(char.text for char in line.chars).split()) or SourceMessage("（空歌词）")


def _line_refs(track: TimingTrack, style: Style) -> Callable[[int], str]:
    """Locator label (``S2 P3 T1（第 17 行）``) for one ``track.lines`` index.

    Blank / untimed lines carry no S/P/T position and fall back to the bare
    source line number.  The page resolution runs once per builder call.
    """

    locators = line_locators(track, style)

    def ref(track_index: int) -> str:
        locator = locators.get(int(track_index))
        if locator is None:
            return SourceMessage("第 {number} 行", number=int(track_index) + 1)
        return locator.label()

    return ref


def build_timing_window_diagnostics(
    track: TimingTrack,
    style: Style,
    *,
    ideal: list[DisplayLine],
    synchronized: list[DisplayLine],
    animation_candidate: list[DisplayLine],
    final: list[DisplayLine],
    adjustments: list[TimingCollisionAdjustment],
    entry_animation_ms_of: Callable[[Style, TimingLine], int],
    auto_exit_reserve_ms_of: Callable[[Style, TimingLine], int],
) -> list[LayoutTimingDiagnostic]:
    """Explain automatic entry/exit compression from resolved timing snapshots.

    Every line reference carries the full locator (``S2 P3 T1（第 17 行）``),
    resolved from the same page plan / implicit page assignment the renderer
    uses, so diagnostics point at the exact sentence, page and row.
    """

    ref = _line_refs(track, style)
    track_index_of = {id(line): index for index, line in enumerate(track.lines)}
    final_by_track = {
        track_index_of[id(item.line)]: item
        for item in final
        if id(item.line) in track_index_of
    }
    ideal_by_track = {
        track_index_of[id(item.line)]: item
        for item in ideal
        if id(item.line) in track_index_of
    }
    sync_by_track = {
        track_index_of[id(item.line)]: item
        for item in synchronized
        if id(item.line) in track_index_of
    }
    animation_by_track = {
        track_index_of[id(item.line)]: item
        for item in animation_candidate
        if id(item.line) in track_index_of
    }
    render_to_track = {
        render_index: track_index_of[id(item.line)]
        for render_index, item in enumerate(synchronized)
        if id(item.line) in track_index_of
    }
    actions_by_track: dict[int, list[str]] = {}
    for action in adjustments:
        previous = render_to_track.get(action.previous_index)
        incoming = render_to_track.get(action.incoming_index)
        if previous is None or incoming is None:
            continue
        previous_text = diagnostic_line_text(track.lines[previous])
        incoming_text = diagnostic_line_text(track.lines[incoming])
        if action.boundary == "exit":
            affected = previous
            final_item = final_by_track.get(affected)
            if (
                final_item is None
                or int(final_item.display_end_ms) >= int(action.before_ms)
            ):
                continue
            final_boundary = int(final_item.display_end_ms)
            message = (
                SourceMessage(
                    "与{incoming}「{incoming_text}」发生行盒时间碰撞，按优先级先压缩本行退场：{before} → {after}。",
                    incoming=ref(incoming),
                    incoming_text=incoming_text,
                    before=format_diagnostic_ms(action.before_ms),
                    after=format_diagnostic_ms(final_boundary),
                )
            )
        else:
            affected = incoming
            final_item = final_by_track.get(affected)
            if (
                final_item is None
                or int(final_item.display_start_ms) <= int(action.before_ms)
            ):
                continue
            final_boundary = int(final_item.display_start_ms)
            message = (
                SourceMessage(
                    "{previous}「{previous_text}」的退场已无法继续压缩，因此推迟本行入场：{before} → {after}。",
                    previous=ref(previous),
                    previous_text=previous_text,
                    before=format_diagnostic_ms(action.before_ms),
                    after=format_diagnostic_ms(final_boundary),
                )
            )
        actions_by_track.setdefault(affected, []).append(message)

    diagnostics: list[LayoutTimingDiagnostic] = []
    for track_index, item in final_by_track.items():
        ideal_item = ideal_by_track.get(track_index)
        sync_item = sync_by_track.get(track_index)
        animation_item = animation_by_track.get(track_index)
        if ideal_item is None or sync_item is None or animation_item is None:
            continue
        compressed_entry = int(item.display_start_ms) > int(
            animation_item.display_start_ms
        )
        compressed_exit = int(item.display_end_ms) < int(
            animation_item.display_end_ms
        )
        if not (compressed_entry or compressed_exit or track_index in actions_by_track):
            continue
        line = item.line
        text = diagnostic_line_text(line)
        changes = []
        if compressed_entry:
            changes.append(SourceMessage("入场被推迟"))
        if compressed_exit:
            changes.append(SourceMessage("退场被提前"))
        detail_lines = [
            SourceMessage("{line}「{text}」", line=ref(track_index), text=text),
            SourceMessage(
                "演唱区间：{start} – {end}",
                start=format_diagnostic_ms(line_start_ms(line)),
                end=format_diagnostic_ms(line_end_ms(line)),
            ),
            SourceMessage(
                "N3 初始排期窗口（已受换页约束）：{start} – {end}",
                start=format_diagnostic_ms(ideal_item.display_start_ms),
                end=format_diagnostic_ms(ideal_item.display_end_ms),
            ),
            SourceMessage(
                "同步最长候选：{start} – {end}",
                start=format_diagnostic_ms(sync_item.display_start_ms),
                end=format_diagnostic_ms(sync_item.display_end_ms),
            ),
            SourceMessage(
                "保留完整动画后：{start} – {end}",
                start=format_diagnostic_ms(animation_item.display_start_ms),
                end=format_diagnostic_ms(animation_item.display_end_ms),
            ),
            SourceMessage(
                "最终消费窗口：{start} – {end}",
                start=format_diagnostic_ms(item.display_start_ms),
                end=format_diagnostic_ms(item.display_end_ms),
            ),
            SourceMessage(
                "动画保护：入场 {entry} ms；退场至少 {exit} ms",
                entry=entry_animation_ms_of(style, line),
                exit=auto_exit_reserve_ms_of(style, line),
            ),
            SourceMessage(
                "自动窗口参数：提前 {lead} ms；尾留 {tail} ms（上限，换页时可压缩稳定停留段）",
                lead=max(int(style.line_lead_in_ms), 0),
                tail=max(int(style.line_tail_ms), 0),
            ),
            SourceMessage(
                "手动覆盖：入场 {entry}；退场 {exit}",
                entry=line.display_start_override_ms if line.display_start_override_ms is not None else SourceMessage("无"),
                exit=line.display_end_override_ms if line.display_end_override_ms is not None else SourceMessage("无"),
            ),
        ]
        detail_lines.extend(actions_by_track.get(track_index, ()))
        diagnostics.append(
            LayoutTimingDiagnostic(
                kind="timing",
                line_indices=(track_index,),
                title=SourceMessage("时间窗口自动压缩"),
                summary=SourceMessage(
                    "{line}「{text}」：{changes}",
                    line=ref(track_index),
                    text=text,
                    changes=SourceMessage.join_parts("{left}、{right}", changes) or SourceMessage("窗口已调整"),
                ),
                detail=SourceMessage.join_parts("{left}\n{right}", detail_lines),
            )
        )
    return diagnostics


def build_force_bottom_diagnostics(
    track: TimingTrack,
    style: Style,
    *,
    collision_window_label: str,
    before: list[DisplayLine],
    after: list[DisplayLine],
    measured: list[tuple[int, tuple[int, int], LineVisualBand, float]],
    collision_pairs: tuple[tuple[int, int], ...],
) -> list[LayoutTimingDiagnostic]:
    """Explain one-line bottom-page lane changes from measured collision data."""

    ref = _line_refs(track, style)
    track_index_of = {id(line): index for index, line in enumerate(track.lines)}
    before_render_to_track = {
        render_index: track_index_of[id(item.line)]
        for render_index, item in enumerate(before)
        if id(item.line) in track_index_of
    }
    before_by_track = {
        track_index_of[id(item.line)]: item
        for item in before
        if id(item.line) in track_index_of
    }
    after_by_track = {
        track_index_of[id(item.line)]: item
        for item in after
        if id(item.line) in track_index_of
    }
    bands = {
        render_index: band
        for render_index, _page, band, _gap in measured
    }
    diagnostics: list[LayoutTimingDiagnostic] = []
    reported: set[int] = set()
    for previous_render, incoming_render in collision_pairs:
        previous_track = before_render_to_track.get(previous_render)
        incoming_track = before_render_to_track.get(incoming_render)
        if previous_track is None or incoming_track is None:
            continue
        before_item = before_by_track.get(incoming_track)
        after_item = after_by_track.get(incoming_track)
        if (
            before_item is None
            or after_item is None
            or int(before_item.lane) == int(after_item.lane)
            or incoming_track in reported
        ):
            continue
        reported.add(incoming_track)
        previous_text = diagnostic_line_text(track.lines[previous_track])
        incoming_text = diagnostic_line_text(track.lines[incoming_track])
        previous_band = bands.get(previous_render)
        incoming_band = bands.get(incoming_render)
        detail_lines = [
            SourceMessage(
                "触发行：{previous}「{previous_text}」与{incoming}「{incoming_text}」",
                previous=ref(previous_track),
                previous_text=previous_text,
                incoming=ref(incoming_track),
                incoming_text=incoming_text,
            ),
            SourceMessage("避让路径：ForceBottom 单行底部页行位切换"),
            SourceMessage(
                "消费行位：第 {before} 行位 → 第 {after} 行位（画面上移）",
                before=int(before_item.lane) + 1,
                after=int(after_item.lane) + 1,
            ),
        ]
        if previous_band is not None and incoming_band is not None:
            overlap_start = max(
                int(previous_band.display_start_ms),
                int(incoming_band.display_start_ms),
            )
            overlap_end = min(
                int(previous_band.display_end_ms),
                int(incoming_band.display_end_ms),
            )
            detail_lines.extend(
                (
                    SourceMessage(
                        "触发前{window}时间交集：{start} – {end}",
                        window=collision_window_label,
                        start=format_diagnostic_ms(overlap_start),
                        end=format_diagnostic_ms(overlap_end),
                    ),
                    SourceMessage(
                        "前行纵向盒：{start:.1f} – {end:.1f}",
                        start=previous_band.axis_min,
                        end=previous_band.axis_max,
                    ),
                    SourceMessage(
                        "后行原始纵向盒：{start:.1f} – {end:.1f}",
                        start=incoming_band.axis_min,
                        end=incoming_band.axis_max,
                    ),
                )
            )
        diagnostics.append(
            LayoutTimingDiagnostic(
                kind="force_bottom_shift",
                line_indices=(previous_track, incoming_track),
                title=SourceMessage("单行页发生避让抬升"),
                summary=(
                    SourceMessage(
                        "{previous}「{previous_text}」 ↔ {incoming}「{incoming_text}」",
                        previous=ref(previous_track),
                        previous_text=previous_text,
                        incoming=ref(incoming_track),
                        incoming_text=incoming_text,
                    )
                ),
                detail=SourceMessage.join_parts("{left}\n{right}", detail_lines),
            )
        )
    return diagnostics


def build_page_shift_diagnostics(
    track: TimingTrack,
    style: Style,
    *,
    collision_window_label: str,
    synchronized: list[DisplayLine],
    measured: list[tuple[int, tuple[int, int], LineVisualBand, float]],
    page_offsets: dict[tuple[int, int], float],
) -> list[LayoutTimingDiagnostic]:
    """Explain rigid page displacement from resolved offsets and line bands."""

    ref = _line_refs(track, style)
    track_index_of = {id(line): index for index, line in enumerate(track.lines)}
    render_to_track = {
        render_index: track_index_of[id(item.line)]
        for render_index, item in enumerate(synchronized)
        if id(item.line) in track_index_of
    }
    diagnostics: list[LayoutTimingDiagnostic] = []
    occupied: list[tuple[int, tuple[int, int], LineVisualBand]] = []
    for incoming_index, incoming_page, incoming_band, _gap in measured:
        incoming_track = render_to_track.get(incoming_index)
        if incoming_track is None:
            continue
        offset = float(page_offsets.get(incoming_page, 0.0))
        for previous_track, previous_page, previous_band in occupied:
            if previous_page == incoming_page:
                continue
            if not time_windows_overlap(incoming_band, previous_band):
                continue
            if not bands_require_separation(incoming_band, previous_band, 0.0):
                continue
            if offset == 0.0:
                continue
            incoming_text = diagnostic_line_text(track.lines[incoming_track])
            previous_text = diagnostic_line_text(track.lines[previous_track])
            overlap_start = max(
                int(incoming_band.display_start_ms),
                int(previous_band.display_start_ms),
            )
            overlap_end = min(
                int(incoming_band.display_end_ms),
                int(previous_band.display_end_ms),
            )
            axis_name = SourceMessage("横向") if style.vertical else SourceMessage("纵向")
            diagnostics.append(
                LayoutTimingDiagnostic(
                    kind="page_shift",
                    line_indices=(previous_track, incoming_track),
                    title=SourceMessage("页面发生横向避让") if style.vertical else SourceMessage("页面发生避让抬升"),
                    summary=(
                        SourceMessage(
                            "{previous}「{previous_text}」 ↔ {incoming}「{incoming_text}」",
                            previous=ref(previous_track),
                            previous_text=previous_text,
                            incoming=ref(incoming_track),
                            incoming_text=incoming_text,
                        )
                    ),
                    detail=(
                        SourceMessage(
                            "触发行：{previous}「{previous_text}」与{incoming}「{incoming_text}」\n{window}时间交集：{start} – {end}\n前行{axis}盒：{previous_min:.1f} – {previous_max:.1f}\n后行{axis}盒：{incoming_min:.1f} – {incoming_max:.1f}\n最终整页偏移：{offset:+.1f} px",
                            previous=ref(previous_track),
                            previous_text=previous_text,
                            incoming=ref(incoming_track),
                            incoming_text=incoming_text,
                            window=collision_window_label,
                            start=format_diagnostic_ms(overlap_start),
                            end=format_diagnostic_ms(overlap_end),
                            axis=axis_name,
                            previous_min=previous_band.axis_min,
                            previous_max=previous_band.axis_max,
                            incoming_min=incoming_band.axis_min,
                            incoming_max=incoming_band.axis_max,
                            offset=offset,
                        )
                    ),
                )
            )
        occupied.append(
            (
                incoming_track,
                incoming_page,
                incoming_band.shifted(float(page_offsets.get(incoming_page, 0.0))),
            )
        )
    return diagnostics


__all__ = [
    "TimingCollisionAdjustment",
    "build_force_bottom_diagnostics",
    "build_page_shift_diagnostics",
    "build_timing_window_diagnostics",
    "diagnostic_line_text",
    "format_diagnostic_ms",
    "LayoutMarginBox",
    "LayoutMarginPorts",
    "LayoutMarginWarning",
    "LayoutTimingDiagnostic",
    "layout_pass",
    "resolve_layout_margin_warnings",
]
