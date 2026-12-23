"""入退场和唱字卡片的显示布局。编辑值由属性面板原有控件负责。"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtWidgets import (
    QBoxLayout, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget,
)

from krok_helper.subtitle_render.domain.timing import visual_direction_field
from ..text import t
from .effect_variants import EffectVariantField
from .layout import ResponsiveFieldGrid, property_field
from .widgets import Disclosure, subgroup_label


def _sing_choice_field(title: str, combo: QWidget) -> QWidget:
    """短选项靠左排列，宽面板给选择框限宽，下方的条件参数仍然可以占满整行。"""
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    combo.setMaximumWidth(420)
    layout.addWidget(combo, 1)
    layout.addStretch(0)
    return property_field(title, row)


class _ParticleChoices(QWidget):
    """同族粒子的样式紧跟主选项。换行时 Qt 只为当前可见的选择器分配空间。"""

    def __init__(self, variant: EffectVariantField) -> None:
        super().__init__()
        self._variant = variant
        self._choices = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._choices.setContentsMargins(0, 0, 0, 0)
        self._choices.setSpacing(6)
        self._choices.addWidget(variant.main)
        self._choices.addWidget(variant)

    def fit_choices(self) -> None:
        """按实际字体和所选文案给两端预留箭头、内边距，避免长变体被截成省略号。"""
        variant = self._variant
        main_width = variant.main.fontMetrics().horizontalAdvance(variant.main.currentText()) + 46
        value_width = variant.combo.fontMetrics().horizontalAdvance(variant.combo.currentText()) + 46
        variant_width = variant.label.sizeHint().width() + variant.layout().spacing() + value_width
        required = max(320, main_width + self._choices.spacing() + variant_width)
        direction = QBoxLayout.Direction.LeftToRight if self.width() >= required else QBoxLayout.Direction.TopToBottom
        self._choices.setDirection(direction)
        for index, width in enumerate((main_width, variant_width)):
            if self._choices.stretch(index) != width:
                self._choices.setStretch(index, width)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self.fit_choices()
        super().resizeEvent(event)


class AnimationCardBody(QWidget):
    """把常用选择与条件参数放在同组，并复用全局、反向和逐行共享的设置。"""

    def __init__(
        self, host: Any, parent: QWidget, entry_field: QWidget, exit_field: QWidget,
        head_field: QWidget, tail_field: QWidget, sing_fx_variant: EffectVariantField,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._viewport: QWidget | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(7)
        root.addWidget(subgroup_label("整行出入场"))
        host._animation_grid = ResponsiveFieldGrid(self, min_column_width=330, max_columns=2)
        host._animation_grid.add_widget(entry_field)
        host._animation_grid.add_widget(exit_field)
        root.addWidget(host._animation_grid)
        self._direction_slots = (
            (True, host._entry_anim_combo, entry_field, host._section_head_anim_combo, head_field),
            (False, host._exit_anim_combo, exit_field, host._section_tail_anim_combo, tail_field),
        )

        self.section_edges = Disclosure("段首段尾", self)
        root.addWidget(self.section_edges)
        self.section_edges.fields.addWidget(host._section_edge_check)
        self._edges_grid = ResponsiveFieldGrid(self.section_edges.body, min_column_width=210, max_columns=2)
        self._edges_grid.add_widget(head_field)
        self._edges_grid.add_widget(tail_field)
        self.section_edges.fields.addWidget(self._edges_grid)
        self.section_edges.fields.addWidget(host._section_edge_both_check)

        root.addSpacing(4)
        root.addWidget(subgroup_label("逐字唱色"))
        self._forward_field = _sing_choice_field("唱字动画", host._karaoke_anim_combo)
        root.addWidget(self._forward_field)
        self.sing_details = Disclosure("唱字细节", self)
        self.sing_details.button.setChecked(True)
        root.addWidget(self.sing_details)
        # 同行的两个字段分别负责选动画和选粒子，下一行再调闪光与羽化。
        # 列数随细节区实际宽度改变；字段顶部对齐，展开变体或放大参数不挪动同排标题。
        details_grid = ResponsiveFieldGrid(self.sing_details.body, min_column_width=285, max_columns=2)
        self.sing_details.fields.addWidget(details_grid)
        self._reverse_field = property_field("反向唱字动画", host._reverse_karaoke_anim_combo)
        details_grid.add_widget(self._reverse_field)
        self._particles = _ParticleChoices(sing_fx_variant)
        particle_field = property_field("唱字粒子样式", self._particles)
        details_grid.add_widget(particle_field)

        # 闪光的开关和强度占用同一字段，关闭时保留与羽化滑条对齐的操作位置。
        flash = QWidget()
        flash.setMinimumHeight(host._stroke_flash_strength.height())
        flash_column = QVBoxLayout(flash)
        flash_column.setContentsMargins(0, 0, 0, 0)
        flash_layout = QHBoxLayout()
        flash_column.addLayout(flash_layout)
        flash_layout.setSpacing(6)
        flash_layout.addWidget(host._stroke_flash_check, 0, Qt.AlignmentFlag.AlignLeft)
        flash_layout.addWidget(host._stroke_flash_strength, 1)
        self._flash_color_field = property_field("闪光颜色", host._stroke_flash_color_btn)
        flash_column.addWidget(self._flash_color_field)
        flash_field = property_field("唱字闪光", flash)
        details_grid.add_widget(flash_field)
        feather_field = property_field("走字边界羽化", host._wipe_feather_control)
        details_grid.add_widget(feather_field)
        for field in (self._reverse_field, particle_field, flash_field, feather_field):
            field.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
        self.shared_zoom = Disclosure("逐行共用放大参数", self.sing_details.body)
        self.sing_details.fields.addWidget(self.shared_zoom)
        self._zoom_grid = ResponsiveFieldGrid(self, min_column_width=240, max_columns=2)
        self._zoom_grid.add_field("整字放大速度等级", host._zoom_pulse_curve_combo)
        self._zoom_grid.add_field("整字放大倍数", host._zoom_pulse_peak_control)

        # 用户操作走原模型写入链；这里只读控件状态，同步折叠摘要与参数位置。
        for combo in (
            host._karaoke_anim_combo, host._reverse_karaoke_anim_combo, host._entry_anim_combo, host._exit_anim_combo,
            host._section_head_anim_combo, host._section_tail_anim_combo,
            host._fx_sing_combo, host._zoom_pulse_curve_combo,
        ):
            combo.currentIndexChanged.connect(self.refresh)
        for checkbox in (host._section_edge_check, host._section_edge_both_check, host._stroke_flash_check):
            checkbox.toggled.connect(self.refresh)
        for slider in (host._stroke_flash_strength, host._wipe_feather_control, host._zoom_pulse_peak_control):
            slider.valueChanged.connect(self.refresh)
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802
        """卡片加入特效页后绑定真实视口，包括从其他属性页切回来的情况。"""
        super().showEvent(event)
        if self._viewport is None:
            ancestor = self.parentWidget()
            while ancestor is not None and not isinstance(ancestor, QScrollArea):
                ancestor = ancestor.parentWidget()
            if ancestor is not None:
                self._viewport = ancestor.viewport()
                self._viewport.installEventFilter(self)
        self._fit_viewport()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self._viewport and event.type() == QEvent.Type.Resize:
            self._fit_viewport()
        return super().eventFilter(watched, event)

    def _fit_viewport(self) -> None:
        """其他卡片可能撑宽滚动页，动画输入区仍按可见宽度和卡片左右留白排版。"""
        if self._viewport is None:
            return
        content = self.parentWidget()
        inset = content.mapTo(self._viewport, QPoint()).x() + content.layout().contentsMargins().left()
        self.setMaximumWidth(max(1, self._viewport.width() - 2 * inset))

    def refresh(self, *_args) -> None:
        """工程回填会屏蔽控件信号，面板完成回填后同样调用此方法。"""
        h = self._host
        separate = h._section_edge_check.isChecked()
        self._edges_grid.setVisible(separate)
        h._section_edge_both_check.setVisible(separate)
        section_summary = t("跟随全局")
        if separate:
            section_summary = t("段首 {head} · 段尾 {tail}", head=h._section_head_anim_combo.currentText(),
                                tail=h._section_tail_anim_combo.currentText())
            if h._section_edge_both_check.isChecked():
                section_summary += " · " + t("同时设置出入场")
        self.section_edges.set_summary(section_summary)

        # 全局和段首尾共用同一组工程方向。只在段首尾选择的效果，就在对应段落下显示。
        for is_entry, global_combo, global_slot, section_combo, section_slot in self._direction_slots:
            global_field = visual_direction_field(global_combo.currentData(), is_entry)
            section_field = visual_direction_field(section_combo.currentData(), is_entry) if separate else None
            for kind in ("wind_dissolve", "burn_erosion"):
                name = visual_direction_field(kind, is_entry)
                control = h._animation_direction_fields[name]
                slot = section_slot if name == section_field and name != global_field else global_slot
                if control.parentWidget() is not slot:
                    slot.layout().addWidget(control)
                control.setVisible(name in (global_field, section_field))

        # 共用参数只建一份。正向启用时就近显示，反向独立启用时紧跟反向菜单；
        # 仅逐行采用放大的工程也能从细节入口访问，不必临时切换全局唱字动画。
        forward_zoom = h._karaoke_anim_combo.currentData() == "zoom_pulse"
        reverse_zoom = h._reverse_karaoke_anim_combo.currentData() == "zoom_pulse"
        zoom_slot = self.shared_zoom.body
        if forward_zoom:
            zoom_slot = self._forward_field
        elif reverse_zoom:
            zoom_slot = self._reverse_field
        if self._zoom_grid.parentWidget() is not zoom_slot:
            zoom_slot.layout().addWidget(self._zoom_grid)
            self._zoom_grid.show()
        self.shared_zoom.setVisible(not (forward_zoom or reverse_zoom))
        self.shared_zoom.set_summary(f"{h._zoom_pulse_peak_control.value()}% · {h._zoom_pulse_curve_combo.currentText()}")
        h._stroke_flash_strength.setVisible(h._stroke_flash_check.isChecked())
        self._flash_color_field.setVisible(h._stroke_flash_check.isChecked())
        self._particles.fit_choices()

        details = [t("反向跟随") if h._reverse_karaoke_anim_combo.currentData() == "inherit"
                   else t("反向 {effect}", effect=h._reverse_karaoke_anim_combo.currentText())]
        if h._stroke_flash_check.isChecked():
            details.append(t("闪光 {strength}%", strength=h._stroke_flash_strength.value()))
        if h._fx_sing_combo.currentData() not in (None, "none"):
            details.append(h._fx_sing_combo.currentText())
        if h._wipe_feather_control.value():
            details.append(t("羽化 {radius} px", radius=h._wipe_feather_control.value()))
        if len(details) == 1:
            details.append(t("无附加效果"))
        self.sing_details.set_summary(" · ".join(details))
