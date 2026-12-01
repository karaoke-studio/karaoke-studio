"""Resolve a clip on the complete project's rational output-frame grid."""

from dataclasses import dataclass
from fractions import Fraction
from math import ceil

from krok_helper.messages import SourceMessage
from krok_helper.errors import ProcessingError
from krok_helper.subtitle_render.domain.frame_rate import frame_rate


@dataclass(frozen=True)
class ExportFrameRange:
    start: int
    stop: int
    rate: Fraction

    @property
    def count(self) -> int:
        return self.stop - self.start

    @property
    def start_seconds(self) -> float:
        return float(self.start / self.rate)

    @property
    def duration_seconds(self) -> float:
        return float(self.count / self.rate)


def resolve_export_range(
    duration_ms: int, fps: int | float, start_ms: int = 0, end_ms: int | None = None,
) -> ExportFrameRange:
    end_ms = duration_ms if end_ms is None else end_ms
    if not 0 <= start_ms < end_ms <= duration_ms:
        raise ProcessingError(SourceMessage("导出范围无效：开始时间须早于结束时间，且不能超出工程时长。"))
    rate = frame_rate(fps)
    start = round(start_ms * rate / 1000)
    stop = ceil(duration_ms * rate / 1000) if end_ms == duration_ms else round(end_ms * rate / 1000)
    if stop <= start:
        raise ProcessingError(SourceMessage("导出范围内没有完整的输出帧，请扩大范围。"))
    return ExportFrameRange(start, stop, rate)
