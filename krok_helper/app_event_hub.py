"""One application-wide Python event filter shared by workbench services.

Every Python filter installed on ``QApplication`` sees every event of every
object, and each one pays a C++ -> Python call plus an ``event.type()`` enum
conversion. Building the workbench delivers ~250k events, so each extra
application filter cost a few hundred milliseconds of startup. Services that
only watch a handful of event types subscribe here instead: the hub converts
the type once and calls only the handlers registered for it.

Handlers receive ``(obj, event)`` and must not consume events: the hub always
returns ``False``, exactly like the separate filters it replaces.

A filter object used to stop filtering the moment its C++ side was destroyed.
To keep that, a handler bound to a ``QObject`` is dropped when that object is
destroyed, so teardown never calls into a deleted wrapper.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QObject

Handler = Callable[[QObject, QEvent], object]

_HUB_ATTR = "_krok_app_event_hub"


class AppEventHub(QObject):
    """Dispatch application events to handlers subscribed by event type."""

    def __init__(self, app: QCoreApplication) -> None:
        super().__init__(app)
        self._handlers: dict[QEvent.Type, tuple[Handler, ...]] = {}
        app.installEventFilter(self)

    def subscribe(self, event_types: Iterable[QEvent.Type], handler: Handler) -> None:
        added = False
        for event_type in event_types:
            current = self._handlers.get(event_type, ())
            if handler not in current:
                self._handlers[event_type] = (*current, handler)
                added = True
        owner = getattr(handler, "__self__", None)
        if added and isinstance(owner, QObject):
            owner.destroyed.connect(lambda *_: self.unsubscribe(handler))

    def unsubscribe(self, handler: Handler) -> None:
        for event_type, current in list(self._handlers.items()):
            if handler in current:
                remaining = tuple(h for h in current if h != handler)
                if remaining:
                    self._handlers[event_type] = remaining
                else:
                    del self._handlers[event_type]

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        handlers = self._handlers.get(event.type())
        if handlers:
            for handler in handlers:
                try:
                    handler(obj, event)
                except RuntimeError:
                    # The owner's C++ side is gone but its destroyed() signal
                    # has not reached us (e.g. deleted during app teardown).
                    owner = getattr(handler, "__self__", None)
                    if isinstance(owner, QObject) and sip.isdeleted(owner):
                        self.unsubscribe(handler)
                    else:
                        raise
        return False


def app_event_hub(app: QCoreApplication | None = None) -> AppEventHub | None:
    """The hub of ``app`` (default: the running application), created on first use."""
    app = app if app is not None else QCoreApplication.instance()
    if app is None:
        return None
    hub = getattr(app, _HUB_ATTR, None)
    if hub is None:
        hub = AppEventHub(app)
        setattr(app, _HUB_ATTR, hub)
    return hub
