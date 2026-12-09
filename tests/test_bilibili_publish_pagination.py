from __future__ import annotations

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from krok_helper.bilibili_publish.pagination import BACK, FORWARD, Pagination, page_items


@pytest.fixture
def pager(qapp):
    widget = Pagination()
    requested: list[int] = []
    widget.pageRequested.connect(requested.append)
    yield widget, requested
    widget.deleteLater()


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(("page", "pages", "expected"), [
    (1, 1, [1]),
    (3, 9, list(range(1, 10))),  # few pages: all of them
    (1, 30, [1, 2, 3, 4, 5, 6, FORWARD, 30]),
    (5, 30, [1, 2, 3, 4, 5, 6, 7, FORWARD, 30]),  # a single hidden page shows instead of "…"
    (6, 30, [1, BACK, 4, 5, 6, 7, 8, FORWARD, 30]),
    (26, 30, [1, BACK, 24, 25, 26, 27, 28, 29, 30]),
    (30, 30, [1, BACK, 25, 26, 27, 28, 29, 30]),
])
def test_page_items_keep_the_ends_and_the_pages_around_the_current_one(page, pages, expected) -> None:
    assert page_items(page, pages) == expected


def test_pagination_buttons_ellipses_and_jump(pager) -> None:
    widget, requested = pager
    widget.set_pages(6, 30)
    shown = [slot.item for slot in widget.slots if not slot.isHidden()]
    assert shown == [1, BACK, 4, 5, 6, 7, 8, FORWARD, 30]
    assert [slot.current for slot in widget.slots if not slot.isHidden()].index(True) == 4

    by_item = {slot.item: slot for slot in widget.slots if not slot.isHidden()}
    QTest.mouseClick(by_item[30], Qt.MouseButton.LeftButton)
    QTest.mouseClick(by_item[BACK], Qt.MouseButton.LeftButton)  # five pages back
    QTest.mouseClick(by_item[FORWARD], Qt.MouseButton.LeftButton)
    QTest.mouseClick(by_item[6], Qt.MouseButton.LeftButton)  # the current page: nothing
    QTest.mouseClick(widget.prev_button, Qt.MouseButton.LeftButton)
    assert requested == [30, 1, 11, 5]

    widget.jump_edit.setText("99")
    widget.jump_edit.returnPressed.emit()  # past the end: the last page
    widget.jump_edit.setText("12")
    widget.jump_edit.returnPressed.emit()
    assert requested[-2:] == [30, 12] and widget.jump_edit.text() == ""

    widget.set_pages(1, 1)
    assert not widget.prev_button.isEnabled() and not widget.next_button.isEnabled()
    assert not widget.jump_edit.isEnabled()
    assert [slot.item for slot in widget.slots if not slot.isHidden()] == [1]


def test_archive_pages_are_requested_through_the_pagination(qapp, monkeypatch) -> None:
    from types import SimpleNamespace

    from krok_helper.bilibili_publish import page as page_module

    loads: list[int] = []
    monkeypatch.setattr(page_module.BilibiliPublishPage, "_load_archives", lambda self, page: loads.append(page))
    host = SimpleNamespace(track_background_task=lambda task: task, resolve_ffmpeg_dir=lambda: None,
                           bilibili_cookie_manager=lambda: None, open_bilibili_login=lambda: None)
    widget = page_module.BilibiliPublishPage(host)
    widget._archive_total = 594
    widget._archive_page = 1
    widget._render_archive_paging()
    assert widget.pagination.pages == 30
    widget.pagination.pageRequested.emit(30)
    assert loads[-1] == 30
    widget.deleteLater()
