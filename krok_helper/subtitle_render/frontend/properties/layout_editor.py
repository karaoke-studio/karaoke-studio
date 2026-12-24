"""The canvas and settings of the layout page in a larger window.

There is only one canvas and one set of controls. The window borrows them from
the page and hands them back when it closes, so an edit goes straight to the
project here as well, and there is no draft to lose.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..widgets.theme import control_qss, palette, themed
from .controls.layout import LayoutBoard, plain_property_card
from .layout_stage import button, check
from .text import PropertyDialog, bind, caption


def _stylesheet():
    p = palette()
    return control_qss("#LayoutEditor") + f"""
        QDialog#LayoutEditor {{ background: {p.panel_bg}; }}
        #LayoutEditor QLabel, #LayoutEditor QCheckBox {{ color: {p.text_primary}; }}
    """


class LayoutEditor(PropertyDialog):
    undoRequested = pyqtSignal()
    redoRequested = pyqtSignal()

    def __init__(self, board: LayoutBoard, usage, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setObjectName("LayoutEditor")
        bind(self.setWindowTitle, "布局编辑器")
        available = self.screen().availableGeometry()
        self.setMinimumWidth(960)  # The settings always fit beside the canvas.
        self.resize(min(1320, round(available.width() * .93)), min(830, round(available.height() * .91)))
        self.board, self.stage = board, board.stage
        self._usage = usage
        self._home = board.parentWidget()

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)
        top = QHBoxLayout()
        self.undo_button = button("撤销", lambda: self.undoRequested.emit())
        self.redo_button = button("重做", lambda: self.redoRequested.emit())
        top.addWidget(self.undo_button)
        top.addWidget(self.redo_button)
        top.addStretch()
        for key, text in (("guides", "辅助线"), ("snap", "吸附"), ("rulers", "标尺")):
            top.addWidget(check(text, getattr(self.stage.canvas, key), lambda on, k=key: self._show(k, on)))
        root.addLayout(top)

        self._placeholder = self._make_placeholder()
        self._home.layout().replaceWidget(board, self._placeholder)
        self._placeholder.show()
        card, column = plain_property_card(self)
        column.addWidget(board)
        board.show()
        board.set_enlarged(True)
        root.addWidget(card, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        self.size_label = QLabel()
        self.usage_label = QLabel()
        bottom.addWidget(self.size_label)
        bottom.addWidget(self.usage_label)
        bottom.addStretch(1)
        bottom.addWidget(button("关闭", self.reject))
        root.addLayout(bottom)

        # The shortcuts of the workbench stop at its own window.
        for sequence, target in (
            (QKeySequence.StandardKey.Undo, self.undo_button),
            (QKeySequence.StandardKey.Redo, self.redo_button),
            ("Ctrl+Shift+Z", self.redo_button),
        ):
            QShortcut(QKeySequence(sequence), self, activated=target.click)
        self.finished.connect(self._hand_back)
        self.stage.changed.connect(self._sync_info)
        themed(self, _stylesheet)
        self._sync_info()
        self.stage.canvas.setFocus()

    def _make_placeholder(self) -> QWidget:
        """What the page shows while its canvas is here."""
        host = QWidget(self._home)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        text = caption(QLabel("画布和设置已移到「布局编辑器」窗口，改动直接写入工程。"))
        text.setWordWrap(True)
        themed(text, lambda: f"color: {palette().text_secondary};")
        row.addWidget(text, 1)
        self.return_button = button("移回这里", self.reject)
        row.addWidget(self.return_button)
        return host

    def _hand_back(self) -> None:
        self.stage.changed.disconnect(self._sync_info)
        self._home.layout().replaceWidget(self._placeholder, self.board)
        self._placeholder.hide()
        self._placeholder.deleteLater()
        self.board.show()
        self.board.set_enlarged(False)

    def _show(self, key: str, on: bool) -> None:
        setattr(self.stage.canvas, key, on)
        self.stage.canvas.update()

    def _sync_info(self) -> None:
        width, height = self.stage.canvas.output
        self.size_label.setText(f"{width} × {height}")
        usage = self._usage()
        if usage:
            bind(self.usage_label.setText, usage)
        self.usage_label.setVisible(bool(usage))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # Enter confirms the number being typed. A dialog would also press one
        # of its buttons, which here may be "apply to all pages".
        if event.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            super().keyPressEvent(event)


__all__ = ["LayoutEditor"]
