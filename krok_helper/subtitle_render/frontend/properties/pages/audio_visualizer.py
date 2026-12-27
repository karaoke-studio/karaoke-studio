"""「背景/音频」页的音频可视化设置。

预设以动态缩略图挑选：缩略图用合成的示例音乐经 Skia Raster 画出，与成片同一
渲染器。编辑结果整份通过 ``audioVisualizerChanged`` 交给宿主保存到工程。
"""

from __future__ import annotations

from dataclasses import replace
import math
import time
from typing import Any, Optional

from PyQt6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QRegion
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox as FluentComboBox,
    FluentIcon as FIF,
    LineEdit as FluentLineEdit,
    PushButton as FluentPushButton,
)

from krok_helper.subtitle_render.domain.audio_visualizer import (
    COLOR_SCHEME_CUSTOM,
    COVER_CORNER,
    COVER_PLACEMENTS,
    INFO_OFFSET_MAX,
    INFO_OFFSET_MIN,
    INFO_SCALE_MAX,
    INFO_SCALE_MIN,
    HIDDEN_VISUALIZER_PRESETS,
    INTENSITY_MAX,
    INTENSITY_MIN,
    METER_AUTO,
    OFFSET_LIMIT,
    EDGE_BOTTOM,
    EDGE_LEFT,
    EDGE_RIGHT,
    EDGE_TOP,
    PLACEMENT_RESET,
    ROTATION_LIMIT,
    SCALE_MAX,
    SCALE_MIN,
    SONG_TEXT_LIMIT,
    VISUALIZER_COLOR_SCHEMES,
    VISUALIZER_METERS,
    VISUALIZER_PRESETS,
    VISUALIZER_PRESET_BEAT_COOKIE,
    AudioVisualizerConfig,
    edge_placement,
    follows_meter,
    has_decor,
    strip_placement,
    variants_for,
    with_shape,
)
from krok_helper.subtitle_render.frontend.properties.color_controls import (
    ColorButton,
    _select_color,
    display_color,
    editing_color,
    selected_color_value,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    SCRUB_HINT,
    ScrubSpinBox,
    WheelFocusedFontComboBox,
)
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
    "bar_ring": "水面光柱",
    "star_clock": "时空钟表",
    "beat_cookie": "节拍圆饼",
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
    ("audio_tunnel", "on_beat"): "踩拍圆环",
    ("audio_tunnel", "pulse"): "律动隧道",
    ("hud_radar", "default"): "仪表盘",
    ("hud_radar", "sweep"): "雷达扫描",
    ("hud_radar", "pulse"): "律动雷达",
    ("twin_wave", "default"): "镜像双线",
    ("bar_ring", "default"): "单圈光柱",
    ("bar_ring", "pulse"): "律动水环",
    ("star_clock", "default"): "霓虹机芯",
    ("star_clock", "brass"): "金属机芯",
    ("beat_cookie", "default"): "弹弹饼",
}

SCHEME_LABELS = {
    "default": "预设配色",
    "gold": "金色",
    "emerald": "翡翠",
    "ruby": "红宝石",
    "violet": "紫罗兰",
    "rose": "玫瑰",
    "custom": "自定义",
}

CUSTOM_COLOR_LABELS = (
    ("主色", "频谱本身的颜色。"),
    ("辅色", "高光、碎片和第二层图案的颜色。"),
    ("背景色", "预设背景的底色；只在绘制预设背景时看得到。"),
)

COVER_LABELS = {"corner": "左下角", "center": "图案中央"}

METER_LABELS = {METER_AUTO: "自动"}
"""拍号本身（4/4、3/4……）各语言写法相同，直接显示业务键。"""

_THUMB_SIZE = QSize(160, 90)
_LOOP_START_MS = 400
_LOOP_SPAN_MS = 3160
_FRAME_INTERVAL_MS = 40
_TYPING_PAUSE_MS = 400
_SCRUB_PAUSE_MS = 120  # about what the preview needs to show one change


def variant_label(preset: str, variant: str) -> str:
    return VARIANT_LABELS.get((preset, variant), "默认形态")


class VisualizerPresetCard(QWidget):
    """One preset: a looping Skia thumbnail with its name; unavailable presets are greyed out."""

    chosen = Signal(str)
    settled = Signal()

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
        self._skia.settled.connect(self.settled)
        self._preview = None
        self._timer = QTimer(self)
        self._timer.setInterval(_FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self.update)
        self.setFixedSize(_THUMB_SIZE.width() + 8, _THUMB_SIZE.height() + 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor if available else Qt.CursorShape.ArrowCursor)
        bind(self.setAccessibleName, PRESET_LABELS[preset])
        if not available:
            bind(self.setToolTip, "这个预设还在制作中。")

    @property
    def loading(self) -> bool:
        return self._skia.loading

    def show_preview(self, key, build_clip) -> None:
        if self._preview is not None and self._preview[0] == key and self._skia.active:
            return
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


class PeekingCookie(QWidget):
    """The hidden preset's way in: a cookie behind the edge of the gallery.

    It shows a sliver of itself and one eye, now and then a little more; under the mouse it comes
    right out. While its preset is in use it stays out and bounces.
    """

    chosen = Signal(str)

    SIZE = 88
    RESTING, CURIOUS, IN_USE, OUT = 0.32, 0.46, 0.86, 1.0
    _GLANCE_MS = 9000

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.preset = VISUALIZER_PRESET_BEAT_COOKIE
        self._selected = False
        self._hovered = False
        self._shown = self.RESTING  # how much of it is out
        self._home = (0, 0)
        self._look = QPointF(-1.0, 0.0)
        self._started = time.monotonic()
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # The disc and the way it takes in and out, so that coming out never slips from under the mouse.
        half = self.SIZE // 2
        self.setMask(QRegion(0, 0, self.SIZE, self.SIZE, QRegion.RegionType.Ellipse)
                     .united(QRegion(half, 0, half, self.SIZE)))
        bind(self.setAccessibleName, PRESET_LABELS[self.preset])
        bind(self.setToolTip, "你发现了一个彩蛋：节拍圆饼。点一下就能用。")
        self._slide = QVariantAnimation(self)
        self._slide.valueChanged.connect(self._set_shown)
        self._frames = QTimer(self)
        self._frames.setInterval(_FRAME_INTERVAL_MS)
        self._frames.timeout.connect(self.update)
        self._glance = QTimer(self)
        self._glance.setInterval(self._GLANCE_MS)
        self._glance.timeout.connect(self._peek)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(1100)
        self._settle.timeout.connect(self._go)

    @property
    def shown(self) -> float:
        return self._shown

    def set_home(self, right: int, middle: int) -> None:
        self._home = (right, middle)
        self._set_shown(self._shown)

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self._go()
            self.update()

    def _set_shown(self, value: float) -> None:
        self._shown = float(value)
        right, middle = self._home
        self.move(round(right - self._shown * self.SIZE), middle - self.SIZE // 2)
        self.update()

    def _go(self, to: Optional[float] = None) -> None:
        """Slide to where it belongs now, or to `to`."""
        if to is None:
            to = self.OUT if self._hovered else self.IN_USE if self._selected else self.RESTING
        self._slide.stop()
        if not self.isVisible():
            self._set_shown(to)
            return
        self._slide.setStartValue(self._shown)
        self._slide.setEndValue(float(to))
        self._slide.setDuration(380 if to > self._shown else 260)
        self._slide.setEasingCurve(
            QEasingCurve.Type.OutBack if to > self._shown else QEasingCurve.Type.InOutQuad)
        self._slide.start()
        if self._hovered or self._selected:
            self._frames.start()
        else:
            self._frames.stop()

    def _peek(self) -> None:
        if self.isEnabled() and not self._hovered and not self._selected:
            self._go(self.CURIOUS)
            self._settle.start()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._glance.start()
        if self._selected:
            self._frames.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        for timer in (self._glance, self._settle, self._frames, self._slide):
            timer.stop()
        self._hovered = False
        self._set_shown(self.IN_USE if self._selected else self.RESTING)
        super().hideEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._hovered = True
        self._go()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._hovered = False
        self._look = QPointF(-1.0, 0.0)
        self._go()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        away = event.position() - QPointF(self.SIZE / 2, self.SIZE / 2)
        self._look = away / max(math.hypot(away.x(), away.y()), self.SIZE / 4)
        self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(self.preset)
        event.accept()  # not for the card underneath

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002 - Qt API
        elapsed = time.monotonic() - self._started
        lively = self._hovered or self._selected
        beat = (elapsed * 2.0) % 1.0  # 120 a minute
        size = 0.93 - (0.06 * (1.0 - beat) ** 3 if lively else 0.0)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if not self.isEnabled():
                painter.setOpacity(0.45)
            painter.translate(self.SIZE / 2, self.SIZE / 2)
            painter.scale(size * self.SIZE / 100, size * self.SIZE / 100)  # drawn 100 across
            painter.rotate(-14.0 * (1.0 - min(self._shown, 1.0)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(palette().accent_primary) if self._selected else QColor(0, 0, 0, 70))
            painter.drawEllipse(QPointF(0, 0), 50, 50)
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(QPointF(0, 0), 47.5, 47.5)
            face = QPainterPath()
            face.addEllipse(QPointF(0, 0), 41, 41)
            painter.save()
            painter.setClipPath(face)
            pink = QLinearGradient(0, -41, 0, 41)
            pink.setColorAt(0, QColor("#ff66ab"))
            pink.setColorAt(1, QColor("#cc5289"))
            painter.fillPath(face, pink)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for index, (x, side, pace) in enumerate(((-26, 26, 5.0), (-4, 40, 3.2), (22, 30, 4.1), (8, 18, 6.3))):
                y = 60 - (elapsed * pace * (2.2 if lively else 1.0) + index * 37) % 130
                faint = max(0.0, min((y + 45) / 80, 1.0))  # outlines, gone by the time they reach the top
                painter.setPen(QPen(QColor(190, 30, 100, round(130 * faint)), 1.3))
                painter.drawPolygon(QPolygonF([QPointF(x, y - side * .87), QPointF(x + side / 2, y), QPointF(x - side / 2, y)]))
            painter.restore()
            # The eyes are where it is looking: out past the edge while it hides, at the mouse otherwise.
            aside = QPointF(self._look.x() * 9, self._look.y() * 7)
            if not lively:
                aside = QPointF(-14, 0)
            blink = 0.12 if elapsed % 4.3 < 0.13 else 1.0
            painter.setBrush(QColor("#ffffff"))
            for x in (-13, 13):
                painter.drawEllipse(QPointF(x, -5) + aside, 5.2, 8.2 * blink)
            painter.setBrush(QColor(255, 255, 255, 80))
            for x in (-24, 24):
                painter.drawEllipse(QPointF(x, 9) + aside * .8, 5, 2.8)
            smile = QPainterPath()
            smile.moveTo(QPointF(-7, 9) + aside * .8)
            smile.quadTo(QPointF(0, 19 if lively else 13) + aside * .8, QPointF(7, 9) + aside * .8)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#ffffff"), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPath(smile)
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
        self._pet: Optional[PeekingCookie] = None
        self._columns = 3
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def add_card(self, card: QWidget) -> None:
        card.setParent(self)
        self._cards.append(card)
        self._arrange(self._columns_for(self.width()) if self.width() > 0 else self._columns)

    def set_pet(self, pet: PeekingCookie) -> None:
        """Someone who lives behind the right edge of the panel, beside the second row of cards."""
        self._pet = pet
        pet.setParent(self.parentWidget())
        self._place_pet()
        pet.show()

    def _place_pet(self) -> None:
        if self._pet is not None:
            row = self._cards[0].height() + self._V_SPACING if self._cards else 0
            self._pet.set_home(self._pet.parentWidget().width(), self.y() + min(row * 3 // 2, self.height() // 2))
            self._pet.raise_()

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
        self._place_pet()

    def moveEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().moveEvent(event)
        self._place_pet()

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
        self._place_pet()


def _scrub_field(label: str, spin: ScrubSpinBox) -> QWidget:
    """A number under its caption; both can be dragged sideways."""
    field = property_field(label, spin)
    caption_label = field.findChild(QLabel)
    spin.add_handle(caption_label)
    bind(caption_label.setToolTip, SCRUB_HINT)
    return field


class AudioVisualizerEditor:
    """Builds the section and keeps its controls in step with one ``AudioVisualizerConfig``."""

    def __init__(self, host: Any) -> None:
        from krok_helper.subtitle_render.engine.visualizer.scene import IMPLEMENTED_PRESETS

        self._host = host
        self._config = AudioVisualizerConfig()
        self._allow_preset_background = True
        self._syncing = False
        self._waiting_thumbnails: list[tuple] = []
        self._number_spins: list[ScrubSpinBox] = []
        section, layout = property_section("音频可视化", switch=True)
        self.section = section
        self._scrub_unsent = False
        self._scrub_pause = QTimer(section)
        self._scrub_pause.setSingleShot(True)
        self._scrub_pause.setInterval(_SCRUB_PAUSE_MS)
        self._scrub_pause.timeout.connect(self._send_scrub)
        self._enabled = section.header_switch
        self._enabled.toggled.connect(lambda checked: self._update(enabled=bool(checked)))
        bind(self._enabled.setToolTip, "启用音频可视化")

        hint = caption(CaptionLabel(
            "跟随当前音频绘制（独立音频优先于视频内嵌音轨），位于字幕之下；开启后不加载字幕也可以导出。"
        ))
        hint.setWordWrap(True)
        themed(hint, lambda: f"color: {palette().text_secondary};")
        layout.addWidget(hint)

        gallery = _PresetGallery(section)
        self._gallery = gallery
        self._cards: dict[str, VisualizerPresetCard] = {}
        for preset in VISUALIZER_PRESETS:
            if preset in HIDDEN_VISUALIZER_PRESETS:
                continue
            card = VisualizerPresetCard(preset, preset in IMPLEMENTED_PRESETS, gallery)
            card.chosen.connect(self._choose_preset)
            card.settled.connect(self._draw_waiting_thumbnails)
            gallery.add_card(card)
            self._cards[preset] = card
        layout.addWidget(gallery)
        self._pet = PeekingCookie()
        self._pet.chosen.connect(self._choose_preset)
        gallery.set_pet(self._pet)

        self._variant_combo = FluentComboBox(section)
        self._variant_combo.currentIndexChanged.connect(
            lambda _index: self._choose_shape(
                self._config.preset, str(self._variant_combo.currentData() or "default")
            )
        )
        self._scheme_combo = FluentComboBox(section)
        for scheme in VISUALIZER_COLOR_SCHEMES:
            add_choice(self._scheme_combo, SCHEME_LABELS.get(scheme, scheme), userData=scheme)
        self._scheme_combo.currentIndexChanged.connect(
            lambda _index: self._update(color_scheme=str(self._scheme_combo.currentData() or "default"))
        )
        self._intensity_spin = self._percent_spin(
            "intensity", round(INTENSITY_MIN * 100), round(INTENSITY_MAX * 100), "频谱高度的倍率，100% 为预设原样。")
        self._intensity_spin.setSingleStep(5)

        self._meter_combo = FluentComboBox(section)
        for meter in VISUALIZER_METERS:
            add_choice(self._meter_combo, METER_LABELS.get(meter, meter), userData=meter)
        self._meter_combo.currentIndexChanged.connect(
            lambda _index: self._update(meter=str(self._meter_combo.currentData() or METER_AUTO))
        )
        bind(self._meter_combo.setToolTip,
             "决定哪一拍是小节的强拍，只对「律动」「踩拍」形态和钟表有效。自动只区分 4/4 和 3/4；2/4、6/8 或判断不对时请手动选择。")

        fields = QGridLayout()
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(8)
        fields.addWidget(property_field("形态", self._variant_combo), 0, 0)
        fields.addWidget(property_field("配色", self._scheme_combo), 0, 1)
        fields.addWidget(_scrub_field("强度", self._intensity_spin), 0, 2)
        fields.addWidget(property_field("拍号", self._meter_combo), 1, 0)
        layout.addLayout(fields)

        self._color_buttons = [self._custom_color_button(index) for index in range(len(CUSTOM_COLOR_LABELS))]
        self._custom_colors = QWidget(section)
        color_row = QGridLayout(self._custom_colors)
        color_row.setContentsMargins(0, 0, 0, 0)
        color_row.setSpacing(8)
        for index, (label, _tip) in enumerate(CUSTOM_COLOR_LABELS):
            color_row.addWidget(property_field(label, self._color_buttons[index]), 0, index)
        layout.addWidget(self._custom_colors)

        limit = round(OFFSET_LIMIT * 100)
        self._offset_x_spin = self._percent_spin("offset_x", -limit, limit, "向右为正，按画面宽度的百分比；预设背景不动。")
        self._offset_y_spin = self._percent_spin("offset_y", -limit, limit, "向下为正，按画面高度的百分比；预设背景不动。")
        self._scale_spin = self._percent_spin("scale", round(SCALE_MIN * 100), round(SCALE_MAX * 100),
                                              "整个频谱的大小；只想压低或拉高频谱时请调「强度」。")
        turn = round(ROTATION_LIMIT)
        self._rotation_spin = self._number_spin("rotation", -turn, turn, "°", 1.0,
                                                "顺时针为正；绕频谱自身的中心转，立柱绕底边转。封面始终保持正立。")
        self._mirror_check = self._turn_check("左右镜像", "mirror", "低音和高音左右对调。")
        self._flip_check = self._turn_check("上下翻转", "flip", "频谱上下颠倒，立柱朝下长。")
        place_fields = QGridLayout()
        place_fields.setContentsMargins(0, 0, 0, 0)
        place_fields.setSpacing(8)
        place_fields.addWidget(_scrub_field("水平位置", self._offset_x_spin), 0, 0)
        place_fields.addWidget(_scrub_field("垂直位置", self._offset_y_spin), 0, 1)
        place_fields.addWidget(_scrub_field("大小", self._scale_spin), 0, 2)
        place_fields.addWidget(_scrub_field("旋转", self._rotation_spin), 1, 0)
        turn_row = QHBoxLayout()
        turn_row.setContentsMargins(0, 0, 0, 0)
        turn_row.setSpacing(16)
        turn_row.addWidget(self._mirror_check)
        turn_row.addWidget(self._flip_check)
        turn_row.addStretch(1)
        place_fields.addLayout(turn_row, 1, 1, 1, 2, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(place_fields)

        self._edge_buttons = {
            edge: self._place_button(label, tip, lambda config, edge=edge: edge_placement(
                config.preset, config.variant, edge, self._aspect()))
            for edge, label, tip in (
                (EDGE_BOTTOM, "贴底部", "把频谱移到画面底部；圆形的会同时缩小一半。"),
                (EDGE_TOP, "贴顶部", "把频谱移到画面顶部，立柱朝下长；圆形的会同时缩小一半。"),
                (EDGE_LEFT, "贴左侧", "把频谱竖着放到画面左侧，长度与画面一样高；圆形的不转，只缩小一半。"),
                (EDGE_RIGHT, "贴右侧", "把频谱竖着放到画面右侧，长度与画面一样高；圆形的不转，只缩小一半。"),
            )
        }
        self._bottom_button = self._edge_buttons[EDGE_BOTTOM]
        self._strip_button = self._place_button(
            "底部细条", "压成贴着画面下沿的一条，可以放进宽银幕视频下方的黑边；只适用于立柱和横线类形态。",
            lambda config: strip_placement(config.preset, config.variant))
        self._reset_place_button = self._place_button(
            "恢复原位", "位置、大小、方向、强度和装饰都回到预设原样。", lambda _config: PLACEMENT_RESET)
        place_box = QWidget(section)
        place_rows = QGridLayout(place_box)
        place_rows.setContentsMargins(0, 0, 0, 0)
        place_rows.setSpacing(8)
        for column, button in enumerate(self._edge_buttons.values()):
            place_rows.addWidget(button, 0, column)
            place_rows.setColumnStretch(column, 1)
        place_rows.addWidget(self._strip_button, 1, 0, 1, 2)
        place_rows.addWidget(self._reset_place_button, 1, 2, 1, 2)
        layout.addWidget(place_box)

        self._background_check = caption(CheckBox("绘制预设背景", section))
        bind(self._background_check.setToolTip, "只有背景素材为纯色，且背景风格与动效都选「无」时，才会绘制预设背景。")
        self._background_check.toggled.connect(lambda checked: self._update(show_background=bool(checked)))
        self._progress_check = caption(CheckBox("显示播放进度", section))
        self._progress_check.toggled.connect(lambda checked: self._update(show_progress=bool(checked)))
        self._decor_check = caption(CheckBox("显示装饰", section))
        bind(self._decor_check.setToolTip, "频谱四周漂浮的方块、碎片和星点；关掉后只留频谱，横向的频谱也不再随节拍倾斜。")
        self._decor_check.toggled.connect(lambda checked: self._update(show_decor=bool(checked)))
        toggles = QHBoxLayout()
        toggles.setContentsMargins(0, 0, 0, 0)
        toggles.setSpacing(16)
        toggles.addWidget(self._background_check)
        toggles.addWidget(self._progress_check)
        toggles.addWidget(self._decor_check)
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

        self._info_check = caption(CheckBox("显示歌曲信息栏", section))
        bind(self._info_check.setToolTip,
             "画面下方的封面、歌手、歌名、已播放时间和进度线。时间和进度线随「显示播放进度」一起开关。")
        self._info_check.toggled.connect(lambda checked: self._update(show_song_info=bool(checked)))
        layout.addWidget(self._info_check)
        self._info_box = self._make_song_info_box()
        layout.addWidget(self._info_box)

        self._controls = (gallery, self._pet, self._variant_combo, self._scheme_combo, self._intensity_spin,
                          self._meter_combo, self._custom_colors, self._offset_x_spin, self._offset_y_spin,
                          self._scale_spin, self._rotation_spin, self._mirror_check, self._flip_check, place_box, self._background_check, self._progress_check,
                          self._decor_check, cover_box, self._info_check, self._info_box)
        self.set_config(self._config)

    # ------------------------------------------------------------------ building blocks

    def _percent_spin(self, field: str, low: int, high: int, tip: str) -> ScrubSpinBox:
        return self._number_spin(field, low, high, " %", 100.0, tip)

    def _number_spin(self, field: str, low: int, high: int, suffix: str, per_unit: float, tip: str) -> ScrubSpinBox:
        spin = ScrubSpinBox(self.section)
        spin.setRange(low, high)
        spin.setSuffix(suffix)
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(lambda value: self._update(**{field: value / per_unit}))
        spin.scrubFinished.connect(self._finish_scrub)
        bind(spin.set_tip, tip)
        self._number_spins.append(spin)
        return spin

    def _turn_check(self, label: str, field: str, tip: str) -> CheckBox:
        check = caption(CheckBox(label, self.section))
        bind(check.setToolTip, tip)
        check.toggled.connect(lambda checked: self._update(**{field: bool(checked)}))
        return check

    def _aspect(self) -> float:
        """Width over height of the picture being made."""
        size = getattr(self._host, "screen_size", None)
        width, height = size()[:2] if size is not None else (16, 9)
        return width / max(height, 1)

    def _make_song_info_box(self) -> QWidget:
        box = QWidget(self.section)
        self._typing = QTimer(box)
        self._typing.setSingleShot(True)
        self._typing.setInterval(_TYPING_PAUSE_MS)
        self._typing.timeout.connect(self._flush_typing)
        self._title_edit = self._song_text_edit(box)
        self._artist_edit = self._song_text_edit(box)
        self._info_font_combo = WheelFocusedFontComboBox(box)
        self._info_font_combo.enable_inheritance("跟随歌词字体")
        self._info_font_combo.currentFontChanged.connect(lambda font: self._update(
            info_font="" if self._info_font_combo.is_inherited() else font.family()))
        self._cover_place_combo = FluentComboBox(box)
        for placement in COVER_PLACEMENTS:
            add_choice(self._cover_place_combo, COVER_LABELS[placement], userData=placement)
        self._cover_place_combo.currentIndexChanged.connect(lambda _index: self._update(
            cover_placement=str(self._cover_place_combo.currentData() or COVER_CORNER)))
        bind(self._cover_place_combo.setToolTip, "左下角是信息栏里的方形封面；图案中央与不显示信息栏时相同。")
        self._info_offset_spin = self._percent_spin(
            "info_offset_y", round(INFO_OFFSET_MIN * 100), round(INFO_OFFSET_MAX * 100),
            "信息栏向上移为负，按画面高度的百分比；与歌词重叠时可以上移。")
        self._info_scale_spin = self._percent_spin(
            "info_scale", round(INFO_SCALE_MIN * 100), round(INFO_SCALE_MAX * 100), "封面、文字和进度线的大小。")
        self._info_bold_check = caption(CheckBox("粗体", box))
        self._info_bold_check.toggled.connect(lambda checked: self._update(info_bold=bool(checked)))

        rows = QGridLayout(box)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(8)
        rows.addWidget(property_field("歌名", self._title_edit), 0, 0)
        rows.addWidget(property_field("歌手", self._artist_edit), 0, 1)
        rows.addWidget(property_field("字体", self._info_font_combo), 1, 0)
        rows.addWidget(property_field("封面位置", self._cover_place_combo), 1, 1)
        rows.addWidget(_scrub_field("信息栏位置", self._info_offset_spin), 2, 0)
        rows.addWidget(_scrub_field("信息栏大小", self._info_scale_spin), 2, 1)
        rows.addWidget(self._info_bold_check, 3, 0)
        rows.setColumnStretch(0, 1)
        rows.setColumnStretch(1, 1)
        return box

    def _song_text_edit(self, parent: QWidget) -> FluentLineEdit:
        edit = FluentLineEdit(parent)
        edit.setMaxLength(SONG_TEXT_LIMIT)
        edit.textEdited.connect(lambda _text: self._typing.start())
        edit.editingFinished.connect(self.flush)
        return edit

    def discard_pending(self) -> None:
        self._typing.stop()
        self._scrub_pause.stop()
        self._scrub_unsent = False

    def flush(self) -> None:
        if self._typing.isActive():
            self._flush_typing()

    def _flush_typing(self) -> None:
        """Typed text is taken over after a short pause, or as soon as anything else happens."""
        self._typing.stop()
        self._update(song_title=self._title_edit.text(), song_artist=self._artist_edit.text())

    def _place_button(self, label: str, tip: str, placement) -> FluentPushButton:
        button = caption(FluentPushButton(label, self.section))
        button.setMinimumHeight(30)
        bind(button.setToolTip, tip)
        button.clicked.connect(lambda: self._update(**(placement(self._config) or {})))
        return button

    def _custom_color_button(self, index: int) -> ColorButton:
        button = ColorButton(self._config.custom_colors[index], self.section)
        bind(button.setToolTip, CUSTOM_COLOR_LABELS[index][1])
        button.colorEntered.connect(lambda color: self._set_custom_color(index, color))
        button.clicked.connect(lambda: self._open_color_dialog(index))
        button.screenPickRequested.connect(
            lambda: self._host._begin_screen_color_pick(
                button, lambda color: self._set_custom_color(index, selected_color_value(color))
            )
        )
        return button

    def _open_color_dialog(self, index: int) -> None:
        current = editing_color(self._config.custom_colors[index])
        color = _select_color(current, self._host, t("选择颜色"), rgb_only=True)
        if color.isValid():
            self._set_custom_color(index, selected_color_value(color))

    def _set_custom_color(self, index: int, value: str) -> None:
        color = display_color(value)
        if not color.isValid():
            return
        colors = list(self._config.custom_colors)
        colors[index] = color.name(QColor.NameFormat.HexRgb).upper()
        self._update(custom_colors=tuple(colors))
        # Transparency is not kept, so the button may have been showing another value.
        self._color_buttons[index].set_color(self._config.custom_colors[index])

    # ------------------------------------------------------------------ state

    @property
    def config(self) -> AudioVisualizerConfig:
        return self._config

    def allow_preset_background(self, allowed: bool) -> None:
        """Remember the user's preference while an image or a design takes precedence."""
        changed = self._allow_preset_background != allowed
        self._allow_preset_background = allowed
        with QSignalBlocker(self._background_check):
            self._background_check.setChecked(allowed and self._config.show_background)
        self._background_check.setEnabled(allowed and self._config.enabled)
        if changed and self._config.show_background:
            self._refresh_thumbnails()

    def set_config(self, config: Optional[AudioVisualizerConfig]) -> None:
        """Show ``config`` without reporting it back to the host."""
        self._typing.stop()
        self._config = (config or AudioVisualizerConfig()).normalized()
        self._syncing = True
        try:
            config = self._config
            self._enabled.setChecked(config.enabled)
            self._fill_variants(config.preset, config.variant)
            self._scheme_combo.setCurrentIndex(max(self._scheme_combo.findData(config.color_scheme), 0))
            self._intensity_spin.setValue(round(config.intensity * 100))
            self._offset_x_spin.setValue(round(config.offset_x * 100))
            self._offset_y_spin.setValue(round(config.offset_y * 100))
            self._scale_spin.setValue(round(config.scale * 100))
            self._rotation_spin.setValue(round(config.rotation))
            self._mirror_check.setChecked(config.mirror)
            self._flip_check.setChecked(config.flip)
            self._decor_check.setChecked(config.show_decor)
            for button, color in zip(self._color_buttons, config.custom_colors):
                button.set_color(color)
            self._custom_colors.setVisible(config.color_scheme == COLOR_SCHEME_CUSTOM)
            self._progress_check.setChecked(config.show_progress)
            self._cover_edit.setText(config.cover_image)
            self._info_check.setChecked(config.show_song_info)
            self._info_box.setVisible(config.show_song_info)
            for edit, text in ((self._title_edit, config.song_title), (self._artist_edit, config.song_artist)):
                if " ".join(edit.text().split()) != text:  # a space just typed at the end stays
                    edit.setText(text)
            if config.info_font:
                self._info_font_combo.setCurrentFont(QFont(config.info_font))
            else:
                self._info_font_combo.setInherited()
            self._cover_place_combo.setCurrentIndex(max(self._cover_place_combo.findData(config.cover_placement), 0))
            self._info_offset_spin.setValue(round(config.info_offset_y * 100))
            self._info_scale_spin.setValue(round(config.info_scale * 100))
            self._info_bold_check.setChecked(config.info_bold)
            self._meter_combo.setCurrentIndex(max(self._meter_combo.findData(config.meter), 0))
            for preset, card in self._cards.items():
                card.set_selected(preset == config.preset)
            self._pet.set_selected(config.preset == self._pet.preset)
            for control in self._controls:
                control.setEnabled(config.enabled)
            self.allow_preset_background(self._allow_preset_background)
            self._meter_combo.setEnabled(config.enabled and follows_meter(config.preset, config.variant))
            self._strip_button.setEnabled(strip_placement(config.preset, config.variant) is not None)
            self._decor_check.setEnabled(config.enabled and has_decor(config.preset, config.variant))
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
            self._choose_shape(preset, "default")

    def _choose_shape(self, preset: str, variant: str) -> None:
        if not self._syncing:
            if self._typing.isActive():
                self._flush_typing()
            self._report(with_shape(self._config, preset, variant, self._aspect()))

    def _update(self, **changes) -> None:
        if self._syncing:
            return
        if self._typing.isActive():
            changes = {"song_title": self._title_edit.text(), "song_artist": self._artist_edit.text(), **changes}
        from ....domain.audio_visualizer import with_edited_song
        self._report(with_edited_song(self._config, replace(self._config, **changes).normalized()))

    def _report(self, updated: AudioVisualizerConfig) -> None:
        if updated == self._config:
            return
        if any(spin.scrubbing for spin in self._number_spins):
            # Being dragged: the picture follows at a pace it can keep up with; the
            # other controls and the thumbnails wait for the button to be let go.
            self._config = updated
            self._scrub_unsent = True
            if not self._scrub_pause.isActive():
                self._send_scrub()
            return
        self.set_config(updated)
        self._host.audioVisualizerChanged.emit(updated)

    def _send_scrub(self) -> None:
        if self._scrub_unsent:
            self._scrub_unsent = False
            self._scrub_pause.start()
            self._host.audioVisualizerChanged.emit(self._config)

    def _finish_scrub(self) -> None:
        self._scrub_pause.stop()
        unsent, self._scrub_unsent = self._scrub_unsent, False
        self.set_config(self._config)
        if unsent:
            self._host.audioVisualizerChanged.emit(self._config)

    def _refresh_thumbnails(self) -> None:
        from krok_helper.subtitle_render.engine.visualizer.cache import ANALYSIS_VERSION
        from krok_helper.subtitle_render.engine.visualizer.preview_sample import SAMPLE_VERSION

        config = self._config if self._allow_preset_background else replace(self._config, show_background=False)
        waiting = []
        for preset, card in self._cards.items():
            # The selected card previews the chosen shape; the others show their default one.
            if preset == config.preset:
                shown = config
            else:  # in its usual place: how one shape was moved says nothing about another
                shown = replace(config, preset=preset, variant="default", **PLACEMENT_RESET)
            shown = shown.normalized()
            key = ("audio_visualizer", preset, shown.variant, shown.color_scheme, shown.show_background,
                   shown.custom_colors if shown.color_scheme == COLOR_SCHEME_CUSTOM else None, shown.show_decor,
                   shown.offset_x, shown.offset_y, shown.scale, shown.rotation, shown.mirror, shown.flip, round(shown.intensity, 2),
                   shown.analysis_params(), ANALYSIS_VERSION, SAMPLE_VERSION)
            waiting.append((card, key, lambda shown=shown: _preview_clip(shown)))
        # The thumbnail queue holds fewer clips than there are presets and drops the oldest, so the
        # chosen preset is asked for at once and the others one after another.
        waiting.sort(key=lambda item: item[0].preset != config.preset)
        chosen, *self._waiting_thumbnails = waiting
        chosen[0].show_preview(*chosen[1:])
        self._draw_waiting_thumbnails()

    def _draw_waiting_thumbnails(self) -> None:
        while self._waiting_thumbnails and not any(card.loading for card in self._cards.values()):
            card, key, build = self._waiting_thumbnails.pop(0)
            card.show_preview(key, build)


def _preview_clip(config: AudioVisualizerConfig):
    from krok_helper.subtitle_render.engine.visualizer.preview_sample import preview_features
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import visualizer_clip

    return visualizer_clip(config, preview_features(config))


__all__ = ["AudioVisualizerEditor", "CUSTOM_COLOR_LABELS", "METER_LABELS", "PRESET_LABELS", "PeekingCookie", "SCHEME_LABELS", "VARIANT_LABELS", "VisualizerPresetCard"]
