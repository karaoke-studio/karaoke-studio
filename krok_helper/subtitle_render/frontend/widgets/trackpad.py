"""Mac trackpad gestures shared by the canvases that zoom and pan."""

from __future__ import annotations

import math
import sys

from PyQt6.QtCore import QEvent, QPointF, Qt

_KEEP_VISIBLE = 40.0


def pinch_factor(event):
    """Zoom factor of one pinch step, or ``None`` for any other event."""
    if (sys.platform != "darwin" or event.type() != QEvent.Type.NativeGesture
            or event.gestureType() != Qt.NativeGestureType.ZoomNativeGesture):
        return None
    factor = 1.0 + event.value()
    return factor if math.isfinite(factor) and factor > 0.0 else None


def is_trackpad_scroll(event):
    """Whether a wheel event comes from two fingers rather than a mouse wheel."""
    return sys.platform == "darwin" and (
        not event.pixelDelta().isNull() or event.phase() != Qt.ScrollPhase.NoScrollPhase)


def scroll_offset(event, picture, view):
    """How far a two-finger scroll moves ``picture``. Inertia cannot push it out of ``view``."""
    # Pixel deltas already follow the user's natural-scrolling preference.
    delta = event.pixelDelta()
    return QPointF(
        min(max(delta.x(), view.left() + _KEEP_VISIBLE - picture.right()),
            view.right() - _KEEP_VISIBLE - picture.left()),
        min(max(delta.y(), view.top() + _KEEP_VISIBLE - picture.bottom()),
            view.bottom() - _KEEP_VISIBLE - picture.top()),
    )
