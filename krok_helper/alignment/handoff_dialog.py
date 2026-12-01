"""波形对齐导出完成后的交接弹窗（「去下一步」/「留在本页」）。"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout, QWidget

# 勾选框与「取消」必须用 qfluentwidgets 的实现 —— ``gui_qt`` 里这两个名字是
# ``CheckBox as QCheckBox`` / ``PushButton as QPushButton`` 的别名。换成
# PyQt 原生控件会和同一行的 ``PrimaryPushButton``（Fluent）高度对不齐，
# 「取消」看着比「确认」矮一截。
from qfluentwidgets import (
    BodyLabel,
    CheckBox as QCheckBox,
    PrimaryPushButton,
    PushButton as QPushButton,
    TitleLabel,
)

from krok_helper.alignment.text import bind_text
from krok_helper.localization import refresh_bound_text

__all__ = ["AlignmentHandoffDialog"]


class AlignmentHandoffDialog(QDialog):
    """Choose which completed alignment assets to prefill into later modules."""

    def __init__(
        self,
        *,
        is_video_target: bool,
        output_path: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        title_source = "对齐视频导出完成" if is_video_target else "对齐音频导出完成"
        bind_text(self, title_source, setter="setWindowTitle")
        if parent is not None:
            self.setWindowIcon(parent.windowIcon())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        title = bind_text(TitleLabel(self), title_source)
        layout.addWidget(title)

        summary = bind_text(
            BodyLabel(self), "文件已保存到：\n{path}\n\n请选择要自动填入的后续模块素材：", path=output_path,
        )
        summary.setWordWrap(True)
        summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(summary)

        subtitle_text = (
            "将导出的对齐视频作为字幕渲染背景素材"
            if is_video_target
            else "将用于对齐的视频作为字幕渲染背景素材"
        )
        hires_text = (
            "将用于对齐的原唱音源作为 Hi-Res 混流原唱音源"
            if is_video_target
            else "将导出的对齐音频作为 Hi-Res 混流原唱音源"
        )
        self.subtitle_check = bind_text(QCheckBox(self), subtitle_text)
        self.hires_check = bind_text(QCheckBox(self), hires_text)
        self.subtitle_check.setChecked(True)
        self.hires_check.setChecked(True)
        layout.addWidget(self.subtitle_check)
        layout.addWidget(self.hires_check)

        layout.addSpacing(8)
        button_layout = QHBoxLayout()
        button_layout.setSpacing(12)
        self.yesButton = bind_text(PrimaryPushButton(self), "确认")
        self.cancelButton = bind_text(QPushButton(self), "取消")
        self.yesButton.clicked.connect(self.accept)
        self.cancelButton.clicked.connect(self.reject)
        button_layout.addWidget(self.yesButton, 1)
        button_layout.addWidget(self.cancelButton, 1)
        layout.addLayout(button_layout)
        self.setMinimumWidth(620)

    def selections(self) -> tuple[bool, bool]:
        return self.subtitle_check.isChecked(), self.hires_check.isChecked()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)
