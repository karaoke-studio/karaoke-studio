"""On-demand font trials. Only explicit acceptance changes the role."""

from dataclasses import replace

from PyQt6.QtCore import QEvent, QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontDatabase
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import CheckBox, LineEdit, PrimaryPushButton, PushButton

from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.n3.font_catalog import resolve_qt_font_family
from krok_helper.subtitle_render.settings.store import SubtitleRenderSettingsStore

from ..controls.widgets import PillSelector
from ..text import bind, caption

_FIELDS = {
    ("main", "japanese"): "font_family",
    ("main", "latin"): "font_family_latin",
    ("ruby", "japanese"): "ruby_font_family",
    ("ruby", "latin"): "ruby_font_family_latin",
}


class _FontRow(QStyledItemDelegate):
    """Only visible catalog rows instantiate fonts."""

    def sizeHint(self, option, index):
        return QSize(160, 54)

    def paint(self, painter, option, index):
        browser = self.parent()
        name = index.data()
        painter.save()
        rect = option.rect.adjusted(9, 2, -9, -2)
        pal = palette()
        if browser.list.currentRow() == index.row():
            painter.fillRect(option.rect, QColor(pal.accent_subtle_bg))
        painter.setPen(QColor(pal.text_secondary))
        painter.drawText(
            QRect(rect.x(), rect.y(), rect.width(), 21),
            Qt.AlignmentFlag.AlignVCenter,
            option.fontMetrics.elidedText(name, Qt.TextElideMode.ElideRight, rect.width()),
        )
        painter.setFont(QFont(resolve_qt_font_family(name), 14))
        painter.setPen(QColor(pal.text_primary))
        painter.drawText(rect.adjusted(0, 21, 0, 0), Qt.AlignmentFlag.AlignVCenter, browser.sample)
        painter.restore()


class TypeBrowser(QWidget):
    finished = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.store = SubtitleRenderSettingsStore()
        self.canvas = None
        self.sample = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        self.search = LineEdit(self)
        bind(self.search.setPlaceholderText, "输入以筛选字体")
        self.search.setClearButtonEnabled(True)
        self.tabs = PillSelector((("all", "全部"), ("recent", "最近使用"), ("star", "收藏")), self)
        self.support = caption(CheckBox("仅显示支持当前文字类型的字体", self))
        self.list = QListWidget(self)
        self.list.setItemDelegate(_FontRow(self))
        self.list.setUniformItemSizes(True)
        self.list.setMouseTracking(True)
        self.list.setMinimumHeight(225)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        themed(self.list, lambda: f"background: {palette().shell_bg}; border: 0;")
        for widget in (self.search, self.tabs, self.support, self.list):
            layout.addWidget(widget)
        bottom = QHBoxLayout()
        self.star = PushButton("☆", self)
        self.star.setFixedWidth(40)
        bind(self.star.setToolTip, "收藏")
        self.star.clicked.connect(self._star)
        cancel = caption(PushButton("取消", self))
        cancel.clicked.connect(self.finished)
        self.apply = caption(PrimaryPushButton("应用", self))
        self.apply.clicked.connect(self._accept)
        bottom.addWidget(self.star)
        bottom.addStretch(1)
        bottom.addWidget(cancel)
        bottom.addWidget(self.apply)
        layout.addLayout(bottom)
        self._delay = QTimer(self, interval=110, singleShot=True)
        self._delay.timeout.connect(self._trial)
        self.search.textChanged.connect(self._filter)
        self.support.toggled.connect(self._filter)
        self.tabs.changed.connect(self._filter)
        self.list.currentRowChanged.connect(self._select)
        self.list.itemEntered.connect(self.list.setCurrentItem)
        self.list.itemDoubleClicked.connect(self._accept)
        for widget in self.findChildren(QWidget):
            widget.installEventFilter(self)

    def start(self, canvas, combo):
        self.stop()
        combo._refresh_font_catalog()
        self.names = [
            combo.itemText(i) for i in range(int(combo._inheritance_label is not None), combo.count())
        ]
        self.combo = combo
        self.canvas = canvas
        self.slot = canvas.subject, canvas.script
        self.sample = canvas.texts[canvas.script][int(canvas.subject == "ruby")]
        self._supported = {}
        self.data = self.store.load()
        self.tabs.set_current("all")
        self.search.clear()
        self._filter()
        self.search.setFocus()

    def stop(self):
        self._delay.stop()
        if self.canvas:
            self.canvas.cancel()
            self.canvas = None

    def _supports(self, name):
        if name not in self._supported:
            script = QFontDatabase.WritingSystem
            systems = QFontDatabase.writingSystems(resolve_qt_font_family(name))
            self._supported[name] = (
                script.Latin if self.slot[1] == "latin" else script.Japanese
            ) in systems
        return self._supported[name]

    def _filter(self):
        if not self.canvas:
            return
        key = self.tabs.current()
        names = self.names
        if key != "all":
            available = set(names)
            names = [n for n in self.data.get("role_fonts_" + key, []) if n in available]
        needle = self.search.text().strip().casefold()
        self.list.clear()
        for name in names:
            if needle in name.casefold() and (not self.support.isChecked() or self._supports(name)):
                self.list.addItem(QListWidgetItem(name))
        matched = self.list.findItems(self.combo.currentText(), Qt.MatchFlag.MatchExactly)
        self.list.setCurrentRow(self.list.row(matched[0]) if matched else 0)
        self._select()

    def _select(self):
        item = self.list.currentItem()
        self.star.setEnabled(item is not None)
        self.apply.setEnabled(item is not None)
        self.star.setText("★" if item and item.text() in self.data.get("role_fonts_star", []) else "☆")
        self._delay.start()

    def _trial(self):
        if not self.canvas:
            return
        item = self.list.currentItem()
        if item is None:
            self.canvas.cancel()
            return
        changes = {_FIELDS[self.slot]: item.text()}
        if self.slot[0] == "ruby":
            changes["ruby_font_follow_main"] = False
        self.canvas._preview_style = replace(self.canvas.role_style, **changes)
        self.canvas._request()

    def _remember(self, name, favorites):
        key = "role_fonts_star" if favorites else "role_fonts_recent"

        def merge(old):
            old = old if isinstance(old, list) else []
            names = [n for n in old if n != name]
            if not favorites or name not in old:
                names.insert(0, name)
            return names if favorites else names[:20]

        self.data[key] = self.store.update_field(key, merge)

    def _star(self):
        if item := self.list.currentItem():
            self._remember(item.text(), True)
            if self.tabs.current() == "star":
                self._filter()
            self._select()

    def _accept(self):
        item = self.list.currentItem()
        if item is not None and self.canvas:
            name = item.text()
            index = self.combo.findText(name)
            if index >= 0:
                self._remember(name, False)
                self.finished.emit()
                self.combo.setCurrentIndex(index)

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Type.KeyPress and self.canvas:
            if event.key() == Qt.Key.Key_Escape:
                self.finished.emit()
                return True
            if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return) and widget in (
                self.search,
                self.list,
            ):
                self._accept()
                return True
            if widget is self.search and event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                step = 1 if event.key() == Qt.Key.Key_Down else -1
                self.list.setCurrentRow(
                    max(0, min(self.list.count() - 1, self.list.currentRow() + step))
                )
                return True
        return super().eventFilter(widget, event)
