"""唱字粒子设置。全部歌词、角色和选中行共用控件、单位及颜色来源。"""

from __future__ import annotations

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QGridLayout
from qfluentwidgets import CheckBox, PushButton

from krok_helper.subtitle_render.domain.effect_catalog import effect_options
from krok_helper.subtitle_render.domain.models import (
    SCANLINE_GLOBAL_ROLE_KEY, TITLE_SCHEME_NAME, Style, clamp_particle_speed_pct,
)
from krok_helper.subtitle_render.domain.timing import extra_singing_particles
from krok_helper.subtitle_render.engine.fx.particles import CUSTOM_LIFE_SING_KINDS
from ..color_controls import ColorButton, _select_color, editing_color, selected_color_value
from ..controls.effect_fields import EffectGroup
from ..controls.layout import compact_property_control
from ..text import PropertyPopover, add_choice, bind, t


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


class ParticleExtras(PushButton):
    """选择额外的种类，它们与主选粒子共用一组参数。"""

    def __init__(self, parent, on_change):
        super().__init__(parent)
        self._change = on_change
        self._selected = ()
        self._primary = "none"
        self._popup = None
        self._checks = {}
        compact_property_control(self)
        bind(self.setAccessibleName, "附加粒子")
        self.clicked.connect(self._open)
        self.refresh(Style())

    def _open(self):
        if self._popup is None:
            self._popup = PropertyPopover(self, Qt.WindowType.Popup)
            self._popup.setFrameShape(PropertyPopover.Shape.StyledPanel)
            grid = QGridLayout(self._popup)
            for label, kind in effect_options("sing_fx"):
                if kind == "none":
                    continue
                box = CheckBox(self._popup)
                bind(box.setText, label)
                grid.addWidget(box, len(self._checks) // 2, len(self._checks) % 2)
                box.toggled.connect(lambda on, key=kind: self._toggle(key, on))
                self._checks[kind] = box
        self._sync_checks()
        self._popup.adjustSize()
        rect = self.screen().availableGeometry()
        pos = self.mapToGlobal(self.rect().bottomLeft())
        pos.setX(max(rect.left(), min(pos.x(), rect.right() - self._popup.width())))
        if pos.y() + self._popup.height() > rect.bottom():
            pos.setY(max(rect.top(), pos.y() - self.height() - self._popup.height()))
        self._popup.move(pos)
        self._popup.show()

    def _sync_checks(self):
        for key, check in self._checks.items():
            with QSignalBlocker(check):
                check.setEnabled(key != self._primary)
                check.setChecked(key == self._primary or key in self._selected)

    def _toggle(self, kind, checked):
        selected = (*self._selected, kind) if checked else tuple(k for k in self._selected if k != kind)
        self._change(sing_fx_extra=selected)

    def refresh(self, style):
        self._primary = style.sing_fx
        self._selected = extra_singing_particles(style.sing_fx_extra, style.sing_fx)
        self.setVisible(style.sing_fx not in ("inherit", "none"))
        if self._selected:
            bind(self.setText, "已添加 {count} 种", count=len(self._selected))
        else:
            bind(self.setText, "选择组合…")
        self._sync_checks()


class ParticleControls:
    """回显和编辑参数，宿主只处理变更写入及颜色选取。"""

    def _sync_fx_particle_controls(self) -> None:
        """按正在编辑的特效回显粒子颜色/尺寸/数量。

        三类目标字段彻底解耦：入退场 ``anim_fx_*``、唱字装饰
        ``fx_particle_*``、扫字线粒子 ``scanline_effect_*``。颜色模式决定
        第三列显示双色槽还是来源下拉；取色层级只对来源配色四档启用；
        入退场粒子数量固定，编辑入退场时不显示数量。
        """

        self._fx_particle_extras.refresh(self._style)
        target = self._fx_target if self._fx_target in PARTICLE_TARGET_FIELDS else "sing"
        fields = PARTICLE_TARGET_FIELDS[target]
        scanline_target = target == "scanline"
        default_mode = "theme" if scanline_target else "color"
        mode = str(getattr(self._style, fields["mode"], default_mode) or default_mode)
        valid_modes = (
            {"theme", "color", "sakura", "follow_mix", "follow_before",
             "follow_after", "role"}
            if scanline_target
            else {"color", "sakura", "follow_mix", "follow_before",
                  "follow_after", "role"}
        )
        if mode not in valid_modes:
            mode = default_mode
        options = (
            SCANLINE_PARTICLE_COLOR_MODE_OPTIONS
            if scanline_target
            else FX_PARTICLE_COLOR_MODE_OPTIONS
        )
        was_syncing = self._syncing
        self._syncing = True
        try:
            combo = self._fx_particle_mode_combo
            combo.blockSignals(True)
            try:
                if [
                    combo.itemData(index) for index in range(combo.count())
                ] != [value for _label, value in options]:
                    combo.clear()
                    for label, value in options:
                        add_choice(combo, label, value)
                combo.setCurrentIndex(max(0, combo.findData(mode)))
            finally:
                combo.blockSignals(False)

            layers = str(
                getattr(self._style, fields["layers"], "solid") or "solid"
            )
            layers_combo = self._fx_particle_layers_combo
            layers_combo.blockSignals(True)
            try:
                layers_combo.setCurrentIndex(
                    max(0, layers_combo.findData(layers))
                )
            finally:
                layers_combo.blockSignals(False)

            size_field = fields["size"]
            if scanline_target:
                self._fx_size_spin.setRange(5, 200)
                size_value = int(
                    getattr(self._style, size_field, 30)
                )
            else:
                self._fx_size_spin.setRange(5, 200)
                size_value = int(
                    round(
                        float(getattr(self._style, size_field, 0.40)) * 100.0
                    )
                )
            self._fx_size_spin.blockSignals(True)
            self._fx_size_spin.setValue(min(max(size_value, 5), 200))
            self._fx_size_spin.blockSignals(False)

            count_field = fields["count"]
            self._fx_count_spin.blockSignals(True)
            try:
                if count_field is None:
                    # 入退场的粒子数量固定，没有可调的内容。
                    self._fx_count_spin.setVisible(False)
                else:
                    self._fx_count_spin.setVisible(True)
                    self._fx_count_spin.setEnabled(True)
                    if scanline_target:
                        self._fx_count_spin.setRange(1, 32)
                        count_value = int(
                            getattr(self._style, count_field, 4)
                        )
                    else:
                        self._fx_count_spin.setRange(2, 64)
                        count_value = int(
                            getattr(self._style, count_field, 14)
                        )
                    self._fx_count_spin.setValue(count_value)
            finally:
                self._fx_count_spin.blockSignals(False)

            # 速度调整：三类目标各自独立（-1000~1000，0 = 原速），滑条与
            # 输入框共用同一个值，回显期间屏蔽信号防止写回样式。
            speed_field = fields.get("speed")
            if speed_field and hasattr(self, "_fx_speed_control"):
                speed_control = self._fx_speed_control
                speed_control.blockSignals(True)
                try:
                    speed_control.setValue(
                        clamp_particle_speed_pct(
                            getattr(self._style, str(speed_field), 0)
                        )
                    )
                finally:
                    speed_control.blockSignals(False)

            life_mode_field = fields.get("life_mode")
            life_mode = str(getattr(self._style, life_mode_field, "auto")) if life_mode_field else "auto"
            life_combo = self._fx_life_mode_combo
            life_combo.blockSignals(True)
            try:
                life_combo.setCurrentIndex(max(0, life_combo.findData(life_mode)))
            finally:
                life_combo.blockSignals(False)
            for slot, spin in (("life_min", self._fx_life_min_spin), ("life_max", self._fx_life_max_spin)):
                field = fields.get(slot)
                spin.blockSignals(True)
                try:
                    spin.setValue(int(getattr(self._style, field, 600 if slot == "life_min" else 1200)) if field else 600)
                finally:
                    spin.blockSignals(False)
            self._sync_fx_life_fields()

            color1 = str(
                getattr(self._style, fields["color"], "#FFFFFF") or "#FFFFFF"
            )
            color2 = str(
                getattr(self._style, fields["color2"], "#FFFFFF") or "#FFFFFF"
            )
            self._fx_color_btn.set_color(color1)
            self._fx_color_btn2.set_color(color2)

            follow = mode in {
                "sakura", "follow_mix", "follow_before", "follow_after",
            }
            role = mode == "role"
            theme = mode == "theme"
            self._fx_color_slot.setVisible(mode == "color")
            self._fx_particle_role_combo.setVisible(role)
            self._fx_particle_layers_combo.setVisible(
                mode in {"follow_before", "follow_after", "follow_mix", "role"}
            )
            if role:
                self._refresh_fx_particle_role_combo()
            else:
                self._fx_particle_role_combo.blockSignals(True)
                try:
                    self._fx_particle_role_combo.hide()
                finally:
                    self._fx_particle_role_combo.blockSignals(False)
            self._fx_particle_mode_combo.setEnabled(True)
            self._fx_size_spin.setEnabled(True)
            self._fx_color_slot.setEnabled(True)
            self._fx_particle_layers_combo.setEnabled(
                mode in {"follow_before", "follow_after", "follow_mix", "role"}
            )
        finally:
            self._syncing = was_syncing

    def _sync_fx_life_fields(self) -> None:
        """入退场粒子跟随动画时长；火焰、闪电等唱字粒子的寿命也是固定的，都不显示寿命。"""
        target = self._fx_target
        kind = self._style.sing_fx
        adjustable = target == "scanline" or (
            target == "sing" and (kind == "none" or any(
                item == "drip" or item in CUSTOM_LIFE_SING_KINDS for item in (kind, *self._style.sing_fx_extra)
            ))
        )
        mode = self._fx_life_mode_combo.currentData()
        self._fx_life_mode_field.setVisible(adjustable)
        self._fx_life_min_field.setVisible(adjustable and mode != "auto")
        bind(self._fx_life_min_field.label.setText, "最短寿命" if mode == "range" else "固定值")
        self._fx_life_max_field.setVisible(adjustable and mode == "range")

    def _on_fx_target_changed(self, target: str) -> None:
        """换到当前特效的粒子参数（不写样式）。"""

        if target not in PARTICLE_TARGET_FIELDS or target == self._fx_target:
            return
        self._fx_target = target
        self._sync_fx_particle_controls()

    def _fx_field(self, slot: str) -> str:
        fields = PARTICLE_TARGET_FIELDS.get(self._fx_target, {})
        field = fields.get(slot)
        if not field:
            raise KeyError(f"未知粒子目标字段: {self._fx_target}/{slot}")
        return str(field)

    def _on_fx_color_mode_changed(self, mode: object) -> None:
        if self._syncing or mode is None:
            return
        self._update_style(**{self._fx_field("mode"): str(mode)})

    def _on_fx_role_name_changed(self, name: object) -> None:
        if self._syncing:
            return
        self._update_style(**{self._fx_field("role"): name})

    def _on_fx_layers_changed(self, layers: object) -> None:
        if self._syncing or layers is None:
            return
        self._update_style(**{self._fx_field("layers"): str(layers)})

    def _on_fx_size_changed(self, value: int) -> None:
        if self._syncing:
            return
        field = self._fx_field("size")
        if self._fx_target == "scanline":
            self._update_style(**{field: int(value)})
        else:
            self._update_style(**{field: float(value) / 100.0})

    def _on_fx_count_changed(self, value: int) -> None:
        if self._syncing:
            return
        field = PARTICLE_TARGET_FIELDS.get(self._fx_target, {}).get("count")
        if field is None:
            return
        self._update_style(**{str(field): int(value)})

    def _on_fx_speed_changed(self, value: int) -> None:
        if self._syncing:
            return
        field = PARTICLE_TARGET_FIELDS.get(self._fx_target, {}).get("speed")
        if not field:
            return
        self._update_style(
            **{str(field): clamp_particle_speed_pct(value)}
        )

    def _on_fx_life_mode_changed(self, mode: object) -> None:
        if self._syncing or mode not in {"auto", "fixed", "range"} or self._fx_target == "anim":
            return
        self._update_style(**{self._fx_field("life_mode"): str(mode)})

    def _on_fx_life_value_changed(self, slot: str, value: int) -> None:
        if self._syncing or self._fx_target == "anim":
            return
        value = max(50, min(10000, int(value)))
        changes = {self._fx_field(f"life_{slot}"): value}
        other_slot = "max" if slot == "min" else "min"
        other_field = self._fx_field(f"life_{other_slot}")
        other = int(getattr(self._style, other_field))
        if (slot == "min" and value > other) or (slot == "max" and value < other):
            changes[other_field] = value
        self._update_style(**changes)

    def _refresh_fx_particle_role_combo(self) -> None:
        """粒子颜色「复用配色方案」的来源下拉（当前目标独立引用）。"""
        if hasattr(self, "_fx_particle_role_combo"):
            name_field = PARTICLE_TARGET_FIELDS.get(
                self._fx_target, {}
            ).get("role", "fx_particle_role_name")
            self._refresh_role_source_combo(
                self._fx_particle_role_combo,
                str(getattr(self._style, str(name_field), None) or ""),
            )


class SingParticleEditor(ParticleControls, EffectGroup):
    """角色和逐行选项只修改唱字参数。编辑界面始终回显解析后的 Style。"""

    def __init__(self, parent, on_change, *, host):
        from .effects import EffectsPropertyPageBuilder

        super().__init__("粒子参数", parent)
        self._host = host
        self._style = Style()
        self._syncing = True
        self._fx_target = "sing"
        self._change = on_change
        self._fx_particle_extras = ParticleExtras(self, self._update_style)
        self.add("附加粒子", self._fx_particle_extras)
        builder = EffectsPropertyPageBuilder(self)
        builder.make_particle_controls(self)
        builder.fill_particle_group(self)
        self._syncing = False
        self.title.hide()
        self.stack_title(True)

    def refresh(self, style):
        self._style = style
        self._sync_fx_particle_controls()

    def _update_style(self, **changes):
        if self._syncing:
            return
        if changes.get("fx_particle_color_mode") == "role" and not self._style.fx_particle_role_name:
            names = (key for key in self._style.custom_style_schemes if key != TITLE_SCHEME_NAME)
            changes["fx_particle_role_name"] = next(names, SCANLINE_GLOBAL_ROLE_KEY)
        self._change(**changes)

    def _refresh_role_source_combo(self, combo, selected):
        self._host._refresh_role_source_combo(combo, selected)

    def _fx_color_button(self, slot, color):
        field = self._fx_field(slot)
        return effect_color_button(self._host, self, color, lambda value: self._update_style(**{field: value}))


def effect_color_button(host, parent, color, on_change):
    """角色闪光和局部粒子参数共用色号输入、调色板及屏幕取色。"""
    button = ColorButton(color, parent)
    host._wire_color_edit_session(button)

    def pick():
        chosen = _select_color(editing_color(button.color), parent, t("选择颜色"))
        if chosen.isValid():
            on_change(selected_color_value(chosen))

    button.clicked.connect(pick)
    button.colorEntered.connect(on_change)
    button.screenPickRequested.connect(lambda: host._begin_screen_color_pick(
        button, lambda picked: on_change(selected_color_value(picked))))
    return button
