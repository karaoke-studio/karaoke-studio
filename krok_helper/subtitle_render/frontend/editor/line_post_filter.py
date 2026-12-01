"""歌词列表的逐行画面后期编辑器。"""

from krok_helper.subtitle_render.frontend.widgets.text import caption, choice
from dataclasses import replace

from PyQt6.QtWidgets import QFormLayout, QLabel, QVBoxLayout, QWidget

from krok_helper.subtitle_render.domain.models import (
    POST_FILTER_STARBURST_MODES, POST_FILTER_TURBULENCE_PRESETS, Style, post_filter_selection,
)
from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride
from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedComboBox
from krok_helper.subtitle_render.frontend.properties.pages.effects import (
    POST_FILTER_TRIGGER_OPTIONS, make_post_filter_combo, make_post_filter_preset_combo, make_post_filter_sliders, post_filter_param_label,
)


class LinePostFilterEditor(QWidget):
    """保留每行的继承状态；仅在选择指定滤镜后保存这行自己的参数。"""

    def __init__(self, style: Style, value: LinePostFilterOverride | None, mixed: bool, parent=None):
        super().__init__(parent)
        self._style = style
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setSpacing(10)
        layout.addLayout(form)
        self.mode = WheelFocusedComboBox(self)
        if mixed:
            choice(self.mode, "保留各行设置", userData="keep")
        for key, label in (("inherit", "跟随全局"), ("off", "本行关闭"), ("custom", "本行指定")):
            choice(self.mode, label, userData=key)
        form.addRow(caption(QLabel("应用方式")), self.mode)

        self.details = QWidget(self)
        detail = QFormLayout(self.details)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.setSpacing(10)
        layout.addWidget(self.details)
        layout.addStretch(1)
        self.kind = make_post_filter_combo(self.details, self._preview_style)
        self.trigger = WheelFocusedComboBox(self.details)
        for label, key in POST_FILTER_TRIGGER_OPTIONS:
            choice(self.trigger, label, context="RenderProperties", userData=key)
        self.preset = make_post_filter_preset_combo(self.details, POST_FILTER_TURBULENCE_PRESETS)
        self.starburst_mode = make_post_filter_preset_combo(self.details, POST_FILTER_STARBURST_MODES)
        self.strength, self.param = make_post_filter_sliders()
        self.param_label = QLabel(self.details)
        detail.addRow(caption(QLabel("后期效果")), self.kind)
        detail.addRow(caption(QLabel("扰动预设")), self.preset)
        detail.addRow(caption(QLabel("星芒模式")), self.starburst_mode)
        detail.addRow(caption(QLabel("触发时机")), self.trigger)
        detail.addRow(caption(QLabel("效果强度")), self.strength)
        detail.addRow(self.param_label, self.param)
        self._form = detail

        # 回填时先选类型再接信号，避免覆盖用户已保存的触发时机。
        custom = value is not None and value.kind != "none"
        mode = "keep" if mixed else "custom" if custom else "off" if value else "inherit"
        self.mode.setCurrentIndex(self.mode.findData(mode))
        kind = value.kind if custom else style.post_filter_kind
        self.kind.setCurrentIndex(max(0, self.kind.findData(kind)))
        self._previous_kind = self.kind.currentData()
        self.trigger.setCurrentIndex(self.trigger.findData(value.trigger if custom else style.post_filter_trigger))
        self.preset.setCurrentIndex(self.preset.findData(value.turbulence_preset if custom else style.post_filter_turbulence_preset))
        mode = value.starburst_mode if custom else style.post_filter_starburst_mode
        self.starburst_mode.setCurrentIndex(self.starburst_mode.findData(mode))
        self.strength.setValue(value.strength_pct if custom else style.post_filter_strength_pct)
        self.param.setValue(value.param_pct if custom else style.post_filter_param_pct)
        self.mode.currentIndexChanged.connect(self._sync_fields)
        self.kind.currentIndexChanged.connect(self._select_kind)
        self.param.valueChanged.connect(self._sync_fields)
        self._sync_fields()

    def _select_kind(self, _index: int) -> None:
        """用户主动切换类型时，应用与全局菜单相同的默认触发规则。"""
        kind = self.kind.currentData()
        changes = post_filter_selection(self._previous_kind, kind)
        self._previous_kind = kind
        if "post_filter_trigger" in changes:
            self.trigger.setCurrentIndex(self.trigger.findData(changes["post_filter_trigger"]))
        self._sync_fields()

    def _sync_fields(self, _index: int = 0) -> None:
        """只有自定义滤镜才展示参数，扰动预设仅用于湍流。"""
        self.details.setVisible(self.mode.currentData() == "custom")
        kind = self.kind.currentData()
        self._form.setRowVisible(self.starburst_mode, kind == "starburst")
        self._form.setRowVisible(self.preset, kind == "turbulence")
        self.param_label.setText(post_filter_param_label(kind, self.param.value()))

    def _preview_style(self) -> Style:
        """样片实时取弹窗中的参数，确认编辑之前不改工程样式。"""
        return replace(self._style, post_filter_enabled=True, post_filter_kind=self.kind.currentData(),
                       post_filter_strength_pct=self.strength.value(), post_filter_param_pct=self.param.value(),
                       post_filter_starburst_mode=self.starburst_mode.currentData(),
                       post_filter_trigger=self.trigger.currentData(), post_filter_turbulence_preset=self.preset.currentData())

    def value(self) -> LinePostFilterOverride | None:
        """使用空值跟随全局，显式关闭也能覆盖已开启的全局滤镜。"""
        mode = self.mode.currentData()
        if mode in ("inherit", "keep"):
            return None
        if mode == "off":
            return LinePostFilterOverride(kind="none")
        return LinePostFilterOverride(kind=self.kind.currentData(), trigger=self.trigger.currentData(),
                                      strength_pct=self.strength.value(), param_pct=self.param.value(),
                                      starburst_mode=self.starburst_mode.currentData(),
                                      turbulence_preset=self.preset.currentData())
