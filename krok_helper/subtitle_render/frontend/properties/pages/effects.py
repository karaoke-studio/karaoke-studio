"""Effects-property page construction isolated from the property panel host."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget
from qfluentwidgets import (
    CheckBox,
    LineEdit as FluentLineEdit,
    PushButton as FluentPushButton,
    SegmentedWidget,
)

from krok_helper.subtitle_render.frontend.properties.pages.registry import finish_construction
from krok_helper.subtitle_render.domain.band_presets import BAND_PRESETS
from krok_helper.subtitle_render.domain.effect_catalog import animation_selection, effect_options
from krok_helper.subtitle_render.domain.timing import (
    VISUAL_DIRECTION_DEFAULTS, WIND_DIRECTION_LABELS, default_post_filter,
)
from krok_helper.subtitle_render.domain.models import (
    PARTICLE_SPEED_PCT_MAX,
    PARTICLE_SPEED_PCT_MIN,
    PUDDING_SPEED_MAX,
    PUDDING_SPEED_MIN,
    PUDDING_STRENGTH_MAX,
    ZOOM_PULSE_PEAK_PCT_DEFAULT,
    ZOOM_PULSE_PEAK_PCT_MAX,
    ZOOM_PULSE_PEAK_PCT_MIN,
)
from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import (
    ZoomPulseCurveComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import (
    directional_blur_angle_label,
    install_scanline_blend_hover,
    install_stroke_flash_hover,
    make_effect_preview_combo,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_fields import EffectGroup, effect_section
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
    ParticleSpeedSpinBox,
    WheelFocusedComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.page_navigation import PropertyPageNavigation
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    ResponsiveControlPair,
    compact_property_control,
)
from krok_helper.subtitle_render.frontend.properties.pages.timing import timing_spin
from krok_helper.subtitle_render.frontend.properties.controls.lit_bpm import LitBpmControls
from krok_helper.subtitle_render.frontend.properties.band_preview_dialog import LineBandRealPreview
from krok_helper.subtitle_render.frontend.properties.controls.widgets import LineBandCapPreview, ToggleSwitch
from krok_helper.subtitle_render.frontend.properties.pages.effect_board import EffectBoard
from krok_helper.subtitle_render.frontend.properties.pages.post_filter_stack import (  # noqa: F401 - 旧入口
    POST_FILTER_PARAM_LABELS,
    POST_FILTER_TRIGGER_OPTIONS,
    PostFilterStackEditor,
    make_post_filter_combo,
    make_post_filter_preset_combo,
    make_post_filter_sliders,
    post_filter_param_label,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from ..text import add_choice, bind, caption


ENTRY_ANIMATION_OPTIONS = effect_options("entry")

EXIT_ANIMATION_OPTIONS = effect_options("exit")

FX_PARTICLE_OPTIONS = (
    ("无", "none"),
    ("星光闪烁", "sparkle"),
    ("涟漪光环", "ripple"),
)

FX_SING_OPTIONS = effect_options("sing_fx")

FX_PARTICLE_COLOR_MODE_OPTIONS = (
    ("自带颜色", "sakura"),
    ("自选颜色", "color"),
    ("跟随歌词 · 唱前唱后混合", "follow_mix"),
    ("跟随歌词 · 唱前颜色", "follow_before"),
    ("跟随歌词 · 唱后颜色", "follow_after"),
    ("借用角色颜色", "role"),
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
    ("引路星", "guiding_star"),
    ("自定义图片", "image"),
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
    ("自带颜色", "theme"),
    ("自带颜色 · 同唱字粒子", "sakura"),
) + FX_PARTICLE_COLOR_MODE_OPTIONS[1:]


class EffectsPropertyPageBuilder:
    """Build effect controls while leaving style transitions with the host."""

    def __init__(
        self,
        host: Any,
        *,
        spin_factory: Callable[..., Any] = timing_spin,
        section_factory: Callable[..., Any] = effect_section,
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
        section, _layout = self._section_factory("音量柱", switch=True)
        host._volume_section = section
        host._volume_enabled_switch = section.header_switch
        host._volume_enabled_switch.toggled.connect(
            lambda checked: host._update_style(volume_enabled=checked)
        )

        add = section.group("样式").add
        self._add_canvas_spin(add, "_volume_column_count_spin", "柱数", 1, 16, "volume_column_count", "hard")
        self._add_canvas_spin(add, "_volume_ratio_spin", "首尾高度比", 1, 20, "volume_ratio", "hard", transform=float)

        add = section.group("颜色").add
        host._volume_appearance_mode_combo = self._combo(
            section,
            (
                ("自选颜色", "custom"),
                ("跟随歌词", "auto"),
                ("借用角色颜色", "role"),
            ),
            "volume_appearance_mode",
        )
        bind(host._volume_appearance_mode_combo.setToolTip, "跟随歌词：用段首行第一个角色的填充、描边和发光，大小按主文字字号计算；"
            "借用角色颜色：大小同样自动计算，颜色固定取所选角色；自选颜色：颜色和大小都在这里设置。")
        add("颜色来源", host._volume_appearance_mode_combo)
        host._volume_role_combo = WheelFocusedComboBox(section)
        compact_property_control(host._volume_role_combo)
        bind(host._volume_role_combo.setToolTip, "使用所选角色的颜色；在「角色」里修改后，这里同步变化。")
        host._volume_role_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                volume_role_name=host._volume_role_combo.currentData()
            )
        )
        host._volume_role_combo.hide()
        add("角色", host._volume_role_combo)
        yield
        self._add_color(add, "_volume_fill_btn", "柱填充色", "volume_fill_color")
        self._add_color(add, "_volume_stroke_btn", "柱描边色", "volume_stroke_color")
        self._add_color(add, "_volume_overlay_fill_btn", "覆盖填充色", "volume_overlay_fill_color")
        self._add_color(add, "_volume_overlay_stroke_btn", "覆盖描边色", "volume_overlay_stroke_color")
        self._add_spin(add, "_volume_stroke_width_spin", "描边宽度", 0, 40, "volume_stroke_width", suffix=" px")
        self._add_spin(add, "_volume_opacity_spin", "不透明度", 0, 100, "volume_opacity_pct", suffix=" %")

        yield
        add = section.group("大小与位置").add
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
        bind(host._volume_auto_size_ratio_spin.setToolTip, "整体高度占主文字字号的百分比。")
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
        bind(host._volume_auto_column_ratio_spin.setToolTip, "柱宽占整体高度的百分比。")
        self._add_canvas_spin(add, "_volume_size_spin", "整体高度", 4, 240, "volume_size", "short_quarter", suffix=" px")
        self._add_canvas_spin(add, "_volume_column_width_spin", "柱宽", 1, 120, "volume_column_width", "short_twelfth", suffix=" px")
        self._add_canvas_spin(add, "_volume_column_spacing_spin", "柱间距", 0, 120, "volume_column_spacing", "short_twelfth", suffix=" px")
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

        yield
        add = section.group("时间").add
        self._add_spin(add, "_volume_duration_spin", "持续时间", 0, 60_000, "volume_duration_ms", suffix=" ms")
        self._add_spin(add, "_volume_waiting_time_spin", "结束等待", 0, 60_000, "volume_waiting_time_ms", suffix=" ms")
        self._add_spin(add, "_volume_time_offset_spin", "时间偏移", -60_000, 60_000, "volume_time_offset_ms", suffix=" ms")
        add = section.more_group("闪烁").add
        self._add_spin(add, "_volume_flash_times_spin", "闪烁次数", 1, 20, "volume_flash_times")
        self._add_spin(add, "_volume_flash_duration_spin", "闪烁占比", 0, 100, "volume_flash_duration_ratio", suffix=" %", transform=lambda value: value / 100.0)
        self._add_spin(add, "_volume_transition_ratio_spin", "覆盖过渡", 0, 100, "volume_transition_ratio_pct", suffix=" %")
        return section

    def make_lit_section(self, *, incremental: bool = False):
        steps = self._make_lit_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_lit_section_steps(self):
        host = self._host
        section, _layout = self._section_factory("指示灯", switch=True)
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
        add = section.group("样式").add
        add("形状", host._lit_style_combo)
        self._add_canvas_spin(add, "_lit_number_spin", "数量", 1, 8, "lit_number", "hard")
        host._lit_image_path_edit = FluentLineEdit(section)
        compact_property_control(host._lit_image_path_edit)
        bind(host._lit_image_path_edit.setPlaceholderText, "选择一张图片")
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
        add("图片", lit_image_row, wide=True)
        yield
        add = section.group("颜色").add
        host._lit_appearance_mode_combo = self._combo(
            section,
            (
                ("自选颜色", "custom"),
                ("跟随歌词", "auto"),
                ("借用角色颜色", "role"),
            ),
            "lit_appearance_mode",
        )
        bind(host._lit_appearance_mode_combo.setToolTip, "跟随歌词：用段首行第一个角色的填充、描边和发光，大小按主文字字号计算；"
            "借用角色颜色：大小同样自动计算，颜色固定取所选角色；自选颜色：颜色和大小都在这里设置。")
        add("颜色来源", host._lit_appearance_mode_combo)
        host._lit_role_combo = WheelFocusedComboBox(section)
        compact_property_control(host._lit_role_combo)
        bind(host._lit_role_combo.setToolTip, "使用所选角色的颜色；在「角色」里修改后，这里同步变化。")
        host._lit_role_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                lit_role_name=host._lit_role_combo.currentData()
            )
        )
        host._lit_role_combo.hide()
        add("角色", host._lit_role_combo)
        self._add_color(add, "_lit_fill_btn", "填充颜色", "lit_fill_color")
        self._add_color(add, "_lit_stroke_btn", "描边颜色", "lit_stroke_color")
        self._add_spin(add, "_lit_stroke_width_spin", "描边宽度", 0, 40, "lit_stroke_width", suffix=" px")
        self._add_spin(add, "_lit_stroke_soften_spin", "描边柔化", 0, 40, "lit_stroke_soften", suffix=" px")
        self._add_spin(add, "_lit_opacity_spin", "不透明度", 0, 100, "lit_opacity_pct", suffix=" %")
        self._add_spin(add, "_lit_edge_brightness_spin", "高光亮度", 0, 100, "lit_edge_brightness_pct", suffix=" %")
        host._lit_shadow_check = caption(CheckBox("启用", section))
        host._lit_shadow_check.toggled.connect(
            lambda checked: host._update_style(lit_shadow=checked)
        )
        add("阴影", host._lit_shadow_check)
        yield
        add = section.group("大小与位置").add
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
        bind(host._lit_auto_size_ratio_spin.setToolTip, "每个灯的大小占主文字字号的百分比。")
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
        time_group = section.group("时间")
        add = time_group.add
        self._add_spin(add, "_lit_duration_spin", "持续时间", 0, 60_000, "signals_duration_ms", suffix=" ms")
        self._add_spin(add, "_lit_waiting_time_spin", "结束等待", 0, 60_000, "lit_waiting_time_ms", suffix=" ms")
        self._add_spin(add, "_lit_time_offset_spin", "时间偏移", -60_000, 60_000, "lit_time_offset_ms", suffix=" ms")
        host._lit_bpm_controls = LitBpmControls(section)
        host._lit_bpm_controls.edited.connect(
            lambda enabled, bpm: host._update_style(lit_bpm_enabled=enabled, lit_bpm=bpm)
        )
        time_group.add(None, host._lit_bpm_controls, wide=True)
        yield
        add = section.more_group("转场").add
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
        return section

    def make_animation_section(self, *, incremental: bool = False):
        steps = self._make_animation_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_animation_section_steps(self):
        host = self._host
        # 四个特效共用这一轮构建：粒子参数和段首段尾只建一份，由特效页主体搬到选中的特效下面。
        section, _layout = self._section_factory("入场", switch=True)
        host._entry_section = section
        host._exit_section, _layout = self._section_factory("退场", switch=True)
        host._sing_section, _layout = self._section_factory("唱字动画")
        host._scanline_section, _layout = self._section_factory("扫字线", switch=True)
        host._scanline_enabled_switch = host._scanline_section.header_switch
        bind(host._scanline_enabled_switch.setToolTip, "在唱到的位置叠加一条高亮，可以和任意唱字动画一起使用。")
        host._scanline_enabled_switch.toggled.connect(
            lambda checked: host._update_style(scanline_enabled=checked)
        )
        host._edge_slots = {}
        host._particle_slots = {}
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
        bind(host._entry_lead_spin.setToolTip, "入场动画时长")
        entry_style = section.group("样式")
        entry_style.add("入场动画", host._entry_anim_combo)
        entry_style.add_widget(make_variant_field(host._entry_anim_combo, "entry"))
        host._particle_slots["entry"] = section.slot()
        section.group("时间").add("入场时长", host._entry_lead_spin)
        host._edge_slots["entry"] = section.more_slot()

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
        bind(host._exit_fade_spin.setToolTip, "退场动画时长")
        exit_style = host._exit_section.group("样式")
        exit_style.add("退场动画", host._exit_anim_combo)
        exit_style.add_widget(make_variant_field(host._exit_anim_combo, "exit"))
        host._particle_slots["exit"] = host._exit_section.slot()
        host._exit_section.group("时间").add("退场时长", host._exit_fade_spin)
        host._edge_slots["exit"] = host._exit_section.more_slot()
        # 每个效果、每个阶段保留自己的方向，隐藏输入框不会清空另一项已选的值。
        direction_options = tuple((label, key) for key, label in WIND_DIRECTION_LABELS.items())
        host._animation_direction_combos = {}
        host._animation_direction_fields = {}
        for name, title in ANIMATION_DIRECTION_TITLES.items():
            combo = self._animation_combo(section, direction_options, name)
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(VISUAL_DIRECTION_DEFAULTS[name]))
            field = (entry_style if "entry" in name else exit_style).add(title, combo)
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
            ("布丁弹字", "pudding_sing"),
        ):
            add_choice(host._karaoke_anim_combo, label, value)
        bind(host._karaoke_anim_combo.setToolTip, "正在唱的字使用的动画。整字放大会在唱字期间放大，唱完后缩回。"
            "扫字线是单独的特效，可以和这里的任意动画叠加。")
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
            ("布丁弹字", "pudding_sing"),
        ):
            add_choice(host._reverse_karaoke_anim_combo, label, value)
        bind(host._reverse_karaoke_anim_combo.setToolTip, "只对标记为反向唱字的行生效。扫字线是否用于这些行，在扫字线的「应用范围」里选择。")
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
            ("自带颜色", "default"),
            ("自选颜色", "color"),
            ("跟随歌词 · 提亮", "brighten"),
            ("跟随歌词 · 唱前颜色", "follow_before"),
            ("跟随歌词 · 唱后颜色", "follow_after"),
            ("借用角色颜色", "role"),
        ):
            add_choice(host._scanline_mode_combo, label, value)
        bind(host._scanline_mode_combo.setToolTip, "自带颜色：当前形态原本的颜色；自选颜色：用旁边选的颜色，烈焰棒、水泡和引路星的内层会自动提亮；"
            "跟随歌词：提亮锋面两侧的颜色，或整条使用本行唱前、唱后的颜色；"
            "借用角色颜色：使用所选角色唱后的颜色，渐变取首尾两色，图片取平均色。")
        host._scanline_mode_combo.currentIndexChanged.connect(
            lambda _index: host._update_style(
                scanline_mode=host._scanline_mode_combo.currentData()
            )
        )
        host._scanline_role_combo = WheelFocusedComboBox(host._scanline_section)
        compact_property_control(host._scanline_role_combo)
        bind(host._scanline_role_combo.setToolTip, "使用所选角色的颜色；在「角色」里修改后，这里同步变化。")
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
        bind(host._scanline_brightness_spin.setToolTip, "在歌词颜色上提亮多少：0% 保持原色，100% 为纯白。")
        host._scanline_brightness_spin.valueChanged.connect(
            lambda value: host._update_style(scanline_brightness_pct=value)
        )
        host._scanline_color_btn = host._color_button(
            "scanline_color", getattr(host._style, "scanline_color", "#FFFFFF")
        )
        bind(host._scanline_color_btn.setToolTip, "扫字线的颜色。烈焰棒、水泡和引路星用它画外沿，内层会自动提亮。")
        host._scanline_shape_combo = self._combo(
            host._scanline_section,
            SCANLINE_SHAPE_OPTIONS,
            "scanline_shape",
            preview_category="scanline_shape",
        )
        bind(host._scanline_shape_combo.setToolTip, "普通高亮：一条发光带；能量脉冲：锋面经过时笔画鼓起再恢复；"
            "引路星：横排、竖排都能用；烈焰棒、水泡和自定义图片只用于横排。找不到图片时显示普通高亮。")
        host._scanline_effect_combo = self._combo(
            host._scanline_section,
            SCANLINE_EFFECT_OPTIONS,
            "scanline_effect",
            preview_category="scanline_effect",
        )
        bind(host._scanline_effect_combo.setToolTip, "沿锋面放出的装饰粒子，换到下一个字后继续拖尾。")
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
        host._pudding_strength_control = CanvasSliderSpinBox(
            self._spin_factory(0, PUDDING_STRENGTH_MAX, suffix=" %")
        )
        host._pudding_strength_control.set_slider_range(0, PUDDING_STRENGTH_MAX)
        host._pudding_strength_control.setValue(100)
        bind(host._pudding_strength_control.setToolTip, "控制唱字时压扁和回弹的幅度。0% 只扫色，100% 为默认强度。")
        host._pudding_strength_control.valueChanged.connect(
            lambda value: host._update_style(pudding_strength_pct=value)
        )
        host._pudding_speed_control = CanvasSliderSpinBox(
            self._spin_factory(PUDDING_SPEED_MIN, PUDDING_SPEED_MAX, suffix=" %")
        )
        host._pudding_speed_control.set_slider_range(PUDDING_SPEED_MIN, PUDDING_SPEED_MAX)
        host._pudding_speed_control.setValue(100)
        bind(host._pudding_speed_control.setToolTip, "控制压扁和回弹的快慢。50% 为半速，200% 为两倍速，歌词扫色时间不变。")
        host._pudding_speed_control.valueChanged.connect(
            lambda value: host._update_style(pudding_speed_pct=value)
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
        host._stroke_flash_check = ToggleSwitch(host._sing_section)
        bind(host._stroke_flash_check.setAccessibleName, "唱字闪光")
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
        host._stroke_flash_hover_filter = install_stroke_flash_hover(
            host._stroke_flash_check,
            style_provider=lambda: getattr(host, "_style", None),
        )
        host._stroke_flash_check.toggled.connect(
            lambda checked: host._update_style(karaoke_stroke_flash=checked)
        )

        yield
        host._fx_sing_combo = self._combo(
            host._sing_section,
            FX_SING_OPTIONS,
            "sing_fx",
            preview_category="sing_fx",
        )
        bind(host._fx_sing_combo.setToolTip, "唱字装饰粒子：唱到哪个字就在那个字上生效——星光闪烁=按伪随机"
            "位置冒星、音符飘出=自字框升起、涟漪光环=每字两圈细环扩散"
            "（随机位置/大小/时机）")
        host._fx_particle_mode_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_particle_mode_combo)
        for label, value in FX_PARTICLE_COLOR_MODE_OPTIONS:
            add_choice(host._fx_particle_mode_combo, label, value)
        bind(host._fx_particle_mode_combo.setToolTip, "自带颜色：每种粒子原本的两种颜色；自选颜色：两种颜色随机混合，选成相同就是单色；"
            "跟随歌词：使用所在行唱前、唱后的颜色；借用角色颜色：使用所选角色的颜色。")
        host._fx_particle_mode_combo.currentIndexChanged.connect(
            lambda _index: host._on_fx_color_mode_changed(
                host._fx_particle_mode_combo.currentData()
            )
        )
        host._fx_particle_role_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_particle_role_combo)
        bind(host._fx_particle_role_combo.setToolTip, "使用所选角色的颜色；在「角色」里修改后，这里同步变化。")
        host._fx_particle_role_combo.currentIndexChanged.connect(
            lambda _index: host._on_fx_role_name_changed(
                host._fx_particle_role_combo.currentData()
            )
        )
        host._fx_particle_layers_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_particle_layers_combo)
        for label, value in FX_PARTICLE_LAYER_OPTIONS:
            add_choice(host._fx_particle_layers_combo, label, value)
        bind(host._fx_particle_layers_combo.setToolTip, "从歌词或角色取色时用到哪些部分：仅实色只取文字填充；另外两项分别加上描边、阴影或发光；"
            "全有则都加上。")
        host._fx_particle_layers_combo.currentIndexChanged.connect(
            lambda _index: host._on_fx_layers_changed(
                host._fx_particle_layers_combo.currentData()
            )
        )
        host._fx_size_spin = self._spin_factory(5, 200, suffix=" %")
        bind(host._fx_size_spin.setToolTip, "粒子大小占主文字字号的百分比。")
        host._fx_size_spin.valueChanged.connect(
            lambda value: host._on_fx_size_changed(value)
        )
        host._fx_count_spin = self._spin_factory(1, 64, suffix=" 个")
        bind(host._fx_count_spin.setToolTip, "每个字放出多少粒子。")
        host._fx_count_spin.valueChanged.connect(
            lambda value: host._on_fx_count_changed(value)
        )
        # 滑条按存储的百分比等距，对应的倍数按等比变化；输入框直接显示倍数。
        host._fx_speed_control = CanvasSliderSpinBox(ParticleSpeedSpinBox())
        host._fx_speed_control.set_slider_range(
            PARTICLE_SPEED_PCT_MIN, PARTICLE_SPEED_PCT_MAX
        )
        bind(host._fx_speed_control.setToolTip, "粒子运动的快慢，×1 为原速。只影响粒子自身，逐字的先后和入场提前量仍按歌词时间。")
        host._fx_speed_control.valueChanged.connect(host._on_fx_speed_changed)
        host._fx_life_mode_combo = WheelFocusedComboBox(section)
        compact_property_control(host._fx_life_mode_combo)
        for label, value in (("使用原有效果", "auto"), ("固定值", "fixed"), ("区间值", "range")):
            add_choice(host._fx_life_mode_combo, label, value)
        bind(host._fx_life_mode_combo.setToolTip, "粒子从出现到消失的时间。「使用原有效果」按粒子种类自动决定。")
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
        bind(host._fx_color_btn.setToolTip, "粒子的第一种颜色，与第二种颜色随机混合。")
        host._fx_color_btn2 = host._fx_color_button(
            "color2",
            getattr(host._style, "fx_particle_color2", "#FFFFFF"),
        )
        bind(host._fx_color_btn2.setToolTip, "粒子的第二种颜色，与第一种颜色随机混合。")
        # 双色槽容器：两颗颜色按钮并排，共占参数行的「颜色/来源」列位。
        # 窄窗下自动改竖排——两颗颜色按钮并排要 344px，会把特效页网格的
        # 最小宽度顶到 539px，360px 窄窗就再也降不到 1 列（响应式失效）。
        host._fx_color_slot = ResponsiveControlPair(section)
        host._fx_color_slot.set_widgets(host._fx_color_btn, host._fx_color_btn2)
        host._fx_particle_role_combo.hide()

        yield
        host._section_edge_check = ToggleSwitch(section)
        bind(host._section_edge_check.setToolTip, "每段第一页的入场、最后一页的退场换成另外的动画")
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
        yield
        self._arrange_animation_sections()
        return section

    def _arrange_animation_sections(self) -> None:
        """每个特效都按「样式、颜色、大小与位置、时间」的顺序排列设置。"""
        host = self._host
        edges = host._section_edge_group = EffectGroup("段首段尾", host._entry_section)
        edges.add("单独设置", host._section_edge_check, wide=True)
        host._section_head_field = edges.add("段首入场", host._section_head_anim_combo)
        edges.add_widget(make_variant_field(host._section_head_anim_combo, "entry"))
        host._section_tail_field = edges.add("段尾退场", host._section_tail_anim_combo)
        edges.add_widget(make_variant_field(host._section_tail_anim_combo, "exit"))
        edges.add(None, host._section_edge_both_check, wide=True)
        host._edge_slots["entry"].addWidget(edges)

        style = host._sing_section.group("样式")
        style.add("唱字动画", host._karaoke_anim_combo)
        style.add("反向唱字动画", host._reverse_karaoke_anim_combo)
        style.add("走字边界羽化", host._wipe_feather_control)
        host._zoom_group = host._sing_section.group("整字放大")
        host._zoom_group.add("放大倍数", host._zoom_pulse_peak_control)
        host._zoom_group.add("速度等级", host._zoom_pulse_curve_combo)
        host._pudding_group = host._sing_section.group("布丁弹字")
        host._pudding_group.add("弹性强度", host._pudding_strength_control)
        host._pudding_group.add("回弹速度", host._pudding_speed_control)
        flash = host._sing_section.group("唱字闪光")
        flash.add("启用", host._stroke_flash_check, wide=True)
        host._stroke_flash_fields = (
            flash.add("颜色", host._stroke_flash_color_btn), flash.add("强度", host._stroke_flash_strength))
        particles = host._sing_section.group("粒子")
        particles.add("唱字粒子", host._fx_sing_combo)
        particles.add_widget(make_variant_field(host._fx_sing_combo, "sing_fx"))
        host._particle_slots["sing"] = host._sing_section.slot()

        scanline = host._scanline_section
        style = scanline.group("样式")
        style.add("扫字线形态", host._scanline_shape_combo)
        style.add("应用范围", host._scanline_scope_row)
        style.add("混合模式", host._scanline_blend_row)
        self._fill_scanline_image_group(scanline.group("图片"))
        color = scanline.group("颜色")
        color.add("颜色来源", host._scanline_mode_combo)
        color.add("颜色", host._scanline_color_btn)
        color.add("亮度", host._scanline_brightness_spin)
        color.add("角色", host._scanline_role_combo)
        host._scanline_brightness_spin.hide()
        host._scanline_role_combo.hide()
        size = scanline.group("大小")
        size.add("粗细", host._scanline_width_spin)
        size.add("柔化半径", host._scanline_glow_spin)
        particles = scanline.group("粒子")
        particles.add("锋面粒子", host._scanline_effect_combo)
        particles.add_widget(make_variant_field(host._scanline_effect_combo, "scanline_effect"))
        host._particle_slots["scanline"] = scanline.slot()

        # 三类粒子各存各的数值，共用这一份控件。
        group = host._particle_group = EffectGroup("粒子参数", host._sing_section)
        group.add("颜色来源", host._fx_particle_mode_combo)
        group.add("颜色", host._fx_color_slot)
        group.add("角色", host._fx_particle_role_combo)
        group.add("取色层级", host._fx_particle_layers_combo)
        group.add("大小", host._fx_size_spin)
        group.add("数量", host._fx_count_spin)
        group.add("速度", host._fx_speed_control)
        host._fx_life_mode_field = group.add("寿命", host._fx_life_mode_combo)
        host._fx_life_min_field = group.add("最短寿命", host._fx_life_min_spin)
        host._fx_life_max_field = group.add("最长寿命", host._fx_life_max_spin)
        host._particle_shared_note = caption(QLabel("入场和退场共用这些粒子设置", group))
        host._particle_shared_note.setWordWrap(True)
        themed(host._particle_shared_note, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        group.add_block(host._particle_shared_note)
        host._particle_slots["sing"].addWidget(group)

    def make_effect_board(self) -> EffectBoard:
        """全部设置建好以后，装进演出轨下面的设置区。"""
        host = self._host
        host._effect_board = EffectBoard(host, {
            "post_filter": host._post_filter_section,
            "volume": host._volume_section,
            "lit": host._lit_section,
            "entry": host._entry_section,
            "sing": host._sing_section,
            "scanline": host._scanline_section,
            "exit": host._exit_section,
            "line_band": host._line_band_section,
        })
        gpu = getattr(host, "_gpu_preview", None)
        if gpu is not None:
            host.set_gpu_preview_enabled(gpu)
        lines = getattr(host, "_effect_lines", None)
        if lines is not None:
            host._effect_board.set_lines(*lines)
        host._effect_board.set_scope(getattr(host, "_effect_scope", "all"))
        return host._effect_board

    def make_post_filter_section(self) -> QFrame:
        """画面后期：可叠加多个滤镜，作用于文字本体、字内扫字高亮带和音量柱，绕开行背景与粒子挂件。"""
        host = self._host
        section, layout = self._section_factory("画面后期", switch=True)
        host._post_filter_section = section
        host._post_filter_enabled_switch = section.header_switch
        stack = PostFilterStackEditor(
            section, style_provider=lambda: getattr(host, "_style", None), spin_factory=self._spin_factory
        )
        host._post_filter_stack = stack

        def _on_toggled(checked: bool) -> None:
            if checked and not stack.filters():
                # 首次打开时给一个默认滤镜，和单滤镜时代打开开关即见效一致；添加时一并打开总开关。
                stack.add_kind(default_post_filter().kind)
            else:
                host._update_style(post_filter_enabled=checked)

        host._post_filter_enabled_switch.toggled.connect(_on_toggled)

        def _on_filters(filters) -> None:
            changes: dict[str, Any] = {"post_filters": filters}
            # 关着总开关添加滤镜时一并打开，避免添加后看不到效果。
            if filters and not getattr(getattr(host, "_style", None), "post_filter_enabled", False):
                changes["post_filter_enabled"] = True
            host._update_style(**changes)

        stack.filtersChanged.connect(_on_filters)
        # 旧属性名继续指向选中滤镜的参数控件，样片与测试沿用同一入口。
        host._post_filter_kind_combo = stack.kind_combo
        host._post_filter_trigger_pill = stack.trigger_pill
        host._post_filter_turbulence_preset_combo = stack.turbulence_combo
        host._post_filter_turbulence_preset_field = stack.turbulence_field
        host._post_filter_starburst_mode_combo = stack.starburst_combo
        host._post_filter_starburst_mode_field = stack.starburst_field
        host._post_filter_strength_control = stack.strength_control
        host._post_filter_param_control = stack.param_control
        host._post_filter_param_field = stack.param_field
        host._post_filter_param_label = stack.param_label
        layout.addSpacing(8)
        layout.addWidget(stack)
        return section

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

        def select_animation(_index: int) -> None:
            duration = {"entry_anim": "entry_lead_ms", "exit_anim": "exit_fade_ms"}.get(model_field)
            if not duration:
                host._update_style(**{model_field: combo.currentData()})
                return
            spin = host._entry_lead_spin if model_field == "entry_anim" else host._exit_fade_spin
            changes = animation_selection(model_field, combo.currentData(), duration, spin.value())
            if duration in changes:
                with QSignalBlocker(spin):
                    spin.setValue(changes[duration])
            host._update_style(**changes)

        combo.currentIndexChanged.connect(select_animation)
        return combo

    def make_line_band_section(self, *, incremental: bool = False):
        steps = self._make_line_band_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_line_band_section_steps(self):
        """行背景带：样式（图源与端点）、颜色、大小与位置、图层效果四组。"""
        host = self._host
        section, _layout = self._section_factory("行背景带", switch=True)
        host._line_band_section = section
        host._line_band_enabled_switch = section.header_switch
        host._line_band_enabled_switch.toggled.connect(
            lambda checked: host._update_style(
            _force_global=True, line_band_enabled=checked
        )
        )

        source = section.group("样式")
        add = source.add
        host._line_band_source_grid = source.fields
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
        for title in ("颜色", "大小与位置"):
            section.group(title)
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
        source.add("图片", image_row, wide=True)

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
        source.add_block(host._line_band_preview)

        host._line_band_real_preview = QLabel(section)
        host._line_band_real_preview.setMinimumHeight(96)
        bind(host._line_band_real_preview.setToolTip, "真实效果（与成片同一比例尺：端点缩放、中段铺法、上色、整图投影"
            "发光），随参数实时刷新。")
        source.add_block(host._line_band_real_preview)
        host._line_band_real_preview_driver = LineBandRealPreview(host._line_band_real_preview)

        # 端点不再单独给数字输入框：直接在预览图上拖把手（用户口径
        # 2026-10-24）。保留属性名占位，同步代码按存在性判断，缺控件也不会崩。

        yield
        add = section.groups["大小与位置"].add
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

        color = section.groups["颜色"]
        add = color.add
        self._add_canvas_spin(add, "_line_band_opacity_spin", "不透明度", 0, 100,
                              "line_band_opacity_pct", "hard", suffix=" %", force_global=True)
        # 下面这几行只对部分预设成立（可调色 / 有谱线层 / 有谱号层）。不适用的
        # 时候整行隐藏，不留灰掉的色板（用户口径 2026-10-24）。宿主按 key 控制
        # 显隐，见 ``PropertyPanel._show_line_band_color_rows``。
        host._line_band_color_grid = color.fields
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
        layer_group = section.group("图层效果")
        layer_group.add_block(host._line_band_fx_pill)

        host._line_band_fx_pages: dict[str, QWidget] = {}
        for key in ("shadow", "stroke", "glow"):
            yield
            page = EffectGroup("", section)
            page.title.hide()
            page.layout().setContentsMargins(0, 4, 0, 0)
            layer_group.add_block(page)
            host._line_band_fx_pages[key] = page
            add = page.add

            switch = ToggleSwitch(page)
            switch.setChecked(
                bool(getattr(host._style, f"line_band_{key}_enabled", False))
            )
            switch.toggled.connect(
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

    def _fill_scanline_image_group(self, group: EffectGroup) -> None:
        """自定义图片形态的专属配置组：仅形态选「自定义图片」时显示。

        素材行参考行背景带（只读路径框 + 选择/清除），但按 2026-10 用户
        口径**显示绝对路径**；素材缺失只在组内提示，不弹窗不改形态。
        偏移为 1080 基准存储、按当前输出高度换算显示（与粗细/柔化同口径）；
        取色层级是三个可任意组合的勾选（排列组合，与粒子的四档累进制不同）。
        """

        host = self._host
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
        group.add("扫字线图片", image_row, wide=True)

        host._scanline_image_missing_label = QLabel(group)
        host._scanline_image_missing_label.setStyleSheet("color: #d64545;")
        host._scanline_image_missing_label.setWordWrap(True)
        bind(host._scanline_image_missing_label.setToolTip, "仅提示，不改变设置：渲染会回退普通高亮扫字线；"
            "把素材放回原路径或放到工程（.yurika）所在目录即可恢复")
        group.add_widget(host._scanline_image_missing_label, wide=True)

        host._scanline_image_band_check = caption(CheckBox(
            "同时绘制文字高亮扫字线", group
        ))
        bind(host._scanline_image_band_check.setToolTip, "使用自定义图片时，同时保留普通高亮带。找不到图片时始终显示普通高亮带。")
        host._scanline_image_band_check.toggled.connect(
            lambda checked: host._update_style(
                scanline_image_band_enabled=checked
            )
        )
        group.add(None, host._scanline_image_band_check, wide=True)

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
            group.add(label, control)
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
            group.add(label, control)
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
        group.add("取色层级", layers_row, wide=True)
        hint = caption(QLabel(
            "取色层级可任意组合；动图（GIF/WebP）的上色/描边/装饰会跟随"
            "每一帧轮廓变化", group
        ))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: rgba(128, 128, 128, 200);")
        group.add_block(hint)

        host._scanline_image_group = group
        group.setVisible(False)
