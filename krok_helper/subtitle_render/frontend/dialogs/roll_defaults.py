"""前黑/后黑新建段默认值（app 级偏好）对话框。"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QGridLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox as FluentComboBox,
    DoubleSpinBox as FluentDoubleSpinBox,
    PrimaryPushButton as FluentPrimaryPushButton,
    PushButton as FluentPushButton,
    SpinBox as FluentSpinBox,
    SubtitleLabel,
)

from krok_helper.qfluent_compat import ModelessDialog, dialog_actions, dialog_layout
from krok_helper.subtitle_render.domain.roll import (
    ROLL_FILL_LABELS,
    ROLL_MAIN_TRANSITION_LABELS,
    roll_defaults_from_dict,
)
from ..properties.text import add_choice, t
from ..workflow.ui_text import WorkflowLanguageMixin, bind, caption


class RollDefaultsDialog(WorkflowLanguageMixin, ModelessDialog):
    """「前黑/后黑默认值…」：只保存新建段默认，不覆盖当前工程段。"""

    def __init__(
        self,
        defaults: object,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        bind(self.setWindowTitle, "前黑 / 后黑默认值")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumWidth(480)
        normalized = roll_defaults_from_dict(defaults)
        layout = dialog_layout(self)

        layout.addWidget(caption(SubtitleLabel("新建前黑 / 后黑的默认参数", self)))
        hint = caption(CaptionLabel(
            "只影响之后新建的段；当前工程里已配置的前黑/后黑保持不变。",
            self,
        ))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        def choice(choices, field):
            combo = FluentComboBox(self)
            for key, label in choices.items():
                add_choice(combo, label, userData=key)
            combo.setCurrentIndex(combo.findData(normalized[field]))
            return combo

        grid.addWidget(caption(CaptionLabel("持续时长", self)), 0, 0)
        self.duration_spin = FluentDoubleSpinBox(self)
        bind(self.duration_spin.setAccessibleName, "持续时长")
        self.duration_spin.setDecimals(3)
        self.duration_spin.setRange(0.0, 36_000.0)
        self.duration_spin.setSingleStep(0.001)
        self.duration_spin.setSuffix(" s")
        self.duration_spin.setValue(normalized["duration_ms"] / 1000.0)
        grid.addWidget(self.duration_spin, 0, 1, 1, 2)

        grid.addWidget(caption(CaptionLabel("背景填充风格", self)), 1, 0)
        self.fill_combo = choice(ROLL_FILL_LABELS, "fill")
        bind(self.fill_combo.setAccessibleName, "背景填充风格")
        grid.addWidget(self.fill_combo, 1, 1, 1, 2)

        def transition(row, field, text, choices):
            label = CaptionLabel(self)
            bind(label.setText, t(text))
            grid.addWidget(label, row, 0)
            combo = choice(choices, f"{field}_transition_style")
            grid.addWidget(combo, row, 1)
            spin = FluentSpinBox(self)
            spin.setRange(0, 1_800_000)
            spin.setSuffix(" ms")
            spin.setValue(normalized[f"{field}_transition_ms"])
            bind(combo.setAccessibleName, t(text))
            bind(spin.setAccessibleName, t("{edge}时长", edge=t(text)))
            spin.setEnabled(combo.currentData() != "none")
            combo.currentIndexChanged.connect(lambda: spin.setEnabled(combo.currentData() != "none"))
            grid.addWidget(spin, row, 2)
            return combo, spin

        self.main_style_combo, self.main_ms_spin = transition(
            2, "main", "衔接正片", ROLL_MAIN_TRANSITION_LABELS,
        )
        self.self_style_combo, self.self_ms_spin = transition(
            3, "self", "开场与收尾", {"black": "黑场", "white": "白场", "none": "无"},
        )
        self.auto_offset_check = CheckBox(self)
        bind(self.auto_offset_check.setText, t("歌词跟随正片（仅前黑）"))
        self.auto_offset_check.setChecked(bool(normalized["auto_offset_subtitles"]))
        layout.addWidget(self.auto_offset_check)

        cancel_button = caption(FluentPushButton("取消", self))
        ok_button = caption(FluentPrimaryPushButton("保存默认值", self))
        cancel_button.clicked.connect(self.reject)
        ok_button.clicked.connect(self.accept)
        layout.addLayout(dialog_actions(ok_button, cancel_button))

    def selection(self) -> dict:
        return roll_defaults_from_dict(
            {
                "duration_ms": int(round(self.duration_spin.value() * 1000)),
                "fill": self.fill_combo.currentData(),
                "main_transition_style": self.main_style_combo.currentData(),
                "main_transition_ms": int(self.main_ms_spin.value()),
                "self_transition_style": self.self_style_combo.currentData(),
                "self_transition_ms": int(self.self_ms_spin.value()),
                "auto_offset_subtitles": self.auto_offset_check.isChecked(),
            }
        )
