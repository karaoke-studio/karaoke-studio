"""可视化图层的设置。只报告用户改了什么，不保存状态。"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import LineEdit as FluentLineEdit

from krok_helper.ui_kit import ElidedLabel

from ....domain.audio_visualizer import SONG_TEXT_LIMIT, AudioVisualizerConfig
from ....domain.models import TITLE_SCHEME_NAME, normalize_title_char_role_labels, title_line_units
from ....domain.visualizer_elements import (
    ELEMENT_COVER, ELEMENT_PROGRESS, ELEMENT_SPECTRUM, ELEMENT_TITLE, FREQUENCY_RANGES, VisualizerElements,
    PLAYER_COVERS, SPINNING_COVERS, ImageElement, frequency_range_of, number_range,
)
from ...widgets.theme import palette, themed
from ..color_controls import ColorButton, _select_color, display_color, editing_color, selected_color_value
from ..controls.effect_fields import EffectGroup, EffectSection
from ..controls.inputs import SCRUB_HINT, CanvasSliderSpinBox, ScrubSpinBox, WheelFocusedComboBox, WheelFocusedFontComboBox
from ..controls.layout import compact_property_control
from ..controls.widgets import PillSelector, ToggleSwitch, style_pills
from ..pages.timing import timing_spin
from ..text import add_choice, bind, t
from ..titles.settings import small_button
from .glyphs import GlyphPills

ELEMENT_NAMES = {ELEMENT_SPECTRUM: "频谱", ELEMENT_PROGRESS: "进度条", ELEMENT_COVER: "封面", ELEMENT_TITLE: "歌名歌手",
                 "image": "自定义图片"}
_TYPING_MS = 400
_PLACE = ("x", "水平中心"), ("y", "垂直中心"), ("width", "宽"), ("height", "高")


class ElementSettings(EffectSection):
    changed = pyqtSignal(dict, bool)  # Fields of this element; False while a value is being dragged.
    songChanged = pyqtSignal(dict)  # Fields shared with the full-screen animations.
    followToggled = pyqtSignal(bool)
    sizeReset = pyqtSignal()

    def __init__(self, name: str, host: Any, parent: QWidget | None = None) -> None:
        super().__init__(ELEMENT_NAMES[name], parent)
        self.element = name
        self.kind = ImageElement if name == "image" else type(getattr(VisualizerElements(), name))
        self._host = host
        self._size = 1920, 1080
        self._part = self.kind()
        self._shows: list[Callable[[Any], None]] = []
        self._syncing = False
        self._follow: ToggleSwitch | None = None

    # ------------------------------------------------------------------ state

    @contextmanager
    def _quietly(self):
        before, self._syncing = self._syncing, True
        try:
            yield
        finally:
            self._syncing = before

    def show_part(self, part: Any, *, follow: bool, size) -> None:
        self._part, self._size = part, tuple(size)
        with self._quietly():
            for show in self._shows:
                show(part)
            if self._follow is not None:
                self._follow.setChecked(follow)

    def show_song(self, config: AudioVisualizerConfig) -> None:
        """Song text, font and cover picture."""

    def _report(self, *, final: bool = True, **values) -> None:
        if not self._syncing:
            self.changed.emit(values, final)

    # ------------------------------------------------------------------ controls

    def _slider(self, group: EffectGroup, label: str, name: str, *, unit: float = .01, suffix: str = " %"):
        low, high = (round(value / unit) for value in number_range(self.kind, name))
        slider = CanvasSliderSpinBox(timing_spin(low, high, suffix=suffix))
        slider.set_slider_range(low, high)
        slider.dragged.connect(lambda value: self._report(final=False, **{name: round(value * unit, 4)}))
        slider.valueChanged.connect(lambda value: self._report(**{name: round(value * unit, 4)}))
        self._shows.append(lambda part: slider.setValue(round(getattr(part, name) / unit)))
        return group.add(label, slider)

    def _pills(self, group: EffectGroup, label: str, name: str, options, *, wide: bool = False) -> PillSelector:
        pills = PillSelector(options, self)
        pills.changed.connect(lambda value: self._report(**{name: value}))
        self._shows.append(lambda part: pills.set_current(getattr(part, name)))
        group.add(label, pills, wide=wide)
        return pills

    def _glyphs(self, group: EffectGroup, label: str, name: str, options, *, wide: bool = False) -> GlyphPills:
        pills = GlyphPills(options, self)
        pills.changed.connect(lambda value: self._report(**{name: value}))
        self._shows.append(lambda part: pills.set_current(getattr(part, name)))
        group.add(label, pills, wide=wide)
        return pills

    def _switch(self, group: EffectGroup, label: str, name: str):
        switch = ToggleSwitch(self)
        switch.toggled.connect(lambda on: self._report(**{name: bool(on)}))
        self._shows.append(lambda part: switch.setChecked(getattr(part, name)))
        return group.add(label, switch)

    def _color(self, group: EffectGroup, label: str, name: str):
        button = ColorButton(getattr(self._part, name), self)

        def put(value: str) -> None:
            color = display_color(value)
            if color.isValid():
                self._report(**{name: color.name(QColor.NameFormat.HexRgb).upper()})
                button.set_color(getattr(self._part, name))  # Transparency is not kept.

        def choose() -> None:
            color = _select_color(editing_color(getattr(self._part, name)), self._host, t("选择颜色"), rgb_only=True)
            if color.isValid():
                put(selected_color_value(color))

        button.colorEntered.connect(put)
        button.clicked.connect(choose)
        button.screenPickRequested.connect(lambda: self._host._begin_screen_color_pick(
            button, lambda color: put(selected_color_value(color))))
        self._shows.append(lambda part: button.set_color(getattr(part, name)))
        return group.add(label, button)

    def _follow_switch(self, group: EffectGroup) -> None:
        self._follow = ToggleSwitch(self)
        self._follow.toggled.connect(lambda on: self._syncing or self.followToggled.emit(bool(on)))
        bind(self._follow.setToolTip, "按背景的主要颜色和这个位置的明暗选颜色；换背景或移动位置后会重新选。")
        group.add("跟随背景", self._follow)

    def _placement(self) -> None:
        group = self.more_group("摆放")
        for name, label in _PLACE:
            self._place_spin(group, label, name, self.kind, 0 if name in ("x", "width") else 1)
        if hasattr(self._part, "rotation"):
            spin = ScrubSpinBox(self)
            spin.setRange(*(round(value) for value in number_range(self.kind, "rotation")))
            spin.setSuffix("°")
            self._connect_scrub(group, "角度", spin, lambda value: {"rotation": float(value)})
            self._shows.append(lambda part: spin.setValue(round(part.rotation)))
        buttons = QWidget(self)
        row = QHBoxLayout(buttons)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        for text, slot in (("左右居中", lambda: self._report(x=.5)), ("上下居中", lambda: self._report(y=.5)),
                           ("恢复大小", self.sizeReset.emit)):
            row.addWidget(small_button(text, slot, buttons))
        row.addStretch(1)
        style_pills(buttons)
        group.add(None, buttons, wide=True)

    def _place_spin(self, group, label, name, kind, axis) -> None:
        spin = ScrubSpinBox(self)
        spin.setSuffix(" px")

        def report(value) -> dict[str, float]:
            values = {name: value / self._size[axis]}
            if name in ("width", "height") and keeps_shape(self._part):
                other = "height" if name == "width" else "width"
                ratio = values[name] / max(getattr(self._part, name), 1e-6)
                for field in (name, other):
                    low, high = number_range(kind, field)
                    ratio = max(low / getattr(self._part, field), min(high / getattr(self._part, field), ratio))
                values = {field: getattr(self._part, field) * ratio for field in (name, other)}
            return values

        def show(part) -> None:
            low, high = (round(value * self._size[axis]) for value in number_range(kind, name))
            spin.setRange(low, high)
            spin.setValue(round(getattr(part, name) * self._size[axis]))

        self._connect_scrub(group, label, spin, report)
        self._shows.append(show)

    def _connect_scrub(self, group, label, spin, report) -> None:
        spin.setSymbolVisible(False)
        spin.setKeyboardTracking(False)
        compact_property_control(spin)
        spin.valueChanged.connect(lambda value: self._report(final=not spin.scrubbing, **report(value)))
        spin.scrubFinished.connect(lambda: self._report(**report(spin.value())))
        field = group.add(label, spin)
        spin.add_handle(field.label)
        bind(field.label.setToolTip, SCRUB_HINT)


def keeps_shape(part: Any) -> bool:
    from .canvas import keeps_shape as fixed

    return fixed(part)


class SpectrumSettings(ElementSettings):
    def __init__(self, host: Any, parent: QWidget | None = None) -> None:
        super().__init__(ELEMENT_SPECTRUM, host, parent)
        shape = self.group("形状")
        self._glyphs(shape, "图形", "shape", (
            ("pill", "pill", "圆头条"), ("bar", "bar", "方条"), ("segment", "segment", "分段"),
            ("dot", "dots", "圆点"), ("line", "curve", "曲线"), ("area", "area", "填充")), wide=True)
        self._glyphs(shape, "排成", "layout", (
            ("line", "straight", "直线"), ("arch", "arch", "拱形"), ("ring", "ring", "圆环")))
        self._direction = self._pills(shape, "朝向", "direction", (("both", "两侧"), ("out", "向上"), ("in", "向下")))
        self._slider(shape, "数量", "count", unit=1, suffix="")
        self._slider(shape, "粗细", "thickness")
        self._taper = self._slider(shape, "两端收窄", "taper")
        self._slider(shape, "幅度", "gain")
        color = self.group("颜色")
        self._paint = self._pills(color, "上色", "paint", (("solid", "单色"), ("along", "左右渐变"), ("tall", "上下渐变")),
                                  wide=True)
        self._color(color, "颜色一", "color_a")
        self._second = self._color(color, "颜色二", "color_b")
        self._follow_switch(color)
        sound = self.more_group("声音")
        self._bass = self._pills(sound, "低音放在", "bass", (("center", "中间"), ("left", "左边"), ("right", "右边")))
        self._range = PillSelector((("all", "全部"), ("bass", "低音"), ("voice", "人声")), self)
        self._range.changed.connect(lambda key: self._report(
            low_hz=FREQUENCY_RANGES[key][0], high_hz=FREQUENCY_RANGES[key][1]))
        self._shows.append(self._show_range)
        sound.add("跟随", self._range)
        self._slider(sound, "回落", "smoothing")
        self._slider(sound, "最小高度", "minimum")
        for name, label in (("low_hz", "最低频率"), ("high_hz", "最高频率")):
            spin = ScrubSpinBox(self)
            spin.setRange(*(round(value) for value in number_range(self.kind, name)))
            spin.setSuffix(" Hz")
            self._connect_scrub(sound, label, spin, lambda value, name=name: {name: float(value)})
            self._shows.append(lambda part, spin=spin, name=name: spin.setValue(round(getattr(part, name))))
        effect = self.more_group("效果")
        self._slider(effect, "发光", "glow")
        self._slider(effect, "不透明度", "opacity")
        self._slider(effect, "描边", "outline")
        self._outline = self._color(effect, "描边颜色", "outline_color")
        self._placement()
        self._shows.append(self._show_labels)

    def _show_range(self, part) -> None:
        key = frequency_range_of(part)
        if key in FREQUENCY_RANGES:
            self._range.set_current(key)
        else:
            self._range.set_none()

    def _show_labels(self, part) -> None:
        """Up and down only make sense on a straight line."""
        straight, ring = part.layout == "line", part.layout == "ring"
        self._direction.set_label("out", "向上" if straight else "向外")
        self._direction.set_label("in", "向下" if straight else "向内")
        self._paint.set_label("along", "沿圆周渐变" if ring else "左右渐变")
        self._paint.set_label("tall", "上下渐变" if straight else "内外渐变")
        self._second.setVisible(part.paint != "solid")
        self._taper.setVisible(not ring)
        self._outline.setVisible(part.outline > 0)


class ProgressSettings(ElementSettings):
    def __init__(self, host: Any, parent: QWidget | None = None) -> None:
        super().__init__(ELEMENT_PROGRESS, host, parent)
        shape = self.group("样子")
        self._glyphs(shape, "标记", "marker", (
            ("flower", "flower", "花"), ("dot", "dot", "圆点"), ("diamond", "diamond", "菱形"),
            ("bar", "bar_mark", "竖线"), ("heart", "heart", "心形"), ("star", "star", "星形"),
            ("none", "none", "没有标记")), wide=True)
        self._pills(shape, "时间显示", "time", (("total", "已播/总长"), ("remaining", "已播/剩余"), ("none", "不显示")),
                    wide=True)
        controls = self._switch(shape, "播放图标", "controls")
        bind(controls.setToolTip, "在进度条下方绘制播放图标，仅作画面装饰。")
        self._slider(shape, "线条粗细", "thickness")
        self._slider(shape, "不透明度", "opacity")
        color = self.group("颜色")
        self._color(color, "已播放", "color_played")
        self._color(color, "文字与底线", "color_rest")
        self._follow_switch(color)
        clock = self.more_group("时间数字")
        self.font_combo = WheelFocusedFontComboBox(self)
        self.font_combo.enable_inheritance("跟随歌词字体")
        compact_property_control(self.font_combo)
        self.font_combo.currentFontChanged.connect(lambda font: self._song(
            info_font="" if self.font_combo.is_inherited() else font.family()))
        clock.add("字体", self.font_combo)
        self.bold = ToggleSwitch(self)
        self.bold.toggled.connect(lambda on: self._song(info_bold=bool(on)))
        clock.add("粗体", self.bold)
        self._placement()

    def _song(self, **values) -> None:
        if not self._syncing:
            self.songChanged.emit(values)

    def show_song(self, config) -> None:
        with self._quietly():
            if config.info_font:
                self.font_combo.setCurrentFont(QFont(config.info_font))
            else:
                self.font_combo.setInherited()
            self.bold.setChecked(config.info_bold)


class CoverSettings(ElementSettings):
    browseRequested = pyqtSignal()

    def __init__(self, host: Any, parent: QWidget | None = None) -> None:
        super().__init__(ELEMENT_COVER, host, parent)
        picture = self.group("图片")
        box = QWidget(self)
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.browse = small_button("选择图片…", self.browseRequested.emit, box)
        self.remove = small_button("移除", lambda: self.songChanged.emit({"cover_image": ""}), box)
        self.file = ElidedLabel(parent=box)
        themed(self.file, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        for widget in (self.browse, self.remove):
            row.addWidget(widget)
        row.addWidget(self.file, 1)
        style_pills(box)
        picture.add(None, box, wide=True)
        shape = self.group("样子")
        self.shape = WheelFocusedComboBox(self)
        compact_property_control(self.shape)
        for key, text in (("sleeve", "唱片封套"), ("vinyl", "黑胶唱片"), ("cassette", "磁带"), ("print", "拍立得"),
                          ("reel", "开盘录音机"), ("radio", "木壳收音机"), ("pocket", "随身听"), ("arcade", "掌机"),
                          ("film", "胶片"), ("fan", "折扇"), ("disc", "镭射光碟"),
                          ("circle", "圆形"), ("rounded", "圆角"), ("square", "方形")):
            add_choice(self.shape, text, key)
        self.shape.currentIndexChanged.connect(lambda _: self._report(shape=self.shape.currentData()))
        shape.add("外形", self.shape)
        self._spin = self._switch(shape, "转动", "spin")
        self._slider(shape, "边框", "border")
        self._border = self._color(shape, "边框颜色", "border_color")
        brightness = self._slider(shape, "封面明度", "brightness")
        bind(brightness.setToolTip, "调整整个封面的明暗，保持不透明度不变。")
        self._slider(shape, "不透明度", "opacity")
        shadow = self._slider(shape, "阴影强度", "shadow_strength")
        bind(shadow.setToolTip, "沿封面轮廓投下阴影。展开「更多」可调整模糊和偏移。")
        details = self.more_group("外框阴影")
        self._slider(details, "阴影模糊", "shadow_blur", unit=1, suffix="")
        self._slider(details, "阴影偏移", "shadow_offset", unit=1, suffix="")
        bind(details.setToolTip, "阴影向下偏移。模糊和偏移随封面大小等比缩放。")
        self._placement()
        self._shows.append(self._show_rows)

    def _show_rows(self, part) -> None:
        self.shape.setCurrentIndex(self.shape.findData(part.shape))
        self._spin.setVisible(part.shape in SPINNING_COVERS)
        self._border.setVisible(part.border > 0)

    def show_song(self, config) -> None:
        path = config.cover_image
        bind(self.browse.setText, "更换…" if path else "选择图片…")
        self.remove.setVisible(bool(path))
        if path:
            bind(self.file.setText, "{filename}", filename=Path(path).name)
        else:
            bind(self.file.setText, "使用内置图案" if config.elements.cover.shape in PLAYER_COVERS else "还没有封面图片")
        self.file.setToolTip(path)


class ImageSettings(ElementSettings):
    browseRequested = pyqtSignal()
    duplicateRequested = pyqtSignal()

    def __init__(self, host, parent=None):
        super().__init__("image", host, parent)
        picture = self.group("图片")
        box = QWidget(self)
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        self.browse = small_button("替换图片…", self.browseRequested.emit, box)
        self.duplicate = small_button("复制图层", self.duplicateRequested.emit, box)
        row.addWidget(self.browse)
        row.addWidget(self.duplicate)
        self.file = ElidedLabel(parent=box)
        self.file.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.file, 1)
        style_pills(box)
        picture.add(None, box, wide=True)
        self._switch(picture, "锁定宽高比", "lock_aspect")
        self._slider(picture, "图片明度", "brightness")
        self._slider(picture, "不透明度", "opacity")
        self._slider(picture, "阴影强度", "shadow_strength")
        details = self.more_group("外框阴影")
        self._slider(details, "阴影模糊", "shadow_blur", unit=1, suffix="")
        self._slider(details, "阴影偏移", "shadow_offset", unit=1, suffix="")
        self._placement()

    def show_part(self, part, *, follow, size):
        super().show_part(part, follow=follow, size=size)
        self.file.setText(Path(part.path).name)
        self.file.setToolTip(part.path)


class TitleSettings(ElementSettings):
    def __init__(self, host: Any, parent: QWidget | None = None) -> None:
        super().__init__(ELEMENT_TITLE, host, parent)
        text = self.group("文字")
        self._typing = QTimer(self, interval=_TYPING_MS, singleShot=True)
        self._typing.timeout.connect(self._commit_text)
        self.edits = {}
        for name, label in (("song_title", "歌名"), ("song_artist", "歌手")):
            edit = self.edits[name] = FluentLineEdit(self)
            edit.setMaxLength(SONG_TEXT_LIMIT)
            edit.textEdited.connect(lambda _text: self._typing.start())
            edit.editingFinished.connect(self.flush)
            compact_property_control(edit)
            field = QWidget(self)
            line = QHBoxLayout(field)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(edit, 1)
            button = small_button("逐字样式…", lambda row=len(self.edits) - 1: self._pick_chars(row), field)
            button.setEnabled(False)
            edit.textChanged.connect(lambda value, btn=button: btn.setEnabled(bool(value.strip())))
            line.addWidget(button)
            style_pills(field)
            text.add(label, field, wide=True)
        self.scheme = WheelFocusedComboBox(self)
        compact_property_control(self.scheme)
        bind(self.scheme.setToolTip, "标题的字体、颜色和描边，和角色页是同一份列表。")
        self.scheme.currentIndexChanged.connect(
            lambda _: self._report(scheme_name=self.scheme.currentData(), scene_style=None))
        text.add("角色样式", self.scheme)
        self._pills(text, "对齐", "align", (("left", "左"), ("center", "中"), ("right", "右")))
        self._slider(text, "不透明度", "opacity")
        self._placement()

    def _pick_chars(self, row: int) -> None:
        from ...editor.lyrics_list import choose_song_char_roles

        self.flush()
        text = self.edits[("song_title", "song_artist")[row]].text()
        text = " ".join(text.split())
        if not text:
            return
        rows = [list(values) for values in self._part.char_role_labels]
        while len(rows) < 2:
            rows.append([])
        labels = normalize_title_char_role_labels(text, [rows[row]])[0]
        edited = choose_song_char_roles(self, row, title_line_units(text), labels, self._host._style,
                                        self._part.scheme_name)
        if edited is not None and edited != labels:
            rows[row] = edited
            self._report(char_role_labels=tuple(tuple(values) for values in rows))

    def flush(self) -> None:
        """Typed text is taken over after a short pause, or as soon as the field is left."""
        if self._typing.isActive():
            self._typing.stop()
            self._commit_text()

    def _commit_text(self) -> None:
        self.songChanged.emit({name: edit.text() for name, edit in self.edits.items()})

    def discard_pending(self) -> None:
        self._typing.stop()

    def show_song(self, config) -> None:
        with self._quietly():
            for name, edit in self.edits.items():
                # Text being typed, also a space at its end, stays as it is.
                if not self._typing.isActive() and " ".join(edit.text().split()) != getattr(config, name):
                    edit.setText(getattr(config, name))
            names = [name for name in self._host._style.custom_style_schemes if name != TITLE_SCHEME_NAME]
            embedded = bool(self._part.scene_style)
            if (embedded, names) != getattr(self, "_scheme_choices", None):
                self._scheme_choices = embedded, names
                self.scheme.clear()
                if embedded:
                    add_choice(self.scheme, "场景自带样式", None)
                add_choice(self.scheme, "内置「标题」", None)
                for name in names:
                    self.scheme.addItem(name, name)
            self.scheme.setCurrentIndex(max(0, self.scheme.findData(self._part.scheme_name)))

    def edit_text(self) -> None:
        self.edits["song_title"].setFocus()
        self.edits["song_title"].selectAll()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.flush()
        super().hideEvent(event)


__all__ = ["CoverSettings", "ELEMENT_NAMES", "ElementSettings", "ImageSettings", "ProgressSettings",
           "SpectrumSettings", "TitleSettings"]
