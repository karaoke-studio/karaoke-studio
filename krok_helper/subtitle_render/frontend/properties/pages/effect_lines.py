"""「选中的行」的设置区：每个特效先选跟随全局还是单独设置，再改这几行自己的值。

读到和写回的都是 ``LineEffects``，不碰全局样式；工程的写入与撤销由主窗口负责。
"""

from __future__ import annotations

from dataclasses import replace
from itertools import groupby
from typing import Any, Callable, Optional

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import Action, PushButton as FluentPushButton, RoundMenu

from krok_helper.subtitle_render.domain.effect_catalog import effect_label, effect_options
from krok_helper.subtitle_render.domain.line_effects import LineEffects, style_with_line_effects
from krok_helper.subtitle_render.domain.timing import (
    ENTRY_PARTICLE_ANIMS, EXIT_PARTICLE_ANIMS, WIND_DIRECTION_LABELS, LinePostFilterOverride,
    default_post_filter, visual_direction_field,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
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
from ..text import add_choice, bind, caption, t
from .post_filter_stack import PostFilterStackEditor, post_filter_stack_label
from .timing import timing_spin

#: 入场和退场的常用搭配：名称、入场、退场。
ANIMATION_PAIRS = {
    "none": ("无特效", "none", "none"),
    "fade": ("淡入淡出", "fade", "fade"),
    "slide": ("滑入滑出", "slide_in", "slide_out"),
    "char_fade": ("逐字淡入淡出", "char_fade", "char_fade"),
    "char_drip": ("逐字垂落", "char_drip", "char_drip"),
    "utopia": ("Utopia", "utopia", "utopia"),
    "sparkle": ("星光闪烁", "sparkle", "sparkle"),
    "fx_ripple": ("涟漪光环", "ripple", "ripple"),
    "fx_note": ("音符飘出", "note", "note"),
    "assemble": ("粒子拼散", "assemble_in", "dissolve_out"),
    "glow": ("辉光浮现", "glow_in", "glow_out"),
    "wave": ("波浪上浮", "wave_in", "fade"),
    "stretch": ("逐字拉伸", "stretch_in", "stretch_out"),
}

_KARAOKE_OPTIONS = (("无", "none"), ("无 Wipe", "no_wipe"), ("utopia", "utopia"), ("整字放大", "zoom_pulse"))
_SING_FIELDS = ("karaoke_anim", "sing_fx", "karaoke_stroke_flash")
_FOLLOW, _OFF, _ON, _OWN = "follow", "off", "on", "own"
_MODE_LABELS = {_FOLLOW: "跟随全局", _OFF: "关", _ON: "开", _OWN: "单独设置"}
_MODES = {
    **dict.fromkeys(("entry", "exit", "post_filter"), (_FOLLOW, _OFF, _OWN)),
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
        self.durations: dict[str, QWidget] = {}
        self.directions: dict[str, WheelFocusedComboBox] = {}
        self._notes: dict[str, QLabel] = {}
        self._own_groups: dict[str, list[QWidget]] = {}
        # 改成跟随或关闭以后再切回来，恢复刚才的细节。
        self._kept: dict[str, Any] = {}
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

    def _setting(self, key: str) -> Optional[tuple]:
        """这几行共同的设置；不一致时返回 ``None``。"""
        settings = {line.setting(key) for line in self.effects}
        return settings.pop() if len(settings) == 1 else None

    def mode(self, key: str) -> str:
        """当前方式；几行不一致时为空。"""
        setting = self._setting(key)
        if setting is None:
            return ""
        return self._mode_of(key, setting)

    @staticmethod
    def _mode_of(key: str, setting: tuple) -> str:
        if not setting:
            return _FOLLOW
        value = setting[0]
        if _ON in _MODES[key]:
            return _ON if value else _OFF
        off = not value.filters if key == "post_filter" else key != "sing" and value == "none"
        return _OFF if off else _OWN

    def set_mode(self, key: str, mode: str) -> None:
        if self._syncing or not mode:
            return
        if mode == _OWN:
            change = self._apply_details(key, self._kept.get(key) or self._initial_details(key))
        elif key in ("entry", "exit"):
            # 只关掉动画时时长留着，以后换成别的动画还是原来的长度。
            changes = {_anim(key): "inherit" if mode == _FOLLOW else "none"}
            change = lambda line: line.with_choices(**changes)  # noqa: E731
        elif key == "post_filter":
            value = None if mode == _FOLLOW else LinePostFilterOverride()
            change = lambda line: replace(line, post_filter=value)  # noqa: E731
        elif key in ("volume", "lit"):
            switched = {key: {_FOLLOW: None, _OFF: False, _ON: True}[mode]}
            change = lambda line: replace(line, **switched)  # noqa: E731
        elif key == "sing":
            change = lambda line: line.with_choices(  # noqa: E731
                karaoke_anim="inherit", sing_fx="inherit", karaoke_stroke_flash=None)
        else:
            enabled = {_FOLLOW: None, _OFF: False, _ON: True}[mode]
            change = lambda line: line.with_choices(scanline_enabled=enabled)  # noqa: E731
        self._edit(change, f"{key}.mode")

    @staticmethod
    def _details(key: str, line: LineEffects) -> Any:
        """单独设置时要整组保存的内容。"""
        if key == "post_filter":
            return line.post_filter
        names = {
            "entry": ("entry_anim", "entry_duration_ms", "wind_entry_direction", "burn_entry_direction"),
            "exit": ("exit_anim", "exit_duration_ms", "wind_exit_direction", "burn_exit_direction"),
            "sing": _SING_FIELDS,
        }[key]
        return {name: getattr(line.choices(), name) for name in names}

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
        if key == "sing":
            # 粒子和闪光先继续跟随全局，需要时再单独选。
            value = style.karaoke_anim
            return {"karaoke_anim": value if value in dict(map(reversed, _KARAOKE_OPTIONS)) else "none",
                    "sing_fx": "inherit", "karaoke_stroke_flash": None}
        kind = getattr(style, _anim(key))
        duration = style.entry_lead_ms if key == "entry" else style.exit_fade_ms
        return {_anim(key): kind if kind != "none" else "fade", _duration(key): max(int(duration), 0) or 300}

    def apply_pair(self, pair: str) -> None:
        """同时换掉入场和退场，各行原来的时长不变。"""
        if pair not in ANIMATION_PAIRS or self._syncing:
            return
        _label, entry, exit_ = ANIMATION_PAIRS[pair]
        style = self._host._style

        def change(line: LineEffects) -> LineEffects:
            chosen = line.choices()
            durations = {}
            if chosen.entry_anim == "inherit":
                durations["entry_duration_ms"] = max(int(style.entry_lead_ms), 0) or 300
            if chosen.exit_anim == "inherit":
                durations["exit_duration_ms"] = max(int(style.exit_fade_ms), 0) or 300
            return line.with_choices(entry_anim=entry, exit_anim=exit_, **durations)

        self._edit(change, "pair")

    def pair(self) -> str:
        """入场和退场正好是哪一种搭配；不是任何一种时为空。"""
        found = {(line.choices().entry_anim, line.choices().exit_anim) for line in self.effects}
        if len(found) != 1:
            return ""
        current = found.pop()
        return next((key for key, (_label, *kinds) in ANIMATION_PAIRS.items() if tuple(kinds) == current), "")

    def follow_all(self) -> None:
        self._kept.clear()
        self._edit(LineEffects.following, "follow_all")

    def follows_all(self) -> bool:
        return all(line == line.following() for line in self.effects)

    def stage_style(self) -> tuple[Any, bool]:
        """舞台演示第一行实际的样子：并入逐行设置后的样式，以及是否反向走字。"""
        first = self.effects[0]
        return style_with_line_effects(self._host._style, first), first.wipe_reverse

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
             "post_filter": self._build_post_filter,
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
        combo.currentIndexChanged.connect(
            lambda _index: self._choose(f"{key}.anim", **{_anim(key): combo.currentData()}))
        self.combos[key] = combo
        style = self._own_group(key, section, "样式")
        style.add("入场动画" if entry else "退场动画", combo)
        style.add_widget(make_variant_field(combo, key))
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

    def _build_sing(self, key: str, section: EffectSection) -> None:
        style = self._own_group(key, section, "样式")
        for field, title, options in (
            ("karaoke_anim", "唱字动画", _KARAOKE_OPTIONS), ("sing_fx", "唱字粒子", effect_options("sing_fx")),
        ):
            combo = self._sing_combo(field, section, options)
            style.add(title, combo)
        style.add_widget(make_variant_field(combo, "sing_fx"))
        flash = self.combos["karaoke_stroke_flash"] = WheelFocusedComboBox(section)
        compact_property_control(flash)
        for label, value in (("跟随全局", None), ("关", False), ("开", True)):
            add_choice(flash, label, value)
        flash.currentIndexChanged.connect(
            lambda _index: self._choose("sing.flash", karaoke_stroke_flash=flash.currentData()))
        style.add("唱字闪光", flash)
        self.direction_pill = self._pill((("forward", "正向"), ("reverse", "反向")))
        bind(self.direction_pill.setToolTip, "反向时按时间戳倒着走字：横排从右往左，竖排从下往上。")
        self.direction_pill.currentItemChanged.connect(
            lambda way: self._edit(lambda line: line.with_reverse(way == "reverse"), "sing.reverse"))
        section.group("走字方向").add(None, self.direction_pill, wide=True)

    def _sing_combo(self, field: str, section: EffectSection, options) -> WheelFocusedComboBox:
        """唱字动画和唱字粒子各选各的，都可以单独留着跟随全局。"""
        combo = make_effect_preview_combo(
            field, section, style_provider=lambda: self._host._style,
            inherit_key_provider=lambda: getattr(self._host._style, field))
        compact_property_control(combo)
        for label, value in (("跟随全局", "inherit"), *options):
            add_choice(combo, label, value)
        combo.currentIndexChanged.connect(
            lambda _index: self._choose(f"sing.{field}", **{field: combo.currentData()}))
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
        self._kept[key] = self._details(key, first)
        if key == "post_filter":
            if self.stack.filters() != first.post_filter.filters:
                self.stack.set_filters(first.post_filter.filters)
            return
        chosen = first.choices()
        if key == "sing":
            for field in _SING_FIELDS:
                self.combos[field].setCurrentIndex(max(0, self.combos[field].findData(getattr(chosen, field))))
            return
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
        if not mode:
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
            "sing": chosen.sing_fx not in ("inherit", "none"),
            "entry": chosen.entry_anim in ENTRY_PARTICLE_ANIMS,
            "exit": chosen.exit_anim in EXIT_PARTICLE_ANIMS,
        }.get(key, False)

    def states(self) -> dict[str, EffectState]:
        """演出轨的格子：单独设置过的显示自己的值，其余显示跟随全局。"""
        style, _reverse = self.stage_style()
        on = {
            "post_filter": style.post_filter_enabled and any(entry.enabled for entry in style.post_filters),
            "entry": style.entry_anim != "none",
            "exit": style.exit_anim != "none",
            "volume": style.volume_enabled,
            "lit": style.lit_enabled,
            "sing": True,
            "scanline": style.scanline_enabled,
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
        if key == "sing":
            _value, particles, flash = setting
            parts = [t(label) for label, kind in _KARAOKE_OPTIONS if kind == value]
            if flash is not None:
                parts.append(t("唱字闪光") if flash else t("{effect}：{value}", effect=t("唱字闪光"), value=t("关")))
            if particles != "inherit":
                parts.append(t("无唱字粒子") if particles == "none" else t(effect_label("sing_fx", particles)))
            if value == "none" and (flash or particles not in ("inherit", "none")):
                parts.pop(0)  # 有别的内容时不必再写「无」
            return "\n".join(parts)
        if key == "post_filter":
            return post_filter_stack_label(value.filters)
        return t("开") if value else ""


class EffectScopeBar(QWidget):
    """特效页顶部：改全部歌词，还是只改选中的行。"""

    scopeChanged = pyqtSignal(str)
    pairChosen = pyqtSignal(str)
    followRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.pill = PropertyPageNavigation(self, compact=True)
        self.pill.addItem("all", "全部歌词")
        self.pill.addItem("lines", "选中的行")
        self.pill.setCurrentItem("all")
        self.pill.currentItemChanged.connect(self.scopeChanged)
        self.title = ElidedLabel(parent=self)
        themed(self.title, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        top.addWidget(self.pill)
        top.addWidget(self.title, 1)
        root.addLayout(top)

        self.actions = QWidget(self)
        row = QHBoxLayout(self.actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.pair_button = caption(FluentPushButton(self.actions))
        bind(self.pair_button.setText, "入退场搭配")
        bind(self.pair_button.setToolTip, "一次换掉入场和退场")
        self.pair_button.clicked.connect(self._show_pairs)
        self.follow_button = caption(FluentPushButton(self.actions))
        bind(self.follow_button.setText, "全部跟随全局")
        bind(self.follow_button.setToolTip, "清除这些行单独设置的特效")
        self.follow_button.clicked.connect(self.followRequested)
        for button in (self.pair_button, self.follow_button):
            row.addWidget(button)
        row.addStretch(1)
        root.addWidget(self.actions)

        self.empty = QLabel(self)
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(120)
        bind(self.empty.setText, "先在歌词列表里选中一行或多行，这里的改动只作用于它们。")
        themed(self.empty, lambda: (
            f"color: {palette().text_secondary}; font-size: 10pt; padding: 12px; "
            f"border: 1px dashed {palette().input_border}; border-radius: 8px;"
        ))
        root.addWidget(self.empty)
        self._pair = ""
        self.set_lines((), "")
        self.sync("", True)

    def scope(self) -> str:
        return self.pill.currentRouteKey()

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
            bind(self.title.setText, "第 {rows} 行", rows=_row_ranges(rows))
        self._has_lines = bool(rows)
        self.sync_scope()

    def sync_scope(self) -> None:
        lines = self.scope() == "lines"
        self.actions.setVisible(lines and self._has_lines)
        self.empty.setVisible(lines and not self._has_lines)

    def sync(self, pair: str, follows_all: bool) -> None:
        self._pair = pair
        self.follow_button.setEnabled(not follows_all)

    def pair_menu(self) -> RoundMenu:
        menu = RoundMenu(parent=self)
        for key, (label, _entry, _exit) in ANIMATION_PAIRS.items():
            action = Action(t(label), menu)
            action.setCheckable(True)
            action.setChecked(key == self._pair)
            action.triggered.connect(lambda _checked=False, name=key: self.pairChosen.emit(name))
            menu.addAction(action)
        return menu

    def _show_pairs(self) -> None:
        self.pair_menu().exec(self.pair_button.mapToGlobal(QPoint(0, self.pair_button.height())))


def _row_ranges(rows: tuple[int, ...]) -> str:
    """把行号写成「3、5–8」这样的短写。"""
    parts = []
    for _offset, run in groupby(enumerate(rows), key=lambda item: item[1] - item[0]):
        numbers = [row + 1 for _index, row in run]
        parts.append(str(numbers[0]) if len(numbers) == 1 else f"{numbers[0]}–{numbers[-1]}")
    return ", ".join(parts)


__all__ = ["ANIMATION_PAIRS", "EffectScopeBar", "LineEffectEditor"]
