"""Cursor shapes shared by the workbench's draggable canvases."""

import sys

from PyQt6.QtCore import Qt


def move_cursor() -> Qt.CursorShape:
    # On Cocoa, Qt 6.11.0 loads SizeAllCursor from a PNG. Converting it to a
    # CGImage can crash inside setCursor (QTBUG-147602). OpenHand is an NSCursor.
    if sys.platform == "darwin":
        return Qt.CursorShape.OpenHandCursor
    return Qt.CursorShape.SizeAllCursor
