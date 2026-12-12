"""「复用历史稿件」: pick one of your recent archives to fill a new submission from.

Like the upload page's entry of the same name. Lists your own archives newest first and
loads the next page of the current search when the list is scrolled to its end.
Once the archive is loaded, ``ArchiveReuseDialog`` lets the user
tick which of its fields to fill in, as the upload page does.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Collection, Mapping, Sequence

from PyQt6.QtCore import QEvent, QSize, Qt, QTimer
from PyQt6.QtWidgets import QAbstractItemView, QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    PrimaryPushButton,
    PushButton,
    SubtitleLabel,
)

from krok_helper.qfluent_compat import ModelessDialog

from .models import ARCHIVE_KIND_SCHEDULED, ArchivePage, ArchiveSummary
from .widgets import ArchiveSearchBox, ArchiveThumbnail, _t, caption, format_time, palette, themed, tint

PICKER_PAGE_SIZE = 30
# Start loading the next page this close to the end of the list.
LOAD_AHEAD_PX = 120

# What 「复用历史稿件」 can fill in, in the order the form shows it. Stable keys: the
# preferences remember the ones the user leaves unticked.
REUSE_TITLE = "title"
REUSE_COPYRIGHT = "copyright"
REUSE_PARTITION = "partition"
REUSE_TAGS = "tags"
REUSE_TOPIC = "topic"
REUSE_DESC = "desc"
REUSE_DYNAMIC = "dynamic"
REUSE_SETTINGS = "settings"
REUSE_FIELDS = (REUSE_TITLE, REUSE_COPYRIGHT, REUSE_PARTITION, REUSE_TAGS, REUSE_TOPIC, REUSE_DESC,
                REUSE_DYNAMIC, REUSE_SETTINGS)
# How much of a long description or post the field list previews.
REUSE_PREVIEW_CHARS = 120


@dataclass(frozen=True)
class ReuseField:
    """One field the archive can fill in: its key, the form's name for it, and the archive's value."""

    key: str
    label: str
    value: str


def preview_text(text: str, limit: int = REUSE_PREVIEW_CHARS) -> str:
    text = " ".join(line.strip() for line in text.splitlines() if line.strip())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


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

    def __init__(self, parent: QWidget, *, load: Callable[[int, str], ArchivePage],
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
        self._failed = False  # a page failed: wait for 重试 instead of retrying on every scroll
        self._alive = True
        self.result_archive: ArchiveSummary | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)
        root.addWidget(SubtitleLabel(self.windowTitle(), self))
        root.addWidget(caption("选好稿件后，勾选要复用的标题、分区、标签、简介等内容；已添加的视频和封面会保留。", self))
        self.filter_edit = ArchiveSearchBox(self)
        self.filter_edit.keywordChanged.connect(self._search)
        root.addWidget(self.filter_edit)

        self.list = QListWidget(self)
        self.list.setObjectName("PublishArchivePickerList")
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)  # LOAD_AHEAD_PX is in pixels
        self.list.currentItemChanged.connect(lambda *_args: self._sync_buttons())
        self.list.itemDoubleClicked.connect(lambda _item: self._accept())
        # Checked from the event loop, never inside these signals: they also fire while _render
        # rebuilds the rows, and loading a page from there would rebuild them mid-rebuild.
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(0)
        self._check_timer.timeout.connect(self._maybe_load_more)
        self.list.verticalScrollBar().valueChanged.connect(lambda _value: self._check_timer.start())
        self.list.verticalScrollBar().rangeChanged.connect(lambda *_range: self._check_timer.start())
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
        self.more_button = PushButton(_t("重试"), self)  # only after a page failed to load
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

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._check_timer.start()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "status_label"):
            self._refresh_status()

    def _closed(self, _code: int = 0) -> None:
        self._alive = False
        self._check_timer.stop()

    def _search(self) -> None:
        if not self._alive:
            return
        self._archives.clear()
        self.list.clear()
        self._page = self._seen = self._total = 0
        self._loading = False
        self._load_more()

    def _load_more(self) -> None:
        if self._loading:
            return
        self._loading = True
        page = self._page + 1
        revision = self.filter_edit.revision
        keyword = self.filter_edit.keyword
        self._failed = False
        self.more_button.hide()
        self._refresh_status()

        def done(result: ArchivePage) -> None:
            if not self._alive or revision != self.filter_edit.revision:
                return
            self._loading = False
            self._page = page
            self._total = result.total
            known = {archive.aid for archive in self._archives}
            # Others' joint submissions you are part of cannot be reused; the caller normally leaves them out.
            self._archives += [archive for archive in result.items
                               if archive.editable_by(self._own_mid) and archive.aid not in known]
            if not result.items:
                self._total = self._seen  # the server ran out early; stop asking
            self._seen += len(result.items)
            self._render()
            self._load_covers([archive.cover for archive in result.items])
            self._check_timer.start()  # a short page may leave the list without a scroll bar

        def failed(message: str) -> None:
            if self._alive and revision == self.filter_edit.revision:
                self._loading = False
                self._failed = True
                self.status_label.setText(message)
                self.more_button.setVisible(True)

        self._run(lambda _log: self._load_page(page, keyword), done, failed)

    def _has_more(self) -> bool:
        return self._seen < self._total

    def _maybe_load_more(self) -> None:
        """Load the next page once the list is scrolled near its end, or does not fill the view yet."""

        bar = self.list.verticalScrollBar()
        if not self.list.isVisible():
            return  # without its real size the list always looks unfilled; showEvent checks again
        # Rows just added are laid out later; a stale scroll range would read as "at the end"
        # and pull in every page at once.
        self.list.doItemsLayout()
        near_end = bar.value() >= bar.maximum() - LOAD_AHEAD_PX
        if self._alive and not self._loading and not self._failed and self._has_more() and near_end:
            self._load_more()

    def _render(self) -> None:
        current = self.list.currentItem()
        selected = current.data(Qt.ItemDataRole.UserRole).aid if current is not None else 0
        bar = self.list.verticalScrollBar()
        position = bar.value()  # appending a page keeps the reader where they were
        self.list.clear()
        for archive in self._archives:
            item = QListWidgetItem(self.list)
            item.setData(Qt.ItemDataRole.UserRole, archive)
            widget = _ArchiveItem(archive, self._covers.get(archive.cover, b""), self.list)
            item.setSizeHint(widget.sizeHint())
            self.list.setItemWidget(item, widget)
            if archive.aid == selected:
                self.list.setCurrentItem(item)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        self.list.doItemsLayout()
        bar.setValue(position)
        self._refresh_status()
        self.more_button.setVisible(self._failed)
        self._sync_buttons()

    def _refresh_status(self) -> None:
        if self._failed:
            return  # keep the server's message
        if self._loading:
            self.status_label.setText(_t("正在加载稿件…"))
        elif self._archives:
            self.status_label.setText(_t("已加载 {count} / {total} 个稿件", count=len(self._archives),
                                         total=max(self._total, len(self._archives))))
        else:
            self.status_label.setText(_t("没有找到匹配的稿件") if self.filter_edit.keyword else _t("还没有可以复用的稿件。"))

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


class ArchiveReuseDialog(ModelessDialog):
    """Tick which of a loaded archive's fields fill the submission form.

    Every field starts ticked except those in ``skipped``. ``selected_fields`` holds the
    ticked keys after ``exec()`` returns true.
    """

    def __init__(self, parent: QWidget, *, title: str, fields: Sequence[ReuseField],
                 skipped: Collection[str] = ()) -> None:
        super().__init__(parent.window())
        self.setWindowTitle(_t("复用历史稿件"))
        self.resize(520, 560)
        self.selected_fields: tuple[str, ...] = ()
        self.checks: dict[str, CheckBox] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)
        root.addWidget(SubtitleLabel(self.windowTitle(), self))
        heading = BodyLabel(_t("稿件「{title}」", title=title), self)
        heading.setWordWrap(True)
        root.addWidget(heading)
        root.addWidget(caption("勾选的内容会替换当前填写的内容；已添加的视频和封面会保留。", self))

        rows = QVBoxLayout()
        rows.setSpacing(8)
        for field in fields:
            check = CheckBox(field.label, self)
            check.setChecked(field.key not in skipped)
            check.stateChanged.connect(lambda _state: self._sync_buttons())
            self.checks[field.key] = check
            rows.addWidget(check)
            value = CaptionLabel(field.value, self)
            value.setWordWrap(True)
            value.setContentsMargins(29, 0, 0, 4)  # under the label, past the box
            themed(value, lambda: f"color: {palette().text_hint}; background: transparent;")
            rows.addWidget(value)
        root.addLayout(rows)
        root.addStretch(1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_button = PrimaryPushButton(_t("填入"), self)
        self.ok_button.clicked.connect(self._accept)
        cancel = PushButton(_t("取消"), self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(cancel)
        root.addLayout(buttons)
        self._sync_buttons()

    def _ticked(self) -> tuple[str, ...]:
        return tuple(key for key, check in self.checks.items() if check.isChecked())

    def _sync_buttons(self) -> None:
        self.ok_button.setEnabled(bool(self._ticked()))

    def _accept(self) -> None:
        ticked = self._ticked()
        if not ticked:
            return
        self.selected_fields = ticked
        self.accept()
