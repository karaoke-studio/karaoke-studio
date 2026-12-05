"""CPU preview backpressure and frame-local reuse of mutable inputs."""

import time

import pytest
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.domain.models import (
    TimingChar,
    TimingLine,
    TimingTrack,
)
from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
from krok_helper.subtitle_render.engine.value_signature import track_signature_for_windows


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def wait_for(app, predicate):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.001)
    assert predicate()


def test_window_signature_is_reused_but_invalidates_on_next_frame_edit():
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar('歌', 0)], end_ms=1000)])
    with layout_pass():
        original = track_signature_for_windows(track)
        with layout_pass():
            assert track_signature_for_windows(track) is original
    track.lines[0].chars[0].start_ms = 100
    with layout_pass():
        assert track_signature_for_windows(track) != original


