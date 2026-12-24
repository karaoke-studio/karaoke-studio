"""The canvas and settings of the visualizer page in a larger window."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import ScrollArea

from ...widgets.theme import control_qss, palette, themed
from ..board_window import BoardWindow


def _stylesheet() -> str:
    p = palette()
    return control_qss("#VisualizerEditor") + f"""
        QDialog#VisualizerEditor {{ background: {p.panel_bg}; }}
        #VisualizerEditor QLabel {{ color: {p.text_primary}; }}
        #VisualizerEditorScroll, #VisualizerEditorPage {{ background: transparent; border: none; }}
    """


class VisualizerEditor(BoardWindow):
    def __init__(self, board: QWidget, parent: QWidget) -> None:
        super().__init__(board, parent, title="音频可视化", narrowest=880,
                         moved_text="画布和设置已移到「音频可视化」窗口，改动直接写入工程。")
        self.setObjectName("VisualizerEditor")
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 0, 4)
        area = ScrollArea(self)
        area.setObjectName("VisualizerEditorScroll")
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget(area.viewport())
        page.setObjectName("VisualizerEditorPage")
        column = QVBoxLayout(page)
        column.setContentsMargins(10, 10, 16, 12)
        self._leave_page()
        column.addWidget(board)
        board.show()
        area.setWidget(page)
        root.addWidget(area)
        board.set_enlarged(True)
        board.canvasHidden.connect(self.reject)
        themed(self, _stylesheet)
        board.stage.canvas.setFocus()

    def _hand_back(self) -> None:
        self.board.canvasHidden.disconnect(self.reject)
        super()._hand_back()


__all__ = ["VisualizerEditor"]
