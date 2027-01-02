"""Role appearance editor: two views of one target, using the existing property controls."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import CheckBox, LineEdit, PushButton, ToolButton, setCustomStyleSheet

from krok_helper.subtitle_render.domain.models import LAYER_SYNC_SLOTS, before_stroke_style, layer_synced
from krok_helper.subtitle_render.engine.ruby.style_semantics import (
    font_style_for_ruby_cell,
    ruby_latin_inherited_widths,
    stroke_blur,
)
from krok_helper.subtitle_render.engine.text.font_slots import (
    font_style_for_cell,
    is_n3_latin_text,
)
from krok_helper.subtitle_render.frontend.widgets.role_colors import (
    fill_description,
    paint_fill_swatch,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed

from ..controls.font_preview import (
    _FontSampleWindow,
    _resolve_font_preview_families,
    _scheme_display_name,
)
from ..controls.inputs import DynamicStackedWidget, WheelFocusedComboBox
from ..controls.widgets import PillSelector
from ..pages.timing import timing_spin
from ..text import add_choice, bind, caption, icon_tip, t
from .canvas import SCRIPTS, RoleCanvas, size_field
from .sample import LAYERS, SAMPLES, font_pixels
from .targets import LAYER_NAMES, FontTargetButton, color_label, paint_selection_mark


class _FontLabel(QLabel):
    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(QColor(palette().text_primary))
        text = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, self.width())
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        p.end()


class LayerButton(QAbstractButton):
    """An equal-sized target even for transparent or disabled paint.

    The value sits under the name. Layers with one size hold its editor there,
    the others show a summary and open their settings below the row.
    """

    def __init__(self, layer, parent):
        super().__init__(parent)
        self.layer = layer
        self.fill = None
        self.summary = ""
        self.opened = False
        self.off = self.pointed = self.nearby = False
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(84)
        # The editors of all font slots share one cell; only one is visible.
        values = QGridLayout(self)
        values.setContentsMargins(5, 50, 5, 6)
        values.setSpacing(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        bind(self.setText, LAYER_NAMES[layer])
        bind(self.setAccessibleName, LAYER_NAMES[layer])

    def sizeHint(self):
        return QSize(62, 84)

    def add_value(self, spin):
        spin.setFixedHeight(28)
        spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Equal columns: the digits neither widen a button nor lose their unit
        # to the stock insets in a narrow panel.
        spin.fit_text = False
        spin._sync_text_minimum()
        rule = "SpinBox[symbolVisible=false] { padding: 0px 1px; }"
        setCustomStyleSheet(spin, rule, rule)
        self.layout().addWidget(spin, 0, 0)

    def keyPressEvent(self, event):
        # Keys the value editor leaves unhandled must not press the button.
        if self.hasFocus():
            super().keyPressEvent(event)
        else:
            event.ignore()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = palette()
        active = self.isChecked()
        over = self.pointed or self.underMouse() or self.hasFocus()
        border = pal.accent_primary if active else pal.input_border
        if not active and (over or self.nearby):
            border = pal.input_border_focus
        bg = pal.input_hover_bg if over else pal.shell_bg
        p.setBrush(QColor(pal.accent_subtle_bg if active else bg))
        p.setPen(QPen(QColor(border), 1.5 if active or over else 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)
        bar = QRectF(8, 8, self.width() - 16, 17)
        if self.fill:
            paint_fill_swatch(p, bar, self.fill)
        if self.off:
            p.fillRect(bar, QColor(100, 100, 100, 120))
            p.setPen(QPen(QColor("white"), 1.5))
            p.drawLine(bar.bottomLeft(), bar.topRight())
        if active:
            paint_selection_mark(p, bar)
        p.setPen(QColor(pal.result_accent_text if active else pal.text_primary))
        font = p.font()
        font.setPointSizeF(9)
        p.setFont(font)
        p.drawText(
            QRectF(0, 26, self.width(), 26),
            Qt.AlignmentFlag.AlignCenter,
            p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width() - 4),
        )
        if self.summary:
            area = QRectF(6, 50, self.width() - 12, 28)
            p.setPen(QColor(pal.text_secondary))
            p.drawText(
                area.adjusted(0, 0, -12, 0),
                Qt.AlignmentFlag.AlignCenter,
                p.fontMetrics().elidedText(
                    self.summary, Qt.TextElideMode.ElideRight, int(area.width()) - 12
                ),
            )
            x, y = area.right() - 6, area.center().y()
            tip = -2 if self.opened else 2
            p.setPen(QPen(QColor(pal.text_secondary), 1.4, cap=Qt.PenCapStyle.RoundCap))
            p.drawPolyline([QPointF(x - 4, y - tip), QPointF(x, y + tip), QPointF(x + 4, y - tip)])
        p.end()


class LayerDetails(QWidget):
    """Settings pulled out below the layer they belong to."""

    def __init__(self, parent):
        super().__init__(parent)
        self.button = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 15, 10, 10)
        layout.setSpacing(8)

    def reveal(self):
        """Scroll a short panel just far enough to show the opened settings."""
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is None or not self.isVisible():
            return
        # The page grows to its new height only once pending layouts have run.
        widget = self
        while widget is not area:
            if widget.layout() is not None:
                widget.layout().activate()
            QApplication.sendPostedEvents(widget, QEvent.Type.LayoutRequest)
            widget = widget.parentWidget()
        area.ensureWidgetVisible(self, 0, 6)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()).adjusted(1, 7, -1, -1), 7, 7)
        if self.button is not None:
            x = self.mapFromGlobal(self.button.mapToGlobal(self.button.rect().center())).x()
            tab = QPainterPath(QPointF(x - 7, 8))
            tab.lineTo(x, 1)
            tab.lineTo(x + 7, 8)
            tab.closeSubpath()
            shape = shape.united(tab)
        pal = palette()
        p.setBrush(QColor(pal.shell_bg))
        p.setPen(QPen(QColor(pal.input_border), 1))
        p.drawPath(shape)
        p.end()


def _row():
    box = QHBoxLayout()
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(5)
    return box


def _tool(parent, icon, label, action):
    button = ToolButton(icon, parent)
    button.setFixedSize(29, 29)
    icon_tip(button, label)
    button.clicked.connect(lambda _checked: action())
    return button


class RoleEditor(QWidget):
    def __init__(self, host, parent):
        super().__init__(parent)
        self.host = host
        self._busy = False
        self.inspector = DynamicStackedWidget(parent)
        self.inspector.addWidget(host._color_section)
        self.inspector.addWidget(host._font_section)
        self.inspector.set_stable_width(358)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._sample_window = None
        self._sample_requested = False
        self.canvas = RoleCanvas(self, host._color_state_swap_button)
        self.canvas.openSample.connect(self.open_sample_window)
        self.canvas.picked.connect(self._pick)
        self.canvas.colorSubjectPicked.connect(
            lambda col, subject: self._pick(col, subject, host._current_color_layer_key())
        )
        self.canvas.pointing.connect(self._point)
        self.canvas.resized.connect(self._resize_font)
        self.canvas.editFont.connect(self._browse)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        toolbar = _row()
        self.mode = PillSelector((("color", "配色编辑"), ("font", "字体编辑")), self)
        self.mode.changed.connect(self.set_mode)
        toolbar.addWidget(self.mode)
        toolbar.addStretch(1)
        self.background = _tool(self, FIF.BRUSH, "切换样字背景（深色、浅色、棋盘格）", self._background)
        toolbar.addWidget(self.background)
        self.custom = _tool(self, FIF.EDIT, "自定义样字", self._custom)
        toolbar.addWidget(self.custom)
        layout.addLayout(toolbar)
        self.inputs = QWidget(self)
        inputs = _row()
        self.inputs.setLayout(inputs)
        self.edits = []
        for label, limit in (("主文字", 4), ("注音", 6)):
            edit = LineEdit(self.inputs)
            edit.setMaxLength(limit)
            bind(edit.setPlaceholderText, label)
            bind(edit.setAccessibleName, label)
            edit.editingFinished.connect(self._apply_sample)
            inputs.addWidget(edit)
            self.edits.append(edit)
        inputs.addWidget(_tool(self, FIF.SYNC, "恢复默认样字", self._reset_sample))
        self.inputs.hide()
        layout.addWidget(self.inputs)
        layout.addWidget(self.canvas)
        tools = _row()
        tools.setSpacing(4)
        self.script = PillSelector((("japanese", "日文"), ("latin", "英数")), self)
        self.script.changed.connect(self._script)
        tools.addWidget(self.script)
        self.browse = caption(PushButton("试用字体", self))
        self.browse.clicked.connect(self._browse)
        tools.addWidget(self.browse)
        self.font_info = _FontLabel(self)
        self.font_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.font_info.setTextFormat(Qt.TextFormat.PlainText)
        self.font_info.hide()
        tools.addWidget(self.font_info, 1)
        self.play = ToolButton(FIF.PLAY, self)
        self.play.setFixedSize(29, 29)
        icon_tip(self.play, "按住查看走字")
        self.play.pressed.connect(lambda: self.canvas.play(True))
        self.play.released.connect(lambda: self.canvas.play(False))
        tools.addWidget(self.play)
        self.tool_space = QWidget(self)
        tools.addWidget(self.tool_space, 1)
        tools.addWidget(_tool(self, FIF.REMOVE, "缩小", lambda: self.canvas.zoom_by(0.8)))
        self.fit_button = PushButton("100%", self)
        self.fit_button.setFixedHeight(29)
        self.fit_button.setMinimumWidth(50)
        self.fit_button.setMaximumWidth(62)
        icon_tip(self.fit_button, "适应窗口")
        self.fit_button.clicked.connect(self.canvas.fit)
        self.canvas.zoomChanged.connect(lambda value: self.fit_button.setText(f"{value}%"))
        tools.addWidget(self.fit_button)
        tools.addWidget(_tool(self, FIF.ADD, "放大", lambda: self.canvas.zoom_by(1.25)))
        layout.addLayout(tools)
        self.layers = QWidget(self)
        rail = _row()
        self.layers.setLayout(rail)
        self.buttons = {}
        for key in LAYERS:
            button = LayerButton(key, self.layers)
            self.buttons[key] = button
            button.clicked.connect(lambda checked, layer=key: self._select_layer(layer))
            button.installEventFilter(self)
            rail.addWidget(button, 1)
        layout.addWidget(self.layers)
        self.details = LayerDetails(self)
        self.details.layout().addWidget(host._decoration_type_field)
        self.details.layout().addWidget(host._decoration_details)
        self.details.hide()
        self._folded = None
        layout.addWidget(self.details)
        self.slider_row = QWidget(self)
        size_row = _row()
        self.slider_row.setLayout(size_row)
        self.size_label = QLabel(self.slider_row)
        size_row.addWidget(self.size_label)
        self.slider = QSlider(Qt.Orientation.Horizontal, self.slider_row)
        bind(self.slider.setAccessibleName, "字号")
        self.slider.valueChanged.connect(self._slide)
        self.slider.sliderReleased.connect(self._end_slide)
        size_row.addWidget(self.slider, 1)
        layout.addWidget(self.slider_row)
        self.hint = QLabel(self)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setWordWrap(True)
        self.hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        themed(self.hint, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        layout.addWidget(self.hint)
        self._quick_controls()
        self._size_modes()
        self.color_target = QLabel(host._color_section)
        self.color_target.setTextFormat(Qt.TextFormat.PlainText)
        self.color_target.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        themed(self.color_target, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        self.font_target = FontTargetButton(host._font_section)
        self.font_target.picked.connect(self._pick)
        self._target_header(host._color_section, self.color_target)
        self._target_header(host._font_section, self.font_target)
        for pill in (self.script, self.mode):
            for button in pill._buttons.values():
                button.setStyleSheet("QPushButton#ColorPillCell { padding: 0 6px; }")
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._scope = {}
        for first, enabled, second in host._font_stroke_controls.values():
            self._watch(first, "stroke")
            self._watch(enabled, "stroke2_enabled")
            self._watch(second, "stroke2")
        for layer, spin in self.stroke_blur.items():
            self._watch(spin, layer + "_blur")
        for spin in (self.quick_size, self.ruby_pixels, *(c[1] for c in host._ruby_font_size_ratio_controls.values())):
            self._watch(spin, "size")
        self._watch(self.ruby_size_row, "both")
        self._ruby_rows = (self.ruby_size_row, host._ruby_color_actions_row)
        host._ruby_color_actions_row.installEventFilter(self)
        self._watch(host._glow_strength_field, "glow_strength")
        self._watch(host._fill_editor_stack, "fill")
        self._watch(host._shadow_x_field, "decoration")
        self._watch(host._shadow_y_field, "decoration")
        self._watch(host._glow_concentration_field, "glow_concentration")
        self._watch(host._glow_radius_field, "before")
        self._watch(host._glow_after_radius_field, "after")
        self._watch(host._shadow_blur_field, "shadow_blur")
        self._watch(host._shadow_spread_field, "shadow_spread")
        self._watch(self.slider_row, "size")
        self._watch(host._font_size_spin, "size")
        self._watch(host._ruby_font_size_spin, "size")
        self._watch(host._font_latin_size_spin, "size")
        self._watch(host._ruby_font_latin_size_spin, "size")
        self.browser = None
        self._sample_script = None
        self.slider_row.hide()
        self.browse.hide()
        self._scheme = None

    def sizeHint(self):
        return QSize(326, super().sizeHint().height())

    def _size_modes(self):
        # One exclusive choice for ruby size. Retain the original controls as
        # the source of truth for import, undo and the shared lower-ruby editor.
        self.ruby_size_row = QWidget(self.host._color_section)
        outer = _row()
        self.ruby_size_row.setLayout(outer)
        outer.addWidget(caption(QLabel("注音字号", self.ruby_size_row)))
        row = _row()
        outer.addLayout(row, 1)
        self.size_modes = {}
        for slot, (check, spin) in self.host._ruby_font_size_ratio_controls.items():
            check.parentWidget().hide()
            choices = WheelFocusedComboBox(self.ruby_size_row)
            bind(choices.setAccessibleName, "注音字号")
            bind(choices.setToolTip, "切换到「按主文字比例」时，两层描边宽度都会重新换算。之后手动修改只固定当前层。")
            add_choice(choices, "固定字号", "fixed")
            add_choice(choices, "按主文字比例", "ratio")
            if slot[1] == "latin":
                add_choice(choices, "跟随注音日文", "follow")
                self.host._font_size_follow_checks[slot].hide()
            choices.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            row.addWidget(choices, 1)
            self.buttons["text"].add_value(spin)
            choices.currentIndexChanged.connect(lambda _, s=slot: self._size_mode_changed(s))
            self.size_modes[slot] = choices
        self.ruby_pixels = timing_spin(1, 4096, suffix=" px")
        bind(self.ruby_pixels.setAccessibleName, "注音字号")
        self.ruby_pixels.valueChanged.connect(self._quick_resize)
        self.buttons["text"].add_value(self.ruby_pixels)
        layout = self.host._color_tab_panel.content_layout
        layout.insertWidget(layout.indexOf(self.quick), self.ruby_size_row)

    def _sync_size_mode(self, slot):
        check, spin = self.host._ruby_font_size_ratio_controls[slot]
        follow = self.host._font_size_follow_checks.get(slot)
        mode = "ratio" if check.isChecked() else "follow" if follow and follow.isChecked() else "fixed"
        choices = self.size_modes[slot]
        with QSignalBlocker(choices):
            choices.setCurrentIndex(choices.findData(mode))
        choices.setVisible(slot == self.slot)
        spin.setVisible(slot == self.slot and mode == "ratio")

    def _size_mode_changed(self, slot):
        h = self.host
        if h._syncing:
            return
        mode = self.size_modes[slot].currentData()
        check, _ = h._ruby_font_size_ratio_controls[slot]
        if mode == "follow":
            # Both changes belong to one edit, including ratio -> follow.
            changes = h._scheme_local_inheritance_changes("ruby_latin_font_size_px")
            changes.update(ruby_latin_font_size_pct=0, ruby_latin_font_size_px=None)
            h._update_ruby_font_override(**changes)
        elif mode == "ratio" or check.isChecked():
            h._on_ruby_font_size_ratio_toggled(slot, mode == "ratio")
        else:
            h._on_font_size_follow_toggled(slot, False)

    @staticmethod
    def _target_header(section, target):
        layout = section.layout()
        title = layout.takeAt(0).widget()
        header = _row()
        header.setSpacing(9)
        header.addWidget(title)
        if isinstance(target, FontTargetButton):
            header.addWidget(target)
            header.addStretch(1)
        else:
            header.addWidget(target, 1)
        layout.insertLayout(0, header)

    def _quick_controls(self):
        host = self.host
        self.quick = host._role_quick
        row = _row()
        self.quick.setLayout(row)
        self.quick_label = caption(QLabel("描边 2", self.quick))
        row.addWidget(self.quick_label)
        # Reuse each slot's actual controls, including its three-state switch
        # and inheritance rules. The widths stay in reach for every layer.
        for first, enabled, second in host._font_stroke_controls.values():
            bind(first.setAccessibleName, "描边宽度")
            bind(enabled.setAccessibleName, "启用或关闭描边 2")
            bind(second.setAccessibleName, "描边 2")
            self.buttons["stroke"].add_value(first)
            row.addWidget(enabled)
            self.buttons["stroke2"].add_value(second)
        enabled_sync = caption(CheckBox("同步启用状态", self.quick))
        bind(enabled_sync.setAccessibleName, "同步描边 2 启用状态")
        bind(enabled_sync.setToolTip, "同步本角色描边 2 的走字前后启用状态。重新勾选时沿用当前一侧的开关，不改变宽度。")
        enabled_sync.toggled.connect(lambda on: host._on_layer_sync_toggled("stroke2_enabled", on))
        row.addWidget(enabled_sync)
        self.stroke_sync = {"stroke2_enabled": enabled_sync}
        for layer, label in (("stroke", "同步描边 1 宽度"), ("stroke2", "同步描边 2 宽度")):
            sync = caption(CheckBox("同步宽度", self.quick))
            bind(sync.setAccessibleName, label)
            bind(sync.setToolTip, "同步本角色这一层描边的走字前后宽度。重新勾选时，主文字和注音都沿用当前一侧的宽度。")
            sync.toggled.connect(lambda on, key=layer: host._on_layer_sync_toggled(key, on))
            row.addWidget(sync)
            self.stroke_sync[layer] = sync
        self.font_summary = _FontLabel(self.quick)
        self.font_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.font_summary.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.font_summary, 1)
        self.quick_size = timing_spin(1, 4096, suffix=" px")
        bind(self.quick_size.setAccessibleName, "字号")
        self.quick_size.valueChanged.connect(self._quick_resize)
        self.buttons["text"].add_value(self.quick_size)
        row.addStretch(0)
        self.open_font = caption(PushButton("字体编辑", self.quick))
        self.open_font.clicked.connect(lambda: self.set_mode("font"))
        row.addWidget(self.open_font)
        host._color_tab_panel.content_layout.addWidget(self.quick)

        self.blur_row = QWidget(self.quick.parentWidget())
        blur = _row()
        self.blur_row.setLayout(blur)
        blur.addWidget(caption(QLabel("描边柔化", self.blur_row)))
        self.stroke_blur = {}
        for layer, name, sync_name in (
            ("stroke", "描边 1 柔化", "同步描边 1 柔化"),
            ("stroke2", "描边 2 柔化", "同步描边 2 柔化"),
        ):
            spin = timing_spin(0, 120, suffix=" px")
            spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            bind(spin.setAccessibleName, name)
            spin.valueChanged.connect(lambda value, key=layer: self._set_blur(key, value))
            blur.addWidget(spin)
            self.stroke_blur[layer] = spin
            group = layer + "_blur"
            sync = caption(CheckBox("同步柔化", self.blur_row))
            bind(sync.setAccessibleName, sync_name)
            bind(sync.setToolTip, "同步本角色这一层描边的走字前后柔化。重新勾选时，主文字和注音都沿用当前一侧的柔化值。")
            sync.toggled.connect(lambda on, key=group: host._on_layer_sync_toggled(key, on))
            blur.addWidget(sync)
            self.stroke_sync[group] = sync
        self.follow_blur = _tool(self.blur_row, FIF.SYNC, "恢复按主文字字号比例柔化注音描边",
                                 lambda: self._set_blur(host._current_color_layer_key(), None))
        blur.addWidget(self.follow_blur)
        blur.addStretch(1)
        host._color_tab_panel.content_layout.addWidget(self.blur_row)

    def _set_blur(self, layer, value):
        group = layer + "_blur"
        prefix = "ruby_" if self.canvas.subject == "ruby" else ""
        self.host._set_stroke_value(group, prefix + group + "_px", value)

    @property
    def fonts(self):
        return self.mode.current() == "font"

    @property
    def slot(self):
        return self.canvas.subject, self.canvas.script

    def set_mode(self, mode):
        host = self.host
        if self.browser and self.browser.canvas:
            self._close_browser()
        if self.canvas.fonts == (mode == "font"):
            return
        self.mode.set_current(mode)
        self.canvas.cancel()
        self.canvas.point(None)
        self._busy = True
        try:
            if self.fonts:
                host._font_tab_panel.set_right(host._current_color_subject_key())
                host._sync_font_settings_page()
            else:
                host._on_color_subject_tab_changed(host._font_tab_panel.current_right())
            self.inspector.setCurrentIndex(int(self.fonts))
            self.layers.setVisible(not self.fonts)
            self._show_details()
            self.script.setVisible(not self.fonts)
            self.play.setVisible(not self.fonts)
            self.slider_row.setVisible(self.fonts)
            self.browse.setVisible(self.fonts)
            self.font_info.setVisible(self.fonts)
            self.tool_space.setVisible(not self.fonts)
        finally:
            self._busy = False
        self.refresh()

    def _background(self):
        self.canvas.cycle_background()

    def _custom(self):
        self.inputs.setVisible(self.inputs.isHidden())
        if not self.inputs.isHidden():
            self.edits[0].setFocus()

    def _apply_sample(self):
        script = self._sample_script
        if script is None:
            return
        values = tuple(
            edit.text().strip() or default for edit, default in zip(self.edits, SAMPLES[script])
        )
        if any(is_n3_latin_text(value) != (script == "latin") for value in values):
            for edit, old in zip(self.edits, self.canvas.texts[script]):
                edit.setText(old)
            self.hint.setText(t("请使用与当前文字类型匹配的样字。"))
            self.hint.show()
            return
        self._hint()
        self.canvas.texts[script] = values
        self.canvas.fit()
        self.canvas._request()

    def _reset_sample(self):
        for edit, value in zip(self.edits, SAMPLES[self.canvas.script]):
            edit.setText(value)
        self._apply_sample()

    def _script(self, key):
        self.host._font_tab_panel.set_left(key)
        self.host._on_font_script_changed(key)

    def _pick(self, column, subject, layer="text"):
        host = self.host
        if self.browser and self.browser.canvas:
            self._close_browser()
        self._busy = True
        try:
            if self.fonts:
                host._font_tab_panel.set_right(subject)
                self._script(SCRIPTS[column])
            else:
                host._on_color_subject_tab_changed(subject)
                host._set_combo_data(host._color_state_combo, ("after", "before")[column])
                host._set_combo_data(host._color_layer_combo, layer)
        finally:
            self._busy = False
        self.sync_selection()

    def _select_layer(self, layer):
        # Clicking the open layer again folds its settings away.
        self._folded = layer if self.buttons[layer].opened else None
        self.host._set_combo_data(self.host._color_layer_combo, layer)
        self.sync_selection()
        if self.buttons[layer].opened:
            self.details.reveal()

    def _show_details(self):
        layer = self.host._current_color_layer_key()
        if self._folded != layer:
            self._folded = None
        opened = layer in ("shadow", "glow") and not self.fonts and self._folded is None
        for key, button in self.buttons.items():
            button.opened = opened and key == layer
        self.details.button = self.buttons[layer]
        self.details.setVisible(opened)
        self.details.update()

    def _point(self, target):
        for layer, btn in self.buttons.items():
            btn.pointed = bool(target and target[2] == layer)
            btn.nearby = bool(target and layer in target[3])
            btn.update()

    def _watch(self, widget, scope):
        self._scope[widget] = scope
        widget.installEventFilter(self)

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.Resize and widget in getattr(self, "_ruby_rows", ()):
            direction = QHBoxLayout.Direction
            widget.layout().setDirection(
                direction.TopToBottom if event.size().width() < 302 else direction.LeftToRight
            )
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
            inside = event.type() == QEvent.Type.Enter
            if isinstance(widget, LayerButton):
                self.canvas.point(
                    (self.canvas.column, self.canvas.subject, widget.layer, ()) if inside else None
                )
            elif widget in getattr(self, "_scope", {}):
                self.canvas.affected = self._affected(self._scope[widget]) if inside else ()
                self.canvas.update()
        return super().eventFilter(widget, event)

    def _affected(self, scope):
        c = self.canvas
        if scope == "size":
            affected = [(c.column, c.subject)]
            if c.column == 0:
                if c.subject == "main" and not c.role_style.latin_font_size_px:
                    affected.append((1, "main"))
                if c.subject == "main" and c.role_style.ruby_font_size_pct:
                    affected.append((0, "ruby"))
                if (c.subject == "main" and c.role_style.ruby_latin_font_size_pct) or (
                    (0, "ruby") in affected
                    and not c.role_style.ruby_latin_font_size_px
                    and not c.role_style.ruby_latin_font_size_pct
                ):
                    affected.append((1, "ruby"))
            return affected
        if scope in LAYER_SYNC_SLOTS:
            columns = (0, 1) if layer_synced(c.role_style, scope) else (c.column,)
            subjects = ("main", "ruby") if scope == "glow_strength" else (c.subject,)
            return [(col, subject) for col in columns for subject in subjects]
        both = scope in ("both", "all") or (
            scope == "decoration" and c.role_style.decoration_before_sync
        )
        subjects = (
            ("main", "ruby")
            if scope == "all" or (scope == "fill" and c.subject == "main" and c.role_style.ruby_colors_follow_main)
            else (c.subject,)
        )
        column = {"before": 1, "after": 0}.get(scope, c.column)
        return [(col, sub) for col in ((0, 1) if both else (column,)) for sub in subjects]

    def _hint(self):
        self.hint.setVisible(self.fonts)
        c = self.canvas
        if self.fonts:
            linked = self.host._font_size_follow_checks.get(self.slot)
            if linked is not None and linked.isChecked():
                hint = "字号正在跟随日文。拖动角点将改用独立字号。"
            elif size_field(c.role_style, *self.slot).endswith("pct"):
                hint = "拖动角点调整注音占主文字的比例。"
            else:
                hint = "拖动角点调整字号，拖动英数侧边调整字宽。双击试用字体。"
            self.hint.setText(t(hint))

    def _resize_font(self, field, value):
        # One history entry per drag. Font trial, zoom and hover never touch the project.
        if self.host._merged_scheme_style() != self.canvas.role_style:
            self.refresh()
            return
        changes = {field: value}
        if field.startswith("ruby_") and field.endswith("size_px"):
            changes["ruby_font_follow_main"] = False
        self.host._update_style(**changes)

    def _quick_resize(self, pixels):
        field = size_field(self.canvas.role_style, *self.slot)
        if field.endswith("pct"):
            pixels = self.host._ruby_size_pct_for(self.canvas.role_style, pixels)
        self._resize_font(field, pixels)

    def _slide(self, value):
        field = size_field(self.canvas.role_style, *self.slot)
        if self.slider.isSliderDown():
            self.canvas.preview_value(field, value)
            self.size_label.setText(str(value) + (" %" if field.endswith("pct") else " px"))
        else:
            self._resize_font(field, value)

    def _end_slide(self):
        field = size_field(self.canvas.role_style, *self.slot)
        if self.canvas._preview_style is not None:
            self.canvas.cancel()
            self._resize_font(field, self.slider.value())

    def _sync_tools(self):
        c = self.canvas
        field = size_field(c.role_style, *self.slot)
        pixels = font_pixels(c.role_style, *self.slot)
        ratio = field.endswith("pct")
        value = getattr(c.role_style, field) or pixels
        with QSignalBlocker(self.slider):
            lo = 1 if ratio or c.script == "latin" else (8 if c.subject == "ruby" else 12)
            self.slider.setRange(lo, 400 if ratio else max(240, value))
            self.slider.setValue(value)
        self.size_label.setText(f"{value}% · {pixels} px" if ratio else f"{value} px")
        h = self.host
        selected = before_stroke_style(c.role_style) if c.phase == "before" else c.role_style
        latin_widths = ruby_latin_inherited_widths(selected)
        for subject, spin in (("main", h._font_latin_size_spin), ("ruby", h._ruby_font_latin_size_spin)):
            spin.setSpecialValueText(
                t("随日文 {value} px", value=font_pixels(c.role_style, subject, "japanese"))
            )
            parent = h._font_stroke_controls[subject, "japanese"]
            for i in (0, 2):
                if subject == "ruby" and c.role_style.ruby_latin_font_size_pct:
                    width = latin_widths[i // 2]
                    text = t("按比例 {value} px", value=width)
                else:
                    width = parent[i].value()
                    text = t("随日文 {value} px", value=width)
                spin = h._font_stroke_controls[subject, "latin"][i]
                spin.setSpecialValueText(f"↳ {width}")
                spin.setToolTip("" if spin.value() else text)
        for slot in self.size_modes:
            self._sync_size_mode(slot)
        resolve = font_style_for_ruby_cell if c.subject == "ruby" else font_style_for_cell
        font, _ = resolve(c.role_style, SAMPLES[c.script][0])
        if self.fonts:
            # Keep the N3 inheritance entries (data=0) in the menu. Outside
            # the menu show the font and weight actually used for this slot.
            combo, weight, _ = h._font_controls[self.slot]
            # Fluent supports placeholder styling on the first item. Keep the
            # follow choice clickable and let explicit selections restore normal text.
            if combo.is_inherited():
                combo.setPlaceholderText(t("跟随 · {value}", value=font.font_family))
            if weight.currentData() == 0:
                weight.setPlaceholderText(t("跟随 · {value}", value=font.font_weight))
            self.size_label.setToolTip(f"{font.font_family} · {font.font_weight}")
            self.font_info.setText(f"{font.font_family}  ·  {font.font_weight}")
            self.font_info.setToolTip(self.font_info.text())
            return
        layer = h._current_color_layer_key()
        state = getattr(h._current_editing_karaoke_colors(), c.phase)
        first, enabled, second = h._font_stroke_controls[self.slot]
        if c.script == "latin":
            parent = h._font_stroke_controls[c.subject, "japanese"]
        else:
            parent = (first, enabled, second)
        stroke = first.value() or parent[0].value()
        outer = second.value() or parent[2].value()
        if self.slot == ("ruby", "latin"):
            inner, outer_width = latin_widths
            stroke, outer = first.value() or inner, second.value() or outer_width
        flag = enabled.checkState()
        for check in (parent[1], h._stroke2_enabled_check):
            if flag == Qt.CheckState.PartiallyChecked:
                flag = check.checkState()
        off = {
            "stroke": not stroke,
            "stroke2": not outer or flag == Qt.CheckState.Unchecked,
            "shadow": not h._shadow_enabled_check.isChecked(),
            "glow": not h._glow_enabled_check.isChecked(),
        }
        glow = h._glow_after_radius_spin if c.phase == "after" else h._glow_before_radius_spin
        settings = {
            "shadow": (
                ("阴影 X", h._shadow_x_spin),
                ("阴影 Y", h._shadow_y_spin),
                ("阴影柔化", h._shadow_blur_spin),
                ("阴影扩张", h._shadow_spread_spin),
            ),
            "glow": (
                ("走字前发光", h._glow_before_radius_spin),
                ("走字后发光", h._glow_after_radius_spin),
            ),
        }
        sizes = {
            "shadow": f"{h._shadow_x_spin.value()}, {h._shadow_y_spin.value()}",
            "glow": f"{glow.value()} px",
        }
        for key, button in self.buttons.items():
            button.fill = getattr(state, key) or state.shadow
            button.off = off.get(key, False)
            details = [t(LAYER_NAMES[key]), fill_description(button.fill)]
            if key in sizes:
                button.summary = t("未启用") if button.off else sizes[key]
                if not button.off:
                    details += [f"{t(name)} {spin.text()}" for name, spin in settings[key]]
            if button.off:
                details.append(t("未启用"))
            button.setToolTip(" · ".join(details))
            button.setChecked(layer == key)
            button.update()
        self._show_details()
        self.quick.setVisible(layer in ("text", "stroke", "stroke2"))
        for key, sync in self.stroke_sync.items():
            with QSignalBlocker(sync):
                sync.setChecked(layer_synced(c.role_style, key))
            sync.setVisible(layer == key.removesuffix("_enabled").removesuffix("_blur"))
        self.blur_row.setVisible(layer in self.stroke_blur)
        for key, spin in self.stroke_blur.items():
            with QSignalBlocker(spin):
                spin.setValue(stroke_blur(selected, key, ruby=c.subject == "ruby"))
            spin.setVisible(layer == key)
        self.follow_blur.setVisible(c.subject == "ruby")
        if layer in self.stroke_blur:
            self.follow_blur.setEnabled(getattr(selected, "ruby_" + layer + "_blur_px") is not None)
        self.font_summary.setText(font.font_family)
        self.font_summary.setToolTip(self.font_summary.text())
        self.font_summary.setVisible(layer == "text")
        ruby = c.subject == "ruby"
        self.ruby_size_row.setVisible(ruby)
        self.ruby_pixels.setVisible(ruby and not ratio)
        self.quick_size.setVisible(not ruby)
        self.quick_label.setVisible(layer == "stroke2")
        self.open_font.setVisible(layer == "text")
        size_spin = self.ruby_pixels if ruby else self.quick_size
        with QSignalBlocker(size_spin):
            size_spin.setRange(lo if not ratio else 1, max(4096, pixels))
            size_spin.setValue(pixels)
        for slot, (width, check, width2) in h._font_stroke_controls.items():
            width.setVisible(slot == self.slot)
            check.setVisible(slot == self.slot and layer == "stroke2")
            width2.setVisible(slot == self.slot)

    def sync_selection(self):
        if self._busy:
            return
        h = self.host
        script = h.current_font_script()
        subject = h._font_tab_panel.current_right() if self.fonts else h._current_color_subject_key()
        self.script.set_current(script)
        script_changed = self._sample_script != script
        if script_changed:
            self._sample_script = script
            for edit, text in zip(self.edits, self.canvas.texts[script]):
                edit.setText(text)
        phase = h._current_color_state_key()
        if phase != self.canvas.phase:
            h._sync_subtitle_scheme_controls({"stroke"})
        self.color_target.setText(
            color_label(phase, h._current_color_subject_key(), h._current_color_layer_key())
        )
        self.font_target.sync(SCRIPTS.index(script), h._font_tab_panel.current_right())
        if (script, subject, phase, self.fonts) != (
            self.canvas.script,
            self.canvas.subject,
            self.canvas.phase,
            self.canvas.fonts,
        ):
            self.canvas.point(None)
        self.canvas.set_target(
            self.canvas.role_style,
            h.current_scheme_key(),
            self.fonts,
            script,
            subject,
            phase,
            h._current_color_layer_key(),
        )
        self._sync_tools()
        self._hint()
        if script_changed:
            self._refresh_sample_window()

    def refresh(self, *, fonts_changed=False):
        if self._busy:
            return
        style = self.host._merged_scheme_style()
        scheme = self.host.current_scheme_key()
        changed = self.canvas.role_style != style or scheme != self._scheme
        if changed:
            self.canvas.cancel()
            if scheme == self._scheme:
                self.canvas.keep_scale_for_resize(style)
            self.canvas.role_style = style
            self._scheme = scheme
            if self.browser is not None and self.browser.canvas:
                self._close_browser()
        self.sync_selection()
        if changed or fonts_changed:
            self._refresh_sample_window()

    def reload_image(self):
        # A file can change on disk while its project path stays identical.
        for sample in self.canvas.samples.values():
            sample.image_revision = object()
        self.canvas._request()
        self._sync_tools()

    def open_sample_window(self):
        if self._sample_window is None:
            self._sample_window = _FontSampleWindow(self)
            self._sample_window.renderRequested.connect(self._refresh_sample_window)
            self._sample_window.rejected.connect(self._dismiss_sample)
        self._sample_requested = True
        self.sync_sample_visibility()
        if self._sample_window.isVisible():
            self._sample_window.raise_()
            self._sample_window.activateWindow()

    def _dismiss_sample(self):
        self._sample_requested = False

    def sync_sample_visibility(self):
        if self._sample_window is not None:
            self._sample_window.setVisible(self._sample_requested and self.host._role_sample_allowed)

    def _refresh_sample_window(self):
        window = self._sample_window
        if window is not None and window.isVisible():
            bind(window.setWindowTitle, "样式预览 · {name}", name=_scheme_display_name(self._scheme))
            window.canvas.request_sample(
                _resolve_font_preview_families(self.canvas.role_style), self.canvas.script
            )

    def _browse(self):
        from .type_browser import TypeBrowser

        if self.browser is None:
            self.browser = TypeBrowser(self.inspector)
            self.browser.finished.connect(self._close_browser)
            self.inspector.addWidget(self.browser)
        self.inspector.setCurrentWidget(self.browser)
        self.slider_row.hide()
        self.browser.start(self.canvas, self.host._font_controls[self.slot][0])

    def _close_browser(self):
        self.browser.stop()
        self.inspector.setCurrentIndex(int(self.fonts))
        self.slider_row.setVisible(self.fonts)

    def hideEvent(self, event):
        if self.browser and self.browser.canvas:
            self._close_browser()
        super().hideEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "_scheme"):
            self.sync_selection()
