"""A larger window that borrows a canvas and its settings from their page.

There is only one canvas and one set of controls. The window hands them back
when it closes, so an edit goes straight to the project here as well, and there
is no draft to lose.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget

from ..widgets.theme import palette, themed
from .layout_stage import button
from .text import PropertyDialog, bind, caption


class BoardWindow(PropertyDialog):
    """``board`` has ``set_enlarged()``; ``moved_text`` stands on the page in the meantime."""

    undoRequested = pyqtSignal()
    redoRequested = pyqtSignal()

    def __init__(self, board: QWidget, parent: QWidget, *, title: str, moved_text: str, narrowest: int) -> None:
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        bind(self.setWindowTitle, title)
        available = self.screen().availableGeometry()
        self.setMinimumWidth(narrowest)  # The settings always fit beside the canvas.
        self.resize(min(1320, round(available.width() * .93)), min(830, round(available.height() * .91)))
        self.board = board
        self._home = board.parentWidget()
        self._placeholder = self._make_placeholder(moved_text)
        # The shortcuts of the workbench stop at its own window.
        for sequence, signal in (
            (QKeySequence.StandardKey.Undo, self.undoRequested),
            (QKeySequence.StandardKey.Redo, self.redoRequested),
            ("Ctrl+Shift+Z", self.redoRequested),
        ):
            QShortcut(QKeySequence(sequence), self, activated=signal.emit)
        self.finished.connect(self._hand_back)

    def _make_placeholder(self, moved_text: str) -> QWidget:
        host = QWidget(self._home)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        text = caption(QLabel(moved_text))
        text.setWordWrap(True)
        themed(text, lambda: f"color: {palette().text_secondary};")
        row.addWidget(text, 1)
        self.return_button = button("移回这里", self.reject)
        row.addWidget(self.return_button)
        return host

    def _leave_page(self) -> None:
        """Take the board off its page; the caller puts it into this window."""
        self._home.layout().replaceWidget(self.board, self._placeholder)
        self._placeholder.show()

    def _hand_back(self) -> None:
        self._home.layout().replaceWidget(self._placeholder, self.board)
        self._placeholder.hide()
        self._placeholder.deleteLater()
        self.board.show()
        self.board.set_enlarged(False)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # Enter confirms the number being typed. A dialog would also press one
        # of its buttons, which here may be "apply to all pages".
        if event.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            super().keyPressEvent(event)


__all__ = ["BoardWindow"]
