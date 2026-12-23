"""Large editable layout preview. Keep all edits local until the user applies them."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from PyQt6.QtCore import QEvent, QSignalBlocker, Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from ..widgets.theme import control_qss, palette, themed
from .controls.inputs import WheelFocusedSpinBox
from .controls.layout import _ALIGN_SEGMENT_OPTIONS, _POSITION_SEGMENT_OPTIONS, _GlyphSegment
from .layout_edit import LIMIT, offsets, realign, resize_rows
from .layout_preview import LayoutSource
from .layout_stage import LayoutStage, button, check, choices
from .text import PropertyDialog, bind, caption, icon_tip, t


def label(text):
    return caption(QLabel(text))


def spin(slot):
    widget = WheelFocusedSpinBox()
    widget.setRange(-LIMIT, LIMIT)
    widget.setSuffix(" px")
    widget.setMinimumHeight(32)
    widget.setKeyboardTracking(False)
    widget.valueChanged.connect(slot)
    return widget


def _stylesheet():
    p = palette()
    return control_qss("#LayoutEditor") + f"""
        QDialog#LayoutEditor {{ background: {p.card_bg}; }}
        #LayoutEditor QLabel, #LayoutEditor QCheckBox {{ color: {p.text_primary}; }}
        #LayoutEditor QScrollArea, #LayoutEditor QWidget#Inspector {{ background: transparent; border: none; }}
        #LayoutEditor QPushButton:checked, #LayoutEditor QPushButton#Apply {{
            background: {p.accent_primary}; color: {p.on_accent}; border: none; }}
        #LayoutEditor QLabel#Heading {{ font-size: 11pt; font-weight: 600; }}
        #LayoutEditor QLabel#Detail {{ color: {p.text_secondary}; }}
    """


class LayoutEditor(PropertyDialog):
    def __init__(self, layout, style, size, source=LayoutSource(), usage="", parent=None, page=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setObjectName("LayoutEditor")
        bind(self.setWindowTitle, "布局编辑器")
        available = self.screen().availableGeometry()
        self.resize(min(1320, round(available.width() * .93)), min(830, round(available.height() * .91)))
        self.history, self.history_index = [layout], 0
        # The workbench stays interactive and may reload its active track.
        self.stage = LayoutStage(layout, style, size, deepcopy(source), self, page=page)
        self.canvas = self.stage.canvas
        self.finished.connect(self.stage.stop)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)
        top = QHBoxLayout()
        self.name = QLabel()
        if layout.layout_id == "default":
            bind(self.name.setText, "默认布局")
        else:
            self.name.setTextFormat(Qt.TextFormat.PlainText)
            self.name.setText(layout.name)
            self.name.setToolTip(layout.name)
        self.name.setMaximumWidth(200)
        self.name.setObjectName("Heading")
        top.addWidget(self.name)
        self.mode = choices([("规则布局", False), ("自由布局", True)], self._mode)
        bind(self.mode.setToolTip, "规则布局共用行间距。切回规则布局会清除逐行 Y 偏移，可撤销。")
        top.addWidget(self.mode)
        self.undo_button = button("撤销", lambda: self._history(-1))
        self.redo_button = button("重做", lambda: self._history(1))
        top.addWidget(self.undo_button)
        top.addWidget(self.redo_button)
        top.addStretch()
        for key, text in (("guides", "辅助线"), ("snap", "吸附"), ("rulers", "标尺")):
            top.addWidget(check(text, getattr(self.canvas, key), lambda on, k=key: self._toggle(k, on)))
        root.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(self.stage, 1)
        body.addWidget(self._inspector())
        root.addLayout(body, 1)

        bottom = QHBoxLayout()
        bottom.addWidget(QLabel(f"{size[0]} × {size[1]}"))
        if usage:
            info = QLabel()
            bind(info.setText, usage)
            info.setWordWrap(True)
            bottom.addWidget(info, 1)
        bottom.addStretch()
        bottom.addWidget(button("重置", lambda: self.edit(self.history[0])))
        bottom.addWidget(button("取消", self.reject))
        apply = button("确定", self.accept)
        apply.setObjectName("Apply")
        bottom.addWidget(apply)
        root.addLayout(bottom)
        self.stage.edited.connect(self.edit)
        self.stage.changed.connect(self._selection)
        for sequence, action in (("Ctrl+Z", self.undo_button.click), ("Ctrl+Y", self.redo_button.click),
                                 ("Ctrl+Shift+Z", self.redo_button.click), ("Ctrl+A", self._select_all)):
            QShortcut(QKeySequence(sequence), self, activated=action)
        themed(self, _stylesheet)
        self._sync()
        self.canvas.setFocus()

    @property
    def draft(self):
        return self.canvas.draft

    def _inspector(self):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFixedWidth(294)
        host = QWidget()
        host.setObjectName("Inspector")
        area.setWidget(host)
        main = QVBoxLayout(host)
        main.setContentsMargins(4, 0, 8, 4)
        main.setSpacing(9)
        title = label("整体布局")
        title.setObjectName("Heading")
        main.addWidget(title)
        self.position = _GlyphSegment(_POSITION_SEGMENT_OPTIONS)
        self.position.valueChanged.connect(lambda v: self._field("line_y_position", v))
        main.addWidget(self.position)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.fields = {}
        self.margin_label = label("下余白")
        for key, name in (("horizontal_margin_px", label("左右余白")), ("line_y_margin_px", self.margin_label),
                          ("line_gap_px", label("行间距"))):
            field = spin(lambda v, k=key: self._field(k, v))
            self.fields[key] = field
            form.addRow(name, field)
        self.smart = choices([("左右余白对齐", "equal_margins"), ("中心位置对齐", "center_position"),
                              ("不调整", "none")], lambda v: self._field("smart_horizontal", v))
        for item in (self.smart, self.fields["horizontal_margin_px"]):
            item.setEnabled(not self.canvas.vertical)
        main.addLayout(form)
        main.addWidget(label("智能水平"))
        main.addWidget(self.smart)
        head = QHBoxLayout()
        title = label("行布局")
        title.setObjectName("Heading")
        head.addWidget(title)
        head.addStretch()
        head.addWidget(button("全选", self._select_all))
        main.addLayout(head)
        self.rows = []
        for i in range(8):
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            choose = button(str(i + 1), lambda _, j=i: self._choose(j))
            bind(choose.setAccessibleName, "第 {row} 行", row=i + 1)
            choose.setCheckable(True)
            seg = _GlyphSegment(_ALIGN_SEGMENT_OPTIONS)
            seg.setDisabled(self.canvas.vertical)
            seg.valueChanged.connect(lambda v, j=i: self.edit(realign(self.draft, j, v)))
            remove = button("×", lambda _, j=i: self.edit(resize_rows(self.draft, j)))
            icon_tip(remove, "删除此行")
            line.addWidget(choose)
            line.addWidget(seg, 1)
            line.addWidget(remove)
            self.rows.append((row, choose, seg, remove))
            main.addWidget(row)
        self.add = button("添加一行", lambda: self.edit(resize_rows(self.draft)))
        main.addWidget(self.add)
        fields = QFormLayout()
        self.x = spin(lambda v: self._offset("line_offsets_x", v))
        self.y = spin(lambda v: self._offset("line_offsets_y", v))
        fields.addRow(label("水平偏移"), self.x)
        fields.addRow(label("垂直偏移"), self.y)
        main.addLayout(fields)
        self.distance = QLabel()
        self.distance.setWordWrap(True)
        self.distance.setObjectName("Detail")
        main.addWidget(self.distance)
        main.addStretch()
        return area

    def _toggle(self, key, on):
        setattr(self.canvas, key, on)
        self.canvas.update()

    def _choose(self, index):
        self.canvas.set_selection({index})
        self.canvas.setFocus()

    def _select_all(self):
        self.canvas.set_selection(range(len(self.draft.line_alignments)))
        self.canvas.setFocus()

    def _field(self, key, value):
        self.edit(replace(self.draft, **{key: value}))

    def _offset(self, key, value):
        if len(self.canvas.selection) == 1:
            values = offsets(getattr(self.draft, key), len(self.draft.line_alignments))
            values[next(iter(self.canvas.selection))] = value
            self._field(key, values)

    def _mode(self, free):
        self._field("line_offsets_y", [0] * len(self.draft.line_alignments) if free else [])

    def edit(self, layout, commit=True):
        self.stage.set_layout(layout, commit)
        if commit and layout != self.history[self.history_index]:
            self.history[self.history_index + 1:] = [layout]
            self.history_index += 1
        self._sync()

    def _history(self, step):
        self.history_index += step
        self.edit(self.history[self.history_index])

    def _sync(self):
        layout = self.draft
        n = len(layout.line_alignments)
        self.undo_button.setEnabled(self.history_index > 0)
        self.redo_button.setEnabled(self.history_index + 1 < len(self.history))
        for combo, key in ((self.mode, bool(layout.line_offsets_y)), (self.smart, layout.smart_horizontal)):
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(key))
        with QSignalBlocker(self.position):
            self.position.setValue(layout.line_y_position)
        bind(self.margin_label.setText, "上余白" if layout.line_y_position == "top" else "下余白")
        self.fields["line_y_margin_px"].setEnabled(layout.line_y_position != "center" or self.canvas.vertical)
        for key, field in self.fields.items():
            with QSignalBlocker(field):
                field.setValue(getattr(layout, key))
        for i, (row, _, seg, remove) in enumerate(self.rows):
            row.setVisible(i < n)
            if i < n:
                with QSignalBlocker(seg):
                    seg.setValue(layout.line_alignments[i])
                remove.setEnabled(n > 1)
        self.add.setEnabled(n < 8)
        self._selection()

    def _selection(self):
        selected = self.canvas.selection
        for i, (_, choose, _, _) in enumerate(self.rows):
            choose.setChecked(i in selected)
        single = len(selected) == 1
        self.x.setEnabled(single)
        self.y.setEnabled(single and bool(self.draft.line_offsets_y))
        if not single:
            self.distance.clear()
            return
        i = next(iter(selected))
        for widget, values in ((self.x, self.draft.line_offsets_x), (self.y, self.draft.line_offsets_y)):
            with QSignalBlocker(widget):
                widget.setValue(values[i] if i < len(values) else 0)
        boxes, shifts = self.canvas.geometry_rows()
        r = boxes[i]
        w, h = self.canvas.output
        detail = t("左 {l} · 右 {r} · 上 {u} · 下 {d} px", l=round(r.left()), r=round(w - r.right()),
                   u=round(r.top()), d=round(h - r.bottom()))
        if shifts[i]:
            detail += "\n" + t("智能水平调整 {value} px", value=f"{round(shifts[i]):+d}")
        self.distance.setText(detail)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "distance"):
            self._selection()
