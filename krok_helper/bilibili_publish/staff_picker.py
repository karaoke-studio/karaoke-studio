"""Joint submission (联合投稿) pieces of step 7: the collaborator picker and a collaborator's row.

The invited users confirm on Bilibili before they show as collaborators; until then the
archive is the uploader's alone. Roles (职能) come from the upload page's list for the
chosen partition.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SubtitleLabel,
    TransparentToolButton,
)

from krok_helper.localization import bind_text
from krok_helper.qfluent_compat import ModelessDialog

from .api import StaffCandidate
from .models import StaffMember
from .widgets import CONTEXT, AvatarLabel, _t, caption, field_label, palette, themed, tint

SEARCH_DELAY_MS = 350


def fill_titles(combo: ComboBox, titles: Sequence[str], current: str = "") -> None:
    """Roles in ``combo``; a ``current`` role no longer offered (another partition) stays selectable."""

    combo.blockSignals(True)
    combo.clear()
    options = list(titles)
    if current and current not in options:
        options.insert(0, current)
    for title in options:
        combo.addItem(title, userData=title)
    if current:
        combo.setCurrentIndex(options.index(current))
    elif options:
        combo.setCurrentIndex(0)
    combo.blockSignals(False)


class _CandidateRow(QWidget):
    def __init__(self, candidate: StaffCandidate, avatar: bytes, note: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 5, 12, 5)
        layout.setSpacing(10)
        self.avatar = AvatarLabel(32, self)
        self.avatar.set_avatar(candidate.name, avatar)
        layout.addWidget(self.avatar)
        name = BodyLabel(candidate.name, self)
        themed(name, lambda: f"color: {palette().text_primary if candidate.can_apply else palette().text_hint};"
                             " background: transparent;")
        layout.addWidget(name, 1)
        detail = CaptionLabel(note or (_t("已关注") if candidate.followed else f"UID {candidate.mid}"), self)
        themed(detail, lambda: f"color: {palette().text_hint}; background: transparent;")
        layout.addWidget(detail)


class StaffPickerDialog(ModelessDialog):
    """Find a user and choose their role; ``result_member`` (and ``result_face``) hold the choice."""

    def __init__(self, parent: QWidget, *, titles: Sequence[str], search: Callable[[str], list[StaffCandidate]],
                 fetch_avatars: Callable[[list], dict[str, bytes]], run: Callable[..., Any],
                 own_mid: int = 0, taken: Sequence[int] = ()) -> None:
        super().__init__(parent.window())
        self.setWindowTitle(_t("添加合作成员"))
        self.resize(480, 560)
        self._search = search
        self._fetch_avatars = fetch_avatars
        self._run = run
        self._own_mid = own_mid
        self._taken = set(taken)
        self._alive = True
        self._request = 0
        self._faces: dict[str, bytes] = {}
        self._rows: dict[int, _CandidateRow] = {}
        self._checking = False
        self.result_member: StaffMember | None = None
        self.result_face = b""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)
        root.addWidget(SubtitleLabel(self.windowTitle(), self))
        root.addWidget(caption("对方在 B 站确认邀请后才会显示为合作成员。联合投稿仅支持自制稿件。", self))
        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText(_t("输入用户名或 UID 搜索"))
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        self.search_edit.searchSignal.connect(lambda _text: self._load())
        root.addWidget(self.search_edit)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DELAY_MS)
        self._search_timer.timeout.connect(self._load)

        self.list = QListWidget(self)
        self.list.setObjectName("PublishStaffList")
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(lambda *_args: self._sync_buttons())
        self.list.itemDoubleClicked.connect(lambda _item: self._accept())
        themed(self.list, lambda: (
            f"#PublishStaffList {{ background: {palette().table_header_bg};"
            f" border: 1px solid {palette().card_border}; border-radius: 8px; padding: 4px; outline: none; }}"
            f"#PublishStaffList::item {{ border-radius: 6px; }}"
            f"#PublishStaffList::item:hover {{ background: {palette().table_row_hover}; }}"
            f"#PublishStaffList::item:selected {{ background: {tint(palette().accent_primary, 0.15)}; }}"
        ))
        root.addWidget(self.list, 1)
        self.status_label = caption("输入名字后开始搜索。", self)
        root.addWidget(self.status_label)

        role = QHBoxLayout()
        role.setSpacing(10)
        role.addWidget(field_label("职能", self))
        self.title_combo = ComboBox(self)
        self.title_combo.setMinimumWidth(180)
        fill_titles(self.title_combo, titles)
        role.addWidget(self.title_combo)
        role.addStretch(1)
        root.addLayout(role)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_button = PrimaryPushButton(_t("添加"), self)
        self.ok_button.clicked.connect(self._accept)
        cancel = PushButton(_t("取消"), self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(cancel)
        root.addLayout(buttons)
        self.finished.connect(self._closed)
        self._sync_buttons()

    def _closed(self, _code: int = 0) -> None:
        self._alive = False
        self._search_timer.stop()

    def _load(self) -> None:
        self._search_timer.stop()
        keyword = self.search_edit.text().strip()
        self._request += 1
        request = self._request
        self._checking = False
        if not keyword:
            self.list.clear()
            self.status_label.setText(_t("输入名字后开始搜索。"))
            self._sync_buttons()
            return
        self.status_label.setText(_t("正在搜索…"))

        def done(candidates: list[StaffCandidate]) -> None:
            if self._alive and request == self._request:
                self._show(candidates)

        def failed(message: str) -> None:
            if self._alive and request == self._request:
                self.status_label.setText(message)

        self._run(lambda _log: self._search(keyword), done, failed)

    def _note(self, candidate: StaffCandidate) -> str:
        if candidate.mid == self._own_mid:
            return _t("不能添加自己")
        if candidate.mid in self._taken:
            return _t("已添加")
        return "" if candidate.can_apply else _t("无法邀请")

    def _show(self, candidates: Sequence[StaffCandidate]) -> None:
        self.list.clear()
        self._rows = {}
        for candidate in candidates:
            note = self._note(candidate)
            item = QListWidgetItem(self.list)
            item.setData(Qt.ItemDataRole.UserRole, candidate)
            if note:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable & ~Qt.ItemFlag.ItemIsEnabled)
            row = _CandidateRow(candidate, self._faces.get(str(candidate.mid), b""), note, self.list)
            self._rows[candidate.mid] = row
            item.setSizeHint(row.sizeHint())
            self.list.setItemWidget(item, row)
            if not note and self.list.currentItem() is None:
                self.list.setCurrentItem(item)
        self.status_label.setText(_t("没有找到这个用户") if not candidates else "")
        self._sync_buttons()
        missing = [candidate for candidate in candidates
                   if candidate.face and str(candidate.mid) not in self._faces]
        if missing:
            request = self._request

            def done(faces: Mapping[str, bytes]) -> None:
                if not self._alive:
                    return
                self._faces.update({uid: data for uid, data in faces.items() if data})
                if request == self._request:
                    for candidate in missing:
                        data = faces.get(str(candidate.mid))
                        if data and candidate.mid in self._rows:
                            self._rows[candidate.mid].avatar.set_avatar(candidate.name, data)

            self._run(lambda _log: self._fetch_avatars(missing), done, lambda _message: None)

    def _sync_buttons(self) -> None:
        item = self.list.currentItem()
        self.ok_button.setEnabled(item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
                                  and self.title_combo.count() > 0 and not self._checking)

    def _accept(self) -> None:
        item = self.list.currentItem()
        if item is None or not item.flags() & Qt.ItemFlag.ItemIsEnabled or self._checking:
            return
        candidate: StaffCandidate = item.data(Qt.ItemDataRole.UserRole)
        if not candidate.verified:
            self._verify(candidate)
            return
        self._finish(candidate)

    def _verify(self, candidate: StaffCandidate) -> None:
        """A user from the @ search: ask the staff search, by their exact name, whether they can join."""

        self._checking = True
        request = self._request
        self.status_label.setText(_t("正在确认能否邀请…"))
        self._sync_buttons()

        def done(found: list[StaffCandidate]) -> None:
            if not self._alive or request != self._request:
                return
            self._checking = False
            match = next((user for user in found if user.mid == candidate.mid and user.verified), None)
            if match is None or not match.can_apply:
                self.status_label.setText(_t("无法邀请这位用户为合作成员。"))
                self._sync_buttons()
                return
            self.status_label.setText("")
            self._finish(match)

        def failed(message: str) -> None:
            if self._alive and request == self._request:
                self._checking = False
                self.status_label.setText(message)
                self._sync_buttons()

        self._run(lambda _log: self._search(candidate.name), done, failed)

    def _finish(self, candidate: StaffCandidate) -> None:
        title = str(self.title_combo.currentData() or self.title_combo.currentText() or "")
        self.result_member = StaffMember(candidate.mid, title, candidate.name)
        self.result_face = self._faces.get(str(candidate.mid), b"")
        self.accept()


class StaffRow(QWidget):
    """One collaborator on the page: avatar, name, role, remove."""

    titleChanged = Signal(str)
    removeRequested = Signal()

    def __init__(self, member: StaffMember, face: bytes, titles: Sequence[str],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.member = member
        layout = QHBoxLayout(self)
        layout.setContentsMargins(30, 2, 0, 2)
        layout.setSpacing(10)
        self.avatar = AvatarLabel(26, self)
        self.avatar.set_avatar(member.name, face)
        layout.addWidget(self.avatar)
        name = BodyLabel(member.name or str(member.mid), self)
        name.setToolTip(f"UID {member.mid}")
        layout.addWidget(name, 1)
        self.title_combo = ComboBox(self)
        self.title_combo.setMinimumWidth(130)
        fill_titles(self.title_combo, titles, member.title)
        self.title_combo.currentIndexChanged.connect(
            lambda _index: self.titleChanged.emit(str(self.title_combo.currentData() or "")))
        layout.addWidget(self.title_combo)
        self.remove_button = TransparentToolButton(FIF.CLOSE, self)
        self.remove_button.setFixedSize(28, 28)
        self.remove_button.setIconSize(QSize(10, 10))
        bind_text(self.remove_button.setToolTip, CONTEXT, "移除合作成员")
        self.remove_button.clicked.connect(self.removeRequested.emit)
        layout.addWidget(self.remove_button)
