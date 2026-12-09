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
    _wheel(strip, -1, Qt.KeyboardModifier.ShiftModifier)  # a fine step
    assert scrubbed == pytest.approx([102.0, 98.0, 98.1])
    assert chosen == [] and strip._wheel_settle.isActive()  # chosen once the wheel rests
    strip._wheel_settle.timeout.emit()
    assert chosen == pytest.approx([98.1])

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
    images: list[QImage] = []
    preview.frameReady.connect(images.append)

    preview._frame_arrived(_frame())  # nobody asked: ignored
    preview.seek(1.0)
    preview.seek(2.0)
    preview.seek(3.5)  # the drag went on while the first seek was decoding
    assert player.positions == [1000]
    preview._frame_arrived(_frame())
    assert player.positions == [1000, 3500] and len(images) == 1
    preview._frame_arrived(_frame())
    assert len(images) == 2 and player.positions == [1000, 3500]

    preview.seek(9.0)
    preview._stall.timeout.emit()  # a seek that never delivers stops blocking the next one
    preview.seek(10.0)
    assert player.positions[-2:] == [9000, 10000]
    preview.deleteLater()


class _FakePreview(QObject):
    frameReady = pyqtSignal(QImage)

    def __init__(self, video, parent=None) -> None:
        super().__init__(parent)
        self.seeks: list[float] = []

    def seek(self, seconds: float) -> None:
        self.seeks.append(seconds)

    def close(self) -> None:
        pass


def test_dialog_shows_frames_while_scrubbing_until_the_chosen_frame_lands(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cover_editor, "ScrubPreview", _FakePreview)
    runs: list = []
    host = QWidget()
    dialog = cover_editor.CoverEditorDialog(host, layout=None, video=tmp_path / "v.mkv", ffmpeg_dir=None,
                                            run=lambda runner, ok, fail=None: runs.append(ok))
    dialog.strip.set_duration(60.0)
    dialog.strip.scrubbed.emit(12.0)
    preview = dialog._preview
    assert preview.seeks == [12.0]

    preview.frameReady.emit(QImage(320, 180, QImage.Format.Format_RGB32))
    canvas = dialog.canvases[RATIO_HOME]
    assert canvas._image.size().width() == 320 and canvas._crop.height() == 180

    dialog._grab_frame(12.0)
    frame = QImage(640, 360, QImage.Format.Format_RGB32)
    frame.fill(Qt.GlobalColor.red)
    from krok_helper.bilibili_publish.widgets import image_to_jpeg
    runs[-1](image_to_jpeg(frame))  # the full-quality grab arrives
    assert canvas._image.width() == 640
    preview.frameReady.emit(QImage(320, 180, QImage.Format.Format_RGB32))  # a late preview frame
    assert canvas._image.width() == 640
    dialog.close()
    dialog.deleteLater()
    host.deleteLater()
