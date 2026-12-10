"""Step 7 topic (话题) picker; a topic with a mission is a Bilibili activity (活动).

Like the upload page, it opens on the topics suggested for the chosen partition and
title and can search all topics. Joining an activity is what makes an archive count
for it: the activity's name alone as a tag does not.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SubtitleLabel,
)

from krok_helper.qfluent_compat import ModelessDialog

from .api import Topic
from .widgets import _t, caption, palette, themed, tint

ACTIVITY_COLOR = "#F07D3C"
STAFF_COLOR = "#2E9E6A"
SEARCH_DELAY_MS = 350


def _badge(text: str, color: str, parent: QWidget) -> CaptionLabel:
    badge = CaptionLabel(text, parent)
    badge.setStyleSheet(f"color: {color}; background: {tint(color, 0.12)}; border-radius: 4px; padding: 1px 6px;")
    return badge


class _TopicRow(QWidget):
    def __init__(self, topic: Topic, parent: QWidget | None = None, *, unlocks_staff: bool = False) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(8)
        name = BodyLabel(f"#{topic.name}", self)
        themed(name, lambda: f"color: {palette().text_primary}; background: transparent; font-weight: 600;")
        head.addWidget(name)
        if topic.is_activity:
            head.addWidget(_badge(topic.activity or _t("活动"), ACTIVITY_COLOR, self))
        self.staff_badge: CaptionLabel | None = None
        if unlocks_staff:
            self.staff_badge = _badge(_t("可联合投稿"), STAFF_COLOR, self)
            head.addWidget(self.staff_badge)
        head.addStretch(1)
        layout.addLayout(head)
        detail = " · ".join(part for part in (topic.activity_detail if topic.is_activity else "",
                                              topic.description) if part)
        if detail:
            label = CaptionLabel(detail, self)
            label.setWordWrap(True)
            themed(label, lambda: f"color: {palette().text_hint}; background: transparent;")
            layout.addWidget(label)


class TopicPickerDialog(ModelessDialog):
    """Pick one topic; ``result_topic`` is the choice, ``None`` for none."""

    def __init__(self, parent: QWidget, *, current: Topic | None,
                 recommend: Callable[[], list[Topic]], search: Callable[[str], list[Topic]],
                 run: Callable[..., Any], staff_unlocks: Callable[[Topic], bool] | None = None) -> None:
        """``staff_unlocks`` marks the activities that open joint submissions (联合投稿) for the archive."""

        super().__init__(parent.window())
        self.setWindowTitle(_t("参与话题或活动"))
        self.resize(560, 600)
        self._run = run
        self._recommend = recommend
        self._search = search
        self._staff_unlocks = staff_unlocks
        self._alive = True
        self._request = 0
        self._recommended: list[Topic] | None = None
        self.result_topic: Topic | None = current

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)
        root.addWidget(SubtitleLabel(self.windowTitle(), self))
        root.addWidget(caption(
            "带橙色标记的是 B 站活动，选择后稿件才会参加活动；每个稿件只能参与一个话题。", self))
        if staff_unlocks is not None:
            root.addWidget(caption("带「可联合投稿」标记的活动可以让本稿件发起联合投稿，名单由 B 站随活动调整。", self))
        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText(_t("搜索话题或活动"))
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        self.search_edit.searchSignal.connect(lambda _text: self._load())
        self.search_edit.clearSignal.connect(self._load)
        root.addWidget(self.search_edit)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DELAY_MS)
        self._search_timer.timeout.connect(self._load)

        self.list = QListWidget(self)
        self.list.setObjectName("PublishTopicList")
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setSpacing(2)
        self.list.itemDoubleClicked.connect(lambda _item: self._accept())
        self.list.currentItemChanged.connect(lambda *_args: self._sync_buttons())
        themed(self.list, lambda: (
            f"#PublishTopicList {{ background: {palette().table_header_bg};"
            f" border: 1px solid {palette().card_border}; border-radius: 8px; padding: 4px; outline: none; }}"
            f"#PublishTopicList::item {{ border-radius: 6px; }}"
            f"#PublishTopicList::item:hover {{ background: {palette().table_row_hover}; }}"
            f"#PublishTopicList::item:selected {{ background: {tint(palette().accent_primary, 0.15)}; }}"
        ))
        root.addWidget(self.list, 1)
        self.status_label = caption("", self)
        root.addWidget(self.status_label)

        buttons = QHBoxLayout()
        self.clear_button = PushButton(_t("不参与话题"), self)
        self.clear_button.clicked.connect(self._clear)
        self.clear_button.setEnabled(current is not None)
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        self.ok_button = PrimaryPushButton(_t("确定"), self)
        self.ok_button.clicked.connect(self._accept)
        cancel = PushButton(_t("取消"), self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(cancel)
        root.addLayout(buttons)
        self.finished.connect(self._closed)
        self._current = current
        self._sync_buttons()
        self._load()

    def _closed(self, _code: int = 0) -> None:
        self._alive = False
        self._search_timer.stop()

    def _load(self) -> None:
        self._search_timer.stop()
        keyword = self.search_edit.text().strip()
        if not keyword and self._recommended is not None:
            self._show(self._recommended, keyword)
            return
        self._request += 1
        request = self._request
        self.status_label.setText(_t("正在搜索话题…") if keyword else _t("正在获取推荐话题…"))

        def done(topics: list[Topic]) -> None:
            if not self._alive or request != self._request:
                return
            if not keyword:
                self._recommended = list(topics)
            self._show(topics, keyword)

        def failed(message: str) -> None:
            if self._alive and request == self._request:
                self.status_label.setText(message)

        self._run(lambda _log: self._search(keyword) if keyword else self._recommend(), done, failed)

    def _show(self, topics: Sequence[Topic], keyword: str) -> None:
        self.list.clear()
        current_id = self._current.id if self._current is not None else 0
        for topic in topics:
            item = QListWidgetItem(self.list)
            item.setData(Qt.ItemDataRole.UserRole, topic)
            unlocks = self._staff_unlocks is not None and topic.is_activity and self._staff_unlocks(topic)
            row = _TopicRow(topic, self.list, unlocks_staff=unlocks)
            item.setSizeHint(row.sizeHint())
            self.list.setItemWidget(item, row)
            if topic.id == current_id:
                self.list.setCurrentItem(item)
        if not topics:
            text = _t("没有找到相关话题") if keyword else _t("这个分区暂时没有推荐话题，可以搜索话题或活动名称。")
        else:
            text = _t("搜索结果") if keyword else _t("根据分区和标题推荐")
        self.status_label.setText(text)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.ok_button.setEnabled(self.list.currentItem() is not None)

    def _clear(self) -> None:
        self.result_topic = None
        self.accept()

    def _accept(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        self.result_topic = item.data(Qt.ItemDataRole.UserRole)
        self.accept()
