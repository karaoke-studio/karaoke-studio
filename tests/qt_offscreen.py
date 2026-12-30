"""Keep Qt widgets live without handing offscreen window IDs to AppKit."""

import sys


def isolate_macos_window_effects(app, monkeypatch):
    if sys.platform != "darwin" or app.platformName() != "offscreen":
        return

    from PyQt6.QtCore import Qt
    from qframelesswindow.mac import MacFramelessWindow, MacWindowEffect

    def frameless(window):
        # Offscreen winId() is an integer, not an NSView pointer.
        window.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)

    def no_native_effect(*args, **kwargs):
        pass

    monkeypatch.setattr(MacFramelessWindow, "updateFrameless", frameless)
    # Painting and resizing can also reach the native title bar after show().
    for method in ("_updateSystemTitleBar", "_updateSystemButtonRect", "setSystemTitleBarButtonVisible"):
        monkeypatch.setattr(MacFramelessWindow, method, no_native_effect)
    for method in ("setAcrylicEffect", "addShadowEffect", "removeShadowEffect", "removeMenuShadowEffect"):
        monkeypatch.setattr(MacWindowEffect, method, no_native_effect)
