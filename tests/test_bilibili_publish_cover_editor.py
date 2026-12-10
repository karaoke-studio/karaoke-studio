from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt, QObject, pyqtSignal
from PyQt6.QtGui import QImage, QWheelEvent
from PyQt6.QtWidgets import QApplication, QWidget

from krok_helper.bilibili_publish import cover_editor
from krok_helper.bilibili_publish.cover_editor import RATIO_HOME, FrameStrip, ScrubPreview


@pytest.fixture(autouse=True)
def qapp():
    return QApplication.instance() or QApplication([])


def _wheel(widget: QWidget, notches: int, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
    event = QWheelEvent(QPointF(10, 40), QPointF(10, 40), QPoint(), QPoint(0, 120 * notches),
                        Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)


def test_wheel_moves_along_the_strip_and_settles_on_a_frame() -> None:
    strip = FrameStrip()
    strip.set_duration(200.0)
    strip.set_position(100.0)
    scrubbed: list[float] = []
    chosen: list[float] = []
    strip.scrubbed.connect(scrubbed.append)
    strip.chosen.connect(chosen.append)

    _wheel(strip, -1)  # towards you: later, 1% of the video
    _wheel(strip, 2)
    strip.set_frame_rate(50.0)
    _wheel(strip, -1, Qt.KeyboardModifier.ShiftModifier)  # one frame
    assert scrubbed == pytest.approx([102.0, 98.0, 98.02])
    assert chosen == [] and strip._wheel_settle.isActive()  # chosen once the wheel rests
    strip._wheel_settle.timeout.emit()
    assert chosen == pytest.approx([98.02])

    _wheel(strip, 500)  # never before the start
    assert strip.position() == 0.0
    strip.deleteLater()


class _FakePlayer:
    def __init__(self) -> None:
        self.positions: list[int] = []

    def setPosition(self, position: int) -> None:  # noqa: N802
        self.positions.append(position)


def _frame(width: int = 4):
    return SimpleNamespace(isValid=lambda: True, toImage=lambda: QImage(width, 2, QImage.Format.Format_RGB32))


def test_scrub_preview_seeks_once_at_a_time_and_always_to_the_latest_spot(tmp_path: Path) -> None:
    preview = ScrubPreview(tmp_path / "missing.mkv")
    preview.close()
    player = _FakePlayer()
    preview._player = player
    preview._ready = True
    images: list[tuple[QImage, float]] = []
    preview.frameReady.connect(lambda image, seconds: images.append((image, seconds)))

    preview._frame_arrived(_frame())  # nobody asked: ignored
    preview.seek(1.0)
    preview.seek(2.0)
    preview.seek(3.5)  # the drag went on while the first seek was decoding
    assert player.positions == [1000]
    preview._frame_arrived(_frame())
    assert player.positions == [1000, 3500] and [seconds for _image, seconds in images] == [1.0]
    preview._frame_arrived(_frame())
    assert [seconds for _image, seconds in images] == [1.0, 3.5] and player.positions == [1000, 3500]

    preview.seek(9.0)
    preview._stall.timeout.emit()  # a seek that never delivers stops blocking the next one
    preview.seek(10.0)
    assert player.positions[-2:] == [9000, 10000]
    preview.deleteLater()


class _FakePreview(QObject):
    frameReady = pyqtSignal(QImage, float)

    def __init__(self, video, parent=None) -> None:
        super().__init__(parent)
        self.seeks: list[float] = []

    def seek(self, seconds: float) -> None:
        self.seeks.append(seconds)

    def close(self) -> None:
        pass


def _jpeg(width: int, color=Qt.GlobalColor.red) -> bytes:
    from krok_helper.bilibili_publish.widgets import image_to_jpeg

    image = QImage(width, width * 9 // 16, QImage.Format.Format_RGB32)
    image.fill(color)
    return image_to_jpeg(image)


@pytest.fixture
def dialog(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(cover_editor, "ScrubPreview", _FakePreview)
    runs: list = []
    host = QWidget()
    widget = cover_editor.CoverEditorDialog(host, layout=None, video=tmp_path / "v.mkv", ffmpeg_dir=None,
                                            run=lambda runner, ok, fail=None: runs.append(ok))
    widget.strip.set_duration(60.0)
    yield widget, runs
    widget.close()
    widget.deleteLater()
    host.deleteLater()


def test_dialog_shows_exact_frames_while_scrubbing_until_the_chosen_frame_lands(dialog) -> None:
    dialog, runs = dialog
    dialog.strip.scrubbed.emit(12.0)  # nothing decoded yet: the player is asked at once
    preview = dialog._preview
    assert preview.seeks == [12.0]

    preview.frameReady.emit(QImage(320, 180, QImage.Format.Format_RGB32), 12.0)
    canvas = dialog.canvases[RATIO_HOME]
    assert canvas.image_size().width() == 320 and canvas._crop.height() == 180

    dialog._grab_frame(12.0)
    runs[-1](_jpeg(640))  # the full-quality grab arrives
    assert canvas.image_size().width() == 640
    preview.frameReady.emit(QImage(320, 180, QImage.Format.Format_RGB32), 12.0)  # a late preview frame
    assert canvas.image_size().width() == 640


def test_decoded_frames_show_at_once_and_the_exact_one_follows_at_rest(dialog, tmp_path: Path) -> None:
    from krok_helper.bilibili_publish.publish import preview_frame_path

    dialog, _runs = dialog
    dialog._frame_rate = 4.0
    dialog._frame_dir = tmp_path
    for index in range(0, 81):  # ffmpeg's frames; the last one may still be being written
        preview_frame_path(tmp_path, index).write_bytes(_jpeg(64 + index % 2))
    canvas = dialog.canvases[RATIO_HOME]

    dialog.strip.scrubbed.emit(10.0)  # frame 40 is written: shown at once, no seek yet
    assert canvas.image_size().width() == 64 and dialog._preview is None
    dialog.strip.scrubbed.emit(10.25)
    assert canvas.image_size().width() == 65
    dialog._rest.timeout.emit()  # the handle rests: now the exact frame
    preview = dialog._preview
    assert preview.seeks == [10.25]
    preview.frameReady.emit(QImage(1280, 720, QImage.Format.Format_RGB32), 9.0)  # for a spot already left
    assert canvas.image_size().width() == 65
    preview.frameReady.emit(QImage(1280, 720, QImage.Format.Format_RGB32), 10.25)
    assert canvas.image_size().width() == 1280

    seeks = len(preview.seeks)
    dialog.strip.scrubbed.emit(10.25 + 1 / 30)  # a single frame on: no decoded frame flashed first
    assert canvas.image_size().width() == 1280 and len(preview.seeks) == seeks + 1


def test_bubble_time_shows_hundredths_and_hint_names_the_shift_step() -> None:
    assert cover_editor.format_seconds(121.257) == "02:01"
    assert cover_editor.format_seconds(121.257, precise=True) == "02:01.26"
    assert cover_editor.format_seconds(3725.5, precise=True) == "1:02:05.50"


def test_a_grab_for_a_spot_already_left_does_not_pull_the_handle_back(dialog) -> None:
    dialog, runs = dialog
    dialog.strip.set_position(30.0)
    dialog.strip.chosen.emit(30.0)  # the wheel rested a moment: a grab starts
    grab = runs[-1]
    _wheel(dialog.strip, -1, Qt.KeyboardModifier.ShiftModifier)  # ... and the user goes on scrolling
    grab(_jpeg(640))
    assert dialog.strip.position() == pytest.approx(30 + 1 / 30)
    assert dialog.layout_state.seconds is None  # nothing chosen from the stale grab
    _wheel(dialog.strip, -1, Qt.KeyboardModifier.ShiftModifier)
    assert dialog.strip.position() == pytest.approx(30 + 2 / 30)


def _color(data: bytes):
    image = QImage()
    image.loadFromData(data)
    return image.pixelColor(image.width() // 2, image.height() // 2)


def test_unsynced_frames_go_only_to_the_selected_ratio(dialog) -> None:
    from krok_helper.bilibili_publish.cover_editor import RATIO_WIDE

    dialog, runs = dialog
    dialog._grab_frame(5.0)
    runs[-1](_jpeg(640, Qt.GlobalColor.red))  # the first frame goes to both
    dialog.sync_check.setChecked(False)
    home, wide = dialog.canvases[RATIO_HOME], dialog.canvases[RATIO_WIDE]

    dialog.strip.scrubbed.emit(20.0)  # 4:3 is selected: only it follows the handle
    dialog._preview.frameReady.emit(QImage(320, 180, QImage.Format.Format_RGB32), 20.0)
    assert home.image_size().width() == 320 and wide.image_size().width() == 640
    dialog._grab_frame(20.0)
    grab = runs[-1]
    wide.activated.emit()  # clicking 16:9 before the frame lands does not send it there
    grab(_jpeg(800, Qt.GlobalColor.blue))
    assert home.image_size().width() == 800 and wide.image_size().width() == 640
    assert dialog.strip.position() == 20.0

    wide.activated.emit()
    assert dialog.strip.position() == 5.0  # back to where 16:9's frame came from
    dialog._grab_frame(40.0)
    runs[-1](_jpeg(960, Qt.GlobalColor.green))
    assert home.image_size().width() == 800 and wide.image_size().width() == 960
    crops = dialog.layout_state.crops()
    assert _color(crops[RATIO_HOME]).blue() > 200 and _color(crops[RATIO_HOME]).green() < 60
    assert _color(crops[RATIO_WIDE]).green() > 100 and _color(crops[RATIO_WIDE]).blue() < 60
    assert dialog.layout_state.seconds_for(RATIO_HOME) == 20.0 and dialog.layout_state.seconds_for(RATIO_WIDE) == 40.0

    dialog.sync_check.setChecked(True)  # syncing again puts both on the selected ratio's frame
    assert home.image_size().width() == wide.image_size().width() == 960
    assert not dialog.layout_state.overrides and dialog.layout_state.seconds == 40.0
    dialog._grab_frame(50.0)
    runs[-1](_jpeg(1024))
    assert home.image_size().width() == wide.image_size().width() == 1024


def test_preview_frames_are_written_by_ffmpeg_at_low_priority(monkeypatch, tmp_path: Path) -> None:
    import os
    import subprocess

    from krok_helper.bilibili_publish import publish

    calls: list[tuple[list[str], dict]] = []

    class Process:
        pid = 1

        def __init__(self, command, **kwargs) -> None:
            calls.append((command, kwargs))

    monkeypatch.setattr(publish.subprocess, "Popen", Process)
    monkeypatch.setattr("krok_helper.ffmpeg.find_tool", lambda name, _dir=None: name)
    monkeypatch.setattr(publish.os, "setpriority", lambda *_a: None, raising=False)
    publish.start_video_previews(Path("v.mkv"), 120.0, tmp_path, height=400)
    command, kwargs = calls[0]
    assert "fps=4.000000,scale=-2:400" in command and "-skip_frame" not in command
    assert command[-1] == str(tmp_path / "%06d.jpg") and command[command.index("-start_number") + 1] == "0"
    assert kwargs["stdout"] == subprocess.DEVNULL  # nothing for a Python thread to read
    if os.name == "nt":
        assert kwargs["creationflags"] & subprocess.BELOW_NORMAL_PRIORITY_CLASS
    assert publish.preview_frame_path(tmp_path, 7) == tmp_path / "000007.jpg"

    publish.start_video_previews(Path("v.mkv"), 4 * 3600.0, tmp_path)
    assert "-skip_frame" in calls[1][0]  # hours of video: keyframes only
    assert publish.preview_frame_rate(4 * 3600.0) == pytest.approx(1200 / (4 * 3600))
    assert publish.start_video_previews(Path("v.mkv"), 0.0, tmp_path) is None
