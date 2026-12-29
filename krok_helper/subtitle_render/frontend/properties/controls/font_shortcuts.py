"""A switchable shortcut group above the full list in a role font menu."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidget, QListWidgetItem
from qfluentwidgets import CaptionLabel

from ..text import bind
from .menu_category_tabs import MenuGroupHeader
from .widgets import PillSelector


class FontShortcuts:
    RECENT_COUNT = 5

    def __init__(self, view, first: int, catalog: list[QListWidgetItem]) -> None:
        self.view = view
        self._first = first
        self._by_name = {item.text(): item for item in catalog}
        self.tabs = PillSelector((("recent", "最近使用"), ("star", "收藏")), view)
        self.tabs.layout().setContentsMargins(2, 4, 12, 4)
        self._header = self._insert_widget(first, self.tabs)
        self.hint = CaptionLabel(view)
        self.hint.setContentsMargins(2, 4, 12, 4)
        self._empty = self._insert_widget(first + 1, self.hint)
        self.title = MenuGroupHeader("全部字体", len(self._by_name), view)
        self._all = self._insert_widget(first + 2, self.title)
        self._all.setSizeHint(self.title.size())
        self.items: list[QListWidgetItem] = []
        self._groups: dict[str, list[str]] = {}

    @property
    def visible(self) -> bool:
        return not self._header.isHidden()

    def _insert_widget(self, row, widget):
        item = QListWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        # Insert view rows only. The menu's actions stay in combo index order.
        QListWidget.insertItem(self.view, row, item)
        self.view.setItemWidget(item, widget)
        return item

    def resize_headers(self) -> None:
        self._header.setSizeHint(self.tabs.sizeHint())
        self._empty.setSizeHint(self.hint.sizeHint())

    def reset(self, groups: dict[str, list[str]]) -> None:
        self._groups = groups
        self.tabs.set_current("recent" if groups["recent"] else "star")
        self.select_group(self.tabs.current())

    def select_group(self, key: str) -> None:
        names = self._groups[key]
        if key == "recent":
            names = names[:self.RECENT_COUNT]
        if names != [item.text() for item in self.items]:
            if self.items:
                self.view.model().removeRows(self._first + 1, len(self.items))
            # Each copy points to its original QAction, including for keyboard activation.
            self.items = [self._by_name[name].clone() for name in names]
            for row, item in enumerate(self.items, self._first + 1):
                QListWidget.insertItem(self.view, row, item)
        bind(self.hint.setText, "在「试用字体」中添加收藏" if key == "star" else "暂无最近使用的字体")
        self.resize_headers()
        self.set_filtered(False)

    def set_filtered(self, filtered: bool) -> None:
        hidden = filtered or not any(self._groups.values())
        for item in (self._header, *self.items, self._all):
            item.setHidden(hidden)
        self._empty.setHidden(hidden or bool(self.items))
