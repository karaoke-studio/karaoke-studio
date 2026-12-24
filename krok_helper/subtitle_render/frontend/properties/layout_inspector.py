"""Settings of the current layout, for whatever is selected on the canvas."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QBoxLayout, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF, TransparentToolButton

from ..widgets.theme import palette, themed
from .controls.widgets import style_pills
from .text import bind, icon_tip

MAX_ROWS = 8


class LayoutInspector(QWidget):
    """Buttons for the selectable objects above the settings of the selected one."""

    chosen = pyqtSignal(object)  # "whole", "ruby" or a row index
    addRequested = pyqtSignal()

    def __init__(self, whole: QWidget, row: QWidget, ruby: QWidget, parent=None) -> None:
        super().__init__(parent)
        self.whole = self._pill("整体", "whole")
        self.ruby = self._pill("注音", "ruby")
        self.rows = [self._pill(None, i) for i in range(MAX_ROWS)]
        self.add = TransparentToolButton(FIF.ADD, self)
        self.add.setFixedSize(28, 28)
        self.add.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        icon_tip(self.add, "添加一行")
        self.add.clicked.connect(lambda: self.addRequested.emit())
        number = QLabel(self)
        bind(number.setText, "行")
        themed(number, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")

        self._switch = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._switch.setSpacing(6)
        for widgets in ((self.whole, self.ruby), (number, *self.rows, self.add)):
            line = QHBoxLayout()
            line.setSpacing(4)
            for widget in widgets:
                line.addWidget(widget)
            self._switch.addLayout(line)
            self._switch.setAlignment(line, Qt.AlignmentFlag.AlignLeft)
        self._switch.addStretch(1)
        style_pills(self)

        # The stack is as tall as its tallest page, so selecting something
        # never moves the canvas or the cards below.
        self.stack = QStackedWidget(self)
        self._pages = whole, row, ruby
        for page in self._pages:
            host = QWidget()
            column = QVBoxLayout(host)
            column.setContentsMargins(0, 0, 0, 0)
            column.addWidget(page)
            column.addStretch(1)
            self.stack.addWidget(host)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.addLayout(self._switch)
        root.addWidget(self.stack, 1)

    def _pill(self, text, target) -> QPushButton:
        pill = QPushButton(self)
        pill.setObjectName("ColorPillCell")
        pill.setCheckable(True)
        pill.setFixedHeight(28)
        # Taking the focus makes the number being typed for the old selection final.
        pill.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        pill.setCursor(Qt.CursorShape.PointingHandCursor)
        if text is None:
            pill.setText(str(target + 1))
            pill.setFixedWidth(28)
            pill.setProperty("narrow", True)
            bind(pill.setToolTip, "第 {row} 行", row=target + 1)
            bind(pill.setAccessibleName, "第 {row} 行", row=target + 1)
        else:
            bind(pill.setText, text)
        pill.clicked.connect(lambda: self.chosen.emit(target))
        return pill

    def follow(self, count: int, rows: set[int], ruby: bool) -> None:
        """Show the settings of the selected rows, of the readings, or of the whole layout."""
        for i, pill in enumerate(self.rows):
            pill.setVisible(i < count)
            pill.setChecked(i in rows)
        self.whole.setChecked(not rows and not ruby)
        self.ruby.setChecked(ruby)
        self.add.setEnabled(count < MAX_ROWS)
        across, down = QBoxLayout.Direction.LeftToRight, QBoxLayout.Direction.TopToBottom
        self._switch.setDirection(across if count <= 3 else down)
        self.stack.setCurrentIndex(2 if ruby else 1 if rows else 0)

    @property
    def page(self) -> QWidget:
        """The group of settings on screen."""
        return self._pages[self.stack.currentIndex()]


__all__ = ["LayoutInspector", "MAX_ROWS"]
