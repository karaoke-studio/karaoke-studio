"""The canvas and settings of the layout page in a larger window."""
from __future__ import annotations

from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..widgets.theme import control_qss, palette, themed
from .board_window import BoardWindow
from .controls.layout import LayoutBoard, plain_property_card
from .layout_stage import button, check
from .text import bind


def _stylesheet():
    p = palette()
    return control_qss("#LayoutEditor") + f"""
        QDialog#LayoutEditor {{ background: {p.panel_bg}; }}
        #LayoutEditor QLabel, #LayoutEditor QCheckBox {{ color: {p.text_primary}; }}
    """


class LayoutEditor(BoardWindow):
    def __init__(self, board: LayoutBoard, usage, parent: QWidget) -> None:
        super().__init__(board, parent, title="布局编辑器", narrowest=960,
                         moved_text="画布和设置已移到「布局编辑器」窗口，改动直接写入工程。")
        self.setObjectName("LayoutEditor")
        self.stage = board.stage
        self._usage = usage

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

        self._leave_page()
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

        self.stage.changed.connect(self._sync_info)
        themed(self, _stylesheet)
        self._sync_info()
        self.stage.canvas.setFocus()

    def _hand_back(self) -> None:
        self.stage.changed.disconnect(self._sync_info)
        super()._hand_back()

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


__all__ = ["LayoutEditor"]
