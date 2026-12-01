"""Qt widget font rendering shared by the workbench and standalone updater."""

import sys

from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import QApplication


def apply_windows_ui_font_hinting(
    app: QGuiApplication | None, *, painted_controls: tuple[str, ...] = (),
) -> None:
    """Smooth widget text without changing the default QFont used by renderers."""
    if sys.platform != "win32" or not isinstance(app, QApplication):
        return

    # Target text controls. A QPainter on a plain QWidget or QGraphicsView
    # viewport can render project lyrics and resolves its fonts against that
    # widget; giving QWidget itself this preference would change the output.
    for name in (
        "QLabel", "QAbstractButton", "QLineEdit", "QTextEdit", "QPlainTextEdit",
        "QComboBox", "QAbstractSpinBox", "QAbstractItemView", "QGroupBox",
        "QProgressBar", "QTabBar", "QMenu", "QMenuBar", "QTipLabel", "QStatusBar",
        "QDockWidgetTitle", "QMdiSubWindowTitleBar", *painted_controls,
    ):
        font = app.font(name)
        if font.hintingPreference() != QFont.HintingPreference.PreferNoHinting:
            font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
            app.setFont(font, name)
