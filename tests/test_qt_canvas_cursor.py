"""Exercise the move cursor with real mouse events, including on the Cocoa platform plugin."""

import sys
from contextlib import contextmanager

import pytest
from PyQt6.QtCore import QPoint, QRectF, Qt
from PyQt6.QtGui import QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from krok_helper.bilibili_publish.cover_editor import CropCanvas
from krok_helper.subtitle_render.domain.models import LyricsLayout, Style, TitleOverlay
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.domain.visualizer_elements import VisualizerElements
from krok_helper.subtitle_render.frontend.properties.layout_canvas import LayoutCanvas
from krok_helper.subtitle_render.frontend.properties.roles.fills import (
    RadialGradientPad,
)
from krok_helper.subtitle_render.frontend.properties.titles.canvas import TitleCanvas
from krok_helper.subtitle_render.frontend.properties.titles.picture import Sprite
from krok_helper.subtitle_render.frontend.properties.titles.row_canvas import (
    TitleRowCanvas,
)
from krok_helper.subtitle_render.frontend.properties.titles.rows import TitleRows
from krok_helper.subtitle_render.frontend.properties.visualizer.canvas import (
    ElementCanvas,
)

SIZE = (1920, 1080)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(params=["native"] if sys.platform == "darwin" else ["native", "mac"])
def move_shape(request, monkeypatch, qapp):
    if request.param == "mac":
        monkeypatch.setattr(sys, "platform", "darwin")
    return Qt.CursorShape.OpenHandCursor if sys.platform == "darwin" else Qt.CursorShape.SizeAllCursor


@contextmanager
def exposed(canvas):
    canvas.resize(960, 540)
    canvas.show()
    try:
        assert QTest.qWaitForWindowExposed(canvas)
        # Qt can coalesce a move at the previous window's last pointer position.
        QTest.mouseMove(canvas.windowHandle(), QPoint(4, 4))
        yield canvas.windowHandle()
    finally:
        canvas.close()


def test_move_over_lyrics_without_pressing_a_button(move_shape):
    canvas = LayoutCanvas(SIZE, Style())
    canvas.draft = LyricsLayout(line_alignments=["left"])
    canvas.background = QImage(*SIZE, QImage.Format.Format_RGB32)
    canvas.background.fill(Qt.GlobalColor.black)
    with exposed(canvas) as window:
        row = canvas.screen_boxes()[0].center().toPoint()
        blank = canvas.viewport()[0].center().toPoint()
        for _ in range(3):
            QTest.mouseMove(window, blank)
            assert canvas.cursor().shape() == Qt.CursorShape.CrossCursor
            QTest.mouseMove(window, row)
            assert canvas.cursor().shape() == move_shape
        assert not canvas.selection
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=row)
        assert canvas.selection == {0}


def test_move_over_title_and_selected_row(move_shape):
    layout = LyricsLayout(line_alignments=["left"], line_y_position="top")
    ink = QRectF(60, 60, 400, 80)
    sprite = Sprite(QImage(), ink, ink)
    title = TitleOverlay(enabled=True, text_template="Title", own_layout=layout, layout_index=None)
    view = TitleRows(Style(title_overlays=[title]), title, TimingTrack(), SIZE, ((400, 80),))
    picture = TitleCanvas(SIZE)
    picture.show_titles(0, {0: layout}, scale_pct=100, single_row=True, faint=False)
    picture.set_sprites({0: sprite})
    rows = TitleRowCanvas(SIZE)
    rows.show_rows(view, {0}, current=0, faint=False)
    rows.set_picture(view, {0: sprite}, [])
    for canvas in (picture, rows):
        with exposed(canvas) as window:
            QTest.mouseMove(window, canvas._to_screen(ink).center().toPoint())
            assert canvas.cursor().shape() == move_shape
            QTest.mouseMove(window, canvas._handle().toPoint())
            assert canvas.cursor().shape() in (Qt.CursorShape.SizeFDiagCursor, Qt.CursorShape.SizeBDiagCursor)


def test_move_over_visualizer_element(move_shape):
    canvas = ElementCanvas(SIZE)
    canvas.show_elements("spectrum", VisualizerElements())
    with exposed(canvas) as window:
        assert canvas.cursor().shape() == Qt.CursorShape.ArrowCursor
        QTest.mouseMove(window, canvas.screen()[0].center().toPoint())
        assert canvas.cursor().shape() == move_shape


def test_crop_and_gradient_pan_use_the_same_move_cursor(move_shape):
    assert CropCanvas().cursor().shape() == move_shape
    pad = RadialGradientPad(expanded=True)
    QTest.mousePress(pad, Qt.MouseButton.MiddleButton)
    assert pad.cursor().shape() == move_shape
    QTest.mouseRelease(pad, Qt.MouseButton.MiddleButton)
