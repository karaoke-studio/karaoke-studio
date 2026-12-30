"""Background-property page construction isolated from the property panel host."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Iterable

from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBox as FluentComboBox,
    DoubleSpinBox as FluentDoubleSpinBox,
    FluentIcon,
    RadioButton,
)

from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    CanvasSliderSpinBox, NoWheelSpinBox, WheelFocusedComboBox, WheelFocusedSpinBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    ResponsiveFieldGrid, SideBySide, compact_property_control, property_field,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.widgets.canvas_preset import (
    CanvasSizePresetController,
)
from krok_helper.subtitle_render.frontend.properties.controls.widgets import PillSelector
from krok_helper.subtitle_render.settings.screen import SCREEN_FPS_OPTIONS
from krok_helper.ui_kit import ElidedLabel
from ....domain.background import (
    IMAGE_BLUR_MAX, IMAGE_BREATH_MAX, IMAGE_DRIFT_MAX, IMAGE_LIGHT_FLOW_MAX, IMAGE_OFFSET_LIMIT,
    IMAGE_SCALE_MAX, IMAGE_SCALE_MIN, BackgroundSource, ImagePlacement,
)
from ..color_controls import _select_color
from ..controls.effect_fields import EffectGroup, EffectSection
from ..controls.media_samples import AudioSample, BackgroundSample, duration_label, source_details
from ..controls.widgets import Disclosure, style_pills
from ..text import add_choice, bind, caption, t
from ..titles.settings import small_button, tool_button


BACKGROUND_KIND_PAGES = (
    ("video", "视频"),
    ("image", "图片 / GIF"),
    ("image_sequence", "图片序列"),
    ("solid", "纯色"),
)


TWO_COLUMNS = dict(enough=700, spacing=10, widest=480)
"""可视化页宽到能左右分栏时的尺寸；顶部一行用同一组数，右边的开关与下面的设置对齐。"""


class MediaNumber(NoWheelSpinBox):
    """Leave space for four digits, even in a narrow three-column property page."""

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        arrows = self.width() >= self.fontMetrics().horizontalAdvance("200%") + 96
        if self.upButton.isHidden() == arrows:
            self.setSymbolVisible(arrows)


class BackgroundViews(QWidget):
    """The two halves of the page: what the picture is made of, and what moves with the sound."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.pills = PillSelector((("media", "素材与画面"), ("visualizer", "音频可视化")), self)
        self.pills.changed.connect(self.show_view)
        self._tools = QWidget(self)
        tools = QHBoxLayout(self._tools)
        tools.setContentsMargins(0, 0, 0, 0)
        self._tools_of = ""
        self.header = SideBySide(self.pills, self._tools, self, **TWO_COLUMNS)
        root.addWidget(self.header)
        self._pages: dict[str, QWidget] = {}
        for key in ("media", "visualizer"):
            page = self._pages[key] = QWidget(self)
            column = QVBoxLayout(page)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(10)
            root.addWidget(page)
        self.show_view("media")

    def add(self, key: str, widget: QWidget) -> None:
        self._pages[key].layout().addWidget(widget)

    def set_tools(self, key: str, widget: QWidget) -> None:
        """Controls of one view, in the row of the pills."""
        self._tools.layout().addWidget(widget)
        self._tools_of = key
        self.show_view(self.current())

    def current(self) -> str:
        return self.pills.current()

    def show_view(self, key: str) -> None:
        self.pills.set_current(key)
        self._tools.setVisible(key == self._tools_of)
        for name, page in self._pages.items():
            page.setVisible(name == key)


class _ImagePresets(ResponsiveFieldGrid):
    """Show a temporary look on the canvas without changing the project or sliders."""

    STYLES = (
        ("original", "原图", "清除图片的调色、蒙版和全部效果，保留构图。"),
        ("album", "专辑封面", "模糊并压暗背景，让封面和歌词更醒目。"),
        ("frosted", "毛玻璃", "叠加柔和的模糊、细颗粒和浅蓝色蒙版。"),
        ("cinema", "电影感", "降低饱和度，加入冷色调和暗角。"),
        ("dream", "梦幻", "轻柔模糊，叠加暖色和粉色渐变。"),
        ("mono", "黑白", "去除色彩，增强明暗对比。"),
    )
    MOTIONS = (
        ("still", "静态", "关闭图片动效，保留画面风格和 GIF 原有动画。"),
        ("breathe", "轻呼吸", "小幅度缓慢缩放，适合人像和专辑封面。"),
        ("zoom", "慢推拉", "加大缩放幅度，让画面缓慢推近再拉远。"),
        ("pan", "斜向运镜", "沿对角线缓慢往返，适合风景和宽幅插画。"),
        ("warm_light", "暖光", "保持构图不动，只让暖光在画面中流动。"),
        ("wander", "光影漫游", "让缩放、斜向运镜和暖光以不同的节奏缓慢循环。"),
    )

    def __init__(self, parent, change, options):
        super().__init__(parent, min_column_width=76, max_columns=len(options))
        self.set_spacing(6, 6)
        self._change = change
        self._current = None
        self._hover = None
        self._previewing = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._preview)
        self.buttons = {}
        for key, label, hint in options:
            button = self.buttons[key] = small_button(label, lambda k=key: self._apply(k), self)
            button.setCheckable(True)
            button.setProperty("narrow", True)
            button.setProperty("presetKey", key)
            bind(button.setToolTip, "{hint}\n悬停预览，点击应用。", hint=t(hint))
            bind(button.setAccessibleDescription, hint)
            button.installEventFilter(self)
            self.add_widget(button)
        style_pills(self)

    def _target_columns(self):
        columns = super()._target_columns()
        return 3 if columns in (4, 5) else columns

    def sync(self, current):
        self._stop(restore=False)
        self._current = current
        for key, button in self.buttons.items():
            button.setChecked(key == self._current)

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Type.Enter and not watched.isChecked():
            self._hover = watched.property("presetKey")
            self._timer.start(230)
        elif event.type() == QEvent.Type.Leave:
            self._stop(restore=True)
        return super().eventFilter(watched, event)

    def hideEvent(self, event):  # noqa: N802
        self._stop(restore=True)
        super().hideEvent(event)

    def _preview(self):
        self._previewing = True
        self._change(preview=True, preset=self._hover)

    def _stop(self, *, restore):
        self._timer.stop()
        self._hover = None
        was_previewing = self._previewing
        self._previewing = False
        if restore and was_previewing:
            self._change(preview=True)

    def _apply(self, key):
        # The host synchronizes all buttons after one committed placement change.
        self._stop(restore=key == self._current)
        if key == self._current:
            self.buttons[key].setChecked(True)
        else:
            self._change(preset=key)


class _ImageDetails(Disclosure):
    """A foldable part of the image inspector. Only the values belong to the project."""

    def __init__(self, parent, title, hint, reset_tip, change):
        reset = tool_button(FluentIcon.SYNC, reset_tip, lambda: change(**self.defaults), parent)
        super().__init__(title, parent, action=reset)
        self.reset = reset
        self.hint = hint
        self.defaults = {}
        self.captions = {}
        font = self.name.font()
        font.setBold(True)
        self.name.setFont(font)
        # Only mark effects that actually change the picture. A saved colour
        # or range can still be reset while its strength is zero.
        self.indicator = QFrame(self.button)
        self.indicator.setFixedSize(6, 6)
        self.indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        themed(self.indicator, lambda: f"background: {palette().accent_primary}; border: none; border-radius: 3px;")
        self.button.layout().setSpacing(8)
        self.button.layout().insertWidget(1, self.indicator, 0, Qt.AlignmentFlag.AlignVCenter)
        policy = self.summary.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.summary.setSizePolicy(policy)
        self.button.setFixedHeight(32)
        self.button.toggled.connect(self.summary.setHidden)
        self.fields.setContentsMargins(0, 0, 0, 6)
        self.group = EffectGroup("", self.body)
        self.group.title.hide()
        self.group.layout().setContentsMargins(0, 0, 0, 0)
        self.fields.addWidget(self.group)
        line = self.divider = QFrame(parent)
        line.setFixedHeight(1)
        themed(line, lambda: f"background: {palette().card_border}; border: none;")
        parent.add_block(line)
        parent.add_block(self)

    def add(self, key, label, control, *, summary=None):
        self.defaults[key] = getattr(ImagePlacement, key)
        if summary:
            self.captions[key] = summary
        self.group.add(label, control)

    def sync(self, placement):
        changed = {key for key, default in self.defaults.items() if getattr(placement, key) != default}
        self.reset.setVisible(bool(changed))
        summary = None
        for key, label in self.captions.items():
            if key not in changed:
                continue
            pattern = "{name} {value} px" if key.endswith("_px") else "{name} {value}%"
            item = t(pattern, name=t(label), value=getattr(placement, key))
            summary = t("{first}  ·  {next}", first=summary, next=item) if summary else item
        self.indicator.setVisible(bool(summary))
        bind(self.set_summary, summary or self.hint)


class BackgroundPropertyPageBuilder:
    """Build background controls while state and file actions remain with the host."""

    def __init__(
        self,
        host: Any,
        *,
        fps_options: Iterable[int] = SCREEN_FPS_OPTIONS,
        size_spin_factory: Callable[..., Any] = MediaNumber,
        fps_combo_factory: Callable[..., Any] = FluentComboBox,
        preset_controller_factory: Callable[..., Any] | None = None,
        color_button_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._host = host
        self._fps_options = tuple(int(fps) for fps in fps_options)
        self._size_spin_factory = size_spin_factory
        self._fps_combo_factory = fps_combo_factory
        self._preset_controller_factory = preset_controller_factory
        self._color_button_factory = color_button_factory
        self._source = BackgroundSource()
        self._audio_path = self._video_info = self._audio_info = self._ffmpeg_dir = None

    def make_source_section(self) -> QFrame:
        host = self._host
        section = EffectSection("背景素材")
        section.content_layout.setContentsMargins(12, 10, 12, 12)
        section.content_layout.setSpacing(10)
        self.change = small_button("更换…", lambda: host.backgroundBrowseRequested.emit(self._source.kind), section)
        self.clear = small_button("移除", host.backgroundClearRequested.emit, section)
        bind(self.clear.setToolTip, "清除背景（恢复纯色黑）")
        section.header_layout.addWidget(self.change)
        section.header_layout.addWidget(self.clear)
        style_pills(section.header.parentWidget())

        host._background_kind_pill = PillSelector(BACKGROUND_KIND_PAGES, section)
        # Leave room for all four media types in a narrow English sidebar.
        for button in host._background_kind_pill.findChildren(QWidget, "ColorPillCell"):
            button.setStyleSheet("padding: 0 6px;")
        host._background_kind_pill.changed.connect(host._on_background_kind_pill_changed)
        section.content_layout.addWidget(host._background_kind_pill)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.sample = BackgroundSample(section)
        row.addWidget(self.sample)
        detail = QVBoxLayout()
        detail.setSpacing(4)
        self.name = ElidedLabel(parent=section)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        themed(self.name, lambda: f"color: {palette().text_primary}; font-weight: 600;")
        detail.addWidget(self.name)
        self.details = ElidedLabel(parent=section)
        themed(self.details, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        detail.addWidget(self.details)
        if self._color_button_factory is None:
            raise RuntimeError("color_button_factory is required for solid backgrounds")
        host._solid_color_btn = self._color_button_factory("#000000", section)
        bind(host._solid_color_btn.setAccessibleName, "背景颜色（点击色块输入色值）")
        host._solid_color_btn.clicked.connect(host._choose_solid_color_dialog)
        host._solid_color_btn.screenPickRequested.connect(
            lambda: host._begin_screen_color_pick(host._solid_color_btn, host._apply_solid_color))
        host._solid_color_btn.colorEntered.connect(host._apply_solid_color)
        detail.addWidget(host._solid_color_btn)
        self.edit_motion = small_button("背景动效…", self._focus_motion, section)
        detail.addWidget(self.edit_motion, 0, Qt.AlignmentFlag.AlignLeft)

        host._image_fit_group = QWidget(section)
        fits = QHBoxLayout(host._image_fit_group)
        fits.setContentsMargins(0, 0, 0, 0)
        fits.setSpacing(10)
        host._image_fit_cover_radio = caption(RadioButton("铺满画面", host._image_fit_group))
        host._image_fit_contain_radio = caption(RadioButton("完整显示", host._image_fit_group))
        bind(host._image_fit_cover_radio.setToolTip, "等比放大铺满画面并居中裁掉超出部分（旧工程默认观感）。")
        bind(host._image_fit_contain_radio.setToolTip, "等比缩放使图片完整放入画面，空白处显示背景底色。")
        for radio, mode in ((host._image_fit_cover_radio, "cover"), (host._image_fit_contain_radio, "contain")):
            radio.toggled.connect(lambda on, fit=mode: on and not host._syncing and host.imageFitChanged.emit(fit))
            fits.addWidget(radio)
        fits.addStretch(1)
        self.reset_image = small_button("重置图片设置", self._reset_image, host._image_fit_group)
        bind(self.reset_image.setToolTip, "恢复图片的适配方式、位置和全部效果。")
        fits.addWidget(self.reset_image)
        style_pills(host._image_fit_group)
        detail.addStretch(1)
        row.addLayout(detail, 1)
        section.content_layout.addLayout(row)
        section.content_layout.addWidget(host._image_fit_group)
        self._make_image_controls(section)

        self.set_background(self._source)
        return section

    def _make_image_controls(self, section: EffectSection) -> None:
        host = self._host
        self.image_group = section.group("图片设置")
        self.placement_controls = {}
        self.image_colors = {}
        basic = self.image_group
        self.image_presets = _ImagePresets(basic, self._change_placement, _ImagePresets.STYLES)
        basic.add("一键预设", self.image_presets, wide=True)
        color = self.image_color = _ImageDetails(
            basic, "调色", "亮度、对比度、饱和度", "重置调色", self._change_placement)
        effects = self.image_effects = _ImageDetails(
            basic, "效果", "高斯模糊、磨砂、暗角", "重置图片效果", self._change_placement)
        masks = self.image_masks = _ImageDetails(
            basic, "蒙版", "颜色蒙版、渐变蒙版", "重置蒙版", self._change_placement)
        atmosphere = self.image_atmosphere = _ImageDetails(
            basic, "氛围效果", "柔光辉光、胶片颗粒、漏光", "重置氛围效果", self._change_placement)
        animation = self.image_animation = _ImageDetails(
            basic, "动态效果", "动效预设、呼吸缩放、缓慢运镜、流动光影", "重置动态效果", self._change_placement)

        def slider(group, key, label, low, high, suffix=" %", *, tip=None, summary=None):
            spin = WheelFocusedSpinBox(section)
            spin.setRange(low, high)
            spin.setSuffix(suffix)
            spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            compact_property_control(spin)
            control = CanvasSliderSpinBox(spin)
            control.set_slider_range(low, high)
            control.dragged.connect(lambda value: self._change_placement(preview=True, **{key: value}))
            control.valueChanged.connect(lambda value: self._change_placement(**{key: value}))
            self.placement_controls[key] = control
            if tip:
                bind(control.setToolTip, tip)
            if group is basic:
                basic.add(label, control)
            else:
                group.add(key, label, control, summary=label if summary is None else summary)

        slider(basic, "scale_pct", "整体缩放", IMAGE_SCALE_MIN, IMAGE_SCALE_MAX)
        slider(basic, "rotation_deg", "旋转", -180, 180, "°", tip="绕图片中心旋转，正值为顺时针。")
        slider(basic, "offset_x_px", "水平偏移", -IMAGE_OFFSET_LIMIT, IMAGE_OFFSET_LIMIT, " px")
        slider(basic, "offset_y_px", "垂直偏移", -IMAGE_OFFSET_LIMIT, IMAGE_OFFSET_LIMIT, " px")
        slider(basic, "opacity_pct", "不透明度", 0, 100)
        host._image_base_color_btn = self._add_image_color(basic, "base_color", "背景底色")

        slider(color, "brightness_pct", "亮度", -100, 100, tip="负值调暗，正值提亮，0% 保持原亮度。")
        slider(color, "contrast_pct", "对比度", 0, 200, tip="100% 保持原对比度，调高后明暗差异更明显。")
        slider(color, "saturation_pct", "饱和度", 0, 200, tip="100% 保持原饱和度，0% 变为黑白。")

        slider(effects, "blur_px", "高斯模糊", 0, IMAGE_BLUR_MAX, " px", summary="模糊",
               tip="按输出画面的像素设置模糊强度，只模糊背景图片。")
        slider(effects, "frost_pct", "磨砂效果", 0, 100, summary="磨砂",
               tip="柔化背景图片并添加细腻的固定颗粒，可与高斯模糊叠加。")
        slider(effects, "vignette_pct", "暗角强度", 0, 100, summary="暗角", tip="从画面中心向四角逐渐压暗图片。")
        slider(effects, "vignette_range_pct", "暗角范围", 1, 100, summary="",
               tip="范围越大，暗角越靠近画面中心。")
        self.vignette_hint = caption(QLabel("调高暗角强度可压暗四角，中心亮度不变。", section))
        self.vignette_hint.setWordWrap(True)
        self.vignette_hint.setMinimumHeight(32)
        themed(self.vignette_hint, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        effects.group.add_widget(self.vignette_hint)

        slider(masks, "overlay_pct", "颜色蒙版", 0, 100, summary="颜色", tip="调整纯色蒙版的不透明度，0% 关闭蒙版。")
        self._add_image_color(masks, "overlay_color", "蒙版颜色")
        slider(masks, "gradient_pct", "渐变蒙版", 0, 100, summary="渐变", tip="设置渐变最深处的不透明度。")
        self._add_image_color(masks, "gradient_color", "渐变颜色")
        slider(masks, "gradient_range_pct", "渐变范围", 1, 100, summary="",
               tip="从所选边缘向内渐隐，占画面宽度或高度的比例。")
        direction = self.gradient_direction = WheelFocusedComboBox(section)
        for key, label in (("down", "向下"), ("up", "向上"), ("left", "向左"), ("right", "向右")):
            add_choice(direction, label, userData=key)
        direction.currentIndexChanged.connect(lambda: self._change_placement(gradient_direction=direction.currentData()))
        bind(direction.setToolTip, "选择渐变颜色最深的一侧。")
        masks.add("gradient_direction", "渐变方向", direction)

        slider(atmosphere, "bloom_pct", "柔光辉光", 0, 100, summary="辉光",
               tip="让高亮区域向周围散发柔光，保留原图细节。")
        slider(atmosphere, "grain_pct", "胶片颗粒", 0, 100, summary="颗粒",
               tip="添加细腻的固定颗粒，不模糊图片。")
        slider(atmosphere, "light_leak_pct", "漏光", 0, 100,
               tip="从左侧边缘渗入暖色光晕，向画面中心渐隐。")
        self.motion_presets = _ImagePresets(animation.group, self._change_placement, _ImagePresets.MOTIONS)
        animation.group.add("动效预设", self.motion_presets, wide=True)
        slider(animation, "breath_pct", "呼吸缩放", 0, IMAGE_BREATH_MAX, summary="呼吸",
               tip="每 24 秒缓慢放大再缩回。建议从 2% 开始。")
        slider(animation, "drift_pct", "缓慢运镜", 0, IMAGE_DRIFT_MAX, summary="运镜",
               tip="每 30 秒沿斜向往返一次，自动放大以避免露边。建议从 2% 开始。")
        slider(animation, "light_flow_pct", "流动光影", 0, IMAGE_LIGHT_FLOW_MAX, summary="流光",
               tip="暖光每 20 秒循环一次。超过 100% 可进一步增强亮度。")
        self.set_output_size(1920, 1080)

    def set_output_size(self, width, height):
        self.sample.set_output(width, height)
        for name, extent in (("offset_x_px", width), ("offset_y_px", height)):
            self.placement_controls[name].set_slider_range(-extent, extent)

    def _change_placement(self, *, preview=False, preset=None, **changes):
        if self._source.kind in ("image", "image_sequence") and not self._host._syncing:
            current = self._source.image_placement
            placement = current.with_preset(preset, kind=self._source.kind) if preset else replace(current, **changes)
            if preview:
                self._host.backgroundPreviewRequested.emit(replace(self._source, image_placement=placement))
            else:
                self._host.imagePlacementChanged.emit(placement)

    def _add_image_color(self, group, key, label):
        button = self.image_colors[key] = self._color_button_factory("#000000", self.image_group)

        def apply(color):
            value = QColor(color)
            if value.isValid():
                # Opacity is controlled separately, including for pasted ARGB values.
                button.set_color(value.name())
                self._change_placement(**{key: value.name()})

        def choose():
            title = t("选择背景底色") if key == "base_color" else t("选择颜色")
            apply(_select_color(QColor(button.color), self._host, title, rgb_only=True))

        button.clicked.connect(choose)
        button.screenPickRequested.connect(lambda: self._host._begin_screen_color_pick(button, apply))
        button.colorEntered.connect(apply)
        if group is self.image_group:
            group.add(label, button)
        else:
            group.add(key, label, button)
        return button

    def _reset_image(self):
        self._host._image_fit_cover_radio.setChecked(True)
        self._host.imagePlacementChanged.emit(ImagePlacement())

    def make_audio_section(self) -> QFrame:
        host = self._host
        self.sound = section = EffectSection("声音")
        section.content_layout.setContentsMargins(12, 10, 12, 12)
        section.content_layout.setSpacing(8)
        self.browse_audio = small_button("添加音频…", host.audioBrowseRequested.emit, section)
        self.remove_audio = small_button("移除", host.audioClearRequested.emit, section)
        section.header_layout.addWidget(self.browse_audio)
        section.header_layout.addWidget(self.remove_audio)
        style_pills(section.header.parentWidget())
        self.audio_name = ElidedLabel(parent=section)
        self.audio_name.setTextFormat(Qt.TextFormat.PlainText)
        themed(self.audio_name, lambda: f"color: {palette().text_secondary}; font-size: 9.5pt;")
        section.content_layout.addWidget(self.audio_name)
        self.wave = AudioSample(section)
        section.content_layout.addWidget(self.wave)
        self.set_audio(None)
        return section

    def choose_kind(self, kind: str) -> None:
        # Only a successful selection changes the model. Cancelling the picker
        # keeps the current background, its badge, and its audio controls.
        self._host._background_kind_pill.set_current(self._source.kind)
        if kind != self._source.kind:
            self._host.backgroundBrowseRequested.emit(kind)

    def set_background(self, source):
        host = self._host
        if self._source != source:
            self.image_presets.sync(source.image_placement.preset_for_source(source.kind))
            self.motion_presets.sync(source.image_placement.motion_preset_key)
        self._source = source
        host._background_kind_pill.set_current(source.kind)
        solid, image = source.kind == "solid", source.kind in ("image", "image_sequence")
        self.change.setVisible(not solid)
        self.edit_motion.setVisible(not solid)
        self.clear.setVisible(not solid or source.color.upper() != "#000000" or source.motion.active)
        host._solid_color_btn.setVisible(solid)
        if solid:
            bind(self.name.setText, "纯色")
            bind(self.name.setToolTip, "纯色")
            if host._solid_color_btn.color != source.color:
                host._solid_color_btn.set_color(source.color)
        else:
            bind(self.name.setText, "{name}", name=Path(source.path).name if source.path else "")
            bind(self.name.setToolTip, "{name}", name=source.path or "")
        host._image_fit_group.setVisible(image)
        self.image_group.setVisible(image)
        for group in (self.image_atmosphere, self.image_animation):
            group.divider.setVisible(source.kind == "image")
            group.setVisible(source.kind == "image")
        for key, control in self.placement_controls.items():
            with QSignalBlocker(control):
                control.setValue(getattr(source.image_placement, key))
        for key, button in self.image_colors.items():
            color = getattr(source.image_placement, key)
            if button.color != color:
                button.set_color(color)
        with QSignalBlocker(self.gradient_direction):
            index = self.gradient_direction.findData(source.image_placement.gradient_direction)
            self.gradient_direction.setCurrentIndex(index)
        for details in (self.image_color, self.image_effects, self.image_masks,
                        self.image_atmosphere, self.image_animation):
            details.sync(source.image_placement)
        self.vignette_hint.setVisible(not source.image_placement.vignette_pct)
        self.placement_controls["vignette_range_pct"].setVisible(bool(source.image_placement.vignette_pct))
        self.placement_controls["gradient_range_pct"].setVisible(bool(source.image_placement.gradient_pct))
        self.gradient_direction.setVisible(bool(source.image_placement.gradient_pct))
        first, second = host._image_fit_cover_radio, host._image_fit_contain_radio
        first.setEnabled(image)
        second.setEnabled(image)
        with QSignalBlocker(first), QSignalBlocker(second):
            (second if source.image_fit == "contain" else first).setChecked(True)
        duration = self._video_info.duration if self._video_info is not None else 0
        self.sample.set_source(source, self._ffmpeg_dir, duration)
        self.details.setText(source_details(source, self._video_info))
        if hasattr(self, "sound"):
            self.set_audio(self._audio_path)

    def set_audio(self, path) -> None:
        self._audio_path = path
        video = self._source.kind == "video"
        independent = bool(path) and (
            not video
            or not self._source.path
            or Path(path) != Path(self._source.path)
        )
        self.browse_audio.setVisible(True)
        self.remove_audio.setVisible(independent)
        bind(self.browse_audio.setText, "更换…" if independent else "添加音频…")
        if video:
            if independent:
                bind(self.audio_name.setText, "{name}", name=Path(path).name)
                bind(self.audio_name.setToolTip, "{name}", name=str(path))
            elif path:
                bind(self.audio_name.setText, "使用视频自带的声音")
                bind(self.audio_name.setToolTip, "使用视频自带的声音")
            else:
                bind(self.audio_name.setText, "视频没有音轨")
                bind(self.audio_name.setToolTip, "视频没有音轨")
        elif path:
            bind(self.audio_name.setText, "{name}", name=Path(path).name)
            bind(self.audio_name.setToolTip, "{name}", name=str(path))
        else:
            bind(self.audio_name.setText, "未添加音频")
            bind(self.audio_name.setToolTip, "未添加音频")
        info = self._audio_info
        self.sound.note.setText(duration_label(info.duration) if path and info and info.duration > 0 else "")
        self.wave.set_source(path, self._ffmpeg_dir)

    def set_media_info(self, video, audio, ffmpeg_dir):
        self._video_info, self._audio_info, self._ffmpeg_dir = video, audio, ffmpeg_dir

    def focus_audio(self) -> None:
        self._focus_control(self.browse_audio)

    def _focus_motion(self) -> None:
        self._host._background_views.show_view("visualizer")
        self._focus_control(self._host._visualizer_board.backdrop.motion)

    @staticmethod
    def _focus_control(target: QWidget) -> None:
        target.setFocus(Qt.FocusReason.OtherFocusReason)
        area = target.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is not None:
            area.ensureWidgetVisible(target)

    def make_screen_size_section(self) -> QFrame:
        host = self._host
        section = EffectSection("画面尺寸")
        bind(section.note.setText, "与导出页共用")
        layout = section.content_layout
        layout.setContentsMargins(12, 10, 12, 12)

        host._screen_size_width_spin = self._size_spin_factory(section)
        host._screen_size_width_spin.setRange(160, 7680)
        host._screen_size_width_spin.setValue(1920)
        host._screen_size_width_spin.setSingleStep(2)
        host._screen_size_width_spin.setKeyboardTracking(False)

        host._screen_size_height_spin = self._size_spin_factory(section)
        host._screen_size_height_spin.setRange(90, 4320)
        host._screen_size_height_spin.setValue(1080)
        host._screen_size_height_spin.setSingleStep(2)
        host._screen_size_height_spin.setKeyboardTracking(False)

        host._screen_size_fps_combo = self._fps_combo_factory(section)
        add_choice(host._screen_size_fps_combo, "跟随原视频", userData="source")
        add_choice(host._screen_size_fps_combo, "原视频 2×", userData="source_2x")
        for fps in self._fps_options:
            host._screen_size_fps_combo.addItem(f"{fps} fps", userData=fps)
        add_choice(host._screen_size_fps_combo, "自定义", userData="custom")
        host._screen_size_fps_combo.setCurrentIndex(host._screen_size_fps_combo.findData(60))
        host._screen_size_fps_spin = FluentDoubleSpinBox(section)
        host._screen_size_fps_spin.setRange(0.01, 1000)
        host._screen_size_fps_spin.setDecimals(2)
        host._screen_size_fps_spin.setValue(60)
        host._screen_size_fps_spin.setSuffix(" fps")
        host._screen_size_fps_spin.setKeyboardTracking(False)
        bind(host._screen_size_fps_combo.setToolTip, "2× 按原视频帧率计算；背景复制帧，字幕按输出帧率渲染。")

        host._screen_size_preset_combo = self._fps_combo_factory(section)
        preset_controller = (self._preset_controller_factory or CanvasSizePresetController)(
            host._screen_size_preset_combo,
            host._screen_size_width_spin,
            host._screen_size_height_spin,
            source_modes=True,
        )
        host._screen_size_preset_controller = preset_controller

        for control in (host._screen_size_width_spin, host._screen_size_height_spin, host._screen_size_fps_spin,
                        host._screen_size_preset_combo, host._screen_size_fps_combo):
            compact_property_control(control)
        grid = QGridLayout()
        for column in range(3):
            grid.setColumnStretch(column, 1)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        grid.addWidget(property_field("分辨率", host._screen_size_preset_combo), 0, 0)
        grid.addWidget(property_field("宽度", host._screen_size_width_spin), 0, 1)
        grid.addWidget(property_field("高度", host._screen_size_height_spin), 0, 2)
        grid.addWidget(property_field("帧率", host._screen_size_fps_combo), 1, 0)
        grid.addWidget(property_field("自定义 / 当前值", host._screen_size_fps_spin), 1, 1, 1, 2)
        layout.addLayout(grid)

        host._screen_size_width_spin.valueChanged.connect(
            host._on_panel_screen_size_changed
        )
        host._screen_size_height_spin.valueChanged.connect(
            host._on_panel_screen_size_changed
        )
        host._screen_size_fps_combo.currentIndexChanged.connect(
            host._on_panel_screen_size_changed
        )
        host._screen_size_preset_combo.currentIndexChanged.connect(host._on_panel_screen_size_changed)
        host._screen_size_fps_spin.valueChanged.connect(host._on_panel_screen_size_changed)
        return section
