"""Construction of one role font-settings page."""

from __future__ import annotations

from typing import Any, Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import CheckBox, ToolButton
from qfluentwidgets import FluentIcon as FIF

from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    WheelFocusedComboBox,
    WheelFocusedDoubleSpinBox,
    WheelFocusedFontComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    compact_property_control,
    property_field,
)
from krok_helper.subtitle_render.domain.models import MAX_FONT_EMBOLDEN_PX, RUBY_FONT_SIZE_PCT_MAX
from krok_helper.subtitle_render.frontend.properties.pages.timing import timing_spin
from krok_helper.subtitle_render.settings.role_fonts import RoleFontHistory
from ..text import bind, caption, icon_tip


FONT_SIZE_MAX_PX = 4096
_COMPACT_CONTROL_HEIGHT = 32


class RoleFontSettingsPageBuilder:
    """Build font-slot controls while all state transitions stay on the host."""

    def __init__(
        self,
        host: Any,
        *,
        spin_factory: Callable[..., Any] = timing_spin,
        combo_factory: Callable[..., Any] = WheelFocusedComboBox,
        font_combo_factory: Callable[..., Any] = WheelFocusedFontComboBox,
    ) -> None:
        self._host = host
        self._spin_factory = spin_factory
        self._combo_factory = combo_factory
        self._font_combo_factory = font_combo_factory
        self._font_history = RoleFontHistory()

    def make_page(
        self, subject: str, script: str, parent: QWidget
    ) -> QWidget:
        host = self._host
        page = QWidget(parent)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        font_combo = self._font_combo_factory(page)
        font_combo.enable_font_shortcuts(self._font_history)
        compact_property_control(font_combo)
        inherits_script = script == "latin"
        inheritance_label: Optional[str] = None
        if (subject, script) == ("main", "latin"):
            inheritance_label = "跟随主文字日文（0）"
        elif (subject, script) == ("ruby", "japanese"):
            inheritance_label = "跟随主文字（0）"
        elif (subject, script) == ("ruby", "latin"):
            inheritance_label = "跟随注音日文（0）"
        if inheritance_label is not None:
            font_combo.enable_inheritance(inheritance_label)
        size_spin = self._spin_factory(
            0 if inherits_script else (8 if subject == "ruby" else 12),
            FONT_SIZE_MAX_PX,
            suffix=" px",
        )
        weight_combo = self._combo_factory(page)
        compact_property_control(weight_combo)
        slot = (subject, script)
        host._font_controls[slot] = (
            font_combo,
            weight_combo,
            inheritance_label,
        )
        host._refresh_font_weight_combo(
            slot, preferred_weight=0 if inheritance_label is not None else 400
        )
        font_combo.currentFontChanged.connect(
            lambda font, current_slot=slot: host._on_font_family_changed(
                current_slot, font
            )
        )

        if (subject, script) == ("main", "japanese"):
            host._font_combo = font_combo
            host._font_size_spin = size_spin
            host._font_weight_combo = weight_combo
            size_spin.valueChanged.connect(
                lambda value: host._update_style(font_size_px=value)
            )
            weight_combo.currentIndexChanged.connect(
                lambda _index: host._update_style(
                    font_weight=int(weight_combo.currentData())
                )
            )
        elif (subject, script) == ("main", "latin"):
            host._font_latin_combo = font_combo
            host._font_latin_size_spin = size_spin
            host._font_latin_weight_combo = weight_combo
            size_spin.valueChanged.connect(
                lambda value: host._update_style(
                    latin_font_size_px=None if value == 0 else value
                )
            )
            weight_combo.currentIndexChanged.connect(
                lambda _index: host._on_font_weight_changed(
                    "latin_font_weight",
                    int(weight_combo.currentData()),
                )
            )
        elif (subject, script) == ("ruby", "japanese"):
            host._ruby_font_combo = font_combo
            host._ruby_font_size_spin = size_spin
            host._ruby_font_weight_combo = weight_combo
            size_spin.valueChanged.connect(
                lambda value: host._update_ruby_font_override(
                    ruby_font_size_px=value
                )
            )
            weight_combo.currentIndexChanged.connect(
                lambda _index: host._on_font_weight_changed(
                    "ruby_font_weight",
                    int(weight_combo.currentData()),
                    is_ruby=True,
                )
            )
        else:
            host._ruby_font_latin_combo = font_combo
            host._ruby_font_latin_size_spin = size_spin
            host._ruby_font_latin_weight_combo = weight_combo
            size_spin.valueChanged.connect(
                lambda value: host._update_ruby_font_override(
                    ruby_latin_font_size_px=None if value == 0 else value
                )
            )
            weight_combo.currentIndexChanged.connect(
                lambda _index: host._on_font_weight_changed(
                    "ruby_latin_font_weight",
                    int(weight_combo.currentData()),
                    is_ruby=True,
                )
            )

        stroke_fields = {
            ("main", "japanese"): (
                "stroke_width_px", "stroke2_enabled", "stroke2_width_px"
            ),
            ("main", "latin"): (
                "latin_stroke_width_px",
                "latin_stroke2_enabled",
                "latin_stroke2_width_px",
            ),
            ("ruby", "japanese"): (
                "ruby_stroke_width_px",
                "ruby_stroke2_enabled",
                "ruby_stroke2_width_px",
            ),
            ("ruby", "latin"): (
                "ruby_latin_stroke_width_px",
                "ruby_latin_stroke2_enabled",
                "ruby_latin_stroke2_width_px",
            ),
        }[(subject, script)]
        stroke_width_field, stroke2_enabled_field, stroke2_width_field = stroke_fields
        stroke_parent = getattr(host, "_role_quick", page)
        stroke_width_spin = self._spin_factory(0, 120, suffix=" px")
        stroke2_enabled_check = CheckBox("", stroke_parent)
        bind(stroke2_enabled_check.setToolTip, "启用或关闭描边 2")
        inherits_stroke2 = inherits_script or subject == "ruby"
        if inherits_stroke2:
            stroke2_enabled_check.setTristate(True)
            bind(stroke2_enabled_check.setToolTip, "半选表示跟随上一级字体槽（0）")
        stroke2_enabled_check.setFixedWidth(28)
        stroke2_enabled_check.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        stroke2_width_spin = self._spin_factory(0, 120, suffix=" px")
        stroke_width_spin.valueChanged.connect(
            lambda value, field=stroke_width_field, inherit=inherits_script:
            host._on_font_stroke_width_changed(field, value, inherit_zero=inherit)
        )
        if inherits_stroke2:
            stroke2_enabled_check.stateChanged.connect(
                lambda state, field=stroke2_enabled_field, spin=stroke2_width_spin:
                host._on_font_stroke2_state_changed(field, spin, state)
            )
        else:
            stroke2_enabled_check.toggled.connect(
                lambda checked, field=stroke2_enabled_field, spin=stroke2_width_spin:
                host._on_font_stroke2_toggled(field, spin, checked)
            )
        stroke2_width_spin.valueChanged.connect(
            lambda value, field=stroke2_width_field, inherit=inherits_script:
            host._on_font_stroke_width_changed(field, value, inherit_zero=inherit)
        )
        host._font_stroke_controls[(subject, script)] = (
            stroke_width_spin,
            stroke2_enabled_check,
            stroke2_width_spin,
        )
        attr_prefix = {
            ("main", "japanese"): "",
            ("main", "latin"): "latin_",
            ("ruby", "japanese"): "ruby_",
            ("ruby", "latin"): "ruby_latin_",
        }[(subject, script)]
        setattr(host, f"_{attr_prefix}stroke_width_spin", stroke_width_spin)
        setattr(host, f"_{attr_prefix}stroke2_enabled_check", stroke2_enabled_check)
        setattr(host, f"_{attr_prefix}stroke2_width_spin", stroke2_width_spin)

        # 斜体按槽独立控制：日文-主文字是主组（普通勾选框），其余三个槽与
        # 描边 2 开关同一套三态（开/跟随/关，半选 = 跟随上一级字体槽）。
        # 与字号/字重同排第三列：字段标签「斜体」在上，勾选框本体与描边 2
        # 开关一样不带文字。
        italic_field = {
            ("main", "japanese"): "italic",
            ("main", "latin"): "latin_italic",
            ("ruby", "japanese"): "ruby_italic",
            ("ruby", "latin"): "ruby_latin_italic",
        }[(subject, script)]
        italic_check = CheckBox("", page)
        italic_check.setFixedWidth(28)
        italic_check.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        inherits_italic = slot != ("main", "japanese")
        if inherits_italic:
            italic_check.setTristate(True)
            bind(italic_check.setToolTip,
                {
                    ("main", "latin"): "半选表示跟随主文字日文（斜体）。",
                    ("ruby", "japanese"): "半选表示跟随主文字（斜体）。",
                    ("ruby", "latin"): "半选表示跟随注音日文（斜体）。",
                }[(subject, script)]
            )
            italic_check.stateChanged.connect(
                lambda state, field=italic_field:
                host._on_font_italic_state_changed(field, state)
            )
            host._font_italic_checks[slot] = italic_check
        else:
            bind(italic_check.setToolTip, "主文字·日文槽的斜体；其他字体槽默认跟随这里。")
            italic_check.toggled.connect(
                lambda checked: host._update_style(italic=checked)
            )
            host._italic_check = italic_check

        # 运行期间装入的字体（例如用字体加载器临时挂载）不会自动出现在列表里。
        font_row = QWidget(page)
        font_row.setFixedHeight(_COMPACT_CONTROL_HEIGHT)
        font_row_layout = QHBoxLayout(font_row)
        font_row_layout.setContentsMargins(0, 0, 0, 0)
        font_row_layout.setSpacing(4)
        reload_button = ToolButton(FIF.SYNC, font_row)
        reload_button.setFixedSize(_COMPACT_CONTROL_HEIGHT, _COMPACT_CONTROL_HEIGHT)
        icon_tip(reload_button, "重新载入系统字体")
        reload_button.clicked.connect(lambda _checked=False: host._reload_system_fonts())
        font_row_layout.addWidget(font_combo, 1)
        font_row_layout.addWidget(reload_button)
        layout.addWidget(property_field("字体", font_row))
        row = QWidget(page)
        row_layout = QGridLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setHorizontalSpacing(8)
        row_layout.addWidget(property_field("字号", size_spin), 0, 0)
        row_layout.addWidget(property_field("字重", weight_combo), 0, 1)
        italic_control = QWidget(row)
        italic_control.setFixedHeight(_COMPACT_CONTROL_HEIGHT)
        italic_control_layout = QHBoxLayout(italic_control)
        italic_control_layout.setContentsMargins(0, 0, 0, 0)
        italic_control_layout.setSpacing(0)
        italic_control_layout.addWidget(italic_check, 0, Qt.AlignmentFlag.AlignVCenter)
        italic_control_layout.addStretch(1)
        row_layout.addWidget(property_field("斜体", italic_control), 0, 2)
        row_layout.setColumnStretch(0, 1)
        row_layout.setColumnStretch(1, 1)
        layout.addWidget(row)

        embolden_field = f"{attr_prefix}font_embolden_px"
        embolden = WheelFocusedDoubleSpinBox(page)
        embolden.setDecimals(1)
        embolden.setRange(0.0, MAX_FONT_EMBOLDEN_PX)
        embolden.setSingleStep(0.1)
        embolden.setSuffix(" px")
        embolden.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        compact_property_control(embolden)
        bind(embolden.setToolTip, "加粗文字笔画，字重和描边宽度保持不变。设为 0 保留原字形。")
        embolden.valueChanged.connect(lambda value: host._update_style(**{embolden_field: value}))
        host._font_embolden_controls[embolden_field] = embolden
        layout.addWidget(property_field("笔画加粗", embolden))
        embolden_label = {
            ("main", "latin"): "笔画加粗跟随主文字日文",
            ("ruby", "japanese"): "笔画加粗按字号跟随主文字",
            ("ruby", "latin"): "笔画加粗按字号跟随注音日文",
        }.get(slot)
        if embolden_label is not None:
            follow = caption(CheckBox(embolden_label, page))
            follow.setChecked(True)
            embolden.setEnabled(False)
            follow.toggled.connect(
                lambda checked: host._on_font_embolden_follow_toggled(embolden_field, checked)
            )
            host._font_embolden_follow_checks[embolden_field] = follow
            layout.addWidget(follow)

        if subject == "ruby":
            # 比例模式：注音字号 = 主字号 × 百分比，角色换主字号时注音连同
            # 跟随主文字的描边、阴影、发光一起等比变化；固定字号输入框置灰。
            ratio_row = QWidget(page)
            ratio_layout = QHBoxLayout(ratio_row)
            ratio_layout.setContentsMargins(0, 0, 0, 0)
            ratio_layout.setSpacing(8)
            ratio_check = caption(CheckBox("字号按主文字比例", ratio_row))
            pct_spin = self._spin_factory(1, RUBY_FONT_SIZE_PCT_MAX, suffix=" %")
            pct_spin.setValue(75)
            pct_spin.setEnabled(False)
            if script == "japanese":
                bind(ratio_check.setToolTip,
                     "勾选后注音字号按主文字字号的百分比换算，角色改主字号时注音、"
                     "以及跟随主文字的描边、阴影、发光一起等比缩放。")
                bind(pct_spin.setToolTip, "注音字号占主文字字号的百分比。")
                host._ruby_font_size_ratio_check = ratio_check
                host._ruby_font_size_pct_spin = pct_spin
            else:
                bind(ratio_check.setToolTip,
                     "勾选后注音英数字号按主文字字号的百分比换算，角色改主字号时一起"
                     "等比缩放；此时不再跟随注音日文字号。")
                bind(pct_spin.setToolTip, "注音英数字号占主文字字号的百分比。")
                host._ruby_latin_font_size_ratio_check = ratio_check
                host._ruby_latin_font_size_pct_spin = pct_spin
            ratio_check.toggled.connect(
                lambda checked, current_slot=slot:
                host._on_ruby_font_size_ratio_toggled(current_slot, checked)
            )
            pct_spin.valueChanged.connect(
                lambda value, current_slot=slot:
                host._on_ruby_font_size_pct_changed(current_slot, value)
            )
            if not hasattr(host, "_ruby_font_size_ratio_controls"):
                host._ruby_font_size_ratio_controls = {}
            host._ruby_font_size_ratio_controls[slot] = (ratio_check, pct_spin)
            ratio_layout.addWidget(ratio_check, 1)
            ratio_layout.addWidget(pct_spin, 1)
            layout.addWidget(ratio_row)

        if script == "latin":
            stretch_spin = self._spin_factory(50, 200, suffix=" %")
            stretch_spin.setValue(100)
            bind(stretch_spin.setToolTip, "100% 为字体原宽；小于 100% 压窄，大于 100% 拉宽。")
            if subject == "main":
                host._latin_font_stretch_spin = stretch_spin
                stretch_spin.valueChanged.connect(
                    lambda value: host._update_style(latin_font_stretch_pct=value)
                )
            else:
                host._ruby_latin_font_stretch_spin = stretch_spin
                stretch_spin.valueChanged.connect(
                    lambda value: host._update_style(
                        ruby_latin_font_stretch_pct=value
                    )
                )
            layout.addWidget(property_field("字形宽度", stretch_spin))

        # 英数字号本来就有"0 = 跟随上一级"的语义，但它藏在一个数字里，改了日文
        # 字号还得记得回来把英数也改一遍。这里把它摆成一个勾选框，且默认勾上。
        follow_label = {
            ("main", "latin"): "字号跟随主文字日文",
            ("ruby", "latin"): "字号跟随注音日文",
        }.get((subject, script))
        if follow_label is not None:
            follow_check = caption(CheckBox(follow_label, page))
            follow_check.setChecked(True)
            bind(follow_check.setToolTip, "勾选后，改日文字号时英数字号跟着一起变。")
            follow_check.toggled.connect(
                lambda checked, current_slot=slot:
                host._on_font_size_follow_toggled(current_slot, checked)
            )
            host._font_size_follow_checks[slot] = follow_check
            layout.addWidget(follow_check)

        # 字重同理：英数字重下拉虽有"（0）= 跟随"档，但主文字字重变了它不会
        # 自动跟上（藏在一个数字里）。跟随勾选框默认勾上，取消勾选时把当前
        # 实际生效的字重写死，外观不跳变。
        weight_follow_label = {
            ("main", "latin"): "字重跟随主文字日文",
            ("ruby", "latin"): "字重跟随注音日文",
        }.get((subject, script))
        if weight_follow_label is not None:
            weight_follow_check = caption(CheckBox(weight_follow_label, page))
            weight_follow_check.setChecked(True)
            bind(weight_follow_check.setToolTip, "勾选后，改日文字重时英数字重跟着一起变。")
            weight_follow_check.toggled.connect(
                lambda checked, current_slot=slot:
                host._on_font_weight_follow_toggled(current_slot, checked)
            )
            host._font_weight_follow_checks[slot] = weight_follow_check
            layout.addWidget(weight_follow_check)

        if stroke_parent is not page:
            stroke_width_spin.setParent(stroke_parent)
            stroke2_width_spin.setParent(stroke_parent)
            for control in host._font_stroke_controls[slot]:
                control.hide()
            layout.addStretch(1)
            return page

        stroke_row = QWidget(page)
        stroke_layout = QGridLayout(stroke_row)
        stroke_layout.setContentsMargins(0, 0, 0, 0)
        stroke_layout.setHorizontalSpacing(8)
        stroke_width_widget = property_field("描边宽度", stroke_width_spin)
        stroke2_control = QWidget(stroke_row)
        stroke2_control.setFixedHeight(_COMPACT_CONTROL_HEIGHT)
        stroke2_control_layout = QHBoxLayout(stroke2_control)
        stroke2_control_layout.setContentsMargins(0, 0, 0, 0)
        stroke2_control_layout.setSpacing(2)
        stroke2_control_layout.addWidget(
            stroke2_enabled_check, 0, Qt.AlignmentFlag.AlignVCenter
        )
        stroke2_control_layout.addWidget(
            stroke2_width_spin, 1, Qt.AlignmentFlag.AlignVCenter
        )
        stroke2_widget = property_field("描边 2", stroke2_control)
        setattr(host, f"_{attr_prefix}stroke_width_field", stroke_width_widget)
        setattr(host, f"_{attr_prefix}stroke2_field", stroke2_widget)
        # 兼容现有内部引用；开关与宽度现在属于同一个组合字段。
        setattr(host, f"_{attr_prefix}stroke2_enabled_field", stroke2_widget)
        setattr(host, f"_{attr_prefix}stroke2_width_field", stroke2_widget)
        stroke_layout.addWidget(stroke_width_widget, 0, 0)
        stroke_layout.addWidget(stroke2_widget, 0, 1)
        for column in range(2):
            stroke_layout.setColumnStretch(column, 1)
        layout.addWidget(stroke_row)
        layout.addStretch(1)
        return page
