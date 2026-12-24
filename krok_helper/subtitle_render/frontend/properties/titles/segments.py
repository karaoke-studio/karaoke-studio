"""Where a title appears on the timeline, and which fields move one of its segments.

The four simple modes keep their own fields (an offset and a duration), so a
title at the end of the song still follows the end when the length changes.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from ....domain.models import TitleOverlay, TitleTimeWindow
from ....domain.timing import TimingTrack
from ....engine.style.title_semantics import title_show_specs

MAX_MS = 5_999_990
MIN_MS = 100  # Shortest segment a drag can leave behind.
FADE_MAX_MS = 10_000
_MODES = ("whole", "head", "tail", "head_tail", "custom")


@dataclass(frozen=True)
class Segment:
    key: str  # "whole", "head", "tail", or the position in ``custom_windows``.
    begin: int
    end: int
    fade_in: int
    fade_out: int


def _valid(title):
    return [i for i, window in enumerate(title.custom_windows)
            if window.normalized().end_ms > window.normalized().begin_ms]


def explicit(title: TitleOverlay) -> TitleOverlay:
    """A custom title without segments is shown all the time. Say so, without changing the picture."""
    if title.show_mode != "custom" or _valid(title):
        return title
    crystal = "crystal_shatter"
    return replace(title, show_mode="whole", custom_windows=[],
                   fade_in_ms=title.fade_in_ms if title.entry_effect == crystal else 0,
                   fade_out_ms=title.fade_out_ms if title.exit_effect == crystal else 0)


def segments(title: TitleOverlay, total: int) -> list[Segment]:
    title = explicit(title)
    specs = title_show_specs(title, TimingTrack(), duration_ms=max(total, 1))
    keys = {"custom": [str(i) for i in _valid(title)], "head_tail": ["head", "tail"]}.get(
        title.show_mode, [title.show_mode])
    # The renderer adds a frame at the very end; it is not something to edit.
    return [Segment(key, begin, min(end, total) if key in ("whole", "tail") else end, fade_in, fade_out)
            for key, (begin, end, fade_in, fade_out) in zip(keys, specs, strict=True)]


def _windows(title, total):
    return [TitleTimeWindow(s.begin, s.end, s.fade_in, s.fade_out) for s in segments(title, total)]


def _pin_tail(title: TitleOverlay) -> TitleOverlay:
    """The ending follows the opening until it has values of its own. Give it some."""
    if title.show_mode != "head_tail":
        return title
    return replace(
        title,
        tail_duration_ms=title.duration_ms if title.tail_duration_ms is None else title.tail_duration_ms,
        tail_fade_in_ms=title.fade_in_ms if title.tail_fade_in_ms is None else title.tail_fade_in_ms,
        tail_fade_out_ms=title.fade_out_ms if title.tail_fade_out_ms is None else title.tail_fade_out_ms,
    )


def set_mode(title: TitleOverlay, mode: str, total: int) -> TitleOverlay:
    if mode not in _MODES:
        return title
    title = explicit(title)
    if mode == "custom" and not _valid(title):
        title = replace(title, custom_windows=_windows(title, total))
    return replace(title, show_mode=mode)


def place(title: TitleOverlay, key: str, begin: int, end: int, total: int) -> TitleOverlay:
    """Put one segment at ``begin``..``end``."""
    title = _pin_tail(explicit(title))
    begin = max(0, min(int(begin), MAX_MS))
    end = max(begin + 1, min(int(end), MAX_MS))
    if key == "whole":
        if begin <= 0 and end >= total:
            return title
        window = TitleTimeWindow(begin, end, title.fade_in_ms, title.fade_out_ms)
        return replace(title, show_mode="custom", custom_windows=[window])
    if key == "head":
        return replace(title, head_offset_ms=begin, duration_ms=end - begin)
    if key == "tail":
        return replace(title, tail_offset_ms=max(total - end, 0), tail_duration_ms=end - begin)
    windows = list(title.custom_windows)
    windows[int(key)] = replace(windows[int(key)], begin_ms=begin, end_ms=end)
    return replace(title, custom_windows=windows)


def set_tail(title: TitleOverlay, offset: int, length: int) -> TitleOverlay:
    """Place the ending by its distance from the end, which works without knowing the length of the song."""
    return replace(_pin_tail(title), tail_offset_ms=offset, tail_duration_ms=length)


def set_fade(title: TitleOverlay, key: str, side: str, ms: int) -> TitleOverlay:
    """``side`` is ``"in"`` or ``"out"``."""
    title = _pin_tail(explicit(title))
    ms = max(0, min(int(ms), FADE_MAX_MS))
    if key in ("whole", "head"):
        return replace(title, **{f"fade_{side}_ms": ms})
    if key == "tail":
        return replace(title, **{f"tail_fade_{side}_ms": ms})
    windows = list(title.custom_windows)
    windows[int(key)] = replace(windows[int(key)], **{f"fade_{side}_ms": ms})
    return replace(title, custom_windows=windows)


def add(title: TitleOverlay, total: int, fades: tuple[int, int]) -> tuple[TitleOverlay, str]:
    """Add a segment in the longest free stretch, or make room in the longest segment."""
    windows = _windows(title, total)
    # Segments can overlap, so a gap starts at the latest end so far.
    gaps = []
    reached = 0
    for window in sorted(windows, key=lambda item: item.begin_ms):
        gaps.append((window.begin_ms - reached, reached))
        reached = max(reached, window.end_ms)
    gaps.append((total - reached, reached))
    length, start = max(gaps)
    if length >= 1000:
        size = min(5000, length)
        new = TitleTimeWindow(start + (length - size) // 2, start + (length + size) // 2, *fades)
    else:
        i = max(range(len(windows)), key=lambda n: windows[n].end_ms - windows[n].begin_ms)
        longest = windows[i]
        third = max((longest.end_ms - longest.begin_ms) // 3, 1)
        windows[i] = replace(longest, end_ms=longest.begin_ms + third)
        new = TitleTimeWindow(longest.end_ms - third, longest.end_ms, *fades)
    windows.append(new)
    windows.sort(key=lambda item: (item.begin_ms, item.end_ms))
    return replace(title, show_mode="custom", custom_windows=windows), str(windows.index(new))


def remove(title: TitleOverlay, key: str) -> TitleOverlay:
    """Take one of several segments away. The last one stays."""
    if title.show_mode == "head_tail":
        return replace(_pin_tail(title), show_mode="tail" if key == "head" else "head")
    if title.show_mode != "custom" or len(_valid(title)) < 2:
        return title
    windows = list(title.custom_windows)
    del windows[int(key)]
    return replace(title, custom_windows=windows)


def lyric_ranges(track: TimingTrack | None, shift: int, gap: int = 4000) -> list[tuple[int, int]]:
    """Stretches of the song that have lyrics on screen, on the title timeline."""
    found: list[tuple[int, int]] = []
    if track is None:
        return found
    lines = sorted((line.chars[0].start_ms + shift, (line.end_ms or line.chars[-1].start_ms) + shift)
                   for line in track.lines if line.chars and not line.is_blank)
    for begin, end in lines:
        if found and begin - found[-1][1] < gap:
            found[-1] = found[-1][0], max(found[-1][1], end)
        else:
            found.append((begin, end))
    return found


__all__ = ["FADE_MAX_MS", "MAX_MS", "MIN_MS", "Segment", "add", "explicit", "lyric_ranges", "place", "remove",
           "segments", "set_fade", "set_mode", "set_tail"]
