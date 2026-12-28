"""「选中的行」的设置区：每个特效先选跟随全局还是单独设置，再改这几行自己的值。

读到和写回的都是 ``LineEffects``，不碰全局样式；工程的写入与撤销由主窗口负责。
"""

from __future__ import annotations

from dataclasses import replace
from itertools import groupby
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    FluentIcon as FIF, PushButton as FluentPushButton, TransparentPushButton,
    TransparentToggleToolButton, TransparentToolButton,
)

from krok_helper.subtitle_render.domain.effect_catalog import SING_OPTIONS, animation_selection, effect_label, effect_options
from krok_helper.subtitle_render.domain.line_effects import LINE_OPTION_FIELDS, LineEffects, style_with_line_effects
from krok_helper.subtitle_render.domain.role_effects import IMAGE_FIELDS, MOTION_FIELDS
from krok_helper.subtitle_render.domain.timing import (
    ENTRY_PARTICLE_ANIMS, EXIT_PARTICLE_ANIMS, WIND_DIRECTION_LABELS, LinePostFilterOverride, ParticleSettings,
    default_post_filter, extra_singing_particles, visual_direction_field,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.settings.preferences import EffectViewPreferences
from krok_helper.ui_kit import ElidedLabel
from ..controls.effect_fields import EffectSection
from ..controls.effect_preview import make_effect_preview_combo
from ..controls.effect_track import SLOTS, EffectState
from ..controls.effect_variants import make_variant_field
from ..controls.grouped_animation_combo import (
    ANIMATION_DIRECTION_TITLES, DIRECTION_PREVIEW_PROPERTIES, ENTRY_ANIMATION_GROUPS, EXIT_ANIMATION_GROUPS,
    GroupedAnimationComboBox,
)
from ..controls.inputs import WheelFocusedComboBox
from ..controls.layout import compact_property_control
from ..controls.page_navigation import PropertyPageNavigation
from ..controls.roll_widgets import AdaptiveRow
from ..text import add_choice, bind, caption, icon_tip, t
from .cell_effects import ImageFields, MotionFields, ParticleFields, wipe_overrides
from .post_filter_stack import PostFilterStackEditor, post_filter_stack_label
from .timing import timing_spin

_SING_FIELDS = ("karaoke_anim", "sing_fx", "karaoke_stroke_flash")
_FOLLOW, _OFF, _ON, _OWN = "follow", "off", "on", "own"
_MODE_LABELS = {_FOLLOW: "跟随全局", _OFF: "关", _ON: "开", _OWN: "单独设置"}
_MODES = {
    **dict.fromkeys(("entry", "exit", "post_filter", "image"), (_FOLLOW, _OFF, _OWN)),
    **dict.fromkeys(("volume", "lit", "scanline"), (_FOLLOW, _OFF, _ON)),
    "sing": (_FOLLOW, _OWN),
}
# 滑块和数值框连续变化时，工程最多每隔这么久写一次；画面和格子仍然立刻更新。
_LIVE_WRITE_MS = 120


def _anim(key: str) -> str:
    return f"{key}_anim"


def _duration(key: str) -> str:
    return f"{key}_duration_ms"


class LineEffectEditor(QObject):
    """选中几行就改几行；几行的设置不同时先不显示细节，选定一种方式后统一。"""

    changed = pyqtSignal()
    edited = pyqtSignal(object, str)
    """每行的新设置，以及改动的控件名；宿主据此合并连续的撤销步骤。"""

    def __init__(self, host: Any, parent: QWidget) -> None:
        super().__init__(parent)
        self._host = host
        self._parent = parent
        self.rows: tuple[int, ...] = ()
        self.effects: tuple[LineEffects, ...] = ()
        self.sections: dict[str, EffectSection] = {}
        self.modes: dict[str, PropertyPageNavigation] = {}
        self.combos: dict[str, WheelFocusedComboBox] = {}
        self.motion: dict[str, MotionFields] = {}
        self.durations: dict[str, QWidget] = {}
        self.directions: dict[str, WheelFocusedComboBox] = {}
        self._notes: dict[str, QLabel] = {}
        self._own_groups: dict[str, list[QWidget]] = {}
        # 改成跟随或关闭以后再切回来，恢复刚才的细节。
        self._kept: dict[str, Any] = {}
        # 展开唱字设置只改变界面。直到选定具体项目，选中行仍沿用原有的角色和全局设置。
        self._editing_sing = False
        self._syncing = False
        self._pending = ""
        self._write_timer = QTimer(self)
        self._write_timer.setSingleShot(True)
        self._write_timer.setInterval(_LIVE_WRITE_MS)
        self._write_timer.timeout.connect(self.flush)

    # ------------------------------------------------------------------ 数据

    def set_lines(self, rows: tuple[int, ...], effects: tuple[LineEffects, ...]) -> None:
        if rows != self.rows:
            self._kept.clear()
        elif self._pending or effects == self.effects:
            return
        self._editing_sing = False
        self.rows, self.effects = rows, effects
        self.changed.emit()

    def flush(self) -> None:
        """把还没写出去的连续改动交给宿主。"""
        self._write_timer.stop()
        control, self._pending = self._pending, ""
        if control:
            self.edited.emit(self.effects, control)

    def _edit(self, change: Callable[[LineEffects], LineEffects], control: str, *, live: bool = False) -> None:
        if self._syncing or not self.effects:
            return
        effects = tuple(change(line) for line in self.effects)
        if effects == self.effects:
            return
        if self._pending and self._pending != control:
            self.flush()
        self.effects = effects
        self._pending = control
        self.changed.emit()
        if not live:
            self.flush()
        elif not self._write_timer.isActive():
            self._write_timer.start()

    def _choose(self, control: str, *, live: bool = False, **changes) -> None:
        self._edit(lambda line: line.with_choices(**changes), control, live=live)

    def _edit_fields(self, **changes) -> None:
        field = next(iter(changes))
        self._choose(field, live=field.endswith("_pct") or field == "particle_settings", **changes)

    def _setting(self, key: str) -> Optional[tuple]:
        """这几行共同的设置；不一致时返回 ``None``。"""
        settings = {line.setting(key) for line in self.effects}
        return settings.pop() if len(settings) == 1 else None

    def mode(self, key: str) -> str:
        """当前方式；几行不一致时为空。"""
        if key == "sing" and self._editing_sing:
            return _OWN
        setting = self._setting(key)
        if setting is None:
            return ""
        return self._mode_of(key, setting)

    @staticmethod
    def _mode_of(key: str, setting: tuple) -> str:
        if not setting:
            return _FOLLOW
        value = setting[0]
        if key == "image":
            return _OWN if value else _OFF
        if _ON in _MODES[key]:
            return _ON if value else _OFF
        off = not value.filters if key == "post_filter" else key != "sing" and value == "none"
        return _OFF if off else _OWN

    def set_mode(self, key: str, mode: str) -> None:
        if self._syncing or not mode:
            return
        if key == "sing":
            self._editing_sing = mode == _OWN
            if self._editing_sing or self._setting("sing") == ():
                self.changed.emit()
                return
        if (key == "image" and mode == _OWN and key not in self._kept and not self._host._style.image_path
                and not any(line.choices().image_path for line in self.effects)):
            if not self.image.choose():
                self.changed.emit()
            return
        if mode == _OWN:
            change = self._apply_details(key, self._kept.get(key) or self._initial_details(key))
        elif key in ("entry", "exit"):
            # 只关掉动画时时长留着，以后换成别的动画还是原来的长度。
            changes = {_anim(key): "inherit" if mode == _FOLLOW else "none"}
            change = lambda line: line.with_choices(**changes)  # noqa: E731
        elif key == "image":
            change = lambda line: line.with_choices(image_path=None if mode == _FOLLOW else "")  # noqa: E731
        elif key == "post_filter":
            value = None if mode == _FOLLOW else LinePostFilterOverride()
            change = lambda line: replace(line, post_filter=value)  # noqa: E731
        elif key in ("volume", "lit"):
            switched = {key: {_FOLLOW: None, _OFF: False, _ON: True}[mode]}
            change = lambda line: replace(line, **switched)  # noqa: E731
        elif key == "sing":
            change = lambda line: line.with_choices(  # noqa: E731
                karaoke_anim="inherit", sing_fx="inherit", karaoke_stroke_flash=None, wave_pct=None, wipe_shine_pct=None)
        else:
            enabled = {_FOLLOW: None, _OFF: False, _ON: True}[mode]
            change = lambda line: line.with_choices(scanline_enabled=enabled)  # noqa: E731
        self._edit(change, f"{key}.mode")

    @staticmethod
    def _details(key: str, line: LineEffects) -> Any:
        """单独设置时要整组保存的内容。"""
        if key == "post_filter":
            return line.post_filter
        return {name: getattr(line.choices(), name) for name in LINE_OPTION_FIELDS[key]}

    @staticmethod
    def _apply_details(key: str, details: Any) -> Callable[[LineEffects], LineEffects]:
        if key == "post_filter":
            return lambda line: replace(line, post_filter=details)
        return lambda line: line.with_choices(**details)

    def _initial_details(self, key: str) -> Any:
        """几行里已经有单独设置的就用它，否则从全局现在的值开始改。"""
        for line in self.effects:
            if self._mode_of(key, line.setting(key)) == _OWN:
                return self._details(key, line)
        style = self._host._style
        if key == "post_filter":
            return LinePostFilterOverride(filters=tuple(style.post_filters) or (default_post_filter(),))
        if key == "image":
            values = {name: getattr(style, name) for name in IMAGE_FIELDS}
            # 手动给某行加图时，即使全局只在段首或换人时显示，也能立即看到。
            if style.image_scope not in ("run", "line"):
                values["image_scope"] = "line"
            return values
        motion = {name: getattr(style, name) for name in MOTION_FIELDS[key]}
        kind = getattr(style, _anim(key))
        duration = style.entry_lead_ms if key == "entry" else style.exit_fade_ms
        return {_anim(key): kind if kind != "none" else "fade", _duration(key): max(int(duration), 0) or 300, **motion}

    def follow_all(self) -> None:
        self._editing_sing = False
        self._kept.clear()
        self._edit(LineEffects.following, "follow_all")

    def follows_all(self) -> bool:
        return all(line == line.following() for line in self.effects)

    def style(self) -> Any:
        """第一行实际生效的特效；几行相同的项都以它为准。"""
        return style_with_line_effects(self._host._style, self.effects[0])

    # ------------------------------------------------------------------ 控件

    def section(self, key: str) -> EffectSection:
        """第一次用到某个特效时才建它的控件。"""
        section = self.sections.get(key)
        if section is None:
            section = self.sections[key] = EffectSection(SLOTS[key].title, self._parent)
            section.hide()
            self._parent.layout().addWidget(section)
            self._own_groups[key] = []
            group = section.group("应用方式")
            self.modes[key] = pill = self._pill([(mode, _MODE_LABELS[mode]) for mode in _MODES[key]])
            pill.currentItemChanged.connect(lambda mode, name=key: self.set_mode(name, mode))
            group.add(None, pill, wide=True)
            note = self._notes[key] = QLabel(section)
            note.setWordWrap(True)
            themed(note, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
            group.add_block(note)
            {"entry": self._build_motion, "exit": self._build_motion, "sing": self._build_sing,
             "post_filter": self._build_post_filter, "image": self._build_image,
             }.get(key, lambda _key, _section: None)(key, section)
        return section

    @staticmethod
    def _pill(items) -> PropertyPageNavigation:
        pill = PropertyPageNavigation(compact=True)
        for key, label in items:
            pill.addItem(key, label)
        return pill

    def _own_group(self, key: str, section: EffectSection, title: str):
        group = section.group(title)
        self._own_groups[key].append(group)
        return group

    def _build_motion(self, key: str, section: EffectSection) -> None:
        entry = key == "entry"
        combo = GroupedAnimationComboBox(ENTRY_ANIMATION_GROUPS if entry else EXIT_ANIMATION_GROUPS, section)
        compact_property_control(combo)
        for label, value in effect_options(key):
            add_choice(combo, label, value)

        def select_animation(_index: int) -> None:
            duration = _duration(key)
            self._edit(lambda line: line.with_choices(**animation_selection(
                _anim(key), combo.currentData(), duration, getattr(line.choices(), duration))), f"{key}.anim")

        combo.currentIndexChanged.connect(select_animation)
        self.combos[key] = combo
        style = self._own_group(key, section, "样式")
        style.add("入场动画" if entry else "退场动画", combo)
        style.add_widget(make_variant_field(combo, key))
        self.motion[key] = MotionFields(style, key, self._edit_fields)
        for kind in DIRECTION_PREVIEW_PROPERTIES:
            name = visual_direction_field(kind, entry)
            picker = WheelFocusedComboBox(section)
            compact_property_control(picker)
            add_choice(picker, "跟随全局", None)
            for value, label in WIND_DIRECTION_LABELS.items():
                add_choice(picker, label, value)
            picker.currentIndexChanged.connect(
                lambda _index, field=name, control=picker: self._choose(field, **{field: control.currentData()}))
            style.add(ANIMATION_DIRECTION_TITLES[name], picker)
            self.directions[name] = picker
        spin = self.durations[key] = timing_spin(0, 10_000, suffix=" ms")
        spin.valueChanged.connect(
            lambda value: self._choose(f"{key}.duration", live=True, **{_duration(key): value}))
        self._own_group(key, section, "时间").add("入场时长" if entry else "退场时长", spin)

    def _build_image(self, key: str, section: EffectSection) -> None:
        self.image = ImageFields(self._own_group(key, section, "样式"), self._edit_fields,
                                 lambda: (self._host._project_generation, self.rows))

    def _build_sing(self, key: str, section: EffectSection) -> None:
        style = self._own_group(key, section, "样式")
        style.add("唱字动画", self._sing_combo("karaoke_anim", section, SING_OPTIONS))
        self.motion[key] = MotionFields(style, key, self._edit_fields)
        wipe = self._own_group(key, section, "走字")
        self.wave, self.shine = wipe_overrides(wipe, self._edit_fields)
        flash = self.combos["karaoke_stroke_flash"] = WheelFocusedComboBox(section)
        compact_property_control(flash)
        for label, value in (("跟随全局", None), ("关", False), ("开", True)):
            add_choice(flash, label, value)
        flash.currentIndexChanged.connect(
            lambda _index: self._choose("sing.flash", karaoke_stroke_flash=flash.currentData()))
        style.add("唱字闪光", flash)
        particles = self._own_group(key, section, "粒子")
        combo = self._sing_combo("sing_fx", section, effect_options("sing_fx"))
        particles.add("唱字粒子", combo)
        particles.add_widget(make_variant_field(combo, "sing_fx"))
        self.particles = ParticleFields(particles, self._edit_fields, self._host,
                                        edit_parameters=self._edit_particle_parameters)
        self.direction_pill = self._pill((("forward", "正向"), ("reverse", "反向")))
        bind(self.direction_pill.setToolTip, "反向时按时间戳倒着走字：横排从右往左，竖排从下往上。")
        self.direction_pill.currentItemChanged.connect(
            lambda way: self._edit(lambda line: line.with_reverse(way == "reverse"), "sing.reverse"))
        section.group("走字方向").add(None, self.direction_pill, wide=True)

    def _edit_particle_parameters(self, **changes) -> None:
        """多选时只统一改过的粒子参数，保留每行自己的其余值。"""
        def update(line: LineEffects) -> LineEffects:
            params = line.choices().particle_settings or ParticleSettings.from_style(self._host._style)
            return line.with_choices(particle_settings=replace(params, **changes))

        self._edit(update, "particle_settings", live=True)

    def _sing_combo(self, field: str, section: EffectSection, options) -> WheelFocusedComboBox:
        """唱字动画和唱字粒子各选各的，都可以单独留着跟随全局。"""
        combo = make_effect_preview_combo(
            field, section, style_provider=lambda: self._host._style,
            inherit_key_provider=lambda: getattr(self._host._style, field))
        compact_property_control(combo)
        for label, value in (("跟随全局", "inherit"), *options):
            add_choice(combo, label, value)
        def select(_index: int) -> None:
            value = combo.currentData()
            if field == "sing_fx":
                self._edit(lambda line: line.with_choices(
                    sing_fx=value, sing_fx_extra=extra_singing_particles(line.choices().sing_fx_extra, value)),
                    "sing.sing_fx")
            else:
                self._choose(f"sing.{field}", **{field: value})

        combo.currentIndexChanged.connect(select)
        self.combos[field] = combo
        return combo

    def _build_post_filter(self, key: str, section: EffectSection) -> None:
        self.stack = PostFilterStackEditor(section, style_provider=lambda: self._host._style)
        self.stack.filtersChanged.connect(lambda filters: self._edit(
            lambda line: replace(line, post_filter=LinePostFilterOverride(filters=filters)),
            "post_filter.filters", live=True))
        section.content_layout.addSpacing(8)
        section.content_layout.addWidget(self.stack)
        self._own_groups[key].append(self.stack)

    # ------------------------------------------------------------------ 显示

    def refresh(self, key: str, global_state: EffectState) -> None:
        """把选中行的值填进这个特效的控件，不会反过来改动工程。"""
        section = self.section(key)
        mode = self.mode(key)
        self._syncing = True
        try:
            self._select(self.modes[key], mode)
            for group in self._own_groups[key]:
                group.setVisible(mode == _OWN)
            if key == "sing":
                ways = {line.wipe_reverse for line in self.effects}
                self._select(self.direction_pill, "" if len(ways) != 1 else "reverse" if ways.pop() else "forward")
            if mode == _OWN:
                self._fill(key)
        finally:
            self._syncing = False
        bind(section.note.setText, "全局：{value}", value=global_state.value.replace("\n", " · ") or t("关"))
        self._show_note(key, mode)

    @staticmethod
    def _select(pill: PropertyPageNavigation, key: str) -> None:
        if key:
            pill.setCurrentItem(key)
        else:
            pill.clear_current()

    def _fill(self, key: str) -> None:
        first = self.effects[0]
        if key != "sing":
            self._kept[key] = self._details(key, first)
        if key == "post_filter":
            if self.stack.filters() != first.post_filter.filters:
                self.stack.set_filters(first.post_filter.filters)
            return
        chosen = first.choices()
        if key == "image":
            self.image.refresh(chosen)
            return
        if key == "sing":
            self._editing_sing = True
            for field in _SING_FIELDS:
                combo = self.combos[field]
                value = getattr(chosen, field)
                if any(getattr(line.choices(), field) != value for line in self.effects[1:]):
                    combo.setCurrentIndex(-1)
                    combo.setPlaceholderText(t("各行不同"))
                else:
                    combo.setCurrentIndex(combo.findData(value))
            self.motion[key].refresh(chosen, self.combos["karaoke_anim"].currentData())
            self.wave.refresh(chosen.wave_pct, self._host._style.wave_pct)
            self.shine.refresh(chosen.wipe_shine_pct, self._host._style.wipe_shine_pct)
            self.particles.refresh(self._host._style, chosen, self.combos["sing_fx"].currentData() or "inherit")
            return
        self.motion[key].refresh(chosen, getattr(chosen, _anim(key)))
        combo = self.combos[key]
        combo.setCurrentIndex(max(0, combo.findData(getattr(chosen, _anim(key)))))
        self.durations[key].setValue(max(int(getattr(chosen, _duration(key))), 0))
        entry = key == "entry"
        used = visual_direction_field(getattr(chosen, _anim(key)), entry)
        preview = {name: getattr(chosen, name) or getattr(self._host._style, name) for name in ANIMATION_DIRECTION_TITLES}
        for kind in DIRECTION_PREVIEW_PROPERTIES:
            name = visual_direction_field(kind, entry)
            picker = self.directions[name]
            picker.setCurrentIndex(max(0, picker.findData(getattr(chosen, name))))
            picker.setVisible(name == used)
        combo.set_preview_directions(preview, self._host._style.vertical)

    def _show_note(self, key: str, mode: str) -> None:
        label = self._notes[key]
        style = self._host._style
        source, fields = "", {}
        if key == "sing" and self._setting(key) is None:
            source = "各行设置不同。数值显示第一行的设置，只统一你修改的项目。"
        elif not mode:
            source, fields = "所选 {count} 行的设置不一样，选一种方式就会统一。", {"count": len(self.effects)}
        elif key in ("volume", "lit") and mode == _FOLLOW:
            source = "跟随全局时，只在每段的第一行出现。"
        elif mode == _ON and not getattr(style, {"volume": "volume_enabled", "lit": "lit_enabled"}.get(key, ""), True):
            source, fields = "全局还没有打开{effect}，打开以后这里的设置才会生效。", {"effect": t(SLOTS[key].title)}
        elif key == "sing" and mode == _OWN and style.reverse_karaoke_anim != "inherit" and any(
                line.wipe_reverse and line.choices().karaoke_anim != "inherit" for line in self.effects):
            source = "反向走字的行使用全局里的「反向唱字动画」。"
        elif mode == _OWN and self._uses_particles(key):
            source = "粒子的颜色、大小和数量使用全局设置。"
        bind(label.setText, source, **fields)
        label.setVisible(bool(source))

    def _uses_particles(self, key: str) -> bool:
        chosen = self.effects[0].choices()
        return {
            "entry": chosen.entry_anim in ENTRY_PARTICLE_ANIMS,
            "exit": chosen.exit_anim in EXIT_PARTICLE_ANIMS,
        }.get(key, False)

    def states(self) -> dict[str, EffectState]:
        """演出轨的格子：单独设置过的显示自己的值，其余显示跟随全局。"""
        style = self.style()
        on = {
            "post_filter": style.post_filter_enabled and any(entry.enabled for entry in style.post_filters),
            "entry": style.entry_anim != "none",
            "exit": style.exit_anim != "none",
            "volume": style.volume_enabled,
            "lit": style.lit_enabled,
            "sing": True,
            "scanline": style.scanline_enabled,
            "image": bool(style.image_path),
        }
        states = {}
        for key, active in on.items():
            setting = self._setting(key)
            ways = {line.wipe_reverse for line in self.effects} if key == "sing" else {False}
            if setting is None or len(ways) != 1:
                value, own = t("各行不同"), True
            else:
                own = bool(setting) or True in ways
                value = self._value(key, setting) if setting else t("跟随全局")
                if True in ways:
                    value = f"{value}\n{t('反向')}" if setting else t("反向")
            states[key] = EffectState(bool(active), value, own=own)
        return states

    @staticmethod
    def _value(key: str, setting: tuple) -> str:
        value = setting[0]
        if key in ("entry", "exit"):
            return "" if value == "none" else t(effect_label(key, value))
        if key == "image":
            return t({"before": "文字前", "after": "文字后", "above": "文字上方"}[setting[2]]) if value else ""
        if key == "sing":
            _value, particles, flash = setting[:3]
            parts = [t(label) for label, kind in SING_OPTIONS if kind == value]
            if flash is not None:
                parts.append(t("唱字闪光") if flash else t("{effect}：{value}", effect=t("唱字闪光"), value=t("关")))
            if particles != "inherit":
                parts.append(t("无唱字粒子") if particles == "none" else t(effect_label("sing_fx", particles)))
            if value == "none" and (flash or particles not in ("inherit", "none")):
                parts.pop(0)  # 有别的内容时不必再写「无」
            wave = setting[LINE_OPTION_FIELDS["sing"].index("wave_pct")]
            if wave is not None:
                parts.append(f"{t('走字波幅')} {wave}%")
            shine = setting[LINE_OPTION_FIELDS["sing"].index("wipe_shine_pct")]
            if shine is not None:
                parts.append(f"{t('双道反光')} {shine}%")
            return "\n".join(parts)
        if key == "post_filter":
            return post_filter_stack_label(value.filters)
        return t("开") if value else ""


class EffectScopeBar(QWidget):
    """特效页顶部的编辑范围和逐行选择摘要。"""

    scopeChanged = pyqtSignal(str)
    followRequested = pyqtSignal()

    def __init__(self, presets: tuple[QWidget, QLabel], parent: QWidget) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        self.pill = PropertyPageNavigation(self, compact=True)
        self.pill.addItem("all", "全部歌词")
        self.pill.addItem("role", "指定角色")
        self.pill.addItem("lines", "选中的行")
        self.pill.setCurrentItem("all")
        self.pill.currentItemChanged.connect(self.scopeChanged)
        self.presets, self._preset_label = presets
        self._view_state = None
        tools = QWidget(self)
        row = QHBoxLayout(tools)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addStretch()
        row.addWidget(self.presets)
        self.overview = TransparentPushButton(FIF.LAYOUT, "", tools)
        self.restore = TransparentPushButton(FIF.VIEW, "", tools)
        bind(self.restore.setText, "展开预览")
        self.pin = TransparentToggleToolButton(FIF.PIN, tools)
        self.expand = TransparentToolButton(FIF.FULL_SCREEN, tools)
        self.collapse = TransparentToolButton(FIF.HIDE, tools)
        icon_tip(self.collapse, "收起特效预览")
        for button in (self.overview, self.restore, self.pin, self.expand, self.collapse):
            if button in (self.overview, self.restore):
                button.setFixedHeight(30)
            else:
                button.setFixedSize(30, 30)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            row.addWidget(button)
        header = AdaptiveRow(self, lambda: self.pill.width() + tools.sizeHint().width() + 6, spacing=6)
        header.row.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignLeft)
        header.row.addWidget(tools, 1)
        root.addWidget(header)
        self.title = ElidedLabel(parent=self)
        themed(self.title, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        self.follow_button = caption(FluentPushButton(self))
        bind(self.follow_button.setText, "全部跟随全局")
        bind(self.follow_button.setToolTip, "清除这些行单独设置的特效")
        self.follow_button.clicked.connect(self.followRequested)
        summary = QHBoxLayout()
        summary.addWidget(self.title, 1)
        summary.addWidget(self.follow_button)
        root.addLayout(summary)

        self.empty = QLabel(self)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(120)
        themed(self.empty, lambda: (
            f"color: {palette().text_secondary}; font-size: 10pt; padding: 12px; "
            f"border: 1px dashed {palette().input_border}; border-radius: 8px;"
        ))
        root.addWidget(self.empty)
        self.has_roles = False
        self.set_lines((), "")
        self.sync(True)

    def scope(self) -> str:
        return self.pill.currentRouteKey()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._preset_label.setVisible(self.width() >= 560)
        # 最窄时把空间留给「展开预览」等操作名。
        icons = self.width() >= 380
        if self.overview.property("hasIcon") != icons:
            self.overview.setIcon(FIF.LAYOUT if icons else None)
            self.restore.setIcon(FIF.VIEW if icons else None)

    def sync_view(self, view: EffectViewPreferences, available: bool, beside: bool) -> None:
        state = (view, available, beside)
        if state == self._view_state:
            return
        self._view_state = state
        self.overview.setVisible(available and not beside)
        bind(self.overview.setText, "精简" if view.overview else "总览")
        icon_tip(self.overview, "切换到精简特效栏" if view.overview else "显示完整特效演出轨")
        self.restore.setVisible(available and view.collapsed)
        for button in (self.pin, self.expand, self.collapse):
            button.setVisible(available and not view.collapsed)
        self.pin.setChecked(view.pinned)
        icon_tip(self.pin, "取消特效预览吸顶" if view.pinned else "特效预览吸顶")
        self.expand.setIcon(FIF.BACK_TO_WINDOW if view.height else FIF.FULL_SCREEN)
        icon_tip(self.expand, "恢复自适应预览" if view.height else "放大特效预览")

    def set_lines(self, rows: tuple[int, ...], text: str) -> None:
        item = self.pill.items["lines"]
        source = "选中的 {count} 行" if rows else "选中的行"
        for setter in (item.setText, item.setToolTip, item.setAccessibleName):
            bind(setter, source, count=len(rows))
        self.pill.refresh_caption_widths()
        if not rows:
            bind(self.title.setText, "")
        elif len(rows) == 1 and text:
            bind(self.title.setText, "第 {row} 行：{text}", row=rows[0] + 1, text=text)
        else:
            bind(self.title.setText, "第 {rows} 行", rows=row_ranges(rows))
        self._has_lines = bool(rows)
        self.sync_scope()

    def sync_scope(self) -> None:
        lines = self.scope() == "lines"
        role = self.scope() == "role"
        self.presets.setVisible(not lines)
        self.title.setVisible(lines and self._has_lines)
        self.follow_button.setVisible(lines and self._has_lines)
        self.empty.setVisible((lines and not self._has_lines) or (role and not self.has_roles))
        if not self.empty.isHidden():
            bind(self.empty.setText, "先在「角色」页新建角色，或导入带有演唱者的歌词。" if role else
                 "先在歌词列表里选中一行或多行，这里的改动只作用于它们。")

    def sync(self, follows_all: bool) -> None:
        self.follow_button.setEnabled(not follows_all)


def row_ranges(rows: tuple[int, ...]) -> str:
    """把行号写成「3、5–8」这样的短写。"""
    parts = []
    for _offset, run in groupby(enumerate(rows), key=lambda item: item[1] - item[0]):
        numbers = [row + 1 for _index, row in run]
        parts.append(str(numbers[0]) if len(numbers) == 1 else f"{numbers[0]}–{numbers[-1]}")
    return ", ".join(parts)


__all__ = ["EffectScopeBar", "LineEffectEditor", "row_ranges"]
