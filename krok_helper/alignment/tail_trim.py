"""波形对齐页「对齐控制」里的片尾尾裁控件。

对齐字幕视频和对齐原唱音频各用一份：选项互不影响，切换目标后各自的选择还在。
这里只管控件本身；尾裁点存在波形画布上，裁到哪里由页面计算。
"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal as Signal
from PyQt6.QtWidgets import QButtonGroup, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, RadioButton as QRadioButton

from krok_helper.alignment.text import bind_text, text as _t
from krok_helper.ui_motion import ActionButton as QPushButton

__all__ = ["TailTrimControls"]


class TailTrimControls(QWidget):
    modeChanged = Signal()
    markRequested = Signal()
    clearRequested = Signal()

    def __init__(self, to_end_caption: str, parent: QWidget | None = None) -> None:
        """``to_end_caption`` 是自动尾裁选项的源文，例如「裁到音频末尾」。"""
        super().__init__(parent)
        from krok_helper.theme_workbench import detach_fluent_qss, palette, themed

        self.setStyleSheet("background: transparent; border: 0;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.none_radio = bind_text(QRadioButton(), "不处理")
        self.to_end_radio = bind_text(QRadioButton(), to_end_caption)
        self.none_radio.setChecked(True)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.addButton(self.none_radio)
        self._group.addButton(self.to_end_radio)
        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(14)
        mode_row.addWidget(bind_text(BodyLabel(), "片尾："))
        mode_row.addWidget(self.none_radio)
        mode_row.addWidget(self.to_end_radio)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)

        self.status_label = BodyLabel(_t("未设置"))
        detach_fluent_qss(self.status_label)
        themed(self.status_label, lambda: f"color: {palette().text_secondary};")
        self.mark_button = bind_text(QPushButton(), "设置尾裁点")
        self.clear_button = bind_text(QPushButton(), "清除尾裁点")
        self.mark_button.setMinimumHeight(32)
        self.clear_button.setMinimumHeight(32)
        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(8)
        action_row.addWidget(self.mark_button)
        action_row.addWidget(self.clear_button)
        action_row.addWidget(self.status_label, 1)
        layout.addLayout(action_row)

        # 两个单选互斥，只听一个就够，免得一次切换通知两遍。
        self.to_end_radio.toggled.connect(lambda _checked: self.modeChanged.emit())
        self.mark_button.clicked.connect(lambda _checked=False: self.markRequested.emit())
        self.clear_button.clicked.connect(lambda _checked=False: self.clearRequested.emit())

    def trims_to_end(self) -> bool:
        return self.to_end_radio.isChecked()

    def sync_enabled(self, *, enabled: bool, has_mark: bool) -> None:
        """自动裁到末尾与手动尾裁点二选一，用了其中一个就锁住另一个。"""
        auto = self.trims_to_end()
        self.none_radio.setEnabled(enabled)
        self.to_end_radio.setEnabled(enabled and not has_mark)
        self.mark_button.setEnabled(enabled and not auto)
        self.clear_button.setEnabled(enabled and not auto and has_mark)
