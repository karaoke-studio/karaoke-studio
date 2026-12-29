"""Sparse, source-bound line visibility shared by project open and source reload."""

from __future__ import annotations

from collections import Counter

from krok_helper.subtitle_render.domain.timing import TimingLine, TimingTrack

_LineKey = str | tuple[str, int] | None


def _line_keys(track: TimingTrack) -> tuple[list[str] | None, list[tuple[TimingLine, _LineKey]]]:
    lines = [line for line in track.lines if line.chars and not line.is_blank]
    source = track.sug_source_id or next(
        (line.sug_line_id for line in lines if line.sug_line_id), None
    )
    if source:
        # Store the project and editing track once. Never substitute lyric text,
        # timestamps or former row numbers for a missing SUG sentence ID.
        scope = list(source[:2])
        entries = []
        for line in lines:
            identity = line.sug_line_id
            key = identity[2] if identity and identity[:2] == source[:2] else None
            entries.append((line, key))
        return scope, entries

    # LRC has no sentence IDs. Unique lyrics survive retiming. For repetitions
    # require the original start time as well, and reject ambiguous matches.
    texts = ["".join(char.text for char in line.chars) for line in lines]
    counts = Counter(texts)
    return None, [
        (line, text if counts[text] == 1 else (text, line.chars[0].start_ms))
        for line, text in zip(lines, texts)
    ]


def hidden_line_keys(track: TimingTrack) -> dict:
    """Save only hidden lyrics. A duplicate source key cannot safely be rebound."""
    if not any(line.hidden for line in track.lines):
        return {}
    scope, entries = _line_keys(track)
    counts = Counter(key for _, key in entries)
    hidden = [
        key if counts[key] == 1 else None for line, key in entries if line.hidden
    ]
    if scope:
        return {"sug_track": scope, "sentence_ids": hidden}
    return {"lyrics": [list(key) if isinstance(key, tuple) else key for key in hidden]}


def apply_hidden_line_keys(track: TimingTrack, payload: object) -> int:
    """Return how many saved entries could not be uniquely matched in this track."""
    for line in track.lines:
        line.hidden = False
    if not isinstance(payload, dict) or not payload:
        return 0
    is_sug = "sug_track" in payload
    entries = payload.get("sentence_ids" if is_sug else "lyrics")
    if not isinstance(entries, list):
        return 0
    scope, pairs = _line_keys(track)
    if is_sug != bool(scope) or payload.get("sug_track") != scope:
        return len(entries)

    targets = {}
    for line, key in pairs:
        if key is not None:
            targets[key] = line if key not in targets else None
    unmatched = 0
    for entry in entries:
        line = None
        if isinstance(entry, str):
            line = targets.get(entry)
        elif (
            not is_sug and isinstance(entry, list) and len(entry) == 2
            and isinstance(entry[0], str) and type(entry[1]) is int
        ):
            line = targets.get(tuple(entry))
        if line is None:
            unmatched += 1
        else:
            line.hidden = True
    return unmatched
