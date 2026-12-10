"""Expanded editor for radial gradients: a large pad over a real sample outline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PyQt6.QtCore import QSignalBlocker, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QFont, QPainterPath, QTransform
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    LineEdit,
    PushButton,
    TransparentToolButton,
)

from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.domain.timing import GuideSymbol
from krok_helper.subtitle_render.frontend.properties.color_controls import (
    ColorButton,
    _normalize_hex,
    _select_color,
    editing_color,
    selected_color_value,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    WheelFocusedDoubleSpinBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import property_field
from krok_helper.subtitle_render.frontend.properties.roles.fills import (
    GradientStopsEditor,
    RadialGradientPad,
    _gradient_stops,
    _normalize_gradient_stops,
    make_gradient_space_combo,
    make_gradient_space_field,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.sources.guide_symbols import guide_symbol_path

from .text import PropertyDialog, bind, caption, icon_tip, t

#: Sample outlines are built at this pixel size; only their proportions matter.
_SAMPLE_PX = 200.0


@dataclass(frozen=True)
class RadialPreviewSample:
    """What the edited role actually draws, so the box matches the renderer's."""

    glyph_text: str = "字"
    line_text: str = "字"
    guide_symbol: Optional[GuideSymbol] = None
    font_family: str = ""
    outline_pad_em: float = 0.0
    """Renderer's vertical box pad, ``ceil((stroke + stroke2) / 2)``, over font size."""


def sample_outline(
    sample: RadialPreviewSample, space: str, custom_text: str = ""
) -> QPainterPath:
    """Outline whose ink box the gradient spans: one cell, or the role's line."""
    text = custom_text.strip()
    if space == "glyph" and text:
        text = text[0]
    if not text:
        if sample.guide_symbol is not None and (space == "glyph" or not sample.line_text):
            symbol = sample.guide_symbol
            scale = _SAMPLE_PX / max(int(symbol.units_per_em), 1)
            return QTransform.fromScale(scale, scale).map(guide_symbol_path(symbol))
        text = sample.glyph_text if space == "glyph" else sample.line_text
    path = QPainterPath()
    if text:
        font = QFont(sample.font_family) if sample.font_family else QFont()
        font.setPixelSize(int(_SAMPLE_PX))
        path.addText(0.0, 0.0, font, text)
    return path


class RadialGradientDialog(PropertyDialog):
    """Live, larger view of the property panel's radial controls.

    Every edit is emitted as ``fillEdited`` changes for the panel's current color
    slot; the panel pushes the slot's fill back with :meth:`set_fill`.
    """

    fillEdited = Signal(dict)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        screen_pick: Optional[Callable[[ColorButton, Callable], None]] = None,
    ) -> None:
        super().__init__(parent.window() if parent is not None else None)
        self.setObjectName("RadialGradientDialog")
        themed(self, lambda: f"QDialog#RadialGradientDialog {{ background: {palette().panel_bg}; }}")
        bind(self.setWindowTitle, "径向渐变")
        available = self.screen().availableGeometry() if self.screen() else None
        self.resize(
            min(640, available.width() - 40) if available else 640,
            min(720, available.height() - 60) if available else 720,
        )
        self._screen_pick = screen_pick
        self._fill: Optional[PaintFill] = None
        self._sample = RadialPreviewSample()
        self._syncing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 14)
        root.setSpacing(10)

        self.target_label = caption(CaptionLabel("", self))
        self.target_label.setWordWrap(True)
        root.addWidget(self.target_label)

        sample_row = QHBoxLayout()
        sample_row.setSpacing(8)
        self.sample_edit = LineEdit(self)
        self.sample_edit.setClearButtonEnabled(True)
        bind(self.sample_edit.setPlaceholderText, "留空时使用该角色歌词或导唱符")
        bind(self.sample_edit.setAccessibleName, "预览文字")
        self.sample_edit.textChanged.connect(lambda _text: self._refresh_sample())
        sample_row.addWidget(property_field("预览文字", self.sample_edit), 1)
        self.space_combo = make_gradient_space_combo(self)
        self.space_combo.setFixedWidth(110)
        self.space_combo.currentIndexChanged.connect(self._on_space_changed)
        sample_row.addWidget(make_gradient_space_field(self.space_combo), 0)
        root.addLayout(sample_row)

        self.pad = RadialGradientPad(self, expanded=True)
        self.pad.geometryChanged.connect(self._on_pad_geometry)
        root.addWidget(self.pad, 1)

        self.hint_label = caption(CaptionLabel(
            "虚线框即渐变的 0%–100% 范围，按预览字形的实际墨迹（含描边余量）计算；"
            "按住 Shift 拖动半径保持等比。",
            self,
        ))
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

        geometry = QGridLayout()
        geometry.setHorizontalSpacing(10)
        geometry.setVerticalSpacing(6)
        self.center_x_spin = self._percent_spin(-50.0, 150.0)
        self.center_y_spin = self._percent_spin(-50.0, 150.0)
        self.radius_x_spin = self._percent_spin(1.0, 200.0)
        self.radius_y_spin = self._percent_spin(1.0, 200.0)
        for column, (label, spin) in enumerate((
            ("中心 X", self.center_x_spin),
            ("中心 Y", self.center_y_spin),
            ("横向半径", self.radius_x_spin),
            ("纵向半径", self.radius_y_spin),
        )):
            bind(spin.setAccessibleName, label)
            spin.valueChanged.connect(lambda _value, name=label: self._on_spin(name))
            geometry.addWidget(property_field(label, spin), 0, column)
        root.addLayout(geometry)

        options = QHBoxLayout()
        options.setSpacing(8)
        self.lock_check = caption(CheckBox("等比", self))
        bind(self.lock_check.setToolTip, "勾选时拖动手柄保持横纵半径比例一致；取消可自由拉伸椭圆")
        self.lock_check.toggled.connect(self._on_lock_toggled)
        options.addWidget(self.lock_check)
        options.addStretch(1)
        self.reset_button = caption(PushButton("重置", self))
        bind(self.reset_button.setToolTip, "恢复中心居中 (50%, 50%) 与默认半径")
        self.reset_button.clicked.connect(self.pad.reset_geometry)
        options.addWidget(self.reset_button)
        root.addLayout(options)

        self.stops_editor = GradientStopsEditor(self)
        self.stops_editor.stopsChanged.connect(self._on_stops)
        self.stops_editor.selectedChanged.connect(lambda _index: self._sync_stop_controls())
        root.addWidget(property_field("色阶", self.stops_editor))

        stop_row = QHBoxLayout()
        stop_row.setSpacing(8)
        self.stop_color_button = ColorButton("#FFFFFF", self)
        self.stop_color_button.clicked.connect(self._choose_stop_color)
        self.stop_color_button.colorEntered.connect(self.stops_editor.set_selected_color)
        self.stop_color_button.screenPickRequested.connect(self._pick_stop_color_on_screen)
        stop_row.addWidget(property_field("关键点颜色", self.stop_color_button), 1)
        self.stop_position_spin = WheelFocusedDoubleSpinBox(self)
        self.stop_position_spin.setRange(0.0, 100.0)
        self.stop_position_spin.setDecimals(3)
        self.stop_position_spin.setSuffix(" %")
        self.stop_position_spin.valueChanged.connect(self._on_stop_position)
        position = QWidget(self)
        position_layout = QHBoxLayout(position)
        position_layout.setContentsMargins(0, 0, 0, 0)
        position_layout.setSpacing(6)
        position_layout.addWidget(self.stop_position_spin, 1)
        self.stop_delete_button = TransparentToolButton(FIF.DELETE, position)
        icon_tip(self.stop_delete_button, "删除关键点")
        self.stop_delete_button.setFixedSize(30, 30)
        self.stop_delete_button.clicked.connect(self.stops_editor.delete_selected_stop)
        position_layout.addWidget(self.stop_delete_button, 0, Qt.AlignmentFlag.AlignBottom)
        stop_row.addWidget(property_field("关键点位置", position), 1)
        root.addLayout(stop_row)

        self.status_label = caption(CaptionLabel("", self))
        self.status_label.setWordWrap(True)
        themed(self.status_label, lambda: f"color: {palette().text_secondary};")
        self.status_label.hide()
        root.addWidget(self.status_label)

        self._editors = (
            self.pad, self.space_combo, self.center_x_spin, self.center_y_spin,
            self.radius_x_spin, self.radius_y_spin, self.lock_check, self.reset_button,
            self.stops_editor, self.stop_color_button, self.stop_position_spin,
            self.stop_delete_button,
        )

    def _percent_spin(self, minimum: float, maximum: float) -> WheelFocusedDoubleSpinBox:
        spin = WheelFocusedDoubleSpinBox(self)
        spin.setRange(minimum, maximum)
        spin.setDecimals(1)
        spin.setSingleStep(0.5)
        spin.setSuffix(" %")
        spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return spin

    # -- host → dialog -------------------------------------------------

    def set_target_label(self, text: str) -> None:
        bind(self.target_label.setText, "正在编辑：{target}", target=text)

    def set_sample(self, sample: RadialPreviewSample) -> None:
        if sample != self._sample:
            self._sample = sample
            self._refresh_sample()

    def set_fill(self, fill: PaintFill) -> None:
        """Show the panel's current fill; anything but a radial gradient is read-only."""
        radial = fill.mode == "gradient_radial"
        for editor in self._editors:
            editor.setEnabled(radial)
        if radial:
            self.status_label.hide()
        else:
            bind(self.status_label.setText, "当前颜色不是径向渐变。在属性面板切换到径向渐变后即可在这里调整。")
            self.status_label.show()
        previous = self._fill
        self._fill = fill
        if not radial:
            return
        self._syncing = True
        try:
            stops = _gradient_stops(fill)
            self.pad.set_stops(stops)
            self.pad.set_geometry_values(
                fill.radial_center_x_pct, fill.radial_center_y_pct,
                fill.radial_radius_x_pct, fill.radial_radius_y_pct,
            )
            self._show_geometry(*self.pad.geometry_values())
            if previous is None or previous.mode != "gradient_radial":
                uniform = abs(fill.radial_radius_x_pct - fill.radial_radius_y_pct) < 0.5
                with QSignalBlocker(self.lock_check):
                    self.lock_check.setChecked(uniform)
                self.pad.set_lock_aspect(uniform)
            space_index = max(0, self.space_combo.findData(fill.gradient_space))
            space_changed = self.space_combo.currentIndex() != space_index
            with QSignalBlocker(self.space_combo):
                self.space_combo.setCurrentIndex(space_index)
            if previous is None or _gradient_stops(previous) != stops or self.stops_editor.stops != stops:
                self.stops_editor.set_stops(stops)
            self._sync_stop_controls()
        finally:
            self._syncing = False
        if space_changed:
            self._refresh_sample()

    # -- dialog → host -------------------------------------------------

    def _emit(self, **changes) -> None:
        if not self._syncing and self._fill is not None and self._fill.mode == "gradient_radial":
            self.fillEdited.emit(changes)

    def _on_pad_geometry(self, cx: float, cy: float, rx: float, ry: float) -> None:
        self._show_geometry(cx, cy, rx, ry)
        self._emit(
            radial_center_x_pct=cx, radial_center_y_pct=cy,
            radial_radius_x_pct=rx, radial_radius_y_pct=ry,
        )

    def _on_spin(self, name: str) -> None:
        if self._syncing:
            return
        cx, cy = self.center_x_spin.value(), self.center_y_spin.value()
        rx, ry = self.radius_x_spin.value(), self.radius_y_spin.value()
        if self.lock_check.isChecked():
            if name == "横向半径":
                ry = rx
            elif name == "纵向半径":
                rx = ry
        self.pad.set_geometry_values(cx, cy, rx, ry)
        self._on_pad_geometry(*self.pad.geometry_values())

    def _show_geometry(self, cx: float, cy: float, rx: float, ry: float) -> None:
        was_syncing = self._syncing
        self._syncing = True
        try:
            for spin, value in (
                (self.center_x_spin, cx), (self.center_y_spin, cy),
                (self.radius_x_spin, rx), (self.radius_y_spin, ry),
            ):
                if abs(spin.value() - value) > 1e-6:
                    spin.setValue(value)
        finally:
            self._syncing = was_syncing

    def _on_lock_toggled(self, locked: bool) -> None:
        self.pad.set_lock_aspect(locked)

    def _on_space_changed(self, _index: int) -> None:
        self._refresh_sample()
        self._emit(gradient_space=str(self.space_combo.currentData() or "glyph"))

    def _on_stops(self, stops: list) -> None:
        normalized = _normalize_gradient_stops(stops)
        self.pad.set_stops(normalized)
        self._sync_stop_controls()
        self._emit(
            gradient_stops=normalized,
            start_color=normalized[0][1],
            end_color=normalized[-1][1],
        )

    def _sync_stop_controls(self) -> None:
        position, color = self.stops_editor.selected_stop
        self.stop_color_button.set_color(color)
        with QSignalBlocker(self.stop_position_spin):
            self.stop_position_spin.setValue(position)
        self.stop_delete_button.setEnabled(
            self.stops_editor.isEnabled() and len(self.stops_editor.stops) > 2
        )

    def _on_stop_position(self, value: float) -> None:
        if not self._syncing:
            self.stops_editor.set_selected_position(value)

    def _choose_stop_color(self) -> None:
        current = editing_color(self.stops_editor.selected_stop[1])
        color = _select_color(current, self, t("选择颜色"))
        if color.isValid():
            self.stops_editor.set_selected_color(_normalize_hex(selected_color_value(color)))

    def _pick_stop_color_on_screen(self) -> None:
        if self._screen_pick is None:
            return
        self._screen_pick(
            self.stop_color_button,
            lambda color: self.stops_editor.set_selected_color(
                _normalize_hex(selected_color_value(color))
            ),
        )

    def _refresh_sample(self) -> None:
        space = str(self.space_combo.currentData() or "glyph")
        path = sample_outline(self._sample, space, self.sample_edit.text())
        self.pad.set_sample(path, self._sample.outline_pad_em * _SAMPLE_PX)

