"""背景素材的动效与纯色背景的风格。"""
from __future__ import annotations

from dataclasses import replace

from PyQt6.QtCore import QSignalBlocker, pyqtSignal
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ....domain.background import BackgroundMotion, BackgroundSource
from ...widgets.theme import palette, themed
from ..controls.animation_preview import HoverPreviewComboBox, PreviewPopoverFrame
from ..controls.layout import compact_property_control, plain_property_card, property_field
from ..controls.media_samples import BackgroundSample
from ..controls.widgets import style_pills
from ..pages.background import MediaNumber
from ..text import add_choice, bind, t
from ..titles.settings import small_button


_SCENERY = {
    "四季": {"hanami": "花见 · 樱枝", "wetland": "夏夜 · 芦岸", "autumn": "秋日 · 丹枫", "alpine": "冬夜 · 雪岭"},
    "山海": {"sunset": "落日 · 海岸", "ocean": "深海 · 浮光", "ink": "水墨 · 云岫"},
    "夜色": {"city": "霓虹 · 都市", "cosmos": "深空 · 星环", "synth": "复古 · 电波"},
    "纸艺": {"washi": "和纸 · 金箔", "paper": "拼贴 · 晴日"},
}
_MOTION = {
    "飘落": {"sakura": "飘樱", "maple": "秋枫", "snow": "落雪", "rain": "细雨"},
    "微光": {"fireflies": "流萤", "lanterns": "天灯", "bokeh": "光斑"},
    "天象": {"meteors": "流星", "aurora": "极光"},
}


class BackdropControls(QWidget):
    changed = pyqtSignal(object)
    solidRequested = pyqtSignal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.output_size = 1920, 1080
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        card, layout = plain_property_card(self)
        layout.setContentsMargins(12, 9, 12, 10)
        root.addWidget(card)

        self.options = QWidget(card)
        layout.addWidget(self.options)
        self._grid = options = QGridLayout(self.options)
        options.setContentsMargins(0, 0, 0, 0)
        options.setHorizontalSpacing(10)
        options.setVerticalSpacing(8)
        self.scenery = HoverPreviewComboBox(self._popover, self._preview_scenery, card)
        self.motion = HoverPreviewComboBox(self._popover, self._preview_motion, card)
        for combo, groups in ((self.scenery, _SCENERY), (self.motion, _MOTION)):
            add_choice(combo, "无", "none")
            for category, items in groups.items():
                combo.add_group(category, items, tab_label=category)
        bind(self.scenery.setToolTip, "只改变纯色背景的风格，保留播放器和动效。")
        bind(self.motion.setToolTip, "动效叠在背景素材上方、歌词和音频可视化下方。")
        for column, (label, combo) in enumerate((("背景风格", self.scenery), ("动效", self.motion))):
            bind(combo.setAccessibleName, label)
            compact_property_control(combo)
            combo.currentIndexChanged.connect(self._change_motion)
            field = property_field(label, combo)
            options.addWidget(field, 0, column)
            if combo is self.scenery:
                self._scenery_field = field
            else:
                self._motion_field = field
            options.setColumnStretch(column, 1)
        self.density, self.speed = MediaNumber(card), MediaNumber(card)
        self._rates = []
        for column, (label, control) in enumerate((("密度", self.density), ("速度", self.speed))):
            bind(control.setAccessibleName, label)
            compact_property_control(control)
            control.setRange(20, 200)
            control.setSuffix("%")
            control.setSingleStep(10)
            control.setKeyboardTracking(False)
            control.valueChanged.connect(self._change_motion)
            field = property_field(label, control)
            self._rates.append(field)
            options.addWidget(field, 1, column)

        self.notice = QWidget(card)
        layout.addWidget(self.notice)
        row = QHBoxLayout(self.notice)
        row.setContentsMargins(0, 0, 0, 0)
        self.hint = QLabel(self.notice)
        self.hint.setWordWrap(True)
        themed(self.hint, lambda: f"color: {palette().text_secondary}; font-size: 9.5pt;")
        row.addWidget(self.hint, 1)
        self.switch = small_button("切换到纯色…", self.solidRequested.emit, self.notice)
        style_pills(self.notice)
        row.addWidget(self.switch)
        self.set_source(BackgroundSource())

    def _popover(self) -> PreviewPopoverFrame:
        sample = BackgroundSample(None)
        sample.setFixedSize(320, 180)
        sample.set_output(*self.output_size)
        return PreviewPopoverFrame(sample)

    def _preview_scenery(self, popover, key, label) -> None:
        motion = replace(self._source.motion, scenery=key)
        popover.canvas.set_source(self._source.with_motion(motion))
        popover.set_header_and_summary(label, t("搭配动效  {name}", name=self.motion.currentText()))

    def _preview_motion(self, popover, key, label) -> None:
        motion = replace(self._source.selected_motion, kind=key)
        popover.canvas.set_source(self._source.with_motion(motion))
        summary = (t("搭配背景  {name}", name=self.scenery.currentText()) if self._source.kind == "solid"
                   else t("叠加在当前背景素材上"))
        popover.set_header_and_summary(label, summary)

    @property
    def allows_preset_background(self) -> bool:
        return self._source.kind == "solid" and not self._source.active_motion

    def set_source(self, source: BackgroundSource) -> None:
        self._source = source
        solid = source.kind == "solid"
        self._scenery_field.setVisible(solid)
        self._grid.addWidget(self._motion_field, 0, 1 if solid else 0, 1, 1 if solid else 2)
        self.notice.setVisible(not solid)
        if source.kind == "video":
            bind(self.hint.setText, "背景风格仅适用于纯色。切换会移除背景视频及其音轨。")
        elif not solid:
            bind(self.hint.setText, "背景风格仅适用于纯色背景。")
        motion = source.selected_motion
        with (QSignalBlocker(self.scenery), QSignalBlocker(self.motion),
              QSignalBlocker(self.density), QSignalBlocker(self.speed)):
            self.scenery.setCurrentIndex(self.scenery.findData(source.motion.scenery))
            self.motion.setCurrentIndex(self.motion.findData(motion.kind))
            self.density.setValue(motion.density)
            self.speed.setValue(motion.speed)
        self._show_rates()

    def _show_rates(self) -> None:
        for field in self._rates:
            field.setVisible(self.motion.currentData() != "none")

    def _change_motion(self, _value) -> None:
        self._show_rates()
        scenery = self.scenery.currentData() if self._source.kind == "solid" else "none"
        self.changed.emit(BackgroundMotion(self.motion.currentData(), self.density.value(),
                                           self.speed.value(), scenery))
