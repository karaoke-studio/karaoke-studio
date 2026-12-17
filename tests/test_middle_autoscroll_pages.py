"""Browser-style middle-button autoscroll on workbench pages.

The filter itself lives in SUG (``strange_uta_game.frontend.middle_autoscroll``)
and is installed application-wide at startup; these tests check that the
workbench's own scrollable views pick it up.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QGuiApplication, QMouseEvent
from PyQt6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QLabel,
    QScrollArea,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from strange_uta_game.frontend.middle_autoscroll import install_middle_autoscroll


@pytest.fixture
def autoscroll(monkeypatch):
    app = QApplication.instance() or QApplication([])
    scroller = install_middle_autoscroll(app)
    windows: list[QWidget] = []
    cursor = {"pos": QPoint()}
    monkeypatch.setattr(scroller, "_cursor", lambda: QPoint(cursor["pos"]))
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: windows[-1] if windows else None))
    monkeypatch.setattr(QGuiApplication, "mouseButtons", staticmethod(lambda: Qt.MouseButton.MiddleButton))

    def drag(widget: QWidget, dy: int, seconds: float) -> None:
        point = QPoint(10, 10)
        for kind in (QEvent.Type.MouseButtonPress, None, QEvent.Type.MouseButtonRelease):
            if kind is None:
                cursor["pos"] = scroller._anchor + QPoint(0, dy)
                scroller._last_tick -= seconds
                scroller._tick()
                continue
            held = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.MiddleButton
            QApplication.sendEvent(widget, QMouseEvent(
                kind, QPointF(point), QPointF(widget.mapToGlobal(point)), Qt.MouseButton.MiddleButton,
                held, Qt.KeyboardModifier.NoModifier,
            ))

    yield SimpleNamespace(scroller=scroller, windows=windows, drag=drag, app=app)
    scroller.stop()
    for window in windows:
        window.close()
        window.deleteLater()
    app.processEvents()


def test_property_panel_pages_scroll_with_the_middle_button(autoscroll):
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    panel = PropertyPanel()
    panel.resize(420, 320)
    panel.show()
    autoscroll.windows.append(panel)
    autoscroll.app.processEvents()
    area = next(
        scroll for scroll in panel.findChildren(QAbstractScrollArea, "SubtitlePropertyScroll")
        if scroll.isVisible() and scroll.verticalScrollBar().maximum() > 0
    )
    inner = next(label for label in area.widget().findChildren(QLabel) if label.isVisible())
    assert autoscroll.scroller.target_for(inner).widget is area

    autoscroll.drag(inner, 110, 0.1)
    assert area.verticalScrollBar().value() > 0
    assert not autoscroll.scroller.active


def test_lyrics_search_results_and_preview_scroll_with_the_middle_button(autoscroll):
    from krok_helper.lyrics_search.page import LyricsSearchPage
    from krok_helper.settings import AppSettings

    page = LyricsSearchPage(host=SimpleNamespace(
        settings=AppSettings(),
        track_background_task=lambda task: task,
        install_single_click_combo_behavior=lambda combo: None,
        import_current_lyrics_to_timing=lambda: None,
    ))
    page.resize(760, 640)
    page.show()
    autoscroll.windows.append(page)
    table = page.lyrics_results_table
    table.setRowCount(200)
    for row in range(200):
        table.setItem(row, 0, QTableWidgetItem(f"song {row}"))
    page.lyrics_preview_edit.setPlainText("\n".join(f"line {i}" for i in range(400)))
    autoscroll.app.processEvents()

    for view in (table, page.lyrics_preview_edit):
        assert view.verticalScrollBar().maximum() > 0
        assert autoscroll.scroller.target_for(view.viewport()).widget is view
        autoscroll.drag(view.viewport(), 110, 0.2)
        assert view.verticalScrollBar().value() > 0


def test_expanded_radial_pad_keeps_middle_button_panning(autoscroll):
    from krok_helper.subtitle_render.frontend.properties.roles.fills import RadialGradientPad

    area = QScrollArea()
    content = QWidget()
    content.setMinimumHeight(3000)
    layout = QVBoxLayout(content)
    expanded = RadialGradientPad(expanded=True)
    compact = RadialGradientPad()
    layout.addWidget(expanded)
    layout.addWidget(compact)
    area.setWidget(content)
    area.setWidgetResizable(True)
    area.resize(400, 400)
    area.show()
    autoscroll.windows.append(area)
    autoscroll.app.processEvents()

    assert autoscroll.scroller.target_for(expanded) is None
    assert autoscroll.scroller.target_for(compact).widget is area
