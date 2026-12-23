"""「背景/音频」页的音频可视化设置。

预设以动态缩略图挑选：缩略图用合成的示例音乐经 Skia Raster 画出，与成片同一
渲染器。编辑结果整份通过 ``audioVisualizerChanged`` 交给宿主保存到工程。
"""

from __future__ import annotations

from dataclasses import replace
import time
from typing import Any, Optional

from PyQt6.QtCore import QRectF, QSize, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox as FluentComboBox,
    FluentIcon as FIF,
    LineEdit as FluentLineEdit,
    PushButton as FluentPushButton,
)

from krok_helper.subtitle_render.domain.audio_visualizer import (
    INTENSITY_MAX,
    INTENSITY_MIN,
    METER_AUTO,
    VISUALIZER_COLOR_SCHEMES,
    VISUALIZER_METERS,
    VISUALIZER_PRESETS,
    AudioVisualizerConfig,
    variants_for,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import NoWheelSpinBox
from krok_helper.subtitle_render.frontend.properties.controls.layout import property_field, property_section
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from ..text import add_choice, bind, caption, t

PRESET_LABELS = {
    "led_equalizer": "光束频谱",
    "neon_ring": "霓虹环形频谱",
    "audio_tunnel": "音浪隧道",
    "particle_halo": "粒子光环",
    "dot_wave": "圆点波形",
    "hud_radar": "科幻 HUD 雷达",
    "twin_wave": "双线声波",
}

VARIANT_LABELS = {
    ("neon_ring", "default"): "环形尖峰",
    ("neon_ring", "circular_bands"): "环形柱",
    ("neon_ring", "linear_spikes"): "直线尖峰",
    ("neon_ring", "linear_bands"): "直线柱",
    ("neon_ring", "pulse"): "律动晶环",
    ("dot_wave", "default"): "射线",
    ("dot_wave", "dot_ring"): "圆点列",
    ("dot_wave", "swirl"): "旋转光弧",
    ("dot_wave", "pulse"): "律动点阵",
    ("led_equalizer", "default"): "分段立柱",
    ("led_equalizer", "fine_lines"): "细线频谱",
    ("led_equalizer", "mountain"): "山峰频谱",
    ("led_equalizer", "particle_stream"): "粒子光带",
    ("led_equalizer", "radial_lines"): "环形细线",
    ("led_equalizer", "radial_segments"): "环形分段",
    ("led_equalizer", "pulse"): "律动山脊",
    ("particle_halo", "default"): "向外喷射",
    ("particle_halo", "vortex"): "旋涡",
    ("particle_halo", "pulse"): "律动星尘",
    ("audio_tunnel", "default"): "圆环隧道",
    ("audio_tunnel", "hexagon"): "六边形隧道",
    ("audio_tunnel", "pulse"): "律动隧道",
    ("hud_radar", "default"): "仪表盘",
    ("hud_radar", "sweep"): "雷达扫描",
    ("hud_radar", "pulse"): "律动雷达",
    ("twin_wave", "default"): "镜像双线",
}

SCHEME_LABELS = {
    "default": "预设配色",
    "gold": "金色",
    "emerald": "翡翠",
    "ruby": "红宝石",
    "violet": "紫罗兰",
    "rose": "玫瑰",
}

METER_LABELS = {METER_AUTO: "自动"}
"""拍号本身（4/4、3/4……）各语言写法相同，直接显示业务键。"""

_THUMB_SIZE = QSize(160, 90)
_LOOP_START_MS = 400
_LOOP_SPAN_MS = 3160
_FRAME_INTERVAL_MS = 40


def variant_label(preset: str, variant: str) -> str:
    return VARIANT_LABELS.get((preset, variant), "默认形态")


class VisualizerPresetCard(QWidget):
    """One preset: a looping Skia thumbnail with its name; unavailable presets are greyed out."""

    chosen = Signal(str)

    def __init__(self, preset: str, available: bool, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_service import (
            SkiaThumbnailSlot,
        )

        self.preset = preset
        self.available = available
        self._selected = False
        self._started = time.monotonic()
        self._skia = SkiaThumbnailSlot(self)
        self._preview = None
        self._timer = QTimer(self)
        self._timer.setInterval(_FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self.update)
        self.setFixedSize(_THUMB_SIZE.width() + 8, _THUMB_SIZE.height() + 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor if available else Qt.CursorShape.ArrowCursor)
        bind(self.setAccessibleName, PRESET_LABELS[preset])
        if not available:
            bind(self.setToolTip, "这个预设还在制作中。")

    def show_preview(self, key, build_clip) -> None:
        self._preview = (key, build_clip)
        if self.available:
            self._skia.show(key, build_clip)
        self.update()

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._timer.start()
        # A request the busy thumbnail queue dropped is asked for again when the card is seen.
        if self._preview is not None and self.available and not self._skia.active:
            self._skia.show(*self._preview)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._timer.stop()
        super().hideEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.available and event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(self.preset)
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002 - Qt API
        p = palette()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            frame = QRectF(4, 4, _THUMB_SIZE.width(), _THUMB_SIZE.height())
            clip = QPainterPath()
            clip.addRoundedRect(frame, 6, 6)
            painter.save()
            painter.setClipPath(clip)
            painter.fillRect(frame, QColor("#0c0e18"))
            elapsed = (time.monotonic() - self._started) * 1000.0
            t_ms = _LOOP_START_MS + (elapsed % _LOOP_SPAN_MS)
            if not self._skia.paint(painter, frame, t_ms):
                painter.setPen(QColor("#7b8190"))
                painter.drawText(frame, Qt.AlignmentFlag.AlignCenter,
                                 t("加载中…") if self._skia.loading else "")
            if not self.available:
                painter.fillRect(frame, QColor(12, 14, 24, 170))
                painter.setPen(QColor("#c8ccd6"))
                painter.drawText(frame, Qt.AlignmentFlag.AlignCenter, t("即将推出"))
            painter.restore()
            pen = QPen(QColor(p.accent_primary if self._selected else p.card_border), 2 if self._selected else 1)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(frame, 6, 6)
            font = QFont(self.font())
            font.setBold(self._selected)
            painter.setFont(font)
            painter.setPen(QColor(p.text_primary if self.available else p.text_secondary))
            painter.drawText(QRectF(0, frame.bottom() + 4, self.width(), 20), Qt.AlignmentFlag.AlignCenter,
                             t(PRESET_LABELS[self.preset]))
        finally:
            painter.end()


class _PresetGallery(QWidget):
    """Preset cards in as many columns as the panel width allows.

    Cards have a fixed size, so they are placed by hand: a grid layout squeezes its rows into
    whatever height it is given and lets fixed-size cards overlap.
    """

    _H_SPACING = 8
    _V_SPACING = 6

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cards: list[QWidget] = []
        self._columns = 3
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def add_card(self, card: QWidget) -> None:
        card.setParent(self)
        self._cards.append(card)
        self._arrange(self._columns_for(self.width()) if self.width() > 0 else self._columns)

    def _columns_for(self, width: int) -> int:
        if not self._cards:
            return 1
        step = self._cards[0].width() + self._H_SPACING
        return max(1, min(3, (width + self._H_SPACING) // step))

    def _arrange(self, columns: int) -> None:
        self._columns = columns
        for index, card in enumerate(self._cards):
            row, column = divmod(index, columns)
            card.move(column * (card.width() + self._H_SPACING), row * (card.height() + self._V_SPACING))
            card.show()
        rows = (len(self._cards) + columns - 1) // columns
        card_height = self._cards[0].height() if self._cards else 0
        height = rows * card_height + max(rows - 1, 0) * self._V_SPACING
        if self.height() != height or self.minimumHeight() != height:
            self.setFixedHeight(height)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        if not self._cards:
            return QSize(0, 0)
        card = self._cards[0]
        return QSize(3 * card.width() + 2 * self._H_SPACING, self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(self._cards[0].width() if self._cards else 0, self.height())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        columns = self._columns_for(event.size().width())
        if columns != self._columns:
            self._arrange(columns)


class AudioVisualizerEditor:
    """Builds the section and keeps its controls in step with one ``AudioVisualizerConfig``."""

    def __init__(self, host: Any) -> None:
        from krok_helper.subtitle_render.engine.visualizer.scene import IMPLEMENTED_PRESETS

        self._host = host
        self._config = AudioVisualizerConfig()
        self._syncing = False
        section, layout = property_section("音频可视化", switch=True)
        self.section = section
        self._enabled = section.header_switch
        self._enabled.toggled.connect(lambda checked: self._update(enabled=bool(checked)))
        bind(self._enabled.setToolTip, "启用音频可视化")

        hint = caption(CaptionLabel(
            "跟随视频内嵌音轨或独立音频绘制，位于字幕之下；开启后不加载字幕也可以导出。"
        ))
        hint.setWordWrap(True)
        themed(hint, lambda: f"color: {palette().text_secondary};")
        layout.addWidget(hint)

        gallery = _PresetGallery(section)
        self._gallery = gallery
        self._cards: dict[str, VisualizerPresetCard] = {}
        for preset in VISUALIZER_PRESETS:
            card = VisualizerPresetCard(preset, preset in IMPLEMENTED_PRESETS, gallery)
            card.chosen.connect(self._choose_preset)
            gallery.add_card(card)
            self._cards[preset] = card
        layout.addWidget(gallery)

        self._variant_combo = FluentComboBox(section)
        self._variant_combo.currentIndexChanged.connect(
            lambda _index: self._update(variant=str(self._variant_combo.currentData() or "default"))
        )
        self._scheme_combo = FluentComboBox(section)
        for scheme in VISUALIZER_COLOR_SCHEMES:
            add_choice(self._scheme_combo, SCHEME_LABELS.get(scheme, scheme), userData=scheme)
        self._scheme_combo.currentIndexChanged.connect(
            lambda _index: self._update(color_scheme=str(self._scheme_combo.currentData() or "default"))
        )
        self._intensity_spin = NoWheelSpinBox(section)
        self._intensity_spin.setRange(round(INTENSITY_MIN * 100), round(INTENSITY_MAX * 100))
        self._intensity_spin.setSingleStep(5)
        self._intensity_spin.setSuffix(" %")
        self._intensity_spin.setKeyboardTracking(False)
        self._intensity_spin.valueChanged.connect(lambda value: self._update(intensity=value / 100.0))
        bind(self._intensity_spin.setToolTip, "频谱高度的倍率，100% 为预设原样。")

        self._meter_combo = FluentComboBox(section)
        for meter in VISUALIZER_METERS:
            add_choice(self._meter_combo, METER_LABELS.get(meter, meter), userData=meter)
        self._meter_combo.currentIndexChanged.connect(
            lambda _index: self._update(meter=str(self._meter_combo.currentData() or METER_AUTO))
        )
        bind(self._meter_combo.setToolTip,
             "决定哪一拍是小节的强拍，只对「律动」形态有效。自动只区分 4/4 和 3/4；2/4、6/8 或判断不对时请手动选择。")

        fields = QGridLayout()
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(8)
        fields.addWidget(property_field("形态", self._variant_combo), 0, 0)
        fields.addWidget(property_field("配色", self._scheme_combo), 0, 1)
        fields.addWidget(property_field("强度", self._intensity_spin), 0, 2)
        fields.addWidget(property_field("拍号", self._meter_combo), 1, 0)
        layout.addLayout(fields)

        self._background_check = caption(CheckBox("绘制预设背景", section))
        bind(self._background_check.setToolTip, "用预设的底图代替纯色背景；视频或图片背景始终显示在可视化之下，不会被遮住。")
        self._background_check.toggled.connect(lambda checked: self._update(show_background=bool(checked)))
        self._progress_check = caption(CheckBox("显示播放进度", section))
        self._progress_check.toggled.connect(lambda checked: self._update(show_progress=bool(checked)))
        toggles = QHBoxLayout()
        toggles.setContentsMargins(0, 0, 0, 0)
        toggles.setSpacing(16)
        toggles.addWidget(self._background_check)
        toggles.addWidget(self._progress_check)
        toggles.addStretch(1)
        layout.addLayout(toggles)

        cover_row = QHBoxLayout()
        cover_row.setContentsMargins(0, 0, 0, 0)
        cover_row.setSpacing(8)
        self._cover_edit = FluentLineEdit(section)
        self._cover_edit.setReadOnly(True)
        self._cover_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bind(self._cover_edit.setPlaceholderText, "未设置（圆心显示预设图案）")
        cover_row.addWidget(self._cover_edit, 1)
        browse = caption(FluentPushButton("浏览...", section))
        browse.setIcon(FIF.PHOTO)
        browse.setMinimumHeight(30)
        browse.clicked.connect(host.audioVisualizerCoverBrowseRequested.emit)
        cover_row.addWidget(browse)
        remove = caption(FluentPushButton("移除", section))
        remove.setMinimumHeight(30)
        remove.clicked.connect(lambda: self._update(cover_image=""))
        cover_row.addWidget(remove)
        cover_box = QWidget(section)
        cover_box.setLayout(cover_row)
        layout.addWidget(property_field("封面图片", cover_box))

        self._controls = (gallery, self._variant_combo, self._scheme_combo, self._intensity_spin,
                          self._meter_combo, self._background_check, self._progress_check, cover_box)
        self.set_config(self._config)

    # ------------------------------------------------------------------ state

    @property
    def config(self) -> AudioVisualizerConfig:
        return self._config

    def set_config(self, config: Optional[AudioVisualizerConfig]) -> None:
        """Show ``config`` without reporting it back to the host."""
        self._config = (config or AudioVisualizerConfig()).normalized()
        self._syncing = True
        try:
            config = self._config
            self._enabled.setChecked(config.enabled)
            self._fill_variants(config.preset, config.variant)
            self._scheme_combo.setCurrentIndex(max(self._scheme_combo.findData(config.color_scheme), 0))
            self._intensity_spin.setValue(round(config.intensity * 100))
            self._background_check.setChecked(config.show_background)
            self._progress_check.setChecked(config.show_progress)
            self._cover_edit.setText(config.cover_image)
            self._meter_combo.setCurrentIndex(max(self._meter_combo.findData(config.meter), 0))
            for preset, card in self._cards.items():
                card.set_selected(preset == config.preset)
            for control in self._controls:
                control.setEnabled(config.enabled)
            self._meter_combo.setEnabled(config.enabled and config.variant == "pulse")
        finally:
            self._syncing = False
        self._refresh_thumbnails()

    def _fill_variants(self, preset: str, variant: str) -> None:
        combo = self._variant_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            for key in variants_for(preset):
                add_choice(combo, variant_label(preset, key), userData=key)
            combo.setCurrentIndex(max(combo.findData(variant), 0))
        finally:
            combo.blockSignals(False)

    def _choose_preset(self, preset: str) -> None:
        if preset != self._config.preset:
            self._update(preset=preset, variant="default")

    def _update(self, **changes) -> None:
        if self._syncing:
            return
        updated = replace(self._config, **changes).normalized()
        if updated == self._config:
            return
        self.set_config(updated)
        self._host.audioVisualizerChanged.emit(updated)

    def _refresh_thumbnails(self) -> None:
        from krok_helper.subtitle_render.engine.visualizer.cache import ANALYSIS_VERSION
        from krok_helper.subtitle_render.engine.visualizer.preview_sample import SAMPLE_VERSION

        config = self._config
        for preset, card in self._cards.items():
            # The selected card previews the chosen shape; the others show their default one.
            shown = replace(config, preset=preset, variant=config.variant if preset == config.preset else "default")
            shown = shown.normalized()
            key = ("audio_visualizer", preset, shown.variant, shown.color_scheme, shown.show_background,
                   round(shown.intensity, 2), shown.analysis_params(), ANALYSIS_VERSION, SAMPLE_VERSION)
            card.show_preview(key, lambda shown=shown: _preview_clip(shown))


def _preview_clip(config: AudioVisualizerConfig):
    from krok_helper.subtitle_render.engine.visualizer.preview_sample import preview_features
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import visualizer_clip

    return visualizer_clip(config, preview_features(config))


__all__ = ["AudioVisualizerEditor", "METER_LABELS", "PRESET_LABELS", "SCHEME_LABELS", "VARIANT_LABELS", "VisualizerPresetCard"]
