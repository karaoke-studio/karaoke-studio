"""Large editable layout preview. Keep all edits local until the user applies them."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QFormLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)
from qfluentwidgets import CheckBox

from ...engine.value_signature import value_signature
from ..widgets.theme import control_qss, palette, themed
from .controls.inputs import WheelFocusedComboBox, WheelFocusedSpinBox
from .controls.layout import _ALIGN_SEGMENT_OPTIONS, _POSITION_SEGMENT_OPTIONS, _GlyphSegment
from .controls.skia_thumbnail_service import SkiaThumbnailSlot
from .layout_canvas import LayoutCanvas
from .layout_edit import LIMIT, offsets, realign, resize_rows
from .layout_preview import LayoutSource, VideoStill, page_clip, page_video_ms, preview_pages
from .text import PropertyDialog, add_choice, bind, caption, icon_tip, t


def button(text, slot):
    widget = caption(QPushButton(text))
    widget.setAutoDefault(False)
    widget.setMinimumHeight(32)
    widget.clicked.connect(slot)
    return widget


def label(text):
    return caption(QLabel(text))


def choices(items, slot):
    widget = WheelFocusedComboBox()
    widget.setMinimumHeight(32)
    for text, key in items:
        add_choice(widget, text, key)
    widget.currentIndexChanged.connect(lambda: slot(widget.currentData()))
    return widget


def spin(slot):
    widget = WheelFocusedSpinBox()
    widget.setRange(-LIMIT, LIMIT)
    widget.setSuffix(" px")
    widget.setMinimumHeight(32)
    widget.setKeyboardTracking(False)
    widget.valueChanged.connect(slot)
    return widget


def check(text, initial, slot):
    widget = caption(CheckBox(text))
    widget.setChecked(initial)
    widget.toggled.connect(slot)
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
    def __init__(self, layout, style, size, source=LayoutSource(), usage="", parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setObjectName("LayoutEditor")
        bind(self.setWindowTitle, "布局编辑器")
        available = self.screen().availableGeometry()
        self.resize(min(1320, round(available.width() * .93)), min(830, round(available.height() * .91)))
        self.appearance = style
        # The workbench stays interactive. Its active track may be reloaded
        # while a page is queued for font discovery or rendering.
        self.source = deepcopy(source)
        self.pages, self.page = preview_pages(self.source, style, len(layout.line_alignments))
        self.history, self.history_index = [layout], 0
        self.canvas = LayoutCanvas(size, style, self)
        self.canvas.draft = layout
        self.slot = SkiaThumbnailSlot(self.canvas, on_change=self._preview_ready)
        self.timer = QTimer(self, interval=100, singleShot=True)
        self.timer.timeout.connect(self._request_preview)
        self.video = VideoStill(source, self)
        self.video.finished.connect(self._video_ready)
        self.finished.connect(self._stop)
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
        left = QVBoxLayout()
        left.addWidget(self.canvas, 1)
        display = QHBoxLayout()
        self.view = choices([("布局示意", "bars"), ("真实歌词", "lyrics")], self._view)
        self.view.setEnabled(bool(self.pages))
        display.addWidget(self.view)
        self.video_box = check("视频背景", False, self._sync_video)
        bind(self.video_box.setToolTip, "显示当前页第一句开始时的视频画面，仅在「真实歌词」下可用。")
        self.video_box.setEnabled(False)
        display.addWidget(self.video_box)
        self.prev = button("‹", lambda: self._page(self.page - 1))
        self.next = button("›", lambda: self._page(self.page + 1))
        icon_tip(self.prev, "上一页")
        icon_tip(self.next, "下一页")
        self.page_label = QLabel()
        self.longest = button("最长歌词", self._longest)
        bind(self.longest.setToolTip, "跳到字数最多的歌词所在页")
        for item in (self.prev, self.page_label, self.next, self.longest):
            display.addWidget(item)
            item.setVisible(bool(self.pages))
        display.addStretch()
        self.fit = button("适应窗口", lambda: self.canvas.set_zoom(1.))
        display.addWidget(self.fit)
        left.addLayout(display)
        self.status = QLabel()
        self.status.setObjectName("Detail")
        self.status.setWordWrap(True)
        left.addWidget(self.status)
        body.addLayout(left, 1)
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
        self.canvas.edited.connect(self.edit)
        self.canvas.selectionChanged.connect(self._selection)
        self.canvas.zoomChanged.connect(self._zoom)
        for sequence, action in (("Ctrl+Z", self.undo_button.click), ("Ctrl+Y", self.redo_button.click),
                                 ("Ctrl+Shift+Z", self.redo_button.click), ("Ctrl+A", self._select_all)):
            QShortcut(QKeySequence(sequence), self, activated=action)
        themed(self, _stylesheet)
        self._sync()
        self._status()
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
            item.setEnabled(not self.appearance.vertical)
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
            seg.setDisabled(self.appearance.vertical)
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

    def _zoom(self):
        if self.canvas.zoom == 1.:
            bind(self.fit.setText, "适应窗口")
        else:
            bind(self.fit.setText, "{zoom}% · 适应窗口", zoom=round(self.canvas.zoom * 100))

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
        if layout != self.draft:
            count = len(layout.line_alignments)
            if self.pages and count != len(self.draft.line_alignments):
                first = self.pages[self.page][0]
                self.pages, _ = preview_pages(self.source, self.appearance, count)
                self.page = next(i for i, page in enumerate(self.pages) if first in page)
                self.canvas.measured = ()
                self._sync_video()
            self.canvas.draft = layout
            self._invalidate()
        if commit and layout != self.history[self.history_index]:
            self.history[self.history_index + 1:] = [layout]
            self.history_index += 1
        self._sync()
        if commit and self.view.currentData() == "lyrics" and self.canvas.preview is None:
            self.timer.start()

    def _history(self, step):
        self.history_index += step
        self.edit(self.history[self.history_index])

    def _sync(self):
        layout = self.draft
        n = len(layout.line_alignments)
        if any(i >= n for i in self.canvas.selection):
            self.canvas.selection = {n - 1}
        self.undo_button.setEnabled(self.history_index > 0)
        self.redo_button.setEnabled(self.history_index + 1 < len(self.history))
        for combo, key in ((self.mode, bool(layout.line_offsets_y)), (self.smart, layout.smart_horizontal)):
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(key))
        with QSignalBlocker(self.position):
            self.position.setValue(layout.line_y_position)
        bind(self.margin_label.setText, "上余白" if layout.line_y_position == "top" else "下余白")
        self.fields["line_y_margin_px"].setEnabled(layout.line_y_position != "center" or self.appearance.vertical)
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
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < len(self.pages))
        self.page_label.setText(f"{self.page + 1} / {len(self.pages)}")
        self._selection()
        self.canvas.update()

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

    def _page(self, index):
        self.page = index
        if self.view.currentData() != "lyrics":
            self.view.setCurrentIndex(1)
        else:
            self._view("lyrics")
        self._sync()

    def _longest(self):
        lines = self.source.track.lines
        self._page(max(range(len(self.pages)), key=lambda i: max(
            sum(len(c.text) for c in lines[j].chars) for j in self.pages[i])))

    def _invalidate(self):
        self.timer.stop()
        self.canvas.preview = None
        self.slot.clear()

    def _view(self, key):
        self._invalidate()
        self.canvas.measured = ()
        self._selection()
        self.video_box.setEnabled(key == "lyrics" and self.source.video is not None)
        self._sync_video()
        self.canvas.update()
        if key == "lyrics":
            self._request_preview()
        else:
            self._status()

    def _request_preview(self):
        clip = page_clip(self.source.track, self.pages[self.page], self.appearance, self.draft, self.canvas.output)
        self.slot.show(("layout-page", value_signature(clip)), lambda: clip)
        self._preview_ready()

    def _preview_ready(self):
        if self.slot.ready:
            self.canvas.preview = self.slot
            self.canvas.measured = self.slot.rows
            self._selection()
            self.canvas.update()
        self._status()

    def _status(self):
        if self.view.currentData() == "lyrics" and not self.slot.ready:
            text = "正在排版…" if self.slot.loading or self.timer.isActive() else "歌词预览不可用，已显示示意图。"
        else:
            text = "框选或全选可整组拖动，双击距离可输入数值。Alt 暂停吸附，Ctrl + 滚轮缩放，空格拖动画布。"
        bind(self.status.setText, text)

    def _sync_video(self):
        """Follow the current page. Layout blocks never get a video behind them."""
        if self.video_box.isEnabled() and self.video_box.isChecked():
            image = self.video.frame(page_video_ms(self.source, self.pages[self.page]))
            if image is None:
                return  # Hold the previous page's frame instead of flashing black.
            self.canvas.background = None if image.isNull() else image
        else:
            self.canvas.background = None
        self.canvas.update()

    def _video_ready(self, ok):
        if ok:
            self._sync_video()
        elif self.video_box.isChecked():
            self.video_box.setChecked(False)
            bind(self.status.setText, "无法读取当前视频帧。")

    def _stop(self):
        self._invalidate()
        self.video.close()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "distance"):
            self._selection()
            self.canvas.update()
