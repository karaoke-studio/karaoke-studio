"""标题「显示时段」几个时刻字段的取值上限。

原来写死 600000 ms（10 分钟），那个数没有来源。N3 里 ``TitleShowTime`` 的
HeadOffset / HeadEnd / TailOffset 都直接落在时间标签这条轴上，上限是
``Nkm3Constants.TIME_TAG_TIME_MAX = 5999990``（``[99:59:99]``，约 100 分钟），
没有更窄的限制 —— 我们跟它对齐。

淡入淡出不在这次范围内：那是动画时长，不是时间轴上的时刻。
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from krok_helper.subtitle_render.engine.timing.show_time import MAX_SHOW_TIME_MS  # noqa: E402
from krok_helper.subtitle_render.engine.timing.timecode import format_timecode_ms  # noqa: E402
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel  # noqa: E402
from krok_helper.subtitle_render.frontend.properties.titles.segments import MAX_MS  # noqa: E402
from krok_helper.subtitle_render.domain.models import Style, TitleOverlay  # noqa: E402


@pytest.fixture
def panel():
    app = QApplication.instance() or QApplication([])
    widget = PropertyPanel()
    widget.set_style(Style(title_overlays=[TitleOverlay(enabled=True)]))
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_the_cap_matches_the_n3_time_tag_limit() -> None:
    """和渲染层用的哨兵是同一个数，别各写各的。"""
    assert MAX_MS == MAX_SHOW_TIME_MS == 5_999_990


@pytest.mark.parametrize("mode", ["head", "tail"])
@pytest.mark.parametrize("field", ["begin", "end"])
def test_every_title_time_field_accepts_the_full_range(panel, mode: str, field: str) -> None:
    time = panel._title_board.time
    time.modePicked.emit(mode)
    edit = getattr(time, field)

    assert edit.maximum() == MAX_MS
    # 上限值本身要能规范化显示并解析回来。
    assert edit.submit_text(format_timecode_ms(MAX_MS))
    assert edit.value() == MAX_MS


def test_the_duration_reaches_the_model_unclamped(panel) -> None:
    time = panel._title_board.time
    time.modePicked.emit("head")
    # 旧上限是 600000；这两档以前根本填不进去。
    for value in (1_200_000, MAX_MS):
        time.end.setValue(value)

        assert time.end.value() == value
        assert panel.subtitle_style.title_overlays[0].duration_ms == value


def test_the_fades_keep_their_own_range(panel) -> None:
    """淡入淡出是动画时长，不跟着放宽。"""
    time = panel._title_board.time
    assert time.entry.ms.maximum() == time.exit.ms.maximum() == 10_000
