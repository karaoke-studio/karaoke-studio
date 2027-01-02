"""Standard Qt editing commands for macOS open and save panels."""

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import QApplication, QFileDialog, QMenu, QMenuBar

from krok_helper.app_event_hub import app_event_hub
from krok_helper.localization import tr

def install_file_dialog_edit_menu(app: QApplication) -> None:
    if app.platformName() != "cocoa":
        return

    # Native panels use Qt's default (parentless) menu bar. Detach the menu
    # outside the panel so page shortcuts such as pasting attachments still win.
    bar = QMenuBar()
    edit = QMenu(bar)

    def sync(dialog: QObject, event: QEvent) -> None:
        if not isinstance(dialog, QFileDialog):
            return
        if event.type() == QEvent.Type.Hide:
            bar.removeAction(edit.menuAction())
            edit.clear()
            return

        # Qt hides the widget itself when the native file panel is in use.
        if not dialog.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return
        edit.setTitle(tr("Shell", "编辑"))
        bar.addMenu(edit)
        # Qt's Cocoa plugin recognizes edit commands by their translated titles.
        for label, key in (
            ("Cut", QKeySequence.StandardKey.Cut),
            ("Copy", QKeySequence.StandardKey.Copy),
            ("Paste", QKeySequence.StandardKey.Paste),
            ("Select All", QKeySequence.StandardKey.SelectAll),
        ):
            edit.addAction(QApplication.translate("QCocoaMenuItem", label), key)

    app_event_hub(app).subscribe((QEvent.Type.Show, QEvent.Type.Hide), sync)
