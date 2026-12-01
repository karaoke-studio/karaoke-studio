"""Opt-in grouping after parsing; never reorder or modify a source track."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.domain.timing import SourceLineGroup, TimingTrack


class SourceLineGroupChanged(ValueError):
    """A saved selection can no longer be matched safely to the source."""


def _structure_digest(track: TimingTrack) -> str:
    rows = [(line.is_blank, "".join(char.text for char in line.chars)) for line in track.lines]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def detect_source_line_groups(track: TimingTrack) -> tuple[SourceLineGroup, ...]:
    """Suggest groups only when successive nonempty line starts decrease.

    Equal starts and overlaps with the preceding line's end are ordinary input.
    Detection has no side effects; a caller must obtain the user's choice.
    """
    boundaries = [0]
    previous = None
    for index, line in enumerate(track.lines):
        if not line.chars or line.is_blank:
            continue
        start = line.chars[0].start_ms
        if previous is not None and start < previous:
            boundaries.append(index)
        previous = start
    if len(boundaries) == 1:
        return ()
    boundaries.append(len(track.lines))
    digest = _structure_digest(track)
    return tuple(
        SourceLineGroup(start, end, digest)
        for start, end in zip(boundaries, boundaries[1:])
    )


def select_source_line_group(
    track: TimingTrack, group: SourceLineGroup | None
) -> TimingTrack:
    """Select saved source rows and remap ruby/line indices without retiming.

    Saved ranges remain authoritative when timestamps change. Text/row changes
    require reimport rather than silently guessing a new partition.
    """
    if group is None or track.source_line_group == group:
        return track
    if (
        track.source_line_group is not None
        or not 0 <= group.start < group.end <= len(track.lines)
        or _structure_digest(track) != group.structure_digest
    ):
        raise SourceLineGroupChanged(
            SourceMessage("歌词内容或行结构已变化，无法可靠匹配原有分轨。"
            "请重新导入原文件并确认分组；当前内容已保留。")
        )
    selected = deepcopy(track)
    selected.lines = selected.lines[group.start:group.end]
    for index, line in enumerate(selected.lines):
        line.track_line_index = index
    selected.rubies = [
        ruby for ruby in selected.rubies
        if ruby.target_line_index is None
        or group.start <= ruby.target_line_index < group.end
    ]
    for ruby in selected.rubies:
        if ruby.target_line_index is not None:
            ruby.target_line_index -= group.start
    selected.page_plan = None
    selected.source_line_group = group
    return selected


def source_line_group_to_dict(group: SourceLineGroup) -> dict:
    return {"start": group.start, "end": group.end, "structure_digest": group.structure_digest}


def source_line_group_from_dict(value: object) -> SourceLineGroup | None:
    if value is None:
        return None
    if isinstance(value, dict):
        start, end, digest = value.get("start"), value.get("end"), value.get("structure_digest")
        if (
            type(start) is int and type(end) is int and 0 <= start < end
            and isinstance(digest, str) and len(digest) == 64
            and all(char in "0123456789abcdef" for char in digest)
        ):
            return SourceLineGroup(start, end, digest)
    raise ValueError(SourceMessage("工程中的字幕分轨信息无效，请重新导入字幕文件。"))
