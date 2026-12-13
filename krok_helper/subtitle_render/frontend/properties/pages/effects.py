"""Effects-property page construction isolated from the property panel host."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    CheckBox,
    LineEdit as FluentLineEdit,
    PushButton as FluentPushButton,
    SegmentedWidget,
    SwitchButton,
)

from krok_helper.subtitle_render.frontend.properties.pages.registry import finish_construction
from krok_helper.subtitle_render.domain.band_presets import BAND_PRESETS
from krok_helper.subtitle_render.domain.effect_catalog import effect_options
from krok_helper.subtitle_render.domain.timing import VISUAL_DIRECTION_DEFAULTS, WIND_DIRECTION_LABELS
from krok_helper.subtitle_render.domain.models import (
    POST_FILTER_CATEGORY_TABS,
    POST_FILTER_GROUPS,
    POST_FILTER_STARBURST_MODES,
    POST_FILTER_TURBULENCE_PRESETS,
    post_filter_selection,
    PARTICLE_SPEED_PCT_MAX,
    PARTICLE_SPEED_PCT_MIN,
    ZOOM_PULSE_PEAK_PCT_DEFAULT,
    ZOOM_PULSE_PEAK_PCT_MAX,
    ZOOM_PULSE_PEAK_PCT_MIN,
)
from krok_helper.subtitle_render.frontend.properties.controls.animation_card import AnimationCardBody
from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import (
    ZoomPulseCurveComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import (
    directional_blur_angle_label,
    install_scanline_blend_hover,
    install_stroke_flash_hover,
    make_effect_preview_combo,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_variants import make_variant_field
from krok_helper.subtitle_render.frontend.properties.controls.grouped_animation_combo import (
    ANIMATION_DIRECTION_TITLES,
    AnimationGroupSpec,
    ENTRY_ANIMATION_GROUPS,
    EXIT_ANIMATION_GROUPS,
    GroupedAnimationComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    CanvasSliderSpinBox,
    WheelFocusedComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.page_navigation import PropertyPageNavigation
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    ResponsiveControlPair,
    ResponsiveFieldGrid,
    ResponsivePropertyPair,
    compact_property_control,
    property_field,
    property_section,
)
from krok_helper.subtitle_render.frontend.properties.pages.timing import timing_spin
from krok_helper.subtitle_render.frontend.properties.controls.lit_bpm import LitBpmControls
from krok_helper.subtitle_render.frontend.properties.band_preview_dialog import LineBandRealPreview
from krok_helper.subtitle_render.frontend.properties.controls.widgets import (
    LineBandCapPreview,
    SubGroup,
)
from ..text import add_choice, bind, caption, t


ENTRY_ANIMATION_OPTIONS = effect_options("entry")

EXIT_ANIMATION_OPTIONS = effect_options("exit")

FX_PARTICLE_OPTIONS = (
    ("无", "none"),
    ("星光闪烁", "sparkle"),
    ("涟漪光环", "ripple"),
)

FX_SING_OPTIONS = effect_options("sing_fx")

FX_PARTICLE_COLOR_MODE_OPTIONS = (
    ("默认颜色", "sakura"),
    ("单独颜色", "color"),
    ("跟随字体·前后各一", "follow_mix"),
    ("跟随字体·走字前", "follow_before"),
    ("跟随字体·走字后", "follow_after"),
    ("复用配色方案", "role"),
)

FX_PARTICLE_LAYER_OPTIONS = (
    ("仅实色", "solid"),
    ("+描边", "stroke"),
    ("+装饰", "decor"),
    ("全有", "all"),
)

SCANLINE_EFFECT_OPTIONS = effect_options("scanline_effect")

SCANLINE_SHAPE_OPTIONS = (
    ("普通高亮", "band"),
    ("能量脉冲", "energy_pulse"),
    ("烈焰棒", "flame"),
    ("水泡", "bubble"),
    ("自定义图片", "image"),
)

PARTICLE_TARGET_OPTIONS = (
    ("入退场动画", "anim"),
    ("唱字装饰粒子", "sing"),
    ("扫字线特效", "scanline"),
)

PARTICLE_TARGET_FIELDS: dict[str, dict[str, str | None]] = {
    "anim": {
        "mode": "anim_fx_color_mode",
        "color": "anim_fx_color",
        "color2": "anim_fx_color2",
        "layers": "anim_fx_color_layers",
        "role": "anim_fx_role_name",
        "size": "anim_fx_size_em",
        "count": None,
        "speed": "anim_fx_speed_pct",
        "life_mode": None,
        "life_min": None,
        "life_max": None,
    },
    "sing": {
        "mode": "fx_particle_color_mode",
        "color": "fx_particle_color",
        "color2": "fx_particle_color2",
        "layers": "fx_particle_color_layers",
        "role": "fx_particle_role_name",
        "size": "fx_particle_size_em",
        "count": "fx_particle_count",
        "speed": "fx_particle_speed_pct",
        "life_mode": "fx_particle_life_mode",
        "life_min": "fx_particle_life_min_ms",
        "life_max": "fx_particle_life_max_ms",
    },
    "scanline": {
        "mode": "scanline_effect_color_mode",
        "color": "scanline_effect_color",
        "color2": "scanline_effect_color2",
        "layers": "scanline_effect_color_layers",
        "role": "scanline_effect_role_name",
        "size": "scanline_effect_size_pct",
        "count": "scanline_effect_count",
        "speed": "scanline_effect_speed_pct",
        "life_mode": "scanline_effect_life_mode",
        "life_min": "scanline_effect_life_min_ms",
        "life_max": "scanline_effect_life_max_ms",
    },
}

SCANLINE_PARTICLE_COLOR_MODE_OPTIONS = (
    ("特效主题色", "theme"),
) + FX_PARTICLE_COLOR_MODE_OPTIONS

POST_FILTER_TRIGGER_OPTIONS = (
    ("全程", "always"),
    ("仅唱字时", "singing"),
    ("入退场", "transition"),
)

POST_FILTER_PARAM_LABELS: dict[str, str] = {
    "chromatic": "色散角度",
    "wave": "波动频率",
    "turbulence": "扰动范围",
    "glitch": "闪烁节奏",
    "bloom": "柔焦半径",
    "ink_bleed": "洇墨范围",
    "line_boil": "换帧节奏",
    "film_grain": "颗粒大小",
    "tape_distortion": "抖动节奏",
    "directional_blur": "拖尾角度",
    "starburst": "星芒长度",
}


def post_filter_param_label(kind: str, percent: int) -> str:
    """方向性模糊同时显示物理角度，其余滤镜沿用固定参数名。"""
    if kind == "directional_blur":
        return directional_blur_angle_label(percent)
    return t(POST_FILTER_PARAM_LABELS.get(kind, "细节参数"))


def make_post_filter_combo(parent: QWidget, style_provider: Callable):
    """逐行特效和全局属性面板使用同一目录、分类导航和悬停样片。"""
    combo = make_effect_preview_combo("post_filter", parent, style_provider=style_provider)
    compact_property_control(combo)
    tab_labels = dict(POST_FILTER_CATEGORY_TABS)
    for title, members in POST_FILTER_GROUPS:
        combo.add_group(title, members, tab_label=tab_labels[title])
    return combo


def make_post_filter_preset_combo(parent: QWidget, options: dict[str, str]) -> WheelFocusedComboBox:
    combo = WheelFocusedComboBox(parent)
    compact_property_control(combo)
    for key, label in options.items():
        add_choice(combo, label, key)
    return combo


def make_post_filter_sliders(
    spin_factory: Callable[..., Any] = timing_spin,
) -> tuple[CanvasSliderSpinBox, CanvasSliderSpinBox]:
    """全局面板和逐行弹窗共用强度、细节滑条，两处使用相同的百分比范围和提示。"""
    strength = CanvasSliderSpinBox(spin_factory(0, 100, suffix=" %"))
    param = CanvasSliderSpinBox(spin_factory(0, 100, suffix=" %"))
    for control in (strength, param):
        control.set_slider_range(0, 100)
        control.setValue(50)
    bind(strength.setToolTip, "画面后期总体强度（0% = 无效果，100% = 全强度）")
    bind(param.setToolTip, "细节参数随滤镜类型变化。拖尾角度 0% 为水平、25% 为 45°、50% 为竖直；"
        "星芒长度越大，亮点向四个方向延伸越远。扰动范围越大，一起偏移的笔画区域越宽。")
    return strength, param


def _effect_property(label: str, row: QWidget, variant: QWidget | None = None) -> QWidget:
    """标题与控件顶端对齐；相邻列展开变体时，这一列仍保持原来的间距。"""
    field = property_field(label, row)
    field.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
    if variant is not None:
        field.layout().addWidget(variant)
    return field


class EffectsPropertyPageBuilder:
    """Build effect controls while leaving style transitions with the host."""

    def __init__(
        self,
        host: Any,
        *,
        spin_factory: Callable[..., Any] = timing_spin,
        section_factory: Callable[..., Any] = property_section,
    ) -> None:
        self._host = host
        self._spin_factory = spin_factory
        self._section_factory = section_factory

    def make_volume_section(self, *, incremental: bool = False):
        steps = self._make_volume_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_volume_section_steps(self):
        """Build the line-leading volume-bar module as an independent card."""
        host = self._host
        section, layout = self._section_factory("音量柱", switch=True)
        host._volume_section = section
        host._volume_enabled_switch = section.header_switch
        host._volume_enabled_switch.toggled.connect(
            lambda checked: host._update_style(volume_enabled=checked)
        )
        host._volume_group_grids = {}

        def group(
            title: str,
            *,
            collapsed: bool = False,
            min_column_width: int = 135,
            max_columns: int = 4,
        ):
            box = SubGroup(title, collapsed=collapsed, parent=section)
            layout.addWidget(box)
            fields = ResponsiveFieldGrid(
                box,
                min_column_width=min_column_width,
                max_columns=max_columns,
            )
            box.grid.addWidget(fields, 0, 0, 1, 2)
            host._volume_group_grids[title] = fields

            def add(label: str | None, control: QWidget) -> None:
                fields.add_widget(property_field(label, control) if label is not None else control)
            return add

        add = group("时序", max_columns=3)
        self._add_spin(add, "_volume_duration_spin", "持续时间", 0, 60_000, "volume_duration_ms", suffix=" ms")
        self._add_spin(add, "_volume_waiting_time_spin", "结束等待", 0, 60_000, "volume_waiting_time_ms", suffix=" ms")
        self._add_spin(add, "_volume_time_offset_spin", "时间偏移", -60_000, 60_000, "volume_time_offset_ms", suffix=" ms")

        add = group("布局", min_column_width=220, max_columns=2)
        host._volume_appearance_mode_combo = self._combo(
            section,
            (
                ("自动配合字体", "auto"),
                ("复用配色方案", "role"),
                ("自定义", "custom"),
            ),
            "volume_appearance_mode",
        )
        bind(host._volume_appearance_mode_combo.setToolTip, "自动配合字体：整体高度、柱宽按主文字字号推导（比例由「相对字号」"
            "调整）；柱体改用段首行第一个角色的完整装饰管线——填充/渐变、描边"
            "与二重描边、发光/阴影、整字放大动画与该角色同款同比缩放。对应控件"
            "停用并回显推导值，改字号或输出高度后自动跟随；"
            "复用配色方案：大小推导同自动配合字体，但装饰管线固定改用"
            "「配色来源」所选方案（全局默认/「标题」/角色方案）的配色，"
            "不随所在行的角色变化（与扫字线「复用配色方案」同口径）；"
            "自定义：全部参数独立设置")
        add("外观模式", host._volume_appearance_mode_combo)
        host._volume_role_combo = WheelFocusedComboBox(section)
        compact_property_control(host._volume_role_combo)
        bind(host._volume_role_combo.setToolTip, "复用配色方案模式下装饰管线引用的来源（全局默认/「标题」方案或"
            "角色方案）；在「角色」卡片编辑该来源的配色与描边/发光等装饰，"
            "音量柱即可使用渐变/拼色等效果。来源悬空时按「自动配合字体」"
            "口径回退（段首行第一个角色）")
        host._volume_role_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                volume_role_name=host._volume_role_combo.currentData()
            )
        )
        host._volume_role_combo.hide()
        add("配色来源", host._volume_role_combo)
        yield
        self._add_canvas_spin(
            add,
            "_volume_auto_size_ratio_spin",
            "相对字号",
            5,
            300,
            "volume_auto_size_ratio_pct",
            "hard",
            suffix=" %",
        )
        bind(host._volume_auto_size_ratio_spin.setToolTip, "auto/复用配色方案模式下整体高度相对主文字字号的百分比"
            "（默认 50%）；自定义模式下停用")
        self._add_canvas_spin(
            add,
            "_volume_auto_column_ratio_spin",
            "柱宽比例",
            5,
            100,
            "volume_auto_column_ratio_pct",
            "hard",
            suffix=" %",
        )
        bind(host._volume_auto_column_ratio_spin.setToolTip, "auto/复用配色方案模式下柱宽相对整体高度的百分比（默认 25%，"
            "与 N3 默认比例一致）；描边上限随柱宽推导。自定义模式下停用")
        self._add_canvas_spin(add, "_volume_size_spin", "整体高度", 4, 240, "volume_size", "short_quarter", suffix=" px")
        self._add_canvas_spin(add, "_volume_column_width_spin", "柱宽", 1, 120, "volume_column_width", "short_twelfth", suffix=" px")
        self._add_canvas_spin(add, "_volume_column_count_spin", "柱数", 1, 16, "volume_column_count", "hard")
        self._add_canvas_spin(add, "_volume_column_spacing_spin", "柱间距", 0, 120, "volume_column_spacing", "short_twelfth", suffix=" px")
        self._add_canvas_spin(add, "_volume_ratio_spin", "首尾高度比", 1, 20, "volume_ratio", "hard", transform=float)
        yield
        host._volume_align_combo = self._combo(section, (("顶部", 0), ("居中", 1), ("底部", 2)), "volume_align", transform=int)
        add("垂直对齐", host._volume_align_combo)
        offset_base = getattr(host, "_offset_base_px", None)
        self._add_canvas_spin(
            add, "_volume_x_spin", "水平偏移", -100_000, 100_000, "volume_offset_x", "offset_x",
            suffix=" px", transform=offset_base,
        )
        self._add_canvas_spin(
            add, "_volume_y_spin", "垂直偏移", -100_000, 100_000, "volume_offset_y", "offset_y",
            suffix=" px", transform=offset_base,
        )
        add = group("动画", collapsed=True, max_columns=3)
        self._add_spin(add, "_volume_flash_times_spin", "闪烁次数", 1, 20, "volume_flash_times")
        self._add_spin(add, "_volume_flash_duration_spin", "闪烁占比", 0, 100, "volume_flash_duration_ratio", suffix=" %", transform=lambda value: value / 100.0)
        self._add_spin(add, "_volume_transition_ratio_spin", "覆盖过渡", 0, 100, "volume_transition_ratio_pct", suffix=" %")

        yield
        add = group("外观", max_columns=3)
        self._add_spin(add, "_volume_stroke_width_spin", "描边宽度", 0, 40, "volume_stroke_width", suffix=" px")
        self._add_spin(add, "_volume_opacity_spin", "透明度", 0, 100, "volume_opacity_pct", suffix=" %")
        self._add_color(add, "_volume_fill_btn", "柱填充色", "volume_fill_color")
        self._add_color(add, "_volume_stroke_btn", "柱描边色", "volume_stroke_color")
        self._add_color(add, "_volume_overlay_fill_btn", "覆盖填充色", "volume_overlay_fill_color")
        self._add_color(add, "_volume_overlay_stroke_btn", "覆盖描边色", "volume_overlay_stroke_color")
        section.set_expanded(False)
        return section

    def make_lit_section(self, *, incremental: bool = False):
        steps = self._make_lit_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_lit_section_steps(self):
        host = self._host
        section, layout = self._section_factory("指示灯", switch=True)
        host._lit_section = section
        host._lit_enabled_switch = section.header_switch
        host._lit_enabled_switch.toggled.connect(
            lambda checked: host._update_style(
                lit_enabled=checked,
                **(
                    {"lit_style": host._lit_style_combo.currentData() or "circle"}
                    if checked
                    else {}
                ),
            )
        )
        host._lit_group_grids = {}

        def group(
            title: str,
            *,
            collapsed: bool = False,
            min_column_width: int = 135,
            max_columns: int = 4,
        ):
            box = SubGroup(title, collapsed=collapsed, parent=section)
            layout.addWidget(box)
            fields = ResponsiveFieldGrid(
                box,
                min_column_width=min_column_width,
                max_columns=max_columns,
            )
            box.grid.addWidget(fields, 0, 0, 1, 2)
            host._lit_group_grids[title] = fields

            def add(label: str | None, control: QWidget) -> None:
                fields.add_widget(
                    property_field(label, control) if label is not None else control
                )

            return add

        host._lit_style_combo = self._combo(
            section,
            (
                ("圆形", "circle"),
                ("方形", "square"),
                ("圆角", "rounded"),
                ("星型", "star"),
                ("八分音符", "note8"),
                ("十六分音符", "note16"),
                ("组合八分音符", "notepair"),
                ("图片", "image"),
            ),
            "lit_style",
            preview_category="lit_style",
        )
        add = group("布局", min_column_width=220, max_columns=2)
        add("形状", host._lit_style_combo)
        host._lit_image_path_edit = FluentLineEdit(section)
        compact_property_control(host._lit_image_path_edit)
        bind(host._lit_image_path_edit.setPlaceholderText, "形状=图片时的素材文件")
        host._lit_image_path_edit.editingFinished.connect(
            lambda: host._update_style(
                lit_image_path=host._lit_image_path_edit.text().strip()
            )
        )
        host._lit_image_browse_btn = caption(FluentPushButton("浏览...", section))
        host._lit_image_browse_btn.setMinimumHeight(32)
        host._lit_image_browse_btn.clicked.connect(host._choose_lit_image)
        host._lit_image_clear_btn = caption(FluentPushButton("清除", section))
        host._lit_image_clear_btn.setMinimumHeight(32)
        host._lit_image_clear_btn.clicked.connect(host._clear_lit_image)
        lit_image_row = QWidget(section)
        lit_image_layout = QHBoxLayout(lit_image_row)
        lit_image_layout.setContentsMargins(0, 0, 0, 0)
        lit_image_layout.setSpacing(4)
        lit_image_layout.addWidget(host._lit_image_path_edit, 1)
        lit_image_layout.addWidget(host._lit_image_browse_btn)
        lit_image_layout.addWidget(host._lit_image_clear_btn)
        host._lit_image_row = lit_image_row
        add("图片", lit_image_row)
        yield
        host._lit_appearance_mode_combo = self._combo(
            section,
            (
                ("自动配合字体", "auto"),
                ("复用配色方案", "role"),
                ("自定义", "custom"),
            ),
            "lit_appearance_mode",
        )
        bind(host._lit_appearance_mode_combo.setToolTip, "自动配合字体：灯大小按主文字字号推导（比例由「相对字号」调整）；"
            "矢量灯改用段首行第一个角色的完整装饰管线——填充/渐变、描边与"
            "二重描边、发光/阴影与高光取该角色走字后配色并同比缩放，且不跟随"
            "行入退场动画（独立悬浮，靠自身倒计时转场淡出）。对应控件停用并"
            "回显推导值，改字号或输出高度后自动跟随；"
            "复用配色方案：大小推导同自动配合字体，但装饰管线固定改用"
            "「配色来源」所选方案（全局默认/「标题」/角色方案）的配色，"
            "不随所在行的角色变化（与扫字线「复用配色方案」同口径）；"
            "自定义：全部参数独立设置")
        add("外观模式", host._lit_appearance_mode_combo)
        host._lit_role_combo = WheelFocusedComboBox(section)
        compact_property_control(host._lit_role_combo)
        bind(host._lit_role_combo.setToolTip, "复用配色方案模式下装饰管线引用的来源（全局默认/「标题」方案或"
            "角色方案）；在「角色」卡片编辑该来源的配色与描边/发光等装饰，"
            "指示灯即可使用渐变/拼色等效果。来源悬空时按「自动配合字体」"
            "口径回退（段首行第一个角色）")
        host._lit_role_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                lit_role_name=host._lit_role_combo.currentData()
            )
        )
        host._lit_role_combo.hide()
        add("配色来源", host._lit_role_combo)
        yield
        self._add_canvas_spin(
            add,
            "_lit_auto_size_ratio_spin",
            "相对字号",
            5,
            300,
            "lit_auto_size_ratio_pct",
            "hard",
            suffix=" %",
        )
        bind(host._lit_auto_size_ratio_spin.setToolTip, "auto/复用配色方案模式下灯边长相对主文字字号的百分比"
            "（默认 50%）；自定义模式下停用")
        self._add_canvas_spin(add, "_lit_number_spin", "数量", 1, 8, "lit_number", "hard")
        self._add_canvas_spin(add, "_lit_size_spin", "大小", 4, 160, "lit_size", "short_quarter", suffix=" px")
        self._add_canvas_spin(add, "_lit_tracking_spin", "间距", 0, 200, "lit_tracking", "short_twelfth", suffix=" px")
        # 偏移类：输入硬范围刻意放宽（手动输入无实际上下限），滑条给画布
        # 宽/高 ±20% 拖拽范围（见 _refresh_canvas_slider_ranges 的
        # offset_x / offset_y 档，比通用偏移类的 ±10% 更宽），更远的位置
        # 由数值输入完成。存储恒为 1080 基准（同扫字线）：编辑/显示按当前
        # 输出高度换算，提交写回基准值（_Host 桩无换算方法时按原值提交）。
        offset_base = getattr(host, "_offset_base_px", None)
        self._add_canvas_spin(
            add, "_lit_x_spin", "水平偏移", -100_000, 100_000, "lit_offset_x", "offset_x",
            suffix=" px", transform=offset_base,
        )
        self._add_canvas_spin(
            add, "_lit_y_spin", "垂直偏移", -100_000, 100_000, "lit_offset_y", "offset_y",
            suffix=" px", transform=offset_base,
        )

        yield
        add = group("时序", max_columns=3)
        self._add_spin(add, "_lit_duration_spin", "持续时间", 0, 60_000, "signals_duration_ms", suffix=" ms")
        self._add_spin(add, "_lit_waiting_time_spin", "结束等待", 0, 60_000, "lit_waiting_time_ms", suffix=" ms")
        self._add_spin(add, "_lit_time_offset_spin", "时间偏移", -60_000, 60_000, "lit_time_offset_ms", suffix=" ms")
        host._lit_bpm_controls = LitBpmControls(section)
        host._lit_bpm_controls.edited.connect(
            lambda enabled, bpm: host._update_style(lit_bpm_enabled=enabled, lit_bpm=bpm)
        )
        layout.addWidget(host._lit_bpm_controls)
        yield
        add = group("外观", max_columns=4)
        self._add_color(add, "_lit_fill_btn", "填充颜色", "lit_fill_color")
        self._add_color(add, "_lit_stroke_btn", "描边颜色", "lit_stroke_color")
        self._add_spin(add, "_lit_stroke_width_spin", "描边宽度", 0, 40, "lit_stroke_width", suffix=" px")
        self._add_spin(add, "_lit_opacity_spin", "透明度", 0, 100, "lit_opacity_pct", suffix=" %")
        self._add_spin(add, "_lit_edge_brightness_spin", "高光亮度", 0, 100, "lit_edge_brightness_pct", suffix=" %")
        self._add_spin(add, "_lit_stroke_soften_spin", "描边柔化", 0, 40, "lit_stroke_soften", suffix=" px")
        host._lit_shadow_check = caption(CheckBox("启用", section))
        host._lit_shadow_check.toggled.connect(
            lambda checked: host._update_style(lit_shadow=checked)
        )
        add("阴影", host._lit_shadow_check)

        add = group("转场", collapsed=True, min_column_width=220, max_columns=2)
        host._lit_transition_mode_combo = self._combo(
            section,
            (("无", "none"), ("淡入淡出", "fade"), ("滑动", "slide")),
            "lit_transition_mode",
            preview_category="lit_transition_mode",
        )

        def _lit_transition_mode_changed(_index: int) -> None:
            if host._lit_transition_mode_combo.currentData() != "slide":
                return
            # 滑动距离为 0 时只剩透明度变化（视觉上与淡入淡出无异），
            # 切到滑动时自动补一个可见的默认位移。
            if int(host._lit_transition_distance_spin.value()) == 0:
                host._update_style(lit_transition_distance=24)

        host._lit_transition_mode_combo.currentIndexChanged.connect(
            _lit_transition_mode_changed
        )
        add("类型", host._lit_transition_mode_combo)
        self._add_spin(add, "_lit_transition_ratio_spin", "时长比例", 0, 100, "lit_transition_ratio_pct", suffix=" %")
        self._add_spin(add, "_lit_transition_angle_spin", "角度", -360, 360, "lit_transition_angle_deg", suffix=" °")
        self._add_canvas_spin(add, "_lit_transition_distance_spin", "距离", 0, 800, "lit_transition_distance", "short", suffix=" px")

        section.set_expanded(False)
        return section

    def make_animation_section(self, *, incremental: bool = False):
        steps = self._make_animation_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_animation_section_steps(self):
        host = self._host
        # 此处共用一组样式控件；扫字线和粒子设置分别挂到自己的卡片。
        section, layout = self._section_factory("入退场/唱字动画")
        host._scanline_section, host._scanline_layout = self._section_factory(
            "扫字线", switch=True
        )
        host._scanline_enabled_switch = host._scanline_section.header_switch
        bind(host._scanline_enabled_switch.setToolTip, "扫字线总开关：开启后按下方范围在唱字锋面叠加高亮；"
            "与音量柱/形状指示灯一样独立于唱字动画档位")
        host._scanline_enabled_switch.toggled.connect(
            lambda checked: host._update_style(scanline_enabled=checked)
        )
        host._particle_section, host._particle_layout = self._section_factory("粒子设置")
        host._entry_anim_combo = self._animation_combo(
            section,
            ENTRY_ANIMATION_OPTIONS,
            "entry_anim",
            groups=ENTRY_ANIMATION_GROUPS,
        )
        host._entry_lead_spin = self._spin_factory(0, 3000, suffix=" ms")
        host._entry_lead_spin.valueChanged.connect(
            lambda value: host._update_style(entry_lead_ms=value)
        )
        host._entry_animation_row = self._animation_row(
            section,
            host._entry_anim_combo,
            host._entry_lead_spin,
            "入场动画时长",
        )
        entry_field = _effect_property(
            "入场动画 / 时长", host._entry_animation_row,
            make_variant_field(host._entry_anim_combo, "entry"),
        )

        host._exit_anim_combo = self._animation_combo(
            section,
            EXIT_ANIMATION_OPTIONS,
            "exit_anim",
            groups=EXIT_ANIMATION_GROUPS,
        )
        host._exit_fade_spin = self._spin_factory(0, 3000, suffix=" ms")
        host._exit_fade_spin.valueChanged.connect(
            lambda value: host._update_style(exit_fade_ms=value)
        )
        host._exit_animation_row = self._animation_row(
            section,
            host._exit_anim_combo,
            host._exit_fade_spin,
            "退场动画时长",
        )
        exit_field = _effect_property(
            "退场动画 / 时长", host._exit_animation_row,
            make_variant_field(host._exit_anim_combo, "exit"),
        )
        # 每个效果、每个阶段保留自己的方向，隐藏输入框不会清空另一项已选的值。
        direction_options = tuple((label, key) for key, label in WIND_DIRECTION_LABELS.items())
        host._animation_direction_combos = {}
        host._animation_direction_fields = {}
        for name, title in ANIMATION_DIRECTION_TITLES.items():
            combo = self._animation_combo(section, direction_options, name)
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(VISUAL_DIRECTION_DEFAULTS[name]))
            field = property_field(title, combo)
            field.hide()
            host._animation_direction_combos[name] = combo
            host._animation_direction_fields[name] = field
        # 原风化退场控件仍可由旧的属性面板调用方定位。
        host._wind_direction_combo = host._animation_direction_combos["wind_exit_direction"]
        host._wind_direction_field = host._animation_direction_fields["wind_exit_direction"]
        bind(host._wind_direction_combo.setToolTip, "选择退场时笔画碎屑飘向的方向。")

        host._karaoke_anim_combo = make_effect_preview_combo(
            "karaoke_anim",
            section,
            style_provider=lambda: getattr(host, "_style", None),
        )
        compact_property_control(host._karaoke_anim_combo)
        for label, value in (
            ("无", "none"),
            ("无 Wipe", "no_wipe"),
            ("utopia", "utopia"),
            ("整字放大", "zoom_pulse"),
        ):
            add_choice(host._karaoke_anim_combo, label, value)
        bind(host._karaoke_anim_combo.setToolTip, "控制歌词正在着色时的逐字动画；旧项目的 Utopia 入退场会自动兼容。"
            "扫字线由下方独立扫字线总开关控制，可叠加在任意唱字动画上；"
            "整字放大在唱字期间持续放大、唱字结束后缓慢缩回")
        host._karaoke_anim_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                karaoke_anim=host._karaoke_anim_combo.currentData()
            )
        )

        host._reverse_karaoke_anim_combo = make_effect_preview_combo(
            "reverse_karaoke_anim",
            section,
            style_provider=lambda: getattr(host, "_style", None),
            inherit_key_provider=lambda: str(
                host._karaoke_anim_combo.currentData() or "none"
            ),
        )
        compact_property_control(host._reverse_karaoke_anim_combo)
        for label, value in (
            ("跟随唱字特效", "inherit"),
            ("Wipe", "none"),
            ("无 Wipe", "no_wipe"),
            ("Utopia", "utopia"),
            ("整字放大", "zoom_pulse"),
        ):
            add_choice(host._reverse_karaoke_anim_combo, label, value)
        bind(host._reverse_karaoke_anim_combo.setToolTip, "仅对标记为反向唱字的歌词行生效；扫字线在下方扫字线配置里用"
            "「应用于反向唱字特效」控制")
        host._reverse_karaoke_anim_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                reverse_karaoke_anim=host._reverse_karaoke_anim_combo.currentData()
            )
        )
        yield
        host._scanline_scope_pill = PropertyPageNavigation(host._scanline_section, compact=True)
        for label, scope in (
            ("仅正向", "forward"),
            ("仅反向", "reverse"),
            ("全部", "both"),
        ):
            host._scanline_scope_pill.addItem(scope, label)
        host._scanline_scope_pill.setCurrentItem("forward")
        bind(host._scanline_scope_pill.setToolTip, "扫字线应用范围：仅正向=普通唱字行；仅反向=只给反向唱字行；"
            "全部=两者都应用")
        host._scanline_scope_pill.currentItemChanged.connect(
            lambda scope: host._update_style(
                scanline_forward_enabled=scope in {"forward", "both"},
                scanline_reverse_enabled=scope in {"reverse", "both"},
            )
        )
        host._scanline_blend_pill = PropertyPageNavigation(host._scanline_section, compact=True)
        for label, blend in (
            ("正常", "normal"),
            ("滤色", "screen"),
            ("叠加", "add"),
        ):
            host._scanline_blend_pill.addItem(blend, label)
        host._scanline_blend_pill.setCurrentItem("normal")
        bind(host._scanline_blend_pill.setToolTip, "扫字线高亮带与底层文字的混合模式（仅作用于字形内部，透明导出安全）："
            "正常=普通覆盖；滤色=只提亮不压暗、保留渐变与图片纹理；"
            "叠加=线性减淡增强高光")
        host._scanline_blend_pill.currentItemChanged.connect(
            lambda mode: host._update_style(scanline_blend_mode=mode)
        )
        host._scanline_blend_hover_filter = install_scanline_blend_hover(
            host._scanline_blend_pill,
            style_provider=lambda: getattr(host, "_style", None),
        )
        host._scanline_mode_combo = WheelFocusedComboBox(host._scanline_section)
        compact_property_control(host._scanline_mode_combo)
        for label, value in (
            ("默认颜色", "default"),
            ("单独颜色", "color"),
            ("底色发光", "brighten"),
            ("跟随字体·走字前", "follow_before"),
            ("跟随字体·走字后", "follow_after"),
            ("复用配色方案", "role"),
        ):
            add_choice(host._scanline_mode_combo, label, value)
        bind(host._scanline_mode_combo.setToolTip, "默认颜色：稳定回到出厂火色/水蓝，忽略单独颜色残留；"
            "单独颜色：外沿/水泡主色用设定色，内焰与火芯自动提亮；"
            "选纯白就渲染纯白，不会套用默认色；"
            "底色发光：保留锋面两侧原有前后色的色相和饱和度，只提高 HSV 明度；"
            "跟随字体·走字前/后：与底色发光同一通路，但整条高亮带固定用当前行"
            "实际配色的走字前/走字后颜色（可再提亮，0 = 原色）；"
            "复用配色方案：整条高亮带用所选来源（全局默认/「标题」/角色方案）"
            "「走字后-主文字」的填充，渐变/拼色取首尾色、图片取平均色")
        host._scanline_mode_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                scanline_mode=host._scanline_mode_combo.currentData()
            )
        )
        host._scanline_role_combo = WheelFocusedComboBox(host._scanline_section)
        compact_property_control(host._scanline_role_combo)
        bind(host._scanline_role_combo.setToolTip, "复用配色方案模式下引用的来源（全局默认/「标题」方案或角色方案）；"
            "在「角色」卡片编辑该来源「走字后-主文字」的填充方式，"
            "扫字线即可使用渐变/拼色等效果")
        host._scanline_role_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                scanline_role_name=host._scanline_role_combo.currentData()
            )
        )
        host._scanline_width_spin = self._spin_factory(1, 400, suffix=" px")
        bind(host._scanline_width_spin.setToolTip, "扫字线高亮带宽度（以走字锋面为中心）")
        host._scanline_width_spin.valueChanged.connect(
            lambda value: host._update_style(
                scanline_width_px=host._scanline_base_px(value)
            )
        )
        host._scanline_glow_spin = self._spin_factory(0, 200, suffix=" px")
        bind(host._scanline_glow_spin.setToolTip, "扫字线字形内柔化范围；半径越大边缘越柔和，不会向字形外扩散")
        host._scanline_glow_spin.valueChanged.connect(
            lambda value: host._update_style(
                scanline_glow_px=host._scanline_base_px(value)
            )
        )
        host._scanline_brightness_spin = self._spin_factory(0, 100, suffix=" %")
        bind(host._scanline_brightness_spin.setToolTip, "底色发光/跟随字体的亮度提升程度；0 = 不提亮（跟随字体时为原色），"
            "100 = 提到纯白")
        host._scanline_brightness_spin.valueChanged.connect(
            lambda value: host._update_style(scanline_brightness_pct=value)
        )
        host._scanline_color_btn = host._color_button(
            "scanline_color", getattr(host._style, "scanline_color", "#FFFFFF")
        )
        bind(host._scanline_color_btn.setToolTip, "单独颜色：柱体外沿/水泡主色取此色，内焰与火芯自动提亮；"
            "选纯白就是纯白，不再套用默认火色/水蓝。要回到出厂色请把"
            "左侧模式切到「默认颜色」。")
        host._scanline_row = self._scanline_param_row(
            host._scanline_section,
            host._scanline_mode_combo,
            host._scanline_width_spin,
            host._scanline_color_btn,
            host._scanline_brightness_spin,
            host._scanline_role_combo,
            host._scanline_glow_spin,
        )
        host._scanline_shape_combo = self._combo(
            host._scanline_section,
            SCANLINE_SHAPE_OPTIONS,
            "scanline_shape",
            preview_category="scanline_shape",
        )
        bind(host._scanline_shape_combo.setToolTip, "替换普通高亮带的锋面形态（只在唱字/反向唱字选择扫字线档位时"
            "显示）；能量脉冲=锋面经过时笔画局部鼓起并恢复。烈焰棒、水泡和图片用于横排。"
            "烈焰棒=扫字线本体变成高度固定的发光火棒，"
            "呼吸只改外圈绕柱半径，火舌围绕柱体旋转；水泡=从锋面底部冒出"
            "镂空水泡，中心浅蓝光柱把水泡分成前后两层，并保留一条高亮扫字线；"
            "自定义图片=在走字锋面叠加自己的图片素材（支持 GIF/动图 WebP 等"
            "含透明的动图，逐帧播放；默认锚点为锋面 + 主文字垂直中心，可用"
            "下方偏移微调；是否保留普通高亮带、取色层级装饰在该形态的专属"
            "配置组里设置，素材缺失自动回退普通高亮）。"
            "烈焰棒/水泡沿用上方扫字线颜色方案：默认颜色=出厂火色/水蓝，"
            "单独颜色=外沿取所选色、内焰/火芯自动提亮，复用配色方案=取来源"
            "渐变/拼色首尾色，图片填充取平均色。形态与下方「扫字线特效」粒子"
            "可同时使用。上方「柔化半径」只对普通高亮生效")
        host._scanline_effect_combo = self._combo(
            host._scanline_section,
            SCANLINE_EFFECT_OPTIONS,
            "scanline_effect",
            preview_category="scanline_effect",
        )
        bind(host._scanline_effect_combo.setToolTip, "沿扫字线锋面发射装饰粒子。唱字或反向唱字选择扫字线档位时可用，"
            "Skia 的竖排高亮带也可用。樱花、羽毛、雪花、星光和音符"
            "从锋面向后飘出，越晚出生的粒子越靠近当前走字位置，换字后继续"
            "拖尾。颜色/尺寸/数量在下方「粒子设置对象」切到「扫字线特效」"
            "编辑，与入退场、唱字装饰粒子彻底解耦")
        host._scanline_effect_row = host._scanline_effect_combo
        yield
        host._zoom_pulse_curve_combo = ZoomPulseCurveComboBox(section)
        compact_property_control(host._zoom_pulse_curve_combo)
        for label, value in (
            ("0级（线性）", 0),
            ("1级（匀速·默认）", 1),
            ("2级（稍快）", 2),
            ("3级（较快）", 3),
            ("4级（快）", 4),
            ("5级（极快）", 5),
        ):
            add_choice(host._zoom_pulse_curve_combo, label, value)
        bind(host._zoom_pulse_curve_combo.setToolTip, "整字放大速度等级：0=线性（匀速放大缩小）；1~5 为缓出/缓入曲线阶数，"
            "等级越高放大越快贴近峰值、在峰值附近停留越久（默认 1，"
            "画面与 0 级相同；觉得放大拖沓可调高）")
        host._zoom_pulse_curve_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                zoom_pulse_curve_level=host._zoom_pulse_curve_combo.currentData()
            )
        )
        # 整字放大倍数：与粒子速度同款 slider + 数值输入复合控件（项目内
        # 特效模块的惯用口径）。百分比 100~200（100 = 不放大，200 = 2.00×），
        # 默认 125 = 历史 1.25×；滑条线性等距，与 style 字段 1:1 对应。
        host._zoom_pulse_peak_control = CanvasSliderSpinBox(
            self._spin_factory(
                ZOOM_PULSE_PEAK_PCT_MIN,
                ZOOM_PULSE_PEAK_PCT_MAX,
                suffix=" %",
            )
        )
        host._zoom_pulse_peak_control.set_slider_range(
            ZOOM_PULSE_PEAK_PCT_MIN, ZOOM_PULSE_PEAK_PCT_MAX
        )
        # spin 工厂初值钳在下限（100），构造期先摆到默认 125（此刻尚未
        # 接线，不会触发样式编辑；首次 set_style 仍会正常同步）。
        host._zoom_pulse_peak_control.blockSignals(True)
        try:
            host._zoom_pulse_peak_control.setValue(ZOOM_PULSE_PEAK_PCT_DEFAULT)
        finally:
            host._zoom_pulse_peak_control.blockSignals(False)
        bind(host._zoom_pulse_peak_control.setToolTip, "整字放大倍数：唱字期间缓出放大到的目标倍数（100% = 不放大，"
            "200% = 2.00×，默认 125% = 历史固定 1.25×）。唱字结束后仍按"
            "固定 300ms 从峰值缩回原大；「整字放大速度等级」控制逼近峰值的"
            "快慢，本值控制峰值本身。此偏好改一次一直沿用：之后新建的工程"
            "默认采用；已有工程保留各自保存的倍数，打开它们也不会冲掉这份"
            "记忆")
        host._zoom_pulse_peak_control.valueChanged.connect(
            lambda value: host._update_style(zoom_pulse_peak_pct=value)
        )
        host._wipe_feather_control = CanvasSliderSpinBox(
            self._spin_factory(0, 120, suffix=" px")
        )
        host._wipe_feather_control.set_slider_range(0, 120)
        bind(host._wipe_feather_control.setToolTip, "未唱→已唱走字交界的软边过渡宽度：0 px = 经典硬切，"
            "调大后走字前后的切换边界呈平滑羽化过渡（「无 Wipe」模式下不生效）")
        host._wipe_feather_control.valueChanged.connect(
            lambda value: host._update_style(
                wipe_feather_px=host._scanline_base_px(value)
            )
        )
        host._zoom_pulse_curve_combo.set_peak_pct_provider(
            lambda: int(host._zoom_pulse_peak_control.value())
        )
        host._zoom_pulse_curve_combo.set_style_provider(
            lambda: getattr(host, "_style", None)
        )
        host._stroke_flash_check = caption(CheckBox("启用", section))
        bind(host._stroke_flash_check.setAccessibleName, "启用唱字闪光")
        bind(host._stroke_flash_check.setToolTip, "正文和注音会在各自起唱时以所选颜色闪光，约 240 毫秒后淡出")
        host._stroke_flash_color_btn = host._global_color_button("stroke_flash_color", host._style.stroke_flash_color)
        bind(host._stroke_flash_color_btn.setAccessibleName, "闪光颜色")
        host._stroke_flash_strength = CanvasSliderSpinBox(self._spin_factory(0, 100, suffix=" %"))
        bind(host._stroke_flash_strength.setAccessibleName, "闪光强度")
        host._stroke_flash_strength.set_slider_range(0, 100)
        bind(host._stroke_flash_strength.setToolTip, "调节闪光强度，0% 为完全透明")
        host._stroke_flash_strength.valueChanged.connect(
            lambda value: host._update_style(stroke_flash_strength_pct=value)
        )
        host._stroke_flash_check.toggled.connect(host._stroke_flash_strength.setEnabled)
        host._stroke_flash_hover_filter = install_stroke_flash_hover(
            host._stroke_flash_check,
            style_provider=lambda: getattr(host, "_style", None),
        )
        host._stroke_flash_check.toggled.connect(
            lambda checked: host._update_style(karaoke_stroke_flash=checked)
        )

        yield
        host._fx_sing_combo = self._combo(
            host._particle_section,
            FX_SING_OPTIONS,
            "sing_fx",
            preview_category="sing_fx",
        )
        bind(host._fx_sing_combo.setToolTip, "唱字装饰粒子：唱到哪个字就在那个字上生效——星光闪烁=按伪随机"
            "位置冒星、音符飘出=自字框升起、涟漪光环=每字两圈细环扩散"
            "（随机位置/大小/时机）")
        host._fx_target_pill = PropertyPageNavigation(section, compact=True)
        for label, target_key in PARTICLE_TARGET_OPTIONS:
            host._fx_target_pill.addItem(target_key, label)
        host._fx_target_pill.setCurrentItem("sing")
        bind(host._fx_target_pill.setToolTip, "粒子设置对象：切换下方颜色/尺寸/数量设置作用于哪一类粒子。"
            "入退场动画 / 唱字装饰粒子 / 扫字线特效各自独立保存，互不影响")
        host._fx_target_pill.currentItemChanged.connect(
            host._on_fx_target_changed
        )
        host._fx_particle_mode_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_particle_mode_combo)
        for label, value in FX_PARTICLE_COLOR_MODE_OPTIONS:
            add_choice(host._fx_particle_mode_combo, label, value)
        bind(host._fx_particle_mode_combo.setToolTip, "当前粒子设置对象的颜色模式：默认颜色=按档位/粒子类型的默认双色；"
            "单独颜色=颜色一/颜色二双色槽随机混发（两色相同为单色）；"
            "跟随字体·前后各一=所在行实际配色的走字前/后主文字实色双色随机混发"
            "（渐变/拼色取平均色）；"
            "跟随字体·走字前/后=取所在行实际配色的走字前/走字后主文字"
            "完整装饰（渐变/描边按取色层级下发，渐变/拼色取平均色仅作回退）；"
            "复用配色方案=用所选来源（全局默认/「标题」/角色方案）的配色。"
            "扫字线特效额外提供「特效主题色」档（樱花粉/羽毛白/雪花蓝白/"
            "星光金/音符白粉）")
        host._fx_particle_mode_combo.currentIndexChanged.connect(
            lambda _index: host._on_fx_color_mode_changed(
                host._fx_particle_mode_combo.currentData()
            )
        )
        host._fx_particle_role_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_particle_role_combo)
        bind(host._fx_particle_role_combo.setToolTip, "「复用配色方案」模式下粒子引用的来源（全局默认/「标题」方案或"
            "角色方案）；在「角色」卡片编辑该来源「走字后-主文字」的填充方式，"
            "渐变/拼色折算为平均色")
        host._fx_particle_role_combo.currentIndexChanged.connect(
            lambda _index: host._on_fx_role_name_changed(
                host._fx_particle_role_combo.currentData()
            )
        )
        host._fx_particle_layers_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_particle_layers_combo)
        for label, value in FX_PARTICLE_LAYER_OPTIONS:
            add_choice(host._fx_particle_layers_combo, label, value)
        bind(host._fx_particle_layers_combo.setToolTip, "取色层级（仅对从配色方案取色的四档生效：跟随字体·走字前/"
            "走字后/前后各一、复用配色方案）：仅实色=只取该态主文字色，"
            "粒子呈纯色剪影（默认）；+描边=按角色方案的描边栈（方案启用"
            "二重描边时一起加）、不加装饰；+装饰=不加描边、仅加装饰层；"
            "全有=描边栈 + 装饰层，完全按角色方案。装饰层随角色方案的"
            "装饰设置（阴影/发光）走；改一次一直沿用")
        host._fx_particle_layers_combo.currentIndexChanged.connect(
            lambda _index: host._on_fx_layers_changed(
                host._fx_particle_layers_combo.currentData()
            )
        )
        host._fx_size_spin = self._spin_factory(5, 200, suffix=" %")
        bind(host._fx_size_spin.setToolTip, "当前粒子设置对象的尺寸（相对主字号的百分比）；入退场目标下"
            "作用于入退场动画粒子，扫字线目标下作用于扫字线粒子特效")
        host._fx_size_spin.valueChanged.connect(
            lambda value: host._on_fx_size_changed(value)
        )
        host._fx_count_spin = self._spin_factory(1, 64, suffix=" 个")
        bind(host._fx_count_spin.setToolTip, "当前粒子设置对象的每字数量；入退场动画粒子数量固定为 14，"
            "目标为入退场时控件停用但保持显示")
        host._fx_count_spin.valueChanged.connect(
            lambda value: host._on_fx_count_changed(value)
        )
        # 粒子速度调整：项目内通用的 slider + 输入框复合控件。输入范围
        # -1000%~1000%，0 为原速；滑条按百分比等距、速度按对数轴等比变化
        # （负值减速、正值加速），与 style 字段 1:1 对应，不做额外换算。
        host._fx_speed_control = CanvasSliderSpinBox(
            self._spin_factory(
                PARTICLE_SPEED_PCT_MIN,
                PARTICLE_SPEED_PCT_MAX,
                suffix=" %",
            )
        )
        host._fx_speed_control.set_slider_range(
            PARTICLE_SPEED_PCT_MIN, PARTICLE_SPEED_PCT_MAX
        )
        bind(host._fx_speed_control.setToolTip, "当前粒子设置对象的速度调整：负值减速、0 为原速、正值加速。"
            "百分比走对数轴（速度倍率 = 10^(百分比/1000)）："
            "±250% ≈ 1.78×/0.56×，±500% ≈ 3.16×/0.32×，"
            "±1000% = 10×/0.1×，0% 恰在滑条正中。"
            "粒子自身的运动以及 burst 内部的发射间隔（如涟漪三圈环的"
            "错峰）都会同步缩放，密度观感不随速度突变；"
            "逐字错峰与入场提前量仍跟文字时间轴，不随速度变化。"
            "使用原有效果时淡出也随速度缩放；自定义寿命时由寿命设置控制淡出。"
            "入退场动画 / 唱字装饰粒子 / 扫字线特效各自独立保存，"
            "GPU 预览与 CPU/GPU 导出同口径")
        host._fx_speed_control.valueChanged.connect(host._on_fx_speed_changed)
        host._fx_life_mode_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_life_mode_combo)
        for label, value in (("使用原有效果", "auto"), ("固定值", "fixed"), ("区间值", "range")):
            add_choice(host._fx_life_mode_combo, label, value)
        bind(host._fx_life_mode_combo.setToolTip, "设置唱字装饰或扫字线粒子出生后的寿命，运动与淡出随寿命延展。入退场、火焰、闪电、涟漪和爪印不适用；使用原有效果保持旧工程画面。")
        host._fx_life_mode_combo.currentIndexChanged.connect(
            lambda _index: host._on_fx_life_mode_changed(host._fx_life_mode_combo.currentData())
        )
        host._fx_life_min_spin = self._spin_factory(50, 10000, suffix=" ms")
        host._fx_life_max_spin = self._spin_factory(50, 10000, suffix=" ms")
        bind(host._fx_life_min_spin.setToolTip, "固定值模式为每颗粒子的寿命；区间值模式为最短寿命。")
        bind(host._fx_life_max_spin.setToolTip, "区间值模式下每颗粒子在最短和最长寿命之间稳定随机取值。")
        host._fx_life_min_spin.valueChanged.connect(lambda value: host._on_fx_life_value_changed("min", value))
        host._fx_life_max_spin.valueChanged.connect(lambda value: host._on_fx_life_value_changed("max", value))
        host._fx_color_btn = host._fx_color_button(
            "color", getattr(host._style, "fx_particle_color", "#FFFFFF")
        )
        bind(host._fx_color_btn.setToolTip, "当前粒子设置对象的颜色一；单独颜色档下与颜色二双色随机混发")
        host._fx_color_btn2 = host._fx_color_button(
            "color2",
            getattr(host._style, "fx_particle_color2", "#FFFFFF"),
        )
        bind(host._fx_color_btn2.setToolTip, "当前粒子设置对象的颜色二（默认白色）：单独颜色档恒为双色随机混发")
        # 双色槽容器：两颗颜色按钮并排，共占参数行的「颜色/来源」列位。
        # 窄窗下自动改竖排——两颗颜色按钮并排要 344px，会把特效页网格的
        # 最小宽度顶到 539px，360px 窄窗就再也降不到 1 列（响应式失效）。
        host._fx_color_slot = ResponsiveControlPair(section)
        host._fx_color_slot.set_widgets(host._fx_color_btn, host._fx_color_btn2)
        host._fx_color_row = self._fx_color_row(
            section,
            host._fx_color_slot,
            host._fx_particle_role_combo,
        )
        # 网格条目顺序：入场/退场 → 唱字对 + 段首尾区块 → 整字放大速度
        # 等级 → 整字放大倍数（滑条 + 数值输入）→ 唱字闪光 → 唱字粒子
        # 样式（两列网格，窄窗降一列时逐条顺延；扫字线/粒子参数行在各自
        # 卡片，不在这张网格里）。
        # 粒子参数拆成三个字段：单行塞六控件会把网格最小宽度顶到 539px，
        # 特效页在 360px 窄窗下再也降不到 1 列（响应式失效）。

        yield
        host._section_edge_check = caption(CheckBox("段首尾独立动画", section))
        host._section_edge_check.toggled.connect(host._on_section_edge_toggled)
        host._section_head_anim_combo = self._animation_combo(
            section,
            ENTRY_ANIMATION_OPTIONS,
            "section_head_anim",
            groups=ENTRY_ANIMATION_GROUPS,
        )
        bind(host._section_head_anim_combo.setToolTip, "段首页各行替换全局入场动画；单页段两侧都替换")
        host._section_tail_anim_combo = self._animation_combo(
            section,
            EXIT_ANIMATION_OPTIONS,
            "section_tail_anim",
            groups=EXIT_ANIMATION_GROUPS,
        )
        bind(host._section_tail_anim_combo.setToolTip, "段尾页各行替换全局退场动画；单页段两侧都替换")
        host._section_edge_both_check = caption(CheckBox("同时设置出入场", section))
        bind(host._section_edge_both_check.setToolTip, "开启后段首页与段尾页同时替换入场和退场动画；默认各页只替换自己一侧")
        host._section_edge_both_check.toggled.connect(
            host._on_section_edge_both_toggled
        )
        for control in (host._section_head_anim_combo, host._section_tail_anim_combo, host._section_edge_both_check):
            control.setEnabled(False)
        def sync_animation_directions(*_):
            """全局和段首段尾的菜单样片读取本阶段方向，并立即响应横竖排切换。"""
            vertical = getattr(getattr(host, "_style", None), "vertical", False)
            directions = {name: combo.currentData() for name, combo in host._animation_direction_combos.items()}
            for combo in (host._entry_anim_combo, host._exit_anim_combo,
                          host._section_head_anim_combo, host._section_tail_anim_combo):
                combo.set_preview_directions(directions, vertical)

        for combo in host._animation_direction_combos.values():
            combo.currentIndexChanged.connect(sync_animation_directions)
        host._sync_animation_directions = sync_animation_directions
        sync_animation_directions()
        # 扫字线单独成栏：参数行、形态、特效都归入上面的「扫字线」卡片，
        # 不再挤在入退场/唱字动画网格里。
        host._scanline_scope_row = QWidget(host._scanline_section)
        scope_layout = QHBoxLayout(host._scanline_scope_row)
        scope_layout.setContentsMargins(0, 0, 0, 0)
        scope_layout.setSpacing(8)
        scope_layout.addWidget(host._scanline_scope_pill)
        scope_layout.addStretch(1)
        host._scanline_blend_row = QWidget(host._scanline_section)
        blend_layout = QHBoxLayout(host._scanline_blend_row)
        blend_layout.setContentsMargins(0, 0, 0, 0)
        blend_layout.setSpacing(8)
        blend_layout.addWidget(host._scanline_blend_pill)
        blend_layout.addStretch(1)
        host._scanline_scope_blend_row = ResponsiveControlPair(
            host._scanline_section
        )
        host._scanline_scope_blend_row.set_widgets(
            property_field("应用范围", host._scanline_scope_row),
            property_field("混合模式", host._scanline_blend_row),
        )
        host._scanline_layout.addWidget(host._scanline_scope_blend_row)
        host._scanline_layout.addWidget(
            property_field(
                "模式 · 粗细 · 颜色/亮度/角色 · 柔化半径",
                host._scanline_row,
                wrap_label=True,
            )
        )
        host._scanline_shape_effect_row = ResponsiveControlPair(
            host._scanline_section
        )
        host._scanline_shape_effect_row.set_widgets(
            property_field("扫字线形态", host._scanline_shape_combo),
            _effect_property("扫字线特效", host._scanline_effect_combo,
                             make_variant_field(host._scanline_effect_combo, "scanline_effect")),
        )
        host._scanline_layout.addWidget(host._scanline_shape_effect_row)
        host._scanline_layout.addWidget(
            self._make_scanline_image_group(host._scanline_section)
        )
        # 动画卡复用原控件和信号；段落覆盖与唱字细节的展开状态只属于界面。
        yield
        host._animation_card = AnimationCardBody(
            host, section, entry_field, exit_field,
            _effect_property("段首入场", host._section_head_anim_combo,
                             make_variant_field(host._section_head_anim_combo, "entry")),
            _effect_property("段尾退场", host._section_tail_anim_combo,
                             make_variant_field(host._section_tail_anim_combo, "exit")),
            make_variant_field(host._fx_sing_combo, "sing_fx"),
        )
        layout.addWidget(host._animation_card)
        yield
        # 粒子设置对象药丸单独成行。
        host._fx_target_row = QWidget(section)
        fx_target_layout = QHBoxLayout(host._fx_target_row)
        fx_target_layout.setContentsMargins(0, 0, 0, 0)
        fx_target_layout.setSpacing(6)
        fx_target_layout.addWidget(host._fx_target_pill)
        fx_target_layout.addStretch(1)
        host._particle_layout.addWidget(
            property_field("粒子设置对象", host._fx_target_row)
        )
        # 速度调整独占一整行：滑条需要横向空间，塞进 3 列网格会把窄窗下的
        # 最小宽度顶爆；全宽滑条也好拖（0% 在正中，左右各半对应减速/加速）。
        host._particle_layout.addWidget(
            property_field("粒子速度调整", host._fx_speed_control)
        )
        # 下方粒子/闪光单独一张 3 列网格：与扫字线参数分栏，避免单张
        # 2 列网格里控件越塞越挤；窄窗仍按 3→2→1 列自适应。
        host._fx_grid = ResponsiveFieldGrid(
            host._particle_section, min_column_width=170, max_columns=3
        )
        host._fx_grid.add_field("颜色模式", host._fx_particle_mode_combo)
        host._fx_grid.add_field("取色层级", host._fx_particle_layers_combo)
        host._fx_grid.add_field("粒子尺寸", host._fx_size_spin)
        host._fx_grid.add_field("粒子数量", host._fx_count_spin)
        host._fx_life_mode_field = property_field("粒子寿命", host._fx_life_mode_combo)
        host._fx_life_min_field = property_field("固定值 / 最短寿命", host._fx_life_min_spin)
        host._fx_life_max_field = property_field("最长寿命", host._fx_life_max_spin)
        host._fx_grid.add_widget(host._fx_life_mode_field)
        host._fx_grid.add_widget(host._fx_life_min_field)
        host._fx_grid.add_widget(host._fx_life_max_field)
        host._fx_color_field = property_field(
            "粒子颜色 / 来源",
            host._fx_color_row,
        )
        host._fx_grid.add_widget(host._fx_color_field)
        host._particle_layout.addWidget(host._fx_grid)
        return section

    def make_scanline_section(self) -> QFrame:
        """扫字线独立分栏（参数/形态/特效），排在入退场动画卡片之后。"""

        return self._host._scanline_section

    def make_particle_section(self) -> QFrame:
        return self._host._particle_section

    def make_post_filter_section(self) -> QFrame:
        """画面后期可折叠卡片：作用于文字本体与字内扫字高亮带，绕开行背景与粒子挂件。"""
        host = self._host
        section, layout = self._section_factory("画面后期", switch=True)
        host._post_filter_section = section
        host._post_filter_enabled_switch = section.header_switch

        def _on_toggled(checked: bool) -> None:
            if checked and not section.is_expanded():
                section.set_expanded(True)
            host._update_style(post_filter_enabled=checked)

        host._post_filter_enabled_switch.toggled.connect(_on_toggled)

        combo = make_post_filter_combo(section, lambda: getattr(host, "_style", None))

        def _select_filter(_index: int) -> None:
            # 类型与建议触发时机一次生效，避免中途按旧触发条件多渲染一次。
            previous = getattr(getattr(host, "_style", None), "post_filter_kind", "")
            host._update_style(**post_filter_selection(previous, combo.currentData()))

        combo.currentIndexChanged.connect(_select_filter)
        host._post_filter_kind_combo = combo
        host._post_filter_kind_combo.setMinimumWidth(120)
        bind(host._post_filter_kind_combo.setToolTip, "画面后期滤镜（透明导出安全）：作用于文字本体与字内"
            "扫字高亮带，行背景带、烈焰棒/水泡、粒子、音量柱与指示灯不受影响。")
        host._post_filter_trigger_pill = PropertyPageNavigation(section, compact=True)
        for label, trigger_key in POST_FILTER_TRIGGER_OPTIONS:
            host._post_filter_trigger_pill.addItem(trigger_key, label)
        host._post_filter_trigger_pill.setCurrentItem("always")
        bind(host._post_filter_trigger_pill.setToolTip, "触发时机：全程=整句可见期常驻；仅唱字时=只在该句起唱期间生效；"
            "入退场=仅在入场与退场动画窗口峰值脉冲，定格演唱期恢复锐利")
        host._post_filter_trigger_pill.currentItemChanged.connect(
            lambda trigger: host._update_style(post_filter_trigger=trigger)
        )
        trigger_row = QWidget(section)
        trigger_layout = QHBoxLayout(trigger_row)
        trigger_layout.setContentsMargins(0, 0, 0, 0)
        trigger_layout.setSpacing(6)
        trigger_layout.addWidget(host._post_filter_trigger_pill)
        trigger_layout.addStretch(1)

        top_pair = ResponsiveControlPair(section)
        top_pair.set_widgets(
            property_field("后期效果", host._post_filter_kind_combo),
            property_field("触发时机", trigger_row),
        )
        layout.addWidget(top_pair)

        # 两个预设共用一个滤镜 ID，切换时保留已有的强度、范围和触发时机。
        preset_combo = make_post_filter_preset_combo(section, POST_FILTER_TURBULENCE_PRESETS)
        preset_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(post_filter_turbulence_preset=preset_combo.currentData())
        )
        host._post_filter_turbulence_preset_combo = preset_combo
        host._post_filter_turbulence_preset_field = property_field("扰动预设", preset_combo)
        host._post_filter_turbulence_preset_field.hide()
        layout.addWidget(host._post_filter_turbulence_preset_field)
        combo.currentIndexChanged.connect(
            lambda _index: host._post_filter_turbulence_preset_field.setVisible(
                combo.currentData() == "turbulence"
            )
        )

        mode = make_post_filter_preset_combo(section, POST_FILTER_STARBURST_MODES)
        mode.currentIndexChanged.connect(lambda _: host._update_style(post_filter_starburst_mode=mode.currentData()))
        host._post_filter_starburst_mode_combo = mode
        host._post_filter_starburst_mode_field = property_field("星芒模式", mode)
        host._post_filter_starburst_mode_field.hide()
        layout.addWidget(host._post_filter_starburst_mode_field)
        combo.currentIndexChanged.connect(
            lambda _: host._post_filter_starburst_mode_field.setVisible(combo.currentData() == "starburst")
        )

        host._post_filter_strength_control, host._post_filter_param_control = make_post_filter_sliders(
            self._spin_factory
        )
        host._post_filter_strength_control.valueChanged.connect(
            lambda value: host._update_style(post_filter_strength_pct=value)
        )

        host._post_filter_param_control.valueChanged.connect(
            lambda value: host._update_style(post_filter_param_pct=value)
        )

        host._post_filter_param_field = property_field(
            POST_FILTER_PARAM_LABELS["chromatic"], host._post_filter_param_control
        )
        host._post_filter_param_label = host._post_filter_param_field.findChild(QLabel)

        def _sync_param_label(_index: int = -1) -> None:
            kind = str(host._post_filter_kind_combo.currentData() or "chromatic")
            if host._post_filter_param_label is not None:
                # 同时更新翻译绑定，打开页面切换语言后仍显示当前滤镜的参数。
                bind(host._post_filter_param_label.setText,
                     post_filter_param_label(kind, host._post_filter_param_control.value()))

        host._post_filter_kind_combo.currentIndexChanged.connect(_sync_param_label)
        host._post_filter_param_control.valueChanged.connect(_sync_param_label)

        host._post_filter_grid = ResponsiveFieldGrid(
            section, min_column_width=220, max_columns=2
        )
        host._post_filter_grid.add_field("效果强度", host._post_filter_strength_control)
        host._post_filter_grid.add_widget(host._post_filter_param_field)
        layout.addWidget(host._post_filter_grid)
        section.set_expanded(False)
        return section

    @staticmethod
    def _fx_color_row(
        parent: QWidget,
        color_button: QWidget,
        role_combo: Any,
    ) -> QWidget:
        """粒子颜色/来源单行：双色槽与来源下拉共用同一列位（按颜色模式
        互换显示）。"""
        row = QWidget(parent)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        row_layout.addWidget(color_button, 1)
        row_layout.addWidget(role_combo, 1)
        role_combo.hide()
        return row

    def _animation_combo(
        self,
        parent: QWidget,
        options: tuple[tuple[str, str], ...],
        model_field: str,
        *,
        groups: tuple[AnimationGroupSpec, ...] | None = None,
    ) -> WheelFocusedComboBox:
        host = self._host
        combo: WheelFocusedComboBox = (
            GroupedAnimationComboBox(groups, parent)
            if groups is not None
            else WheelFocusedComboBox(parent)
        )
        compact_property_control(combo)
        for label, value in options:
            add_choice(combo, label, value)
        combo.currentIndexChanged.connect(
            lambda _index, field=model_field, control=combo: host._update_style(
                **{field: control.currentData()}
            )
        )
        return combo

    def make_line_band_section(self, *, incremental: bool = False):
        steps = self._make_line_band_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_line_band_section_steps(self):
        """行背景带卡片：图源 / 端点 / 几何 / 外观四组。"""
        host = self._host
        section, layout = self._section_factory("行背景带", switch=True)
        host._line_band_section = section
        host._line_band_enabled_switch = section.header_switch
        host._line_band_enabled_switch.toggled.connect(
            lambda checked: host._update_style(
            _force_global=True, line_band_enabled=checked
        )
        )

        def group(
            title: str,
            *,
            collapsed: bool = False,
            min_column_width: int = 135,
            max_columns: int = 4,
        ):
            box = SubGroup(title, collapsed=collapsed, parent=section)
            layout.addWidget(box)
            fields = ResponsiveFieldGrid(
                box,
                min_column_width=min_column_width,
                max_columns=max_columns,
            )
            box.grid.addWidget(fields, 0, 0, 1, 2)

            def add(label: str | None, control: QWidget) -> QWidget:
                widget = (
                    property_field(label, control) if label is not None else control
                )
                fields.add_widget(widget)
                return widget

            return add, fields

        add, source_grid = group("图源", min_column_width=220, max_columns=2)
        host._line_band_source_grid = source_grid
        host._line_band_preset_combo = WheelFocusedComboBox(section)
        compact_property_control(host._line_band_preset_combo)
        bind(host._line_band_preset_combo.setToolTip, "内置预设会同时写入左右端点与四边建议边距；选「自定义图片」后"
            "再挑自己的图。上传的图默认按整张重复，端点归零。")
        add_choice(host._line_band_preset_combo, "自定义图片…", "")
        for preset in BAND_PRESETS:
            add_choice(host._line_band_preset_combo, preset.label, preset.image_spec)
        host._line_band_preset_combo.currentIndexChanged.connect(
            host._on_line_band_preset_changed
        )
        add("预设", host._line_band_preset_combo)
        host._line_band_fill_combo = self._combo(
            section,
            (
                ("三段式（端点 + 中段循环）", "three_slice"),
                ("拉伸", "stretch"),
                ("重复", "repeat"),
                ("裁切（覆盖）", "cover"),
            ),
            "line_band_fill_mode",
            force_global=True,
        )
        bind(host._line_band_fill_combo.setToolTip, "三段式：左右端点原样缩放、中段按需平铺，适合带装饰的横幅；"
            "拉伸：整图非等比铺满；重复：按带子高度等比缩放后横向平铺；"
            "裁切：等比覆盖后居中裁掉溢出。")
        add("填充方式", host._line_band_fill_combo)
        host._line_band_mid_combo = self._combo(
            section,
            (("重复", "repeat"), ("拉伸", "stretch"), ("裁切（覆盖）", "cover")),
            "line_band_mid_mode",
            force_global=True,
        )
        bind(host._line_band_mid_combo.setToolTip, "三段式下中段的行为：重复=按带子高度等比后横向平铺；"
            "拉伸=整段非等比铺满；裁切=等比覆盖整段并居中裁掉溢出。")
        add("中段", host._line_band_mid_combo)

        # 五线谱预设：左右两端静态音符 / 中段动态音符各自独立开关。
        # 只对该预设显示（同步时按预设是否有音符变体整行显隐）。
        host._line_band_static_notes_check = caption(CheckBox("两边静态音符", section))
        bind(host._line_band_static_notes_check.setToolTip, "五线谱预设左右两端的静态彩色音符；关闭后只保留谱线与谱号，"
            "中段动态音符由下一个开关单独控制。")
        host._line_band_static_notes_check.setChecked(
            bool(getattr(host._style, "line_band_static_notes_enabled", True))
        )
        host._line_band_static_notes_check.toggled.connect(
            lambda checked: host._update_style(
                _force_global=True, line_band_static_notes_enabled=checked
            )
        )
        host._line_band_static_notes_row = add(
            None, host._line_band_static_notes_check
        )

        host._line_band_dynamic_notes_check = caption(CheckBox("中间动态音符", section))
        bind(host._line_band_dynamic_notes_check.setToolTip, "五线谱预设中段漂浮的小音符（会随时间缓慢移动）；关闭后中段只保留"
            "谱线，两端的静态音符不受影响。")
        host._line_band_dynamic_notes_check.setChecked(
            bool(getattr(host._style, "line_band_dynamic_notes_enabled", True))
        )
        host._line_band_dynamic_notes_check.toggled.connect(
            lambda checked: host._update_style(
                _force_global=True, line_band_dynamic_notes_enabled=checked
            )
        )
        host._line_band_dynamic_notes_row = add(
            None, host._line_band_dynamic_notes_check
        )

        # 图片行独占一行：和预设下拉挤在同一排时路径会被压没。
        yield
        host._line_band_image_label = FluentLineEdit(section)
        compact_property_control(host._line_band_image_label)
        host._line_band_image_label.setReadOnly(True)
        bind(host._line_band_image_label.setPlaceholderText, "未选择图片")
        host._line_band_pick_btn = caption(FluentPushButton("选择图片...", section))
        host._line_band_pick_btn.setMinimumHeight(32)
        host._line_band_pick_btn.clicked.connect(host._choose_line_band_image)
        host._line_band_clear_btn = caption(FluentPushButton("清除", section))
        host._line_band_clear_btn.setMinimumHeight(32)
        host._line_band_clear_btn.clicked.connect(host._clear_line_band_image)
        image_row = QWidget(section)
        image_layout = QHBoxLayout(image_row)
        image_layout.setContentsMargins(0, 0, 0, 0)
        image_layout.setSpacing(4)
        image_layout.addWidget(host._line_band_image_label, 1)
        image_layout.addWidget(host._line_band_pick_btn)
        image_layout.addWidget(host._line_band_clear_btn)
        layout.addWidget(image_row)

        host._line_band_preview = LineBandCapPreview(section)
        host._line_band_preview.setMinimumHeight(84)
        host._line_band_preview.capsChanged.connect(
            lambda left, right: host._update_style(
                line_band_cap_left_px=int(left),
                line_band_cap_right_px=int(right),
            )
        )
        bind(host._line_band_preview.setToolTip, "棋盘格是透明底；拖左右两个把手设置端点（左蓝右红），"
            "中间就是中段实际铺出来的样子。")
        layout.addWidget(host._line_band_preview)

        host._line_band_real_preview = QLabel(section)
        host._line_band_real_preview.setMinimumHeight(96)
        bind(host._line_band_real_preview.setToolTip, "真实效果（与成片同一比例尺：端点缩放、中段铺法、上色、整图投影"
            "发光），随参数实时刷新。")
        layout.addWidget(host._line_band_real_preview)
        host._line_band_real_preview_driver = LineBandRealPreview(host._line_band_real_preview)

        # 端点不再单独给数字输入框：直接在预览图上拖把手（用户口径
        # 2026-10-24）。保留属性名占位，同步代码按存在性判断，缺控件也不会崩。

        yield
        add, _geometry_grid = group("几何", max_columns=2)
        for attribute, label, field_name in (
            ("_line_band_pad_top_spin", "上边距", "line_band_pad_top_px"),
            ("_line_band_pad_bottom_spin", "下边距", "line_band_pad_bottom_px"),
            ("_line_band_pad_left_spin", "左边距", "line_band_pad_left_px"),
            ("_line_band_pad_right_spin", "右边距", "line_band_pad_right_px"),
        ):
            self._add_canvas_spin(add, attribute, label, 0, 2000, field_name,
                                  "short_quarter", suffix=" px")
        self._add_canvas_spin(add, "_line_band_offset_y_spin", "垂直偏移", -500, 500,
                              "line_band_offset_y_px", "offset_y", suffix=" px", force_global=True)
        host._line_band_include_ruby_check = caption(CheckBox("上边距按注音顶计算", section))
        bind(host._line_band_include_ruby_check.setToolTip, "勾选后上边距从注音顶量起（带子会把注音一起包住）；关闭时从主文字顶量起。"
            "下缘始终跟主文字底走。")
        host._line_band_include_ruby_check.toggled.connect(
            lambda checked: host._update_style(
            _force_global=True, line_band_include_ruby=checked
        )
        )
        add(None, host._line_band_include_ruby_check)

        add, color_grid = group("外观 · 颜色", max_columns=2)
        self._add_canvas_spin(add, "_line_band_opacity_spin", "不透明度", 0, 100,
                              "line_band_opacity_pct", "hard", suffix=" %", force_global=True)
        # 下面这几行只对部分预设成立（可调色 / 有谱线层 / 有谱号层）。不适用的
        # 时候整行隐藏，不留灰掉的色板（用户口径 2026-10-24）。宿主按 key 控制
        # 显隐，见 ``PropertyPanel._show_line_band_color_rows``。
        host._line_band_color_grid = color_grid
        host._line_band_color_rows: dict[str, tuple[QWidget, ...]] = {}
        host._line_band_color_rows["tint"] = (
            self._add_canvas_spin(
                add, "_line_band_tint_strength_spin", "上色强度", 0, 100,
                "line_band_tint_strength_pct", "hard", suffix=" %",
                force_global=True,
            ),
            self._add_color(
                add, "_line_band_tint_btn", "上色", "line_band_tint",
                force_global=True,
            ),
        )
        host._line_band_tint_reset_btn = caption(FluentPushButton("用预设默认色", section))
        host._line_band_tint_reset_btn.setMinimumHeight(32)
        host._line_band_tint_reset_btn.clicked.connect(host._reset_line_band_tint)
        host._line_band_color_rows["tint"] += (
            add(None, host._line_band_tint_reset_btn),
        )
        host._line_band_color_rows["line"] = (
            self._add_color(
                add, "_line_band_line_color_btn", "谱线颜色",
                "line_band_line_color", force_global=True,
            ),
        )
        host._line_band_color_rows["clef"] = (
            self._add_color(
                add, "_line_band_clef_color_btn", "谱号颜色",
                "line_band_clef_color", force_global=True,
            ),
        )
        bind(host._line_band_line_color_btn.setToolTip, "五线谱等带独立谱线层的预设才生效；其余预设没有谱线层，这一行隐藏。")
        bind(host._line_band_clef_color_btn.setToolTip, "独立谱号层（高音谱号 + 升降号）的颜色，仅 staff 预设生效。")

        # 图片非透明部分的投影 / 发光（作用于合成后的整张带子图）。
        # 图层效果：胶囊式分段控件（与其它特效同款），点选后显示该效果自己
        # 的配置；尺寸 0 = 关闭，没有独立的开关与强度。
        yield
        host._line_band_fx_pill = SegmentedWidget(section)
        for key, label in (
            ("shadow", "阴影"), ("stroke", "描边"), ("glow", "发光"),
        ):
            button = host._line_band_fx_pill.addItem(key, label)
            bind(button.setText, label)
        host._line_band_fx_pill.setCurrentItem("shadow")
        host._line_band_fx_pill.setFixedWidth(270)
        bind(host._line_band_fx_pill.setToolTip, "像 PS 图层样式一样作用于合成后的整张带子图（含 alpha）。"
            "每个效果尺寸为 0 即关闭。")
        layout.addWidget(host._line_band_fx_pill)

        host._line_band_fx_pages: dict[str, QWidget] = {}
        host._line_band_fx_fields: dict[str, ResponsiveFieldGrid] = {}
        for key in ("shadow", "stroke", "glow"):
            yield
            page = QWidget(section)
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 4, 0, 0)
            page_layout.setSpacing(6)
            fields = ResponsiveFieldGrid(
                page, min_column_width=135, max_columns=2
            )
            page_layout.addWidget(fields)
            layout.addWidget(page)
            host._line_band_fx_pages[key] = page
            host._line_band_fx_fields[key] = fields

            def add(label: str | None, control: QWidget, grid=fields) -> None:
                grid.add_widget(
                    property_field(label, control) if label is not None else control
                )

            switch = SwitchButton(page)
            switch.setChecked(
                bool(getattr(host._style, f"line_band_{key}_enabled", False))
            )
            switch.checkedChanged.connect(
                lambda checked, name=f"line_band_{key}_enabled": (
                    host._update_style(_force_global=True, **{name: bool(checked)})
                )
            )
            setattr(host, f"_line_band_{key}_switch", switch)
            add("启用", switch)

            self._add_color(
                add, f"_line_band_{key}_color_btn", "颜色",
                f"line_band_{key}_color", force_global=True,
            )
            if key == "shadow":
                # PS 图层样式 · 投影：模糊(大小) / 扩展 / 距离 / 角度
                self._add_canvas_spin(
                    add, "_line_band_shadow_size_spin", "模糊", 0, 80,
                    "line_band_shadow_size_px", "hard", suffix=" px",
                    force_global=True,
                )
                self._add_canvas_spin(
                    add, "_line_band_shadow_spread_spin", "扩展", 0, 100,
                    "line_band_shadow_spread_pct", "hard", suffix=" %",
                    force_global=True,
                )
                self._add_canvas_spin(
                    add, "_line_band_shadow_distance_spin", "距离", 0, 200,
                    "line_band_shadow_distance_px", "hard", suffix=" px",
                    force_global=True,
                )
                self._add_canvas_spin(
                    add, "_line_band_shadow_angle_spin", "角度", 0, 360,
                    "line_band_shadow_angle_deg", "hard", suffix=" °",
                    force_global=True,
                )
                bind(host._line_band_shadow_size_spin.setToolTip, "0 = 关闭投影")
            elif key == "stroke":
                # PS 图层样式 · 描边：宽度 / 位置（外/中/内）
                self._add_canvas_spin(
                    add, "_line_band_stroke_size_spin", "宽度", 0, 40,
                    "line_band_stroke_size_px", "hard", suffix=" px",
                    force_global=True,
                )
                bind(host._line_band_stroke_size_spin.setToolTip, "0 = 关闭描边")
                host._line_band_stroke_position_combo = self._combo(
                    page,
                    (("外侧", "outside"), ("居中", "center"), ("内侧", "inside")),
                    "line_band_stroke_position",
                    force_global=True,
                )
                add("位置", host._line_band_stroke_position_combo)
            else:
                # PS 图层样式 · 外发光：大小 / 扩展 / 范围
                self._add_canvas_spin(
                    add, "_line_band_glow_size_spin", "大小", 0, 120,
                    "line_band_glow_size_px", "hard", suffix=" px",
                    force_global=True,
                )
                self._add_canvas_spin(
                    add, "_line_band_glow_spread_spin", "扩展", 0, 100,
                    "line_band_glow_spread_pct", "hard", suffix=" %",
                    force_global=True,
                )
                self._add_canvas_spin(
                    add, "_line_band_glow_range_spin", "范围", 0, 100,
                    "line_band_glow_range_pct", "hard", suffix=" %",
                    force_global=True,
                )
                bind(host._line_band_glow_size_spin.setToolTip, "0 = 关闭发光")

        def show_fx_page(key: str) -> None:
            for name, widget in host._line_band_fx_pages.items():
                widget.setVisible(name == key)

        host._line_band_fx_pill.currentItemChanged.connect(show_fx_page)
        show_fx_page("shadow")
        section.set_expanded(False)
        return section

    def _combo(
        self,
        parent: QWidget,
        options: tuple[tuple[str, Any], ...],
        model_field: str,
        *,
        transform: Callable[[Any], Any] = lambda value: value,
        force_global: bool = False,
        preview_category: str | None = None,
    ) -> WheelFocusedComboBox:
        host = self._host
        combo: WheelFocusedComboBox = (
            make_effect_preview_combo(
                preview_category,
                parent,
                style_provider=lambda: getattr(host, "_style", None),
            )
            if preview_category
            else WheelFocusedComboBox(parent)
        )
        compact_property_control(combo)
        for label, value in options:
            add_choice(combo, label, value)
        combo.currentIndexChanged.connect(
            lambda _index, field=model_field, control=combo, convert=transform,
            global_scope=force_global: (
                host._update_style(
                    _force_global=global_scope,
                    **{field: convert(control.currentData())},
                )
            )
        )
        return combo

    def _add_canvas_spin(
        self,
        add: Callable[[str | None, QWidget], Any],
        attribute: str,
        label: str,
        minimum: int,
        maximum: int,
        model_field: str,
        range_kind: str,
        *,
        suffix: str = "",
        transform: Callable[[int], Any] = lambda value: value,
        force_global: bool = False,
    ) -> QWidget:
        host = self._host
        control = CanvasSliderSpinBox(
            self._spin_factory(minimum, maximum, suffix=suffix)
        )
        setattr(host, attribute, control)
        if range_kind == "hard":
            # 无量纲参数（柱数/比例/数量）：滑块直接覆盖整个硬范围，
            # 不随画布尺寸缩放，也无需注册画布刷新。
            control.set_slider_range(minimum, maximum)
        else:
            register = getattr(host, "_register_canvas_slider", None)
            if callable(register):
                register(control, range_kind)
            else:
                control.set_slider_range(minimum, maximum)
        control.valueChanged.connect(
            lambda value, field=model_field, convert=transform, global_scope=(
                force_global
            ): host._update_style(
                _force_global=global_scope, **{field: convert(value)}
            )
        )
        return add(label, control)

    def _add_spin(
        self,
        add: Callable[[str | None, QWidget], Any],
        attribute: str,
        label: str,
        minimum: int,
        maximum: int,
        model_field: str,
        *,
        suffix: str = "",
        transform: Callable[[int], Any] = lambda value: value,
        force_global: bool = False,
    ) -> None:
        host = self._host
        spin = self._spin_factory(minimum, maximum, suffix=suffix)
        setattr(host, attribute, spin)
        spin.valueChanged.connect(
            lambda value, field=model_field, convert=transform, global_scope=(
                force_global
            ): host._update_style(
                _force_global=global_scope, **{field: convert(value)}
            )
        )
        add(label, spin)

    def _add_color(
        self,
        add: Callable[[str | None, QWidget], Any],
        attribute: str,
        label: str,
        model_field: str,
        *,
        force_global: bool = False,
    ) -> QWidget:
        host = self._host
        factory = (
            host._global_color_button if force_global else host._color_button
        )
        button = factory(model_field, getattr(host._style, model_field))
        setattr(host, attribute, button)
        return add(label, button)

    def _make_scanline_image_group(self, parent: QWidget) -> QWidget:
        """自定义图片形态的专属配置组：仅形态选「自定义图片」时显示。

        素材行参考行背景带（只读路径框 + 选择/清除），但按 2026-10 用户
        口径**显示绝对路径**；素材缺失只在组内提示，不弹窗不改形态。
        偏移为 1080 基准存储、按当前输出高度换算显示（与粗细/柔化同口径）；
        取色层级是三个可任意组合的勾选（排列组合，与粒子的四档累进制不同）。
        """

        host = self._host
        group = QWidget(parent)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        host._scanline_image_path_edit = FluentLineEdit(group)
        compact_property_control(host._scanline_image_path_edit)
        host._scanline_image_path_edit.setReadOnly(True)
        bind(host._scanline_image_path_edit.setPlaceholderText, "未选择图片（支持 png / gif / webp 等含透明通道素材）")
        host._scanline_image_pick_btn = caption(FluentPushButton("选择图片...", group))
        host._scanline_image_pick_btn.setMinimumHeight(32)
        host._scanline_image_pick_btn.clicked.connect(host._choose_scanline_image)
        host._scanline_image_clear_btn = caption(FluentPushButton("清除", group))
        host._scanline_image_clear_btn.setMinimumHeight(32)
        host._scanline_image_clear_btn.clicked.connect(host._clear_scanline_image)
        image_row = QWidget(group)
        image_layout = QHBoxLayout(image_row)
        image_layout.setContentsMargins(0, 0, 0, 0)
        image_layout.setSpacing(4)
        image_layout.addWidget(host._scanline_image_path_edit, 1)
        image_layout.addWidget(host._scanline_image_pick_btn)
        image_layout.addWidget(host._scanline_image_clear_btn)
        layout.addWidget(property_field("扫字线图片", image_row))

        host._scanline_image_missing_label = QLabel(group)
        host._scanline_image_missing_label.setStyleSheet("color: #d64545;")
        host._scanline_image_missing_label.setWordWrap(True)
        bind(host._scanline_image_missing_label.setToolTip, "仅提示，不改变设置：渲染会回退普通高亮扫字线；"
            "把素材放回原路径或放到工程（.yurika）所在目录即可恢复")
        layout.addWidget(host._scanline_image_missing_label)

        host._scanline_image_band_check = caption(CheckBox(
            "同时绘制文字高亮扫字线", group
        ))
        bind(host._scanline_image_band_check.setToolTip, "自定义图片形态下是否保留普通高亮带（颜色沿用上方扫字线颜色"
            "方案，与旧模式完全相同）；默认开启。素材缺失时无论开关如何都"
            "自动回退绘制普通高亮")
        host._scanline_image_band_check.toggled.connect(
            lambda checked: host._update_style(
                scanline_image_band_enabled=checked
            )
        )
        layout.addWidget(host._scanline_image_band_check)

        def offset_control(field: str, label: str, tooltip: str):
            # 编辑框硬范围给足 4×基准的余量：显示值随输出高度换算（2160p
            # 下 2000 基准 ≈ 4000 显示 px），存储端仍按 ±2000 基准钳制。
            spin = self._spin_factory(-8000, 8000, suffix=" px")
            control = CanvasSliderSpinBox(spin)
            control.set_slider_range(-2000, 2000)
            bind(control.setToolTip, tooltip)
            control.valueChanged.connect(
                lambda value: host._update_style(
                    **{field: host._scanline_base_px(value)}
                )
            )
            layout.addWidget(property_field(label, control))
            return control

        host._scanline_image_offset_x_control = offset_control(
            "scanline_image_offset_x_px",
            "左右偏移",
            "图片相对默认锚点（走字锋面 + 主文字垂直中心）的左右偏移："
            "正值向右、负值向左、0 = 不偏移",
        )
        host._scanline_image_offset_y_control = offset_control(
            "scanline_image_offset_y_px",
            "上下偏移",
            "图片相对默认锚点的上下偏移：正值向下、负值向上、0 = 不偏移",
        )

        def pct_control(field: str, label: str, lo: int, hi: int, tip: str):
            spin = self._spin_factory(lo, hi, suffix=" %")
            control = CanvasSliderSpinBox(spin)
            control.set_slider_range(lo, hi)
            control.setToolTip(tip)
            control.valueChanged.connect(
                lambda value: host._update_style(**{field: value})
            )
            layout.addWidget(property_field(label, control))
            return control

        host._scanline_image_scale_control = pct_control(
            "scanline_image_scale_pct",
            "图片尺寸",
            10,
            400,
            "图片显示尺寸（百分比，100 = 原始大小按画布换算后的基准）；"
            "10%~400%",
        )
        host._scanline_image_tint_strength_control = pct_control(
            "scanline_image_tint_strength_pct",
            "上色强度",
            0,
            100,
            "实色上色的混合强度：0 = 不上色（原图），100 = 完全压成目标色"
            "剪影，默认 50 保留一半原图颜色",
        )

        host._scanline_image_layer_checks: dict[str, CheckBox] = {}
        layers_row = QWidget(group)
        layers_layout = QHBoxLayout(layers_row)
        layers_layout.setContentsMargins(0, 0, 0, 0)
        layers_layout.setSpacing(10)
        for token, label, tooltip in (
            (
                "solid",
                "实色上色",
                "按扫字线颜色方案把图片压成实色剪影（保留 alpha 边缘）；"
                "渐变在图片所在位置采样取色",
            ),
            (
                "stroke",
                "描边",
                "按颜色方案的描边槽与描边宽度沿图片轮廓描一圈",
            ),
            (
                "decor",
                "装饰",
                "按颜色方案的装饰槽给图片加阴影/发光（装饰样式随方案"
                "decoration_kind 二选一）",
            ),
        ):
            check = caption(CheckBox(label, layers_row))
            bind(check.setToolTip, tooltip)
            check.toggled.connect(
                lambda _checked, _token=token: host._on_scanline_image_layers_changed()
            )
            host._scanline_image_layer_checks[token] = check
            layers_layout.addWidget(check)
        layers_layout.addStretch(1)
        layout.addWidget(property_field("取色层级", layers_row))
        hint = caption(QLabel(
            "取色层级可任意组合；动图（GIF/WebP）的上色/描边/装饰会跟随"
            "每一帧轮廓变化", group
        ))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: rgba(128, 128, 128, 200);")
        layout.addWidget(hint)

        host._scanline_image_group = group
        group.setVisible(False)
        return group

    @staticmethod
    def _scanline_param_row(
        parent: QWidget,
        mode_combo: Any,
        width_spin: Any,
        color_button: QWidget,
        brightness_spin: Any,
        role_combo: Any,
        glow_spin: Any,
    ) -> QWidget:
        """扫字线参数单行：模式 · 粗细 · 颜色/亮度/来源 · 柔化半径。

        控件全部常驻；模式切换只换第三列的显示项（颜色 ↔ 亮度提升 ↔
        来源下拉；跟随字体两档复用亮度提升），不隐藏其他列、不移位。
        """

        row = QWidget(parent)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        row_layout.addWidget(mode_combo, 3)
        row_layout.addWidget(width_spin, 2)
        row_layout.addWidget(color_button, 2)
        row_layout.addWidget(brightness_spin, 2)
        row_layout.addWidget(role_combo, 2)
        row_layout.addWidget(glow_spin, 2)
        # 参数永久可编辑；宿主按模式回显：单独颜色显示颜色，底色发光与
        # 跟随字体两档显示亮度提升，复用配色方案显示来源下拉
        # （同一列位互换，行宽不变）。
        brightness_spin.hide()
        role_combo.hide()
        return row

    @staticmethod
    def _animation_row(
        parent: QWidget,
        combo: WheelFocusedComboBox,
        duration_spin: Any,
        tooltip: str,
    ) -> QWidget:
        row = QWidget(parent)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        row_layout.addWidget(combo, 2)
        bind(duration_spin.setToolTip, tooltip)
        row_layout.addWidget(duration_spin, 1)
        return row
