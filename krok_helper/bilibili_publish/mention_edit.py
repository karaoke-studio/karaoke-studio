"""Description editor of step 7 that can @ Bilibili users.

Typing ``@`` and part of a name asks the page (through :attr:`MentionTextEdit.mentionSearch`)
for matching users; picking one writes ``@name `` and remembers the user's uid. When the
archive is sent, every ``@name`` of a remembered user becomes a real @ (``desc_v2``); the
editor colours those so it is clear which ones link and which stay plain text.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from PyQt6.QtCore import QPoint, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QSyntaxHighlighter, QTextCharFormat
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, PlainTextEdit

from .api import MentionUser
from .models import mention_pattern, mentioned_names
from .widgets import AvatarLabel, _t, palette, themed, tint

AVATAR_SIZE = 28
MENTION_QUERY_MAX = 20  # Bilibili names are at most 16 characters; longer runs are not a name
SEARCH_DELAY_MS = 250


def mention_query(text: str, cursor: int) -> tuple[int, str] | None:
    """``(position of the @, keyword)`` when ``cursor`` ends an ``@keyword`` being typed in ``text``."""

    at = text.rfind("@", 0, cursor)
    if at < 0:
        return None
    keyword = text[at + 1:cursor]
    if not keyword or len(keyword) > MENTION_QUERY_MAX or any(ch.isspace() or ch == "@" for ch in keyword):
        return None
    return at, keyword


def format_fans(fans: int) -> str:
    return f"{fans / 10000:.1f}w" if fans >= 10000 else str(max(0, fans))


class _MentionHighlighter(QSyntaxHighlighter):
    def __init__(self, editor: "MentionTextEdit") -> None:
        super().__init__(editor.document())
        self._editor = editor

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        known = self._editor.known_mentions()
        if not known or "@" not in text:
            return
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(palette().accent_primary))
        fmt.setFontWeight(QFont.Weight.DemiBold)
        for match in mention_pattern(known).finditer(text):
            self.setFormat(match.start(), match.end() - match.start(), fmt)


class _MentionRow(QWidget):
    def __init__(self, user: MentionUser, avatar: bytes = b"", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 10, 4)
        layout.setSpacing(10)
        self.avatar = AvatarLabel(AVATAR_SIZE, self)
        self.avatar.set_avatar(user.name, avatar)
        layout.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignVCenter)
        name = BodyLabel(user.name, self)
        themed(name, lambda: f"color: {palette().text_primary}; background: transparent;")
        layout.addWidget(name, 1)
        parts = [_t("已关注")] if user.followed else []
        parts.append(_t("粉丝 {count}", count=format_fans(user.fans)))
        detail = CaptionLabel(" · ".join(parts), self)
        themed(detail, lambda: f"color: {palette().text_hint}; background: transparent;")
        layout.addWidget(detail, 0)


class MentionPopup(QFrame):
    """Matching users under the text cursor; it never takes the keyboard from the editor."""

    chosen = Signal(object)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setObjectName("PublishMentionPopup")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._rows: dict[str, _MentionRow] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.list = QListWidget(self)
        self.list.setObjectName("PublishMentionList")
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(lambda item: self.chosen.emit(item.data(Qt.ItemDataRole.UserRole)))
        layout.addWidget(self.list)
        self.hint = CaptionLabel(self)
        self.hint.setContentsMargins(10, 6, 10, 6)
        layout.addWidget(self.hint)
        self.setFixedWidth(300)
        themed(self, lambda: (
            f"#PublishMentionPopup {{ background: {palette().card_bg}; border: 1px solid {palette().card_border};"
            " border-radius: 8px; }"
            f"#PublishMentionList {{ background: transparent; outline: none; }}"
            f"#PublishMentionList::item {{ border-radius: 6px; }}"
            f"#PublishMentionList::item:hover {{ background: {palette().table_row_hover}; }}"
            f"#PublishMentionList::item:selected {{ background: {tint(palette().accent_primary, 0.15)}; }}"
            f"QLabel {{ color: {palette().text_hint}; background: transparent; }}"
        ))

    def set_users(self, users: Sequence[MentionUser], hint: str = "",
                  avatars: Mapping[str, bytes] | None = None) -> None:
        self.list.clear()
        self._rows = {}
        for user in users:
            item = QListWidgetItem(self.list)
            item.setData(Qt.ItemDataRole.UserRole, user)
            row = _MentionRow(user, (avatars or {}).get(user.uid, b""), self.list)
            self._rows[user.uid] = row
            item.setSizeHint(row.sizeHint())
            self.list.setItemWidget(item, row)
        if users:
            self.list.setCurrentRow(0)
        self.list.setVisible(bool(users))
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        rows = sum(self.list.sizeHintForRow(index) for index in range(min(len(users), 8)))
        self.list.setFixedHeight(rows + 4 if users else 0)
        self.adjustSize()

    def set_avatar(self, user: MentionUser, data: bytes) -> None:
        row = self._rows.get(user.uid)
        if row is not None and data:
            row.avatar.set_avatar(user.name, data)

    def current_user(self) -> MentionUser | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def step(self, offset: int) -> None:
        count = self.list.count()
        if count:
            self.list.setCurrentRow((self.list.currentRow() + offset) % count)

    def show_at(self, point: QPoint) -> None:
        screen = QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            point.setX(max(area.left(), min(point.x(), area.right() - self.width())))
            if point.y() + self.height() > area.bottom():
                point.setY(point.y() - self.height() - 28)  # above the line instead
        self.move(point)
        self.show()
        self.raise_()


class MentionTextEdit(PlainTextEdit):
    """``PlainTextEdit`` with an @ picker; :meth:`mentions` gives the @ users to send."""

    mentionSearch = Signal(str)
    knownMentionsChanged = Signal()
    # Users shown without a picture yet; the page fetches their faces and calls set_avatars.
    avatarsNeeded = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._known: dict[str, str] = {}
        self._avatars: dict[str, bytes] = {}  # uid → face, kept for later searches
        self._shown: list[MentionUser] = []
        self._query: tuple[int, str] | None = None
        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self._dismiss_if_unfocused)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DELAY_MS)
        self._search_timer.timeout.connect(self._emit_search)
        self.popup = MentionPopup(self)
        self.popup.chosen.connect(self.choose)
        from krok_helper.theme_workbench import theme

        self._highlighter = _MentionHighlighter(self)
        theme.changed.connect(self._refresh_mention_colors)
        self.textChanged.connect(self._update_query)
        self.cursorPositionChanged.connect(self._update_query)

    # -- mentions ------------------------------------------------------------

    def _refresh_mention_colors(self) -> None:
        if self._known:
            from krok_helper.theme_workbench import schedule_theme_refresh

            schedule_theme_refresh(self, self._highlighter.rehighlight)

    def known_mentions(self) -> dict[str, str]:
        return dict(self._known)

    def set_known_mentions(self, mentions: Mapping[str, str]) -> None:
        """Users whose ``@name`` links (name → uid); replaces the previous ones."""

        self._known = {str(name): str(uid) for name, uid in mentions.items() if name and uid}
        self._highlighter.rehighlight()

    def remember_mentions(self, mentions: Mapping[str, str]) -> None:
        if mentions:
            self._known.update({str(name): str(uid) for name, uid in mentions.items() if name and uid})
            self._highlighter.rehighlight()

    def mentions(self) -> dict[str, str]:
        """The @ users written in the text now: name → uid."""

        return {name: self._known[name] for name in mentioned_names(self.toPlainText(), self._known)}

    def begin_mention(self) -> None:
        """Start an @ at the cursor, as the 「@」 button does."""

        cursor = self.textCursor()
        before = self.toPlainText()[:cursor.position()]
        cursor.insertText("@" if not before or before[-1].isspace() else " @")
        self.setTextCursor(cursor)
        self.setFocus()

    def choose(self, user: MentionUser | None) -> None:
        """Replace the ``@keyword`` being typed with ``@name `` and remember the user."""

        query = self._query
        self.close_popup()
        if user is None or query is None:
            return
        at, keyword = query
        cursor = self.textCursor()
        cursor.setPosition(at)
        cursor.setPosition(at + 1 + len(keyword), cursor.MoveMode.KeepAnchor)
        self._known[user.name] = user.uid
        cursor.insertText(f"@{user.name} ")
        self.setTextCursor(cursor)
        self._highlighter.rehighlight()
        self.knownMentionsChanged.emit()

    # -- search --------------------------------------------------------------

    def show_mention_results(self, keyword: str, users: Sequence[MentionUser]) -> None:
        """Results of a :attr:`mentionSearch`; ignored once the user typed on."""

        if self._query is None or self._query[1] != keyword or not self.hasFocus():
            return
        self._shown = list(users)
        self.popup.set_users(users, "" if users else _t("没有找到这个用户"), self._avatars)
        rect = self.cursorRect()
        self.popup.show_at(self.viewport().mapToGlobal(QPoint(rect.left(), rect.bottom() + 6)))
        missing = [user for user in users if user.face and user.uid not in self._avatars]
        if missing:
            self.avatarsNeeded.emit(missing)

    def set_avatars(self, faces: Mapping[str, bytes]) -> None:
        """Faces fetched for :attr:`avatarsNeeded` (uid → image); rows still shown pick them up."""

        self._avatars.update({uid: data for uid, data in faces.items() if data})
        for user in self._shown:
            if user.uid in faces:
                self.popup.set_avatar(user, faces[user.uid])

    def close_popup(self) -> None:
        self._search_timer.stop()
        self.popup.hide()

    def _update_query(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        query = None if cursor.hasSelection() else mention_query(block.text(), cursor.positionInBlock())
        if query is not None:
            query = (block.position() + query[0], query[1])
        if query == self._query:
            return
        self._query = query
        if query is None:
            self.close_popup()
        else:
            self._search_timer.start()

    def _emit_search(self) -> None:
        if self._query is not None:
            self.mentionSearch.emit(self._query[1])

    # -- events --------------------------------------------------------------

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.popup.isVisible():
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self.popup.step(-1 if key == Qt.Key.Key_Up else 1)
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab) and self.popup.current_user() is not None:
                self.choose(self.popup.current_user())
                return
            if key == Qt.Key.Key_Escape:
                self.close_popup()
                return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        # A click on the list arrives after focus left; let it land first.
        self._dismiss_timer.start(200)

    def _dismiss_if_unfocused(self) -> None:
        if not self.hasFocus() and not self.popup.underMouse():
            self.close_popup()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.close_popup()
        super().hideEvent(event)
