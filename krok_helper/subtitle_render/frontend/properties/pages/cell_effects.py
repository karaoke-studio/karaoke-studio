"""全部歌词、指定角色、选中行共用的逐字动画和装饰控件。"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QSizePolicy, QWidget
from qfluentwidgets import CheckBox, InfoBar, LineEdit, PushButton

from krok_helper.localization import localized_processing_message
from krok_helper.subtitle_render.domain.effect_catalog import (
    CELL_ENTRY_OPTIONS, CELL_EXIT_OPTIONS, CELL_SING_OPTIONS,
)
from krok_helper.subtitle_render.domain.timing import ParticleSettings
from krok_helper.subtitle_render.engine.render.skia_omission import role_image_issue
from ..controls.animation_preview import ZoomPulseCurveComboBox
from ..controls.effect_fields import EffectGroup
from ..controls.page_navigation import PropertyPageNavigation
from ..controls.widgets import ToggleSwitch
from ..controls.inputs import CanvasSliderSpinBox, WheelFocusedComboBox
from ..controls.layout import compact_property_control
from ..text import add_choice, bind, caption, t
from .sing_particles import SingParticleEditor
from .timing import timing_spin

MOTION_OPTIONS = {"entry": CELL_ENTRY_OPTIONS, "exit": CELL_EXIT_OPTIONS, "sing": CELL_SING_OPTIONS}
_SCOPE_OPTIONS = (("逐字", "cell"), ("连续同角色", "run"), ("整行", "line"))


_IMAGE_SCOPES = (
    ("每次出现", "run"), ("每行首次出现", "line"), ("仅段首", "section"),
    ("角色切换时", "change"), ("段首或角色切换时", "section_change"),
)

def zoom_curve_combo(section: QWidget) -> ZoomPulseCurveComboBox:
    combo = ZoomPulseCurveComboBox(section)
    compact_property_control(combo)
    for label, value in (
        ("0级（线性）", 0),
        ("1级（匀速·默认）", 1),
        ("2级（稍快）", 2),
        ("3级（较快）", 3),
        ("4级（快）", 4),
        ("5级（极快）", 5),
    ):
        add_choice(combo, label, value)
    bind(combo.setToolTip, "整字放大速度等级：0=线性（匀速放大缩小）；1~5 为缓出/缓入曲线阶数，"
        "等级越高放大越快贴近峰值、在峰值附近停留越久（默认 1，"
        "画面与 0 级相同；觉得放大拖沓可调高）")
    return combo


def _choice(group: EffectGroup, label: str, options, on_change) -> WheelFocusedComboBox:
    combo = WheelFocusedComboBox(group)
    compact_property_control(combo)
    for text, key in options:
        add_choice(combo, text, key)
    combo.currentIndexChanged.connect(lambda: on_change(combo.currentData()))
    group.add(label, combo)
    return combo


def _percent(group: EffectGroup, label: str, on_change, minimum: int = 0) -> CanvasSliderSpinBox:
    slider = CanvasSliderSpinBox(timing_spin(minimum, 200, suffix="%"), group)
    slider.set_slider_range(minimum, 200)
    slider.valueChanged.connect(on_change)
    group.add(label, slider)
    return slider


class MotionFields:
    """每个阶段保留自己的范围和强度。重音只用于逐字唱字。"""

    def __init__(self, group: EffectGroup, phase: str, change: Callable) -> None:
        self._phase = phase
        self.scope = _choice(group, "动画范围", _SCOPE_OPTIONS,
                             lambda value: change(**{f"{phase}_scope": value}))
        self.strength = _percent(group, "动画强度", lambda value: change(**{f"{phase}_strength_pct": value}))
        if phase == "sing":
            self.accent = _percent(group, "组首重音", lambda value: change(run_accent_pct=value))
            bind(self.accent.setToolTip, "每组开唱时整组轻跳一次，组内各字仍按打轴时间起跳。")

    def refresh(self, source, *values) -> None:
        phase = self._phase
        visible = any(value == key for _label, key in MOTION_OPTIONS[phase] for value in values)
        self.scope.setVisible(visible)
        self.strength.setVisible(visible)
        with QSignalBlocker(self.scope), QSignalBlocker(self.strength):
            scope = getattr(source, f"{phase}_scope")
            self.scope.setCurrentIndex(self.scope.findData(scope))
            self.strength.setValue(getattr(source, f"{phase}_strength_pct"))
        if phase == "sing":
            self.accent.setVisible(visible and scope == "cell")
            with QSignalBlocker(self.accent):
                self.accent.setValue(source.run_accent_pct)


_WAVE_TIP = "调整已唱和未唱部分交界处的波浪幅度。设为 0% 时保持直线。"
_SHINE_TIP = "一宽一窄两道斜光跟随走字，只照亮已唱的文字内部。"


class WipePercentField:
    """可继承的走字参数。勾选时只显示全局值，取消勾选后可单独设为 0%。"""

    def __init__(self, group: EffectGroup, label: str, change: Callable, *, follow_label: str = "") -> None:
        self.follow = None
        if follow_label:
            self.follow = CheckBox(group)
            bind(self.follow.setText, "跟随全局")
            self.follow.toggled.connect(lambda checked: change(None if checked else self.slider.value()))
            group.add(follow_label, self.follow)
        self.slider = _percent(group, label, change)

    def refresh(self, value: int | None, default: int = 0) -> None:
        if self.follow is not None:
            with QSignalBlocker(self.follow):
                self.follow.setChecked(value is None)
            self.slider.setEnabled(value is not None)
        with QSignalBlocker(self.slider):
            self.slider.setValue(default if value is None else value)


def wave_field(group: EffectGroup, change: Callable, *, inherit: bool = False) -> WipePercentField:
    wave = WipePercentField(group, "波幅" if inherit else "走字波幅", lambda v: change(wave_pct=v),
                            follow_label="走字波幅" if inherit else "")
    bind(wave.slider.setToolTip, _WAVE_TIP)
    return wave


def wipe_overrides(group: EffectGroup, change: Callable) -> tuple[WipePercentField, WipePercentField]:
    wave = wave_field(group, change, inherit=True)
    shine = WipePercentField(group, "强度", lambda v: change(wipe_shine_pct=v), follow_label="双道反光")
    bind(shine.slider.setAccessibleName, "反光强度")
    bind(shine.slider.setToolTip, _SHINE_TIP)
    return wave, shine


class InheritableParameter:
    """角色和段首尾参数可逐项跟随全局，取消跟随时保留当前值，包括显式的零。"""

    def __init__(self, group, title, control, on_change, write_value=None, *, inline=False) -> None:
        self.follow = CheckBox(group)
        bind(self.follow.setText, "跟随全局")
        self.control = control
        bind(control.setAccessibleName, title)
        if inline:
            # 窄面板会把字段名移到上方，数值和跟随开关仍在同一行。
            row = QWidget(group)
            row.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
            control.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)
            layout.addWidget(control, 1)
            layout.addWidget(self.follow)
            self.field = group.add(title, row)
        else:
            self.field = group.add(title, self.follow)
            group.add(None, control)
        self._value = None
        self.follow.toggled.connect(lambda checked: on_change(None if checked else self._value))
        self._write = write_value
        if write_value is None:
            control.valueChanged.connect(on_change)

    def refresh(self, value, default) -> None:
        self._value = default if value is None else value
        with QSignalBlocker(self.follow), QSignalBlocker(self.control):
            self.follow.setChecked(value is None)
            if self._write is not None:
                self._write(self._value)
            elif self.control.value() != self._value:
                # 切换语言等仅刷新显示的操作不能覆盖输入框中尚未提交的文字。
                self.control.setValue(self._value)
        self.control.setEnabled(value is not None)


def override_mode(group: EffectGroup, on_change: Callable[[str], None]) -> PropertyPageNavigation:
    """可继承的特效统一在同一行选择跟随、关闭或单独设置。"""
    mode = PropertyPageNavigation(compact=True)
    for key, label in (("follow", "跟随全局"), ("off", "关"), ("own", "单独设置")):
        mode.addItem(key, label)
    mode.currentItemChanged.connect(on_change)
    group.add(None, mode, wide=True)
    return mode


class WipeShineField:
    """全部歌词使用启用开关，关闭后再打开保留本次调好的强度。"""

    def __init__(self, group: EffectGroup, change: Callable) -> None:
        self._target = None
        self.toggle = ToggleSwitch(group)
        group.add("启用", self.toggle, wide=True)
        bind(self.toggle.setAccessibleName, "双道反光")
        bind(self.toggle.setToolTip, _SHINE_TIP)
        self.strength = _percent(group, "强度", lambda value: change(wipe_shine_pct=value), 1)
        bind(self.strength.setAccessibleName, "反光强度")
        self.toggle.toggled.connect(lambda checked: change(wipe_shine_pct=self.strength.value() if checked else 0))

    def refresh(self, value: int, *, target) -> None:
        with QSignalBlocker(self.toggle), QSignalBlocker(self.strength):
            self.toggle.setChecked(bool(value))
            if value or target != self._target:
                self.strength.setValue(value or 100)
        self._target = target
        self.strength.setVisible(bool(value))


class ImageFields:
    def __init__(self, image: EffectGroup, change: Callable, target: Callable) -> None:
        self._change = change
        self._target = target
        self.path = LineEdit(image)
        compact_property_control(self.path)
        self.path.setReadOnly(True)
        bind(self.path.setPlaceholderText, "选择一张图片")
        bind(self.path.setAccessibleName, "图片装饰")
        self.pick = caption(PushButton("选择图片...", image))
        self.pick.clicked.connect(self.choose)
        self.clear = caption(PushButton("清除", image))
        self.clear.clicked.connect(lambda: change(image_path=""))
        row = QWidget(image)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.path, 1)
        layout.addWidget(self.pick)
        layout.addWidget(self.clear)
        image.add_widget(row, wide=True)
        self.scope = _choice(image, "显示范围", _IMAGE_SCOPES, lambda value: change(image_scope=value))
        bind(self.scope.setToolTip, "「仅段首」只在每段第一行显示。「角色切换时」跨行和跨段判断，"
             "「段首或角色切换时」在每段开头重新判断。")
        self.position = _choice(image, "位置", (("文字前", "before"), ("文字后", "after"), ("文字上方", "above")),
                                lambda value: change(image_position=value))
        self.motion = _choice(image, "动效", (("漂浮", "float"), ("弹跳", "pop"), ("摇摆", "swing")),
                              lambda value: change(image_motion=value))
        self.size = _percent(image, "大小", lambda value: change(image_size_pct=value), minimum=10)
        self.strength = _percent(image, "动作幅度", lambda value: change(image_strength_pct=value))
        bind(self.size.setToolTip, "图片大小相对于角色字号的百分比")

    def choose(self) -> bool:
        target = self._target()
        path, _ = QFileDialog.getOpenFileName(
            self.path, t("选择装饰图片"), self.path.text(),
            t("图像文件 (*.png *.gif *.apng *.webp *.jpg *.jpeg *.bmp *.tif *.tiff);;所有文件 (*.*)"),
        )
        if not path or target != self._target():
            return False
        if issue := role_image_issue(path):
            InfoBar.warning(title=t("图片装饰"), content=localized_processing_message(issue),
                            parent=self.path.window(), duration=4000)
            return False
        self._change(image_path=path)
        return True

    def refresh(self, source) -> None:
        path = source.image_path or ""
        if path != self.path.text():
            self.path.setText(path)
            self.path.setToolTip(path)
        for widget in (self.clear, self.scope, self.position, self.motion, self.size, self.strength):
            widget.setVisible(bool(path))
        for combo, value in ((self.scope, source.image_scope), (self.position, source.image_position),
                             (self.motion, source.image_motion)):
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(value))
        for slider, value in ((self.size, source.image_size_pct), (self.strength, source.image_strength_pct)):
            with QSignalBlocker(slider):
                slider.setValue(value)


class ParticleFields:
    """角色和行可单独选粒子类型，参数默认取全局的值。"""

    def __init__(self, group: EffectGroup, change: Callable, host, *, edit_parameters=None) -> None:
        self._change = change
        self._edit_parameters = edit_parameters
        self.follow = CheckBox(group)
        bind(self.follow.setText, "粒子参数跟随全局")
        self.follow.toggled.connect(self._follow)
        group.add(None, self.follow, wide=True)
        self.editor = SingParticleEditor(group, self._edit, host=host)
        group.add_block(self.editor)

    def _follow(self, checked: bool) -> None:
        self._change(particle_settings=None if checked else ParticleSettings.from_style(self._style))

    def _edit(self, **changes) -> None:
        extra = changes.pop("sing_fx_extra", None)
        update = {} if extra is None else {"sing_fx_extra": extra}
        if changes:
            if self._edit_parameters is not None:
                self._edit_parameters(**changes)
            else:
                update["particle_settings"] = ParticleSettings.from_style(replace(self._style, **changes))
        if update:
            self._change(**update)

    def refresh(self, style, source, kind: str) -> None:
        enabled = kind not in ("inherit", "none")
        self.editor.setVisible(enabled)
        self.follow.setVisible(enabled)
        if enabled:
            base = source.particle_settings.apply(style) if source.particle_settings is not None else style
            self._style = replace(base, sing_fx=kind, sing_fx_extra=source.sing_fx_extra)
            with QSignalBlocker(self.follow):
                self.follow.setChecked(source.particle_settings is None)
            self.editor.refresh(self._style)
