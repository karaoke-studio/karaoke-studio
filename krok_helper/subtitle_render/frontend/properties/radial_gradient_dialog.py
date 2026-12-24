"""Expanded editor for radial gradients: a large pad over a real sample outline."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtGui import QFont, QKeySequence, QPainterPath, QShortcut, QTransform
from PyQt6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    LineEdit,
    PushButton,
    TransparentToolButton,
)

from krok_helper.subtitle_render.domain.paint import ColorLayerKey, KaraokeColorState, PaintFill
from krok_helper.subtitle_render.domain.timing import GuideSymbol
from krok_helper.subtitle_render.frontend.properties.color_controls import (
    ColorButton,
    _normalize_hex,
    _select_color,
    editing_color,
    selected_color_value,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    WheelFocusedComboBox,
    WheelFocusedDoubleSpinBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import property_field
from krok_helper.subtitle_render.frontend.properties.roles.fills import (
    _gradient_stops,
    _normalize_gradient_stops,
    make_gradient_space_combo,
    make_gradient_space_field,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.sources.guide_symbols import (
    GuideSymbolImportError,
    guide_symbol_path,
    import_svg_guide_symbol,
)

from .controls.widgets import PillSelector
from .radial_canvas import RadialCanvas, RadialStopsEditor
from .text import PropertyDialog, add_choice, bind, caption, icon_tip, t

#: Sample outlines are built at this pixel size; only their proportions matter.
_SAMPLE_PX = 200.0
#: Throttle continuous numeric edits. Pointer gestures preview locally until release.
_EDIT_INTERVAL_MS = 100


@dataclass(frozen=True)
class RadialPreviewSample:
    """What the edited role actually draws, so the box matches the renderer's."""

    glyph_text: str = "字"
    line_text: str = "字"
    guide_symbol: Optional[GuideSymbol] = None
    guide_symbols: tuple[GuideSymbol, ...] = ()
    """Every vector guide symbol in the track, for picking a preview by hand."""
    font_family: str = ""
    outline_pad_em: float = 0.0
    """Renderer's vertical box pad, ``ceil((stroke + stroke2) / 2)``, over font size."""
    stroke_em: float = 0.0
    stroke2_em: float = 0.0


def _symbol_outline(symbol: GuideSymbol) -> QPainterPath:
    scale = _SAMPLE_PX / max(int(symbol.units_per_em), 1)
    return QTransform.fromScale(scale, scale).map(guide_symbol_path(symbol))


def _symbol_key(symbol: GuideSymbol) -> tuple:
    commands = symbol.path_commands
    return (symbol.name, symbol.units_per_em, len(commands), commands[:2])


def sample_outline(
    sample: RadialPreviewSample,
    space: str,
    custom_text: str = "",
    symbol: Optional[GuideSymbol] = None,
) -> QPainterPath:
    """Outline whose ink box the gradient spans: one cell, or the role's line.

    ``symbol`` previews that guide symbol; ``custom_text`` previews typed text;
    with neither the role's own guide symbol or lyrics are used.
    """
    if symbol is not None:
        return _symbol_outline(symbol)
    text = custom_text.strip()
    if space == "glyph" and text:
        text = text[0]
    if not text:
        if sample.guide_symbol is not None and (space == "glyph" or not sample.line_text):
            return _symbol_outline(sample.guide_symbol)
        text = sample.glyph_text if space == "glyph" else sample.line_text
    path = QPainterPath()
    if text:
        font = QFont(sample.font_family) if sample.font_family else QFont()
        font.setPixelSize(int(_SAMPLE_PX))
        path.addText(0.0, 0.0, font, text)
    return path


class _RotationHandle(TransparentToolButton):
    """Scrub clockwise by dragging right. A click focuses the exact value."""

    dragStarted = Signal()
    dragFinished = Signal()

    def __init__(self, spin: WheelFocusedDoubleSpinBox, parent: QWidget) -> None:
        super().__init__(parent)
        self.setIcon(FIF.ROTATE)
        self._spin = spin
        self._origin = None
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setFixedSize(30, 30)
        icon_tip(self, "左右拖动图标旋转，双击归零")
        self.clicked.connect(lambda: spin.setFocus())

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.globalPosition().x(), self._spin.value()
            self.dragStarted.emit()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._origin is not None:
            x, angle = self._origin
            self._spin.setValue((angle + event.globalPosition().x() - x) % 360)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._origin = None
        super().mouseReleaseEvent(event)
        self.dragFinished.emit()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._spin.setValue(0)
            self.dragFinished.emit()


class RadialGradientDialog(PropertyDialog):
    """Live, larger view of the property panel's radial controls.

    Every edit is emitted as ``fillEdited`` changes for the panel's current color
    slot; the panel pushes the slot's fill back with :meth:`set_target`.
    """

    fillEdited = Signal(dict)
    editBoundary = Signal()
    undoRequested = Signal()
    redoRequested = Signal()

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
            min(760, available.width() - 40) if available else 760,
            min(850, available.height() - 60) if available else 850,
        )
        self._screen_pick = screen_pick
        self._fill: Optional[PaintFill] = None
        self._sample = RadialPreviewSample()
        self._syncing = False
        self._pending: dict = {}
        self._gesture = None
        self._target_key = None
        self._edit_timer = QTimer(self)
        self._edit_timer.setSingleShot(True)
        self._edit_timer.setInterval(_EDIT_INTERVAL_MS)
        self._edit_timer.timeout.connect(self._on_edit_timer)
        self._symbols: list[GuideSymbol] = []
        self._loaded_symbols: list[GuideSymbol] = []
        self._source_index = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 14)
        root.setSpacing(6)

        self.target_label = caption(CaptionLabel("", self))
        self.target_label.setWordWrap(True)
        root.addWidget(self.target_label)

        sample_row = QHBoxLayout()
        sample_row.setSpacing(8)
        self.source_combo = WheelFocusedComboBox(self)
        bind(self.source_combo.setAccessibleName, "预览对象")
        bind(
            self.source_combo.setToolTip,
            "选择画布上预览的字形：该角色的歌词或导唱符、自定义文字、工程里的任一矢量导唱符，"
            "或从 SVG 文件载入。位图导唱符按原图绘制，不受渐变影响，因此不在列表中。",
        )
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        sample_row.addWidget(property_field("预览对象", self.source_combo), 1)
        self.sample_edit = LineEdit(self)
        self.sample_edit.setClearButtonEnabled(True)
        bind(self.sample_edit.setPlaceholderText, "输入要预览的文字")
        bind(self.sample_edit.setAccessibleName, "预览文字")
        self.sample_edit.textChanged.connect(lambda _text: self._refresh_sample())
        self.sample_field = property_field("预览文字", self.sample_edit)
        self.sample_field.hide()
        sample_row.addWidget(self.sample_field, 1)
        self.space_combo = make_gradient_space_combo(self)
        self.space_combo.setFixedWidth(110)
        self.space_combo.currentIndexChanged.connect(self._on_space_changed)
        sample_row.addWidget(make_gradient_space_field(self.space_combo), 0)
        root.addLayout(sample_row)

        tools = QHBoxLayout()
        self.mode_pill = PillSelector((("shape", "形状"), ("color", "颜色")), self)
        tools.addWidget(self.mode_pill)
        self.shortcuts = CaptionLabel(self)
        self.shortcuts.setWordWrap(True)
        bind(self.shortcuts.setText, "C 切换形状和颜色　Alt 临时切换　空格隐藏辅助线")
        tools.addWidget(self.shortcuts, 1)
        tools.addWidget(caption(CaptionLabel("等色线", self)))
        self.guides_combo = WheelFocusedComboBox(self)
        bind(self.guides_combo.setAccessibleName, "等色线")
        for label, key in (("自动", "auto"), ("全部", "all"), ("隐藏", "off")):
            add_choice(self.guides_combo, label, key)
        tools.addWidget(self.guides_combo)
        root.addLayout(tools)

        self.stops_editor = RadialStopsEditor(self)
        self.stops_editor.use_horizontal_strip()
        self.pad = RadialCanvas(self.stops_editor, self)
        self.pad.setMinimumHeight(150)
        self.pad.setFocus()
        self.mode_pill.changed.connect(self._select_mode)
        self.guides_combo.currentIndexChanged.connect(
            lambda: self.pad.set_guides(self.guides_combo.currentData())
        )
        self.pad.modeChanged.connect(self._show_mode)
        self.pad.editStarted.connect(self._begin_gesture)
        self.pad.editCancelled.connect(self._cancel_gesture)
        self.pad.chooseColor.connect(self._choose_stop_color)
        self.pad.geometryChanged.connect(self._on_pad_geometry)
        self.pad.rotationChanged.connect(self._on_rotation)
        self.pad.editFinished.connect(self._finish_gesture)
        self.pad.viewChanged.connect(self._show_zoom)
        root.addWidget(self.pad, 1)

        # Reserve the taller hint's height so a temporary Alt switch cannot
        # move the canvas under the pointer, including in translated layouts.
        self.hints = QStackedWidget(self)
        for message in (
            "拖动椭圆虚线旋转，双击虚线归零。按住 Shift 旋转时每 15° 吸附，拖动半径时保持等比。捏合或 ⌘ + 滚轮缩放视图，双指滑动或按住右键拖动来平移。"
            if sys.platform == "darwin" else
            "拖动椭圆虚线旋转，双击虚线归零。按住 Shift 旋转时每 15° 吸附，拖动半径时保持等比。Ctrl+滚轮缩放视图，右键或中键拖动平移。",
            "单击添加色阶，双击改色。拖动菱形或等色线调整位置，拖动末端圆环只改变控制线方向。",
        ):
            hint = caption(CaptionLabel(message, self))
            hint.setWordWrap(True)
            self.hints.addWidget(hint)
        root.addWidget(self.hints)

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
        self.rotation_spin = WheelFocusedDoubleSpinBox(self)
        self.rotation_spin.setDecimals(1)
        self.rotation_spin.setRange(0, 359.9)
        self.rotation_spin.setWrapping(True)
        self.rotation_spin.setSingleStep(0.1)
        self.rotation_spin.setSuffix("°")
        self.rotation_spin.setFixedWidth(92)
        bind(self.rotation_spin.setAccessibleName, "径向渐变旋转角度")
        self.rotation_spin.valueChanged.connect(self._on_rotation_spin)
        self.rotation_spin.editingFinished.connect(self.flush_edits)
        self.rotation_handle = _RotationHandle(self.rotation_spin, self)
        self.rotation_handle.dragStarted.connect(self._begin_gesture)
        self.rotation_handle.dragStarted.connect(self.pad.freeze_view)
        self.rotation_handle.dragFinished.connect(self.pad.release_view)
        self.rotation_handle.dragFinished.connect(self._finish_gesture)
        options.addWidget(self.rotation_handle)
        options.addWidget(self.rotation_spin)
        options.addStretch(1)
        self.zoom_label = CaptionLabel("100%", self)
        bind(self.zoom_label.setToolTip, "视图缩放比例（只影响显示，不改变渐变）")
        options.addWidget(self.zoom_label)
        self.fit_view_button = caption(PushButton("适配视图", self))
        bind(self.fit_view_button.setToolTip, "恢复自动适配的视图（Ctrl+0）")
        self.fit_view_button.clicked.connect(self.pad.reset_view)
        options.addWidget(self.fit_view_button)
        self.reset_button = caption(PushButton("重置", self))
        bind(self.reset_button.setToolTip, "恢复默认中心和半径，旋转角度归零")
        self.reset_button.clicked.connect(self._reset_geometry)
        options.addWidget(self.reset_button)
        root.addLayout(options)

        self.stops_editor.started.connect(self._begin_strip_edit)
        self.stops_editor.finished.connect(self._finish_gesture)
        self.stops_editor.cancelled.connect(self._cancel_gesture)
        self.stops_editor.colorRequested.connect(self._choose_stop_color)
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

        # Main-window shortcuts stop at its own window; forward history keys from here.
        for sequence, signal in (
            (QKeySequence.StandardKey.Undo, self.undoRequested),
            (QKeySequence.StandardKey.Redo, self.redoRequested),
            (QKeySequence("Ctrl+Shift+Z"), self.redoRequested),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda signal=signal: self._request_history(signal))
        fit = QShortcut(QKeySequence("Ctrl+0"), self)
        fit.setContext(Qt.ShortcutContext.WindowShortcut)
        fit.activated.connect(self.pad.reset_view)
        self.finished.connect(lambda _result: self.pad.finish_click())
        self.finished.connect(lambda _result: self.flush_edits())
        self._rebuild_sources()

        self._editors = (
            self.pad, self.mode_pill, self.guides_combo, self.space_combo, self.center_x_spin, self.center_y_spin,
            self.radius_x_spin, self.radius_y_spin, self.lock_check, self.reset_button,
            self.rotation_spin, self.rotation_handle,
            self.stops_editor, self.stop_color_button, self.stop_position_spin,
            self.stop_delete_button,
        )

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "hints"):
            # The hidden page may wrap differently after retranslation. Invalidate
            # the stack's cached height now, before the next mode switch.
            self.hints.updateGeometry()
            self.layout().invalidate()
            self.layout().activate()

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
            rebuild = [_symbol_key(s) for s in sample.guide_symbols] != [
                _symbol_key(s) for s in self._sample.guide_symbols
            ]
            self._sample = sample
            if rebuild:
                self._rebuild_sources()
            self._refresh_sample()

    # -- preview source --------------------------------------------------

    def _rebuild_sources(self) -> None:
        """Auto, typed text, each guide symbol (project, then loaded SVGs), load…"""
        previous = self.source_combo.currentData()
        previous_symbol = self._selected_symbol()
        symbols: list[GuideSymbol] = []
        seen: set[tuple] = set()
        for symbol in (*self._sample.guide_symbols, *self._loaded_symbols):
            key = _symbol_key(symbol)
            if key not in seen:
                seen.add(key)
                symbols.append(symbol)
        self._symbols = symbols
        with QSignalBlocker(self.source_combo):
            self.source_combo.clear()
            add_choice(self.source_combo, "自动（该角色的歌词或导唱符）", "auto")
            add_choice(self.source_combo, "自定义文字", "text")
            for index, symbol in enumerate(symbols):
                add_choice(
                    self.source_combo, "导唱符：{name}", f"guide:{index}",
                    fields={"name": symbol.name or str(index + 1)},
                )
            add_choice(self.source_combo, "从 SVG 文件载入…", "svg_file")
            index = 0
            if previous_symbol is not None:
                key = _symbol_key(previous_symbol)
                index = next(
                    (i + 2 for i, symbol in enumerate(symbols) if _symbol_key(symbol) == key), 0
                )
            elif previous == "text":
                index = 1
            self.source_combo.setCurrentIndex(index)
            self._source_index = index
        self.sample_field.setVisible(self.source_combo.currentData() == "text")

    def _selected_symbol(self) -> Optional[GuideSymbol]:
        data = self.source_combo.currentData() if self.source_combo.count() else None
        if isinstance(data, str) and data.startswith("guide:"):
            index = int(data.removeprefix("guide:"))
            if 0 <= index < len(self._symbols):
                return self._symbols[index]
        return None

    def select_preview_symbol(self, symbol: GuideSymbol) -> None:
        """Preview ``symbol``, adding it to the list when it is not in the project."""
        key = _symbol_key(symbol)
        if all(_symbol_key(known) != key for known in self._symbols):
            self._loaded_symbols.append(symbol)
            self._rebuild_sources()
        index = next(i for i, known in enumerate(self._symbols) if _symbol_key(known) == key)
        self.source_combo.setCurrentIndex(index + 2)

    def _on_source_changed(self, index: int) -> None:
        if self.source_combo.currentData() == "svg_file":
            with QSignalBlocker(self.source_combo):
                self.source_combo.setCurrentIndex(self._source_index)
            self._load_svg_symbol()
            return
        self._source_index = index
        typed = self.source_combo.currentData() == "text"
        self.sample_field.setVisible(typed)
        if typed:
            self.sample_edit.setFocus()
        self._refresh_sample()

    def _load_svg_symbol(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, t("选择 SVG 文件"), "", t("SVG 图形 (*.svg)")
        )
        if not path:
            return
        try:
            symbol = import_svg_guide_symbol(Path(path))
        except GuideSymbolImportError as exc:
            bind(self.status_label.setText, "无法载入 SVG：{error}", error=str(exc))
            self.status_label.show()
            return
        self.select_preview_symbol(symbol)

    def set_target(self, state: KaraokeColorState, layer: ColorLayerKey, *, target_key=None) -> None:
        """Show the panel's current fill; anything but a radial gradient is read-only."""
        fill = getattr(state, layer) or state.shadow
        key = (target_key, layer)
        if key != self._target_key or fill != self._fill:
            # A modeless editor may outlive a role change or external undo.
            if self._gesture is not None:
                self.pad.cancel_drag()
            self._target_key = key
            self._pending.clear()
        self.pad.set_sample_colors(state, layer)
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
        if not radial or self._pending:
            # Pending edits are newer than this fill; they are flushed shortly.
            return
        self._syncing = True
        try:
            stops = _gradient_stops(fill)
            self.pad.set_stops(stops)
            self.pad.set_rotation(fill.radial_rotation_deg)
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

    def _select_mode(self, mode):
        self.pad.finish_click()
        self.pad.set_mode(mode)
        self.pad.setFocus()

    def _show_mode(self, mode):
        self.mode_pill.set_current(mode)
        self.hints.setCurrentIndex(1 if mode == "color" else 0)

    def _reset_geometry(self):
        self.pad.set_mode("shape")
        self.pad.reset_geometry()

    def _begin_strip_edit(self):
        self.pad.set_mode("color")
        self._begin_gesture()

    def _begin_gesture(self):
        if self._gesture is None:
            self.flush_edits()
            self._edit_timer.stop()
            self._gesture = (self.stops_editor.stops, self.stops_editor.selected_index,
                             self.pad.geometry_values(), self.pad.rotation_deg)

    def _cancel_gesture(self):
        if self._gesture is None:
            return
        stops, index, geometry, rotation = self._gesture
        self._gesture = None
        self._pending.clear()
        self.stops_editor.set_stops(stops)
        self.stops_editor.select_stop(index)
        self.pad.set_stops(stops)
        self.pad.set_geometry_values(*geometry)
        self.pad.set_rotation(rotation)
        self._show_geometry(*geometry)

    def _finish_gesture(self):
        if self._gesture is not None:
            stops, _, geometry, rotation = self._gesture
            self._gesture = None
            if (stops == self.stops_editor.stops and geometry == self.pad.geometry_values()
                    and rotation == self.pad.rotation_deg):
                self._pending.clear()
                return
            # Preview locally at pointer speed and publish a single undoable edit.
            self.editBoundary.emit()
            self.flush_edits()
            self.editBoundary.emit()
        else:
            self.flush_edits()

    def _emit(self, **changes) -> None:
        """Merge an edit; the first after a pause goes out at once, the rest at most
        every ``_EDIT_INTERVAL_MS`` with the latest values, and on release."""
        if self._syncing or self._fill is None or self._fill.mode != "gradient_radial":
            return
        self._pending.update(changes)
        if self._gesture is not None:
            return
        if not self._edit_timer.isActive():
            self.flush_edits()
            self._edit_timer.start()

    def _on_edit_timer(self) -> None:
        if self._pending:
            self.flush_edits()
            self._edit_timer.start()

    def flush_edits(self) -> None:
        if self._pending and self._gesture is None:
            changes, self._pending = self._pending, {}
            self.fillEdited.emit(changes)

    def _request_history(self, signal) -> None:
        self.pad.finish_click()
        if self._gesture is not None:
            self.pad.cancel_drag()
            return
        self.flush_edits()
        signal.emit()

    def _show_zoom(self, zoom: float) -> None:
        self.zoom_label.setText(f"{zoom * 100:.0f}%")

    def _on_rotation_spin(self, angle):
        if not self._syncing:
            self.pad.set_mode("shape")
            self._on_rotation(angle)

    def _on_rotation(self, angle: float) -> None:
        if self._syncing:
            return
        self.pad.set_rotation(angle)
        if self.rotation_spin.value() != angle:
            with QSignalBlocker(self.rotation_spin):
                self.rotation_spin.setValue(angle)
        self._emit(radial_rotation_deg=angle)

    def _on_pad_geometry(self, cx: float, cy: float, rx: float, ry: float) -> None:
        self._show_geometry(cx, cy, rx, ry)
        self._emit(
            radial_center_x_pct=cx, radial_center_y_pct=cy,
            radial_radius_x_pct=rx, radial_radius_y_pct=ry,
            radial_rotation_deg=self.pad.rotation_deg,
        )

    def _on_spin(self, name: str) -> None:
        if self._syncing:
            return
        self.pad.set_mode("shape")
        cx, cy = self.center_x_spin.value(), self.center_y_spin.value()
        rx, ry = self.radius_x_spin.value(), self.radius_y_spin.value()
        if self.lock_check.isChecked():
            if name == "横向半径":
                ry = rx
            elif name == "纵向半径":
                rx = ry
        self.pad.set_geometry_values(cx, cy, rx, ry)
        self._on_pad_geometry(*self.pad.geometry_values())
        self.flush_edits()

    def _show_geometry(self, cx: float, cy: float, rx: float, ry: float) -> None:
        was_syncing = self._syncing
        self._syncing = True
        try:
            for spin, value in (
                (self.center_x_spin, cx), (self.center_y_spin, cy),
                (self.radius_x_spin, rx), (self.radius_y_spin, ry),
                (self.rotation_spin, self.pad.rotation_deg),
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
        self.flush_edits()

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
        self.pad.update()
        self.stop_color_button.set_color(color)
        with QSignalBlocker(self.stop_position_spin):
            self.stop_position_spin.setValue(position)
        movable = self._fill is not None and self._fill.mode == "gradient_radial" and 0 < position < 100
        self.stop_position_spin.setEnabled(movable)
        self.stop_delete_button.setEnabled(movable)

    def _on_stop_position(self, value: float) -> None:
        if not self._syncing:
            self.pad.set_mode("color")
            editor = self.stops_editor
            editor.move_marker(editor.stops, editor.selected_index, value)

    def _choose_stop_color(self) -> None:
        if self._gesture is None:
            self.pad.set_mode("color")
        self._begin_gesture()
        gesture = self._gesture
        current = editing_color(self.stops_editor.selected_stop[1])

        def preview(value):
            if not sip.isdeleted(self) and self._gesture is gesture:
                self.stops_editor.set_selected_color(value)

        # The shared picker is modeless. Keep this selection stable while the
        # workbench remains available (external changes invalidate the gesture).
        self.setEnabled(False)
        try:
            color = _select_color(current, self, t("选择颜色"), preview=preview)
        finally:
            if not sip.isdeleted(self):
                self.setEnabled(True)
        if sip.isdeleted(self) or self._gesture is not gesture:
            return
        if color.isValid():
            self.stops_editor.set_selected_color(_normalize_hex(selected_color_value(color)))
            self._finish_gesture()
        else:
            self._cancel_gesture()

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
        typed = self.source_combo.currentData() == "text"
        path = sample_outline(
            self._sample, space,
            self.sample_edit.text() if typed else "",
            self._selected_symbol(),
        )
        self.pad.set_sample(
            path, self._sample.outline_pad_em * _SAMPLE_PX,
            stroke=self._sample.stroke_em * _SAMPLE_PX,
            stroke2=self._sample.stroke2_em * _SAMPLE_PX,
        )

