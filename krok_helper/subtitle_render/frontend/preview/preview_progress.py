"""Percent progress for whole-track layout rebuilds shown in the editor.

The engine reports ``(stage, done, total)`` ticks through
:func:`~krok_helper.subtitle_render.engine.render_progress.render_progress_scope`;
:func:`render_progress_reporter` folds them into one monotonic percentage.
"""

from __future__ import annotations

RENDER_STAGE_LABELS = {
    "display": "显示窗口",
    "page_offsets": "页偏移",
    "lines": "逐行排版",
}

# 各阶段在总进度里的起止比例。display 阶段的实测碰撞循环带逐行回调，
# 占用最大权重让百分比从接近 0% 连续爬升；整段只有重排时直接爬到 100%。
LAYOUT_STAGE_SPANS = {
    "display": (0.00, 0.60),
    "page_offsets": (0.60, 0.82),
    "lines": (0.82, 1.00),
}


def render_progress_reporter(spans, emit):
    """把引擎 ``(stage, done, total)`` 刻度合成单调整数百分比再 ``emit``。

    同一次重排内阶段会交错复用（页偏移解析内部复跑显示窗口解析），取历史
    最大值防回退；只在整数百分比变化时发射，避免长曲目的信号风暴。99% 封顶，
    100% 保留给真实帧完成（届时徽标由帧到达隐藏）。
    """
    state = {"percent": -1}

    def report(stage: str, done: int, total: int) -> None:
        span = spans.get(stage)
        if span is None or total <= 0:
            return
        fraction = min(max(float(done) / float(total), 0.0), 1.0)
        percent = int(round((span[0] + (span[1] - span[0]) * fraction) * 100))
        if percent > state["percent"]:
            state["percent"] = percent
            emit(min(percent, 99), RENDER_STAGE_LABELS.get(stage, stage))

    return report
