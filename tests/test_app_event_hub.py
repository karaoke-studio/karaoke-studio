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


class _Owner(QObject):
    def __init__(self):
        super().__init__()
        self.seen = []

    def handle(self, obj, event):
        self.objectName()  # raises RuntimeError once the C++ side is gone
        self.seen.append(event.type())


def test_handler_of_destroyed_owner_is_dropped(app):
    from PyQt6 import sip

    hub = AppEventHub(app)
    owner = _Owner()
    try:
        hub.subscribe((QEvent.Type.Show,), owner.handle)
        hub.eventFilter(QObject(), QEvent(QEvent.Type.Show))
        assert owner.seen == [QEvent.Type.Show]
        sip.delete(owner)
        assert QEvent.Type.Show not in hub._handlers
        assert hub.eventFilter(QObject(), QEvent(QEvent.Type.Show)) is False
    finally:
        app.removeEventFilter(hub)
        hub.deleteLater()


def test_owner_deleted_without_destroyed_signal_is_dropped_not_raised(app):
    from PyQt6 import sip

    hub = AppEventHub(app)
    owner = _Owner()
    try:
        hub.subscribe((QEvent.Type.Show,), owner.handle)
        owner.blockSignals(True)  # destroyed() never reaches the hub
        sip.delete(owner)
        assert hub.eventFilter(QObject(), QEvent(QEvent.Type.Show)) is False
        assert QEvent.Type.Show not in hub._handlers
    finally:
        app.removeEventFilter(hub)
        hub.deleteLater()


def test_other_runtime_errors_still_propagate(app):
    hub = AppEventHub(app)

    def broken(obj, event):
        raise RuntimeError("real bug")

    try:
        hub.subscribe((QEvent.Type.Show,), broken)
        with pytest.raises(RuntimeError, match="real bug"):
            hub.eventFilter(QObject(), QEvent(QEvent.Type.Show))
    finally:
        app.removeEventFilter(hub)
        hub.deleteLater()


def test_embedded_sug_observer_receives_only_subscribed_events(app, monkeypatch):
    from strange_uta_game.frontend.app_events import observe_app_events, set_event_subscriber

    hub = app_event_hub(app)
    monkeypatch.setattr(app, "_sug_event_subscriber", None, raising=False)
    set_event_subscriber(app, hub.subscribe)
    target = QObject()
    seen = []

    class Observer(QObject):
        def eventFilter(self, obj, event):
            if obj is target:
                seen.append(event.type())
            return False

    observer = Observer()
    try:
        observe_app_events(app, observer, (QEvent.Type.User,))
        app.sendEvent(target, QEvent(QEvent.Type.User))
        target.setProperty("unrelated", 42)
        assert seen == [QEvent.Type.User]
    finally:
        observer.deleteLater()


def test_child_visibility_burst_is_coalesced(app):
    from krok_helper.background_throttle import background_throttle

    throttle = background_throttle()
    parent = QWidget()
    children = [QWidget(parent) for _ in range(100)]
    calls = []

    def record():
        calls.append(True)

    parent.show()
    app.processEvents()
    throttle.visibility_maybe_changed.connect(record)
    try:
        for child in children:
            child.hide()
        assert not calls
        app.processEvents()
        assert len(calls) == 1
    finally:
        throttle.visibility_maybe_changed.disconnect(record)
        parent.close()
        parent.deleteLater()
