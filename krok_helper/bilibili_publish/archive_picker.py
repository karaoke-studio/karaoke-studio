"""「复用历史稿件」: pick one of your recent archives to fill a new submission from.

Like the upload page's entry of the same name. Lists your own archives newest first, a
page at a time; the filter box narrows the loaded ones by title.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, PrimaryPushButton, PushButton, SearchLineEdit, SubtitleLabel

from krok_helper.qfluent_compat import ModelessDialog

from .models import ARCHIVE_KIND_SCHEDULED, ArchivePage, ArchiveSummary
from .widgets import ArchiveThumbnail, _t, caption, format_time, palette, themed, tint

PICKER_PAGE_SIZE = 30


class _ArchiveItem(QWidget):
    def __init__(self, archive: ArchiveSummary, cover: bytes, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 12, 6)
        layout.setSpacing(12)
        self.thumbnail = ArchiveThumbnail(archive.duration, self, size=QSize(96, 60))
        self.thumbnail.set_image(cover)
        layout.addWidget(self.thumbnail)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        title = BodyLabel(archive.title, self)
        title.setToolTip(archive.title)
        texts.addWidget(title)
        if archive.kind == ARCHIVE_KIND_SCHEDULED and archive.dtime:
            when = _t("定时 {time}", time=format_time(archive.dtime))
        elif archive.ptime:
            when = _t("发布于 {time}", time=format_time(archive.ptime))
        else:
            when = ""
        detail = CaptionLabel(" · ".join(part for part in (when, archive.bvid) if part), self)
        themed(detail, lambda: f"color: {palette().text_hint}; background: transparent;")
        texts.addWidget(detail)
        layout.addLayout(texts, 1)


class ArchivePickerDialog(ModelessDialog):
    """``result_archive`` holds the chosen archive after ``exec()`` returns true."""

    def __init__(self, parent: QWidget, *, load: Callable[[int], ArchivePage],
                 fetch_covers: Callable[[list[str]], Mapping[str, bytes]], run: Callable[..., Any],
                 own_mid: int, covers: dict[str, bytes] | None = None) -> None:
        super().__init__(parent.window())
        self.setWindowTitle(_t("复用历史稿件"))
        self.resize(560, 620)
        self._load_page = load
        self._fetch_covers = fetch_covers
        self._run = run
        self._own_mid = own_mid
        self._covers = covers if covers is not None else {}
        self._archives: list[ArchiveSummary] = []
        self._seen = 0  # archives the server listed so far, others' joint submissions included
        self._page = 0
        self._total = 0
        self._loading = False
        self._alive = True
        self.result_archive: ArchiveSummary | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)
        root.addWidget(SubtitleLabel(self.windowTitle(), self))
        root.addWidget(caption("用所选稿件的标题、分区、标签、简介和发布设置填写投稿；已添加的视频和封面会保留。", self))
        self.filter_edit = SearchLineEdit(self)
        self.filter_edit.setPlaceholderText(_t("按标题筛选已加载的稿件"))
        self.filter_edit.textChanged.connect(lambda _text: self._render())
        root.addWidget(self.filter_edit)

        self.list = QListWidget(self)
        self.list.setObjectName("PublishArchivePickerList")
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(lambda *_args: self._sync_buttons())
        self.list.itemDoubleClicked.connect(lambda _item: self._accept())
        themed(self.list, lambda: (
            f"#PublishArchivePickerList {{ background: {palette().table_header_bg};"
            f" border: 1px solid {palette().card_border}; border-radius: 8px; padding: 4px; outline: none; }}"
            f"#PublishArchivePickerList::item {{ border-radius: 6px; }}"
            f"#PublishArchivePickerList::item:hover {{ background: {palette().table_row_hover}; }}"
            f"#PublishArchivePickerList::item:selected {{ background: {tint(palette().accent_primary, 0.15)}; }}"
        ))
        root.addWidget(self.list, 1)

        status = QHBoxLayout()
        self.status_label = caption("", self)
        status.addWidget(self.status_label, 1)
        self.more_button = PushButton(_t("加载更多"), self)
        self.more_button.clicked.connect(self._load_more)
        self.more_button.hide()
        status.addWidget(self.more_button)
        root.addLayout(status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_button = PrimaryPushButton(_t("使用这个稿件"), self)
        self.ok_button.clicked.connect(self._accept)
        cancel = PushButton(_t("取消"), self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(cancel)
        root.addLayout(buttons)
        self.finished.connect(self._closed)
        self._sync_buttons()
        self._load_more()

    def _closed(self, _code: int = 0) -> None:
        self._alive = False

    def _load_more(self) -> None:
        if self._loading:
            return
        self._loading = True
        page = self._page + 1
        self.more_button.setEnabled(False)
        self.status_label.setText(_t("正在加载稿件…"))

        def done(result: ArchivePage) -> None:
            if not self._alive:
                return
            self._loading = False
            self._page = page
            self._total = result.total
            known = {archive.aid for archive in self._archives}
            # The list also has others' joint submissions you are part of; only your own can be reused.
            self._archives += [archive for archive in result.items
                               if archive.editable_by(self._own_mid) and archive.aid not in known]
            self._seen += len(result.items)
            self._render()
            self._load_covers([archive.cover for archive in result.items])

        def failed(message: str) -> None:
            if self._alive:
                self._loading = False
                self.status_label.setText(message)
                self.more_button.setEnabled(True)
                self.more_button.setVisible(True)

        self._run(lambda _log: self._load_page(page), done, failed)

    def _has_more(self) -> bool:
        return self._seen < self._total

    def _render(self) -> None:
        keyword = self.filter_edit.text().strip().casefold()
        current = self.list.currentItem()
        selected = current.data(Qt.ItemDataRole.UserRole).aid if current is not None else 0
        self.list.clear()
        shown = [archive for archive in self._archives if keyword in archive.title.casefold()]
        for archive in shown:
            item = QListWidgetItem(self.list)
            item.setData(Qt.ItemDataRole.UserRole, archive)
            widget = _ArchiveItem(archive, self._covers.get(archive.cover, b""), self.list)
            item.setSizeHint(widget.sizeHint())
            self.list.setItemWidget(item, widget)
            if archive.aid == selected:
                self.list.setCurrentItem(item)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)  # the selected archive is filtered out, or nothing was selected yet
        if not self._loading:
            if not self._archives:
                self.status_label.setText(_t("还没有可以复用的稿件。"))
            elif not shown:
                self.status_label.setText(_t("已加载的稿件里没有匹配的标题。"))
            else:
                self.status_label.setText(_t("已加载 {count} 个稿件", count=len(self._archives)))
        self.more_button.setVisible(self._has_more())
        self.more_button.setEnabled(not self._loading)
        self._sync_buttons()

    def _load_covers(self, urls: Sequence[str]) -> None:
        wanted = [url for url in dict.fromkeys(urls) if url and url not in self._covers]
        if not wanted:
            return

        def done(images: Mapping[str, bytes]) -> None:
            self._covers.update({url: data for url, data in images.items() if data})
            if not self._alive:
                return
            for row in range(self.list.count()):
                archive = self.list.item(row).data(Qt.ItemDataRole.UserRole)
                data = images.get(archive.cover)
                widget = self.list.itemWidget(self.list.item(row))
                if data and widget is not None:
                    widget.thumbnail.set_image(data)

        self._run(lambda _log: self._fetch_covers(wanted), done, lambda _message: None)

    def _sync_buttons(self) -> None:
        self.ok_button.setEnabled(self.list.currentItem() is not None)

    def _accept(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        self.result_archive = item.data(Qt.ItemDataRole.UserRole)
        self.accept()
