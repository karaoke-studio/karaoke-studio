from __future__ import annotations

import pytest
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QApplication, QWidget

from krok_helper.app_event_hub import AppEventHub, app_event_hub


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_hub_is_one_per_application(app):
    assert app_event_hub(app) is app_event_hub()


def test_hub_dispatches_only_subscribed_types_and_never_consumes(app):
    hub = AppEventHub(app)
    seen = []
    handler = lambda obj, event: seen.append((obj, event.type()))  # noqa: E731
    hub.subscribe((QEvent.Type.Show, QEvent.Type.Hide), handler)
    hub.subscribe((QEvent.Type.Show,), handler)  # duplicate subscription is ignored
    target = QObject()
    try:
        assert hub.eventFilter(target, QEvent(QEvent.Type.Show)) is False
        assert hub.eventFilter(target, QEvent(QEvent.Type.Hide)) is False
        assert hub.eventFilter(target, QEvent(QEvent.Type.FontChange)) is False
        assert seen == [(target, QEvent.Type.Show), (target, QEvent.Type.Hide)]
    finally:
        app.removeEventFilter(hub)
        hub.deleteLater()


def test_throttle_receives_show_and_hide_through_the_shared_hub(app):
    from krok_helper.background_throttle import background_throttle

    throttle = background_throttle()
    hub = app_event_hub(app)
    assert throttle.handle in hub._handlers[QEvent.Type.Show]
    received = []
    throttle.visibility_maybe_changed.connect(lambda: received.append(1))
    widget = QWidget()
    try:
        widget.show()
        app.processEvents()
        shown = len(received)
        widget.hide()
        app.processEvents()
        assert shown >= 1
        assert len(received) > shown
    finally:
        widget.deleteLater()
