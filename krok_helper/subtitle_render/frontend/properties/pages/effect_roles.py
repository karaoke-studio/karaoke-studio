"""指定角色的演出轨。选择角色只改变编辑和预览对象，编辑通过角色方案写回。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from PyQt6.QtCore import QSignalBlocker, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import PushButton

from krok_helper.subtitle_render.domain.effect_catalog import (
    ROLE_ENTRY_OPTIONS, ROLE_EXIT_OPTIONS, ROLE_SING_OPTIONS, effect_label, effect_options, supports_role_override,
)
from krok_helper.subtitle_render.domain.models import (
    PUDDING_SPEED_MAX, PUDDING_SPEED_MIN, PUDDING_STRENGTH_MAX,
    ZOOM_PULSE_PEAK_PCT_MAX, ZOOM_PULSE_PEAK_PCT_MIN,
)
from krok_helper.subtitle_render.domain.role_effects import (
    IMAGE_FIELDS, MOTION_FIELDS, MOTION_PHASES, ROLE_GROUP_FIELDS, SING_PARAMETERS, RoleEffects,
)
from krok_helper.subtitle_render.domain.timing import extra_singing_particles
from krok_helper.subtitle_render.settings.effect_presets import role_effect_blocks
from ..controls.effect_fields import EffectSection
from ..controls.effect_preview import make_effect_preview_combo
from ..controls.effect_track import SLOTS, EffectState
from ..controls.effect_variants import make_variant_field
from ..controls.grouped_animation_combo import ENTRY_ANIMATION_GROUPS, EXIT_ANIMATION_GROUPS, GroupedAnimationComboBox
from ..controls.inputs import CanvasSliderSpinBox, WheelFocusedComboBox
from ..controls.layout import compact_property_control
from ..text import add_choice, bind, caption, t
from .cell_effects import (
    MOTION_OPTIONS, ImageFields, InheritableParameter, MotionFields, ParticleFields, override_mode,
    wipe_overrides, zoom_curve_combo,
)
from .sing_particles import effect_color_button
from .timing import timing_spin

_LABELS = {"entry": "入场动画", "sing": "唱字动画", "particle": "唱字粒子", "exit": "退场动画"}
_ZOOM = SING_PARAMETERS["zoom_pulse"]
_PUDDING = SING_PARAMETERS["pudding_sing"]
_FLASH = ROLE_GROUP_FIELDS["flash"]
_OPTIONS = {
    "entry": ROLE_ENTRY_OPTIONS, "exit": ROLE_EXIT_OPTIONS, "sing": ROLE_SING_OPTIONS,
    "particle": tuple(pair for pair in effect_options("sing_fx") if pair[1] != "none"),
}
_MODE_LABELS = {"particle": "唱字粒子", "flash": "唱字闪光"}
_DETAIL_LABELS = {"particle": "粒子参数", "flash": "闪光参数"}


class RoleEffectEditor(QWidget):
    """角色选择器放在舞台上方，每个阶段的设置在演出轨下单独显示。"""

    targetChanged = pyqtSignal()

    def __init__(self, host: Any, parent: QWidget) -> None:
        super().__init__(parent)
        self._host = host
        self._board = parent
        self.name = ""
        self._target = None
        self._kept = {}
        self._last_field = ""
        self.sections = {}
        self.modes = {}
        self.combos = {}
        self.motion = {}
        self.parameters: dict[str, InheritableParameter] = {}
        self.duration_groups = {}
        self._details = {}
        self._syncing = False
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.role = WheelFocusedComboBox(self)
        compact_property_control(self.role)
        bind(self.role.setAccessibleName, "指定角色")
        self.role.currentIndexChanged.connect(self._select)
        row.addWidget(self.role, 1)
        self.follow = caption(PushButton("全部跟随全局", self))
        bind(self.follow.setToolTip, "清除这个角色单独设置的特效")
        self.follow.clicked.connect(self._follow)
        row.addWidget(self.follow)

    def _select(self) -> None:
        self.name = self.role.currentData() or ""
        self.targetChanged.emit()

    def can_save_preset(self) -> bool:
        scheme = self._host._style.custom_style_schemes.get(self.name)
        return scheme is not None and bool(role_effect_blocks(scheme.role_effects))

    def apply_preset(self, effects: RoleEffects) -> None:
        self._kept.clear()
        self._write("preset", effects)

    def _follow(self) -> None:
        self._kept.clear()
        self._write("follow", None)

    def _section(self, key: str) -> EffectSection:
        if key not in self.sections:
            section = self.sections[key] = EffectSection(SLOTS[key].title, self._board)
            section.hide()
            self._board.layout().addWidget(section)
            self._build(key, section)
            if key == "sing":
                self._build_singing_parameters(section)
                self._build("flash", section)
                self._build("particle", section)
        return self.sections[key]

    def _build(self, key: str, section: EffectSection) -> None:
        group = section.group(_MODE_LABELS.get(key, "应用方式"))
        self.modes[key] = override_mode(group, lambda choice: self.set_mode(key, choice))
        details = self._details[key] = section.group(_DETAIL_LABELS.get(key, "样式"))
        if key == "flash":
            color = effect_color_button(self._host, details, self._host._style.stroke_flash_color,
                                        lambda value: self._edit(stroke_flash_color=value))
            self.parameters["stroke_flash_color"] = InheritableParameter(
                details, "闪光颜色", color, lambda value: self._edit(stroke_flash_color=value), color.set_color)
            self._percent(details, "闪光强度", "stroke_flash_strength_pct", 0, 100)
            return
        if key == "image":
            self.image = ImageFields(details, self._edit, lambda: self._target)
            return
        if key in ("entry", "exit"):
            groups = ENTRY_ANIMATION_GROUPS if key == "entry" else EXIT_ANIMATION_GROUPS
            available = {value for _, value in _OPTIONS[key]}
            combo = GroupedAnimationComboBox(
                [group for group in groups if available.intersection(group.values)], section, direction=key)
        else:
            combo = make_effect_preview_combo(
                "sing_fx" if key == "particle" else "karaoke_anim", section,
                style_provider=self._sample_style)
        compact_property_control(combo)
        for label, value in _OPTIONS[key]:
            add_choice(combo, label, value)
        self.combos[key] = combo
        combo.currentIndexChanged.connect(lambda: self._edit(**{key: combo.currentData()}))
        details.add(_LABELS[key], combo)
        if key == "particle":
            details.add_widget(make_variant_field(combo, "sing_fx"))
            self.particles = ParticleFields(details, self._edit, self._host)
        else:
            self.motion[key] = MotionFields(details, key, self._edit)
            if key in ("entry", "exit"):
                details.add_widget(make_variant_field(combo, key))
                time = self.duration_groups[key] = section.group("时间")
                field = f"{key}_duration_ms"
                spin = timing_spin(0, 10_000, suffix=" ms")
                self.parameters[field] = InheritableParameter(
                    time, "入场时长" if key == "entry" else "退场时长", spin,
                    lambda value: self._edit(**{field: value}))

    def _sample_style(self):
        style = self._host._style
        scheme = style.custom_style_schemes.get(self.name)
        fx = scheme.role_effects if scheme else None
        if fx is None:
            return style
        return replace(style, **{name: getattr(fx, name) for name in (*_ZOOM, *_PUDDING, *_FLASH, "wipe_feather_px")
                                 if getattr(fx, name) is not None})

    def _percent(self, group: EffectGroup, title: str, field: str, minimum: int, maximum: int) -> None:
        slider = CanvasSliderSpinBox(timing_spin(minimum, maximum, suffix=" %"), group)
        slider.set_slider_range(minimum, maximum)
        self.parameters[field] = InheritableParameter(group, title, slider, lambda value: self._edit(**{field: value}))

    def _build_singing_parameters(self, section: EffectSection) -> None:
        zoom = self.zoom = section.group("整字放大")
        self._percent(zoom, "放大倍数", "zoom_pulse_peak_pct", ZOOM_PULSE_PEAK_PCT_MIN, ZOOM_PULSE_PEAK_PCT_MAX)
        curve = zoom_curve_combo(zoom)
        curve.set_peak_pct_provider(self.parameters["zoom_pulse_peak_pct"].control.value)
        curve.set_style_provider(self._sample_style)
        curve.currentIndexChanged.connect(lambda _index: self._edit(zoom_pulse_curve_level=curve.currentData()))
        self.parameters["zoom_pulse_curve_level"] = InheritableParameter(
            zoom, "速度等级", curve, lambda value: self._edit(zoom_pulse_curve_level=value),
            lambda value: curve.setCurrentIndex(curve.findData(value)))
        pudding = self.pudding = section.group("布丁弹字")
        self._percent(pudding, "弹性强度", "pudding_strength_pct", 0, PUDDING_STRENGTH_MAX)
        self._percent(pudding, "回弹速度", "pudding_speed_pct", PUDDING_SPEED_MIN, PUDDING_SPEED_MAX)
        wipe = section.group("走字")
        self.feather_spin = timing_spin(0, 120, suffix=" px")
        feather = CanvasSliderSpinBox(self.feather_spin, wipe)
        feather.valueChanged.connect(lambda px: self._edit(wipe_feather_px=self._host._scanline_base_px(px)))
        self.parameters["wipe_feather_px"] = InheritableParameter(
            wipe, "走字边界羽化", feather, lambda value: self._edit(wipe_feather_px=value),
            self._set_feather_value)
        self.wave, self.shine = wipe_overrides(wipe, self._edit)

    def _set_feather_value(self, value: int) -> None:
        maximum = self._host._scanline_display_px(120)
        feather = self.parameters["wipe_feather_px"].control
        self.feather_spin.setRange(0, maximum)
        feather.set_slider_range(0, maximum)
        feather.setValue(self._host._scanline_display_px(value))

    def set_mode(self, key: str, mode: str) -> None:
        if self._syncing or not mode:
            return
        if mode != "own":
            off = mode == "off"
            values = {field: getattr(RoleEffects(), field) for field in ROLE_GROUP_FIELDS[key]}
            if key == "image":
                values["image_path"] = "" if off else None
            elif key == "flash":
                values["karaoke_stroke_flash"] = False if off else None
            else:
                values[key] = "none" if off else "inherit"
        elif key in self._kept:
            values = self._kept[key]
        elif key == "flash":
            values = {"karaoke_stroke_flash": True}
        elif key == "image":
            if not self._host._style.image_path:
                if not self.image.choose():
                    self.targetChanged.emit()
                return
            values = {field: getattr(self._host._style, field) for field in IMAGE_FIELDS}
        else:
            style = self._host._style
            value = getattr(style, MOTION_PHASES.get(key, "sing_fx"))
            if value in (kind for _label, kind in _OPTIONS[key]):
                values = {key: value}
                if key == "particle":
                    values["sing_fx_extra"] = style.sing_fx_extra
                else:
                    values.update({field: getattr(style, field) for field in MOTION_FIELDS[key]})
            else:
                options = MOTION_OPTIONS.get(key, _OPTIONS[key])
                values = {key: options[0][1]}
        self._edit(**values)

    def refresh(self, names: list[str], key: str, global_state: EffectState) -> None:
        if self.name not in names:
            current = self._host._current_custom_scheme_name()
            self.name = current if current in names else next(iter(names), "")
        with QSignalBlocker(self.role):
            if names != [self.role.itemData(i) for i in range(self.role.count())]:
                self.role.clear()
                for name in names:
                    self.role.addItem(name, name)
            self.role.setCurrentIndex(self.role.findData(self.name))
            self.role.setToolTip(self.name)
        target = self._host._project_generation, self.name
        if target != self._target:
            self._target = target
            self._kept.clear()
            self._last_field = ""
        if not self.name:
            return
        own = self._host._style.custom_style_schemes[self.name].role_effects
        self.follow.setEnabled(own is not None)
        fx = own or RoleEffects()
        section = self._section(key)
        self._syncing = True
        try:
            self._fill(key, fx)
            if key == "sing":
                style = self._host._style
                self.parameters["wipe_feather_px"].refresh(fx.wipe_feather_px, style.wipe_feather_px)
                self.wave.refresh(fx.wave_pct, style.wave_pct)
                self.shine.refresh(fx.wipe_shine_pct, style.wipe_shine_pct)
                self._fill("flash", fx)
                self._fill("particle", fx)
        finally:
            self._syncing = False
        if key in ("entry", "exit") and getattr(fx, key) != "inherit":
            action = getattr(self._host._style, MOTION_PHASES[key])
            if not supports_role_override(key, action):
                bind(section.note.setText, "「{effect}」仍作用于整行", effect=t(effect_label(key, action)))
                return
        bind(section.note.setText, "全局：{value}", value=global_state.value.replace("\n", " · ") or t("关"))

    def _fill(self, key: str, fx: RoleEffects) -> None:
        value = getattr(fx, ROLE_GROUP_FIELDS[key][0])
        mode = "follow" if value in (None, "inherit") else "off" if value in ("none", "", False) else "own"
        self.modes[key].setCurrentItem(mode)
        self._details[key].setVisible(mode == "own")
        if key in self.duration_groups:
            self.duration_groups[key].setVisible(mode == "own")
        if key == "sing":
            self.zoom.setVisible(value == "zoom_pulse")
            self.pudding.setVisible(value == "pudding_sing")
        if mode != "own":
            return
        self._kept[key] = {field: getattr(fx, field) for field in ROLE_GROUP_FIELDS[key]}
        if key == "image":
            self.image.refresh(fx)
            return
        style = self._host._style
        if key == "flash":
            for field in _FLASH[1:]:
                self.parameters[field].refresh(getattr(fx, field), getattr(style, field))
            return
        if key in self.duration_groups:
            field = f"{key}_duration_ms"
            self.parameters[field].refresh(getattr(fx, field), style.entry_lead_ms if key == "entry" else style.exit_fade_ms)
        if key == "sing":
            for field in (*_ZOOM, *_PUDDING):
                self.parameters[field].refresh(getattr(fx, field), getattr(style, field))
        combo = self.combos[key]
        combo.setCurrentIndex(combo.findData(value))
        if key == "particle":
            self.particles.refresh(self._host._style, fx, value)
        else:
            self.motion[key].refresh(fx, value)

    def states(self, global_states: dict[str, EffectState]) -> dict[str, EffectState]:
        fx = self._host._style.custom_style_schemes[self.name].role_effects or RoleEffects()
        states = {}
        for key in self._board.track.active_keys():
            value = getattr(fx, ROLE_GROUP_FIELDS[key][0])
            own = value not in (None, "inherit")
            enabled = value not in ("", "none") if own else global_states[key].on
            labels = []
            if own and enabled:
                if key == "image":
                    labels.append(t(dict(before="文字前", after="文字后", above="文字上方")[fx.image_position]))
                else:
                    labels.extend(t(title) for title, kind in _OPTIONS[key] if kind == value)
            if key == "sing":
                if fx.particle != "inherit":
                    own = True
                    if fx.particle != "none":
                        enabled = True
                        labels.append(t(effect_label("sing_fx", fx.particle)))
                    else:
                        labels.append(t("无唱字粒子"))
                if fx.karaoke_stroke_flash is not None:
                    own = True
                    enabled |= fx.karaoke_stroke_flash
                    labels.append(t("唱字闪光") if fx.karaoke_stroke_flash else
                                  t("{effect}：{value}", effect=t("唱字闪光"), value=t("关")))
                if fx.wipe_feather_px is not None:
                    own = True
                    enabled |= fx.wipe_feather_px > 0
                    labels.append(f"{t('走字边界羽化')} {self._host._scanline_display_px(fx.wipe_feather_px)} px")
                if fx.wave_pct is not None:
                    own = True
                    enabled |= fx.wave_pct > 0
                    labels.append(f"{t('走字波幅')} {fx.wave_pct}%")
                if fx.wipe_shine_pct is not None:
                    own = True
                    enabled |= fx.wipe_shine_pct > 0
                    labels.append(f"{t('双道反光')} {fx.wipe_shine_pct}%")
            states[key] = EffectState(enabled, "\n".join(labels) if own else t("跟随全局"), own=own)
        return states

    def _edit(self, **changes) -> None:
        if self._syncing or not self.name:
            return
        fx = self._host._style.custom_style_schemes[self.name].role_effects or RoleEffects()
        if "particle" in changes:
            changes.setdefault("sing_fx_extra", extra_singing_particles(fx.sing_fx_extra, changes["particle"]))
        updated = replace(fx, **changes)
        self._write(next(iter(changes)), None if updated == RoleEffects() else updated)

    def _write(self, field: str, value: RoleEffects | None) -> None:
        host = self._host
        if host._syncing or host._style.custom_style_schemes[self.name].role_effects == value:
            return
        # 撤销按样式路径合并，整个 role_effects 只有一个路径。换控件时分开计步。
        if field != self._last_field or field in {"entry", "exit", "sing", "particle", "image_path", "karaoke_stroke_flash", "preset"}:
            host.styleEditBoundary.emit()
        self._last_field = field
        host._update_style(**host._role_controller.effect_changes(host._style, self.name, value))
