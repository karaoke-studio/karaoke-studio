"""Read lower ruby from the same rows and cells in a second SUG."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.sources.sug import SugAxisTrack


@dataclass(frozen=True)
class LowerRubySource:
    """A selected file stays selected even when it is temporarily unavailable."""

    path: Path
    axes: tuple[SugAxisTrack, ...] = ()

    def match(self, targets: list[TimingTrack]) -> int:
        """Copy readings by position and count nonblank target rows with different lyrics."""
        by_id = {axis.track.sug_source_id: axis.track for axis in self.axes if axis.track.sug_source_id}
        mismatches = 0
        for index, target in enumerate(targets):
            source = by_id.get(target.sug_source_id)
            if source is None and index < len(self.axes):
                source = self.axes[index].track
            readings = defaultdict(list)
            if source is not None:
                for ruby in source.rubies:
                    if ruby.reading.strip():
                        readings[ruby.target_line_index].append(ruby)

            # Keep blank rows in the numbering. Never search for another occurrence.
            for row, line in enumerate(target.lines):
                if line.is_blank or not line.chars or not self.axes:
                    line.lower_rubies = ()
                    continue
                other = source.lines[row] if source is not None and row < len(source.lines) else None
                if (other is None or other.is_blank
                        or [c.text for c in line.chars] != [c.text for c in other.chars]):
                    line.lower_rubies = ()
                    mismatches += 1
                else:
                    line.lower_rubies = tuple(readings[row])
        return mismatches
