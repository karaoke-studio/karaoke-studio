"""Step 7, third tab: manage collections (合集) — create, edit, delete, order and fill them."""

from __future__ import annotations

import math
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from PyQt6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QCursor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
    ToolButton,
    ToolTip,
    TransparentPushButton,
    getFont,
    isDarkTheme,
)

from krok_helper.localization import bind_text
from krok_helper.qfluent_compat import ModelessDialog, ask_fluent_confirm, show_fluent_error, show_fluent_info
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.ui_kit import CardWidget

from .api import (
    ARCHIVE_STATUS_ALL,
    SEASON_MANAGER_URL,
    CaptchaRequiredError,
    Collection,
    CollectionEpisode,
    CollectionSection,
    CreatorApi,
    EditTooFrequentError,
)
from .autoscroll import enable_middle_button_scrolling
from .models import TITLE_MAX_LENGTH, ArchiveSummary
from .widgets import (
    CONTEXT,
    ArchiveSearchBox,
    ArchiveThumbnail,
    CollectionCard,
    CoverView,
    EmptyState,
    _t,
    caption,
    field_label,
    image_to_jpeg,
    palette,
    themed,
)

if TYPE_CHECKING:
    from .page import BilibiliPublishPage

__all__ = ["CollectionsPanel"]

COVER_SUFFIX = "@320w_200h_1c.jpg"
COLLECTION_TITLE_MAX = 80
COLLECTION_DESC_MAX = 200
PICKER_PAGE_SIZE = 30
# Start loading the next page this close to the end of the list.
PICKER_LOAD_AHEAD_PX = 120
_CAPTCHA = object()
_TOO_FREQUENT = object()
# Bilibili refuses a collection edit right after another (20111 「合集编辑过于频繁」): measured,
# 0.1 s apart is refused and 3 s apart goes through. Renames keep this distance, and one
# refused anyway is tried again after these waits before it is given up.
RENAME_INTERVAL = 3.0
RENAME_RETRY_WAITS = (5.0, 10.0, 20.0)


@dataclass
class _PendingRename:
    section: CollectionSection
    episode: CollectionEpisode  # as shown before this rename: put back if it fails
    title: str
    saved_order: list[int]  # the section's saved order, if another section is open by then
    retries: int = 0


def _transparent_scroll(widget: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
    scroll.viewport().setAutoFillBackground(False)
    widget.setObjectName(widget.objectName() or f"PublishScroll{id(widget)}")
    widget.setStyleSheet(f"#{widget.objectName()} {{ background: transparent; }}")
    scroll.setWidget(widget)
    return enable_middle_button_scrolling(scroll)


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()


def _guard_captcha(work: Callable[[], Any]) -> Any:
    """Run ``work``; a captcha demand becomes the ``_CAPTCHA`` marker instead of an error."""

    try:
        return work()
    except CaptchaRequiredError:
        return _CAPTCHA


class CollectionEditDialog(ModelessDialog):
    """Title, description, cover and (when editing) the 完结 flag of a collection."""

    def __init__(self, parent: QWidget, collection: Collection | None = None, cover: bytes = b"") -> None:
        super().__init__(parent.window())
        self.setWindowTitle(_t("编辑合集") if collection else _t("新建合集"))
        self.setMinimumWidth(560)
        self.cover_image = b""
        self.cover_url = collection.cover if collection else ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        layout.addWidget(SubtitleLabel(self.windowTitle(), self))

        layout.addWidget(field_label("标题", self))
        self.title_edit = LineEdit(self)
        self.title_edit.setMaxLength(COLLECTION_TITLE_MAX)
        self.title_edit.setPlaceholderText(_t("例如：动画歌曲 KTV 字幕合集"))
        self.title_edit.setText(collection.title if collection else "")
        layout.addWidget(self.title_edit)

        layout.addWidget(field_label("简介", self))
        self.desc_edit = PlainTextEdit(self)
        self.desc_edit.setFixedHeight(84)
        self.desc_edit.setPlaceholderText(_t("选填，介绍一下这个合集"))
        self.desc_edit.setPlainText(collection.desc if collection else "")
        layout.addWidget(self.desc_edit)

        layout.addWidget(field_label("封面", self))
        cover_row = QHBoxLayout()
        cover_row.setSpacing(14)
        self.cover_view = CoverView(self)
        self.cover_view.setFixedSize(240, 150)
        self.cover_view.clicked.connect(self._choose_cover)
        self.cover_view.imageDropped.connect(self._load_cover)
        self.cover_view.set_image(cover, _t("沿用现有封面") if cover else "")
        cover_row.addWidget(self.cover_view)
        side = QVBoxLayout()
        choose = PushButton(FIF.FOLDER, _t("选择图片"), self)
        choose.clicked.connect(self._choose_cover)
        side.addWidget(choose, 0, Qt.AlignmentFlag.AlignLeft)
        side.addWidget(caption("建议使用 16:10 的图片。", self))
        side.addStretch(1)
        cover_row.addLayout(side, 1)
        layout.addLayout(cover_row)

        self.end_switch = SwitchButton(self)
        self.end_switch.setOnText(_t("已完结"))
        self.end_switch.setOffText(_t("连载中"))
        self.end_switch.setChecked(bool(collection and collection.is_end))
        self.end_switch.setVisible(collection is not None)
        layout.addWidget(self.end_switch)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_button = PrimaryPushButton(_t("保存") if collection else _t("创建"), self)
        self.ok_button.clicked.connect(self._accept)
        cancel = PushButton(_t("取消"), self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def title(self) -> str:
        return self.title_edit.text().strip()

    def desc(self) -> str:
        return self.desc_edit.toPlainText().strip()

    def _accept(self) -> None:
        if not self.title():
            show_fluent_info(self, _t("请填写合集标题。"))
            return
        if not self.cover_image and not self.cover_url:
            # The creator center refuses a collection without a cover (-400).
            show_fluent_info(self, _t("请选择合集封面。"))
            return
        if len(self.desc()) > COLLECTION_DESC_MAX:
            show_fluent_info(self, _t("简介最多 {limit} 个字。", limit=COLLECTION_DESC_MAX))
            return
        self.accept()

    def _choose_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("选择封面"), "", f"{_t('图片')} (*.jpg *.jpeg *.png *.webp *.bmp)")
        if path:
            self._load_cover(Path(path))

    def _load_cover(self, path: Path) -> None:
        image = QImage(str(path))
        if image.isNull():
            show_fluent_error(self, _t("无法读取这张图片。"))
            return
        self.cover_image = image_to_jpeg(image)
        self.cover_view.set_image(self.cover_image)


class _PickerRow(QFrame):
    toggled = Signal(bool)

    def __init__(self, archive: ArchiveSummary, checked: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.archive = archive
        self.setObjectName("PublishPickerRow")
        themed(self, lambda: (
            f"#PublishPickerRow {{ background: transparent; border-bottom: 1px solid {palette().card_border}; }}"
        ))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 6, 4, 6)
        layout.setSpacing(10)
        self.check = CheckBox(self)
        self.check.setFixedWidth(26)
        self.check.setChecked(checked)
        self.check.toggled.connect(self.toggled.emit)
        layout.addWidget(self.check, 0, Qt.AlignmentFlag.AlignVCenter)
        self.thumbnail = ArchiveThumbnail(archive.duration, self, size=QSize(96, 60))
        layout.addWidget(self.thumbnail)
        column = QVBoxLayout()
        column.setSpacing(2)
        title = BodyLabel(archive.title, self)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title.setToolTip(archive.title)
        column.addWidget(title)
        detail = CaptionLabel(archive.bvid, self)
        themed(detail, lambda: f"color: {palette().text_hint}; background: transparent;")
        column.addWidget(detail)
        layout.addLayout(column, 1)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.check.setChecked(not self.check.isChecked())
        super().mouseReleaseEvent(event)


class ArchivePickerDialog(ModelessDialog):
    """Pick own archives to add to a collection; the next page loads as the list is scrolled to its end."""

    def __init__(self, panel: "CollectionsPanel", exclude: set[int]) -> None:
        super().__init__(panel.window())
        self._panel = panel
        self._exclude = exclude
        self._page = 0
        self._total = 0
        self._seen = 0  # archives the server listed so far, those already in the collection included
        self._loading = False
        self._failed = False  # a page failed: wait for 重试 instead of retrying on every scroll
        self._alive = True
        self._chosen: dict[int, str] = {}
        self._rows: list[_PickerRow] = []
        self.setWindowTitle(_t("添加稿件到合集"))
        self.resize(640, 640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)
        layout.addWidget(SubtitleLabel(self.windowTitle(), self))
        layout.addWidget(caption("已在这个合集里的稿件不会列出。稿件按选择的先后顺序加入合集末尾。", self))
        self.search_edit = ArchiveSearchBox(self)
        self.search_edit.keywordChanged.connect(self._search)
        layout.addWidget(self.search_edit)
        body = QWidget()
        body.setObjectName("PublishPickerBody")
        self.list_layout = QVBoxLayout(body)
        self.list_layout.setContentsMargins(0, 0, 6, 0)
        self.list_layout.setSpacing(0)
        self.list_layout.addStretch(1)
        self.scroll = _transparent_scroll(body)
        layout.addWidget(self.scroll, 1)
        # Checked from the event loop, never inside the scroll bar's signals, which also fire
        # while rows are being added.
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(0)
        self._check_timer.timeout.connect(self._maybe_load_more)
        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(lambda _value: self._check_timer.start())
        bar.rangeChanged.connect(lambda *_range: self._check_timer.start())
        bottom = QHBoxLayout()
        self.status = CaptionLabel(self)
        bottom.addWidget(self.status, 1)
        self.retry_button = PushButton(_t("重试"), self)
        self.retry_button.clicked.connect(self._load_more)
        self.retry_button.hide()
        bottom.addWidget(self.retry_button)
        self.ok_button = PrimaryPushButton(FIF.ADD, "", self)
        self.ok_button.clicked.connect(self.accept)
        cancel = PushButton(_t("取消"), self)
        cancel.clicked.connect(self.reject)
        bottom.addWidget(self.ok_button)
        bottom.addWidget(cancel)
        layout.addLayout(bottom)
        self.finished.connect(self._closed)
        self._refresh_ok()
        self._load_more()

    def chosen(self) -> list[tuple[int, str]]:
        return list(self._chosen.items())

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._check_timer.start()

    def _closed(self, _code: int = 0) -> None:
        self._alive = False
        self._check_timer.stop()

    def _refresh_ok(self) -> None:
        self.ok_button.setText(_t("加入所选（{count}）", count=len(self._chosen)))
        self.ok_button.setEnabled(bool(self._chosen))

    def _search(self) -> None:
        if not self._alive:
            return
        # Keep _chosen (and its insertion order) across searches.
        _clear(self.list_layout)
        self.list_layout.addStretch(1)
        self._rows.clear()
        self.scroll.verticalScrollBar().setValue(0)
        self._page = self._seen = self._total = 0
        self._loading = False
        self._load_more()

    def _has_more(self) -> bool:
        return self._seen < self._total

    def _maybe_load_more(self) -> None:
        """Load the next page once the list is scrolled near its end, or does not fill the view yet."""

        if not self._alive or self._loading or self._failed or not self._has_more() or not self.scroll.isVisible():
            return  # hidden, the list has no real size and always looks unfilled; showEvent checks again
        # Measure the rows themselves: the scroll range catches up with rows just added only later,
        # and a stale range would read as "at the end" and pull in another page at once.
        content = self.list_layout.sizeHint().height()
        bottom = self.scroll.verticalScrollBar().value() + self.scroll.viewport().height()
        if bottom >= content - PICKER_LOAD_AHEAD_PX:
            self._load_more()

    def _load_more(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._failed = False
        self.retry_button.hide()
        page = self._page + 1
        self.status.setText(_t("正在加载稿件…"))
        mid = self._panel.account_mid()
        revision = self.search_edit.revision
        keyword = self.search_edit.keyword

        def done(result) -> None:
            if not self._alive or revision != self.search_edit.revision:
                return
            self._loading = False
            self._page = page
            self._total = result.total
            self._seen += len(result.items)
            if not result.items:
                self._total = self._seen  # the server ran out early; stop asking
            listed = {row.archive.aid for row in self._rows}
            self._append([a for a in result.items
                          if a.editable_by(mid) and a.aid not in self._exclude and a.aid not in listed])
            self._check_timer.start()  # a short page may leave the list without a scroll bar

        def failed(message: str) -> None:
            if self._alive and revision == self.search_edit.revision:
                self._loading = False
                self._failed = True
                self.status.setText(message)
                self.retry_button.show()

        # Without others' joint submissions you are part of: only your own can join your collection.
        self._panel.run(
            lambda _log: self._panel.api().archives(ARCHIVE_STATUS_ALL, page, PICKER_PAGE_SIZE,
                                                    coop=False, keyword=keyword),
            done, failed,
        )

    def _append(self, archives: list[ArchiveSummary]) -> None:
        for archive in archives:
            row = _PickerRow(archive, archive.aid in self._chosen, self)
            row.toggled.connect(lambda checked, a=archive: self._toggle(a, checked))
            self.list_layout.insertWidget(len(self._rows), row)
            self._rows.append(row)
            data = self._panel.thumbnail(archive.cover)
            if data:
                row.thumbnail.set_image(data)
        self._panel.load_thumbnails([a.cover for a in archives], self._apply_thumbnails)
        if self._rows:
            self.status.setText(_t("已加载 {count} / {total} 个稿件", count=self._seen,
                                   total=max(self._total, self._seen)))
        elif not self._has_more():
            self.status.setText(_t("没有可以加入的稿件。"))

    def _apply_thumbnails(self) -> None:
        if not self._alive:
            return
        for row in self._rows:
            data = self._panel.thumbnail(row.archive.cover)
            if data:
                row.thumbnail.set_image(data)

    def _toggle(self, archive: ArchiveSummary, checked: bool) -> None:
        if checked:
            self._chosen[archive.aid] = archive.title
        else:
            self._chosen.pop(archive.aid, None)
        self._refresh_ok()


_SHADOW_SPREAD = 12
_SHADOW_EVENTS = frozenset((QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide))


def _card_shadow(size: QSize, ratio: float) -> QPixmap:
    """The soft shadow ``apply_card_shadow`` gives a card, painted once into a pixmap.

    Stacked rounded rectangles, each a little larger, fade from alpha 12 at the
    card's edge to nothing ``_SHADOW_SPREAD`` pixels out, offset 2 px downwards.
    """

    spread = _SHADOW_SPREAD
    pixmap = QPixmap(QSize(size.width() + 2 * spread, size.height() + 2 * spread) * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    card = QRectF(spread, spread + 2, size.width(), size.height())
    for step in range(spread, 0, -1):
        painter.setBrush(QColor(16, 24, 40, 1))
        painter.drawRoundedRect(card.adjusted(-step, -step, step, step), 8 + step, 8 + step)
    painter.end()
    return pixmap


_EPISODE_ACTIONS = (
    ("open", FIF.LINK, "在浏览器中打开"),
    ("up", FIF.UP, "上移"),
    ("down", FIF.DOWN, "下移"),
    ("edit", FIF.EDIT, "修改稿件"),
    ("remove", FIF.DELETE, "移出合集"),
)


class EpisodeList(QWidget):
    """A collection's episodes, painted directly: one widget however long the collection is.

    A widget per episode costs tens of milliseconds to build and about 3 ms to paint (each has
    seven stylesheet-styled children), so collections with hundreds of episodes froze the
    window while opening and stuttered while scrolling. This list paints only the visible rows
    and handles hover, clicks and tooltips of the row buttons itself. While the episodes are
    still loading it paints pulsing skeleton rows.
    """

    actionTriggered = Signal(int, str)  # episode index, action key from _EPISODE_ACTIONS
    moveRequested = Signal(int, int)  # an episode dragged from one index to another
    renameRequested = Signal(int, str)  # episode index, its new title inside the collection

    ROW_HEIGHT = 49
    EDIT_ICON = 16
    EDIT_HEIGHT = 27
    SPACING = 6
    MARGIN_RIGHT = 6
    LOADING_SLOTS = 8
    BUTTON = 30
    BUTTON_GAP = 10
    DRAG_EDGE = 48  # px from the viewport's top or bottom where a drag scrolls the list
    DRAG_SCROLL = 0.5  # px per tick per px inside that edge

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._episodes: list[CollectionEpisode] = []
        self._skeletons = 0
        self._hover: tuple[int, str] = (-1, "")
        self._pressed: tuple[int, str] | None = None
        self._icons: dict[tuple, QPixmap] = {}
        self._pulse = QTimer(self)
        self._pulse.setInterval(50)
        self._pulse.timeout.connect(self._update_skeletons)
        self._tip_timer = QTimer(self)
        self._tip_timer.setSingleShot(True)
        self._tip_timer.setInterval(300)
        self._tip_timer.timeout.connect(self._show_tip)
        self._tip: ToolTip | None = None
        # Dragging a row to reorder: the press that may become a drag, then the drag itself.
        self._drag_press: tuple[int, QPoint] | None = None
        self._drag_index = -1
        self._drag_target = -1
        self._drag_grab = 0  # px from the dragged row's top to the pointer
        self._drag_pointer = QPoint()  # global position
        self._shifts: dict[int, float] = {}  # rows gliding aside, current offset in px
        self._drag_timer = QTimer(self)
        self._drag_timer.setInterval(16)
        self._drag_timer.timeout.connect(self._drag_tick)
        # Clicking an episode's title edits it in place, as in the creator center.
        self._rename_press: int | None = None
        self._editing: CollectionEpisode | None = None
        self.editor = LineEdit(self)
        self.editor.setMaxLength(TITLE_MAX_LENGTH)
        self.editor.setFixedHeight(self.EDIT_HEIGHT)
        self.editor.hide()
        self.editor.returnPressed.connect(self.finish_editing)
        self.editor.editingFinished.connect(self.finish_editing)  # also when it loses focus
        self.editor.installEventFilter(self)
        self.empty: QWidget | None = None
        self.setMouseTracking(True)
        # Opaque: the parents (the card and its shadow backdrop) need not repaint under the list
        # on every scroll step. paintEvent fills the card colour itself.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

    # -- content -------------------------------------------------------------------------------

    def set_episodes(self, episodes: list[CollectionEpisode], *, skeletons: int = 0) -> None:
        """Show ``episodes`` (kept by reference, so reordering it in place is seen on ``refresh``)."""

        self.cancel_editing()
        self._episodes = episodes
        self._skeletons = 0 if episodes else max(0, skeletons)
        self._pressed = None
        self._rename_press = None
        self._end_drag()
        self._hide_tip()
        count = len(self._episodes) or self._skeletons
        if count:
            self.setMinimumHeight(count * self._stride() - self.SPACING)  # resizes right away
        else:
            self.setMinimumHeight(self.empty.sizeHint().height() if self.empty is not None else 0)
        self._sync_pulse()
        self._update_hover()
        self.update()

    def refresh(self) -> None:
        self._place_editor()  # a reorder may have moved the episode being edited
        self._update_hover()
        self.update()

    # -- editing an episode's title ------------------------------------------------------------

    @property
    def editing(self) -> CollectionEpisode | None:
        return self._editing

    def start_editing(self, index: int) -> None:
        if not 0 <= index < len(self._episodes) or self.dragging:
            return
        self._editing = self._episodes[index]
        self._hide_tip()
        self.editor.setText(self.episode_title(self._editing))
        self._place_editor()
        self.editor.show()
        self.editor.setFocus(Qt.FocusReason.MouseFocusReason)
        self.editor.selectAll()
        self.update(self.slot_rect(index))

    def finish_editing(self) -> None:
        episode = self._close_editor()
        if episode is None:
            return
        title = self.editor.text().strip()
        index = next((i for i, item in enumerate(self._episodes) if item.id == episode.id), -1)
        if title and index >= 0 and title != self.episode_title(episode):
            self.renameRequested.emit(index, title)

    def cancel_editing(self) -> None:
        self._close_editor()

    def _close_editor(self) -> CollectionEpisode | None:
        episode, self._editing = self._editing, None
        if episode is not None:
            self.editor.hide()  # hiding moves the focus away and fires editingFinished: ignored now
            self.update()
        return episode

    def _place_editor(self) -> None:
        if self._editing is None:
            return
        index = next((i for i, item in enumerate(self._episodes) if item.id == self._editing.id), -1)
        if index < 0:
            self.cancel_editing()
            return
        line, _detail = self._line_rects(self.slot_rect(index))
        # The edit's text starts where the title is drawn (Fluent pads it by 10 px).
        self.editor.setGeometry(line.x() - 11, line.center().y() - self.EDIT_HEIGHT // 2,
                                line.width() + 11, self.EDIT_HEIGHT)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if (watched is self.editor and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self.cancel_editing()
            return True
        return super().eventFilter(watched, event)

    def slot_rect(self, index: int) -> QRect:
        return QRect(0, index * self._stride(), max(0, self.width() - self.MARGIN_RIGHT), self.ROW_HEIGHT)

    def action_enabled(self, index: int, action: str) -> bool:
        if not 0 <= index < len(self._episodes):
            return False
        if action == "open":
            return bool(self._episodes[index].bvid)
        if action == "edit":
            episode = self._episodes[index]
            return bool(episode.bvid or episode.aid)
        if action == "up":
            return index > 0
        if action == "down":
            return index < len(self._episodes) - 1
        return action == "remove"

    def trigger(self, index: int, action: str) -> None:
        if self.action_enabled(index, action):
            self.actionTriggered.emit(index, action)

    # -- geometry ------------------------------------------------------------------------------

    def _stride(self) -> int:
        return self.ROW_HEIGHT + self.SPACING

    def _button_rect(self, row: QRect, position: int) -> QRect:
        right = row.right() - 6 - (len(_EPISODE_ACTIONS) - 1 - position) * (self.BUTTON + self.BUTTON_GAP)
        return QRect(right - self.BUTTON + 1, row.center().y() - self.BUTTON // 2 + 1, self.BUTTON, self.BUTTON)

    def _text_rect(self, row: QRect) -> QRect:
        left = row.x() + 58
        right = self._button_rect(row, 0).left() - 10
        return QRect(left, row.y(), max(0, right - left), row.height())

    def _line_rects(self, row: QRect) -> tuple[QRect, QRect]:
        """Where the episode title and, below it, the BV id and archive title are drawn."""

        text = self._text_rect(row)
        title_height = QFontMetrics(self._font("title")).height()
        detail_height = QFontMetrics(self._font("detail")).height()
        top = row.center().y() - (title_height + 1 + detail_height) // 2
        return (QRect(text.x(), top, text.width(), title_height),
                QRect(text.x(), top + title_height + 1, text.width(), detail_height))

    @staticmethod
    def episode_title(episode: CollectionEpisode) -> str:
        return episode.title or episode.archive_title

    @staticmethod
    def _detail_text(episode: CollectionEpisode) -> str:
        return " · ".join(part for part in (episode.bvid, episode.archive_title) if part)

    def _rename_rect(self, row: QRect, index: int) -> QRect:
        """The episode title as drawn, padded: hovering it offers editing, clicking it edits."""

        line, _detail = self._line_rects(row)
        width = QFontMetrics(self._font("title")).horizontalAdvance(self.episode_title(self._episodes[index]))
        width = max(40, min(width + self.EDIT_ICON + 6, line.width()))
        return QRect(line.x() - 5, line.y() - 2, width + 10, line.height() + 4)

    def _hit(self, pos) -> tuple[int, str]:
        index = pos.y() // self._stride()
        if not 0 <= index < len(self._episodes):
            return -1, ""
        row = self.slot_rect(index)
        if not row.contains(pos):
            return -1, ""
        for position, (action, _icon, _tip) in enumerate(_EPISODE_ACTIONS):
            if self._button_rect(row, position).contains(pos):
                return index, action
        if self._rename_rect(row, index).contains(pos):
            return index, "rename"
        if self._text_rect(row).contains(pos):
            return index, "title"
        return index, ""

    def _visible_rows(self, rect: QRect) -> range:
        stride = self._stride()
        count = len(self._episodes) or self._skeletons
        return range(max(0, rect.top() // stride), min(count, rect.bottom() // stride + 1))

    # -- interaction ---------------------------------------------------------------------------

    def _set_hover(self, hover: tuple[int, str]) -> None:
        if hover == self._hover:
            return
        for index in {self._hover[0], hover[0]}:
            if index >= 0:
                self.update(self.slot_rect(index))
        self._hover = hover
        self._hide_tip()
        if hover[1]:
            self._tip_timer.start()
        if self.dragging:
            return
        if hover[1] == "rename" and (self._editing is None or self._editing is not self._episodes[hover[0]]):
            self.setCursor(Qt.CursorShape.IBeamCursor)  # click to edit; it can still be dragged
        elif hover[0] >= 0 and hover[1] in ("", "title") and len(self._episodes) > 1:
            self.setCursor(Qt.CursorShape.OpenHandCursor)  # the row body can be dragged
        else:
            self.unsetCursor()

    def _update_hover(self) -> None:
        if self.underMouse():
            self._set_hover(self._hit(self.mapFromGlobal(QCursor.pos())))
        else:
            self._set_hover((-1, ""))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self.dragging:
            self._drag_pointer = event.globalPosition().toPoint()
            self._update_drag()
            return
        if self._drag_press is not None and (
                (pos - self._drag_press[1]).manhattanLength() >= QApplication.startDragDistance()):
            self._begin_drag(self._drag_press[0], self._drag_press[1], event.globalPosition().toPoint())
            return
        self._set_hover(self._hit(pos))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._set_hover((-1, ""))
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        hit = self._hit(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and self.action_enabled(*hit):
            self._pressed = hit
            self._hide_tip()
            self.update(self.slot_rect(hit[0]))
            return
        if event.button() == Qt.MouseButton.LeftButton and hit[1] == "rename":
            self._rename_press = hit[0]
        if (event.button() == Qt.MouseButton.LeftButton and hit[0] >= 0 and hit[1] in ("", "title", "rename")
                and len(self._episodes) > 1):
            self._drag_press = (hit[0], event.position().toPoint())
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_press = None
        rename, self._rename_press = self._rename_press, None
        if self.dragging:
            if event.button() == Qt.MouseButton.LeftButton:
                self._finish_drag()
            return
        if rename is not None and self._hit(event.position().toPoint()) == (rename, "rename"):
            self.start_editing(rename)
            return
        pressed, self._pressed = self._pressed, None
        if pressed is None:
            super().mouseReleaseEvent(event)
            return
        self.update(self.slot_rect(pressed[0]))
        if self._hit(event.position().toPoint()) == pressed:
            self.trigger(*pressed)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.dragging and event.key() == Qt.Key.Key_Escape:
            self._end_drag()  # put the row back
            return
        super().keyPressEvent(event)

    def moveEvent(self, event) -> None:  # noqa: N802 - the scroll area moves us when scrolling
        super().moveEvent(event)
        if self.dragging:
            self._update_drag()  # the pointer stays put while the rows move under it
        else:
            self._update_hover()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.empty is not None:
            self.empty.setGeometry(0, 0, max(0, self.width() - self.MARGIN_RIGHT), self.empty.sizeHint().height())

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.cancel_editing()
        self._pulse.stop()
        self._hide_tip()
        self._end_drag()

    # -- drag to reorder -----------------------------------------------------------------------

    @property
    def dragging(self) -> bool:
        return self._drag_index >= 0

    def _begin_drag(self, index: int, press: QPoint, pointer: QPoint) -> None:
        self._drag_press = None
        self._rename_press = None
        self.finish_editing()
        self._drag_index = self._drag_target = index
        self._drag_grab = press.y() - self.slot_rect(index).y()
        self._drag_pointer = pointer
        self._shifts = {}
        self._set_hover((-1, ""))
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.grabKeyboard()  # for Esc
        self._drag_timer.start()
        self._update_drag()

    def _dragged_top(self) -> int:
        top = self.mapFromGlobal(self._drag_pointer).y() - self._drag_grab
        return max(0, min(top, (len(self._episodes) - 1) * self._stride()))

    def _update_drag(self) -> None:
        center = self._dragged_top() + self.ROW_HEIGHT // 2
        self._drag_target = max(0, min(len(self._episodes) - 1, center // self._stride()))
        self.update()

    def _shift_for(self, index: int) -> int:
        """Where a row not being dragged goes while the dragged row hovers over ``_drag_target``."""

        source, target = self._drag_index, self._drag_target
        if source < index <= target:
            return -1
        if target <= index < source:
            return 1
        return 0

    def _drag_tick(self) -> None:
        if not self.dragging:
            self._drag_timer.stop()
            return
        viewport = self.parentWidget()
        area = viewport.parentWidget() if viewport is not None else None
        if isinstance(area, QAbstractScrollArea):
            pointer = self.mapFromGlobal(self._drag_pointer).y()
            top = -self.y()
            bottom = top + viewport.height()
            if pointer < top + self.DRAG_EDGE:
                step = -(top + self.DRAG_EDGE - pointer)
            elif pointer > bottom - self.DRAG_EDGE:
                step = pointer - (bottom - self.DRAG_EDGE)
            else:
                step = 0
            if step:
                bar = area.verticalScrollBar()
                bar.setValue(bar.value() + round(max(-40, min(40, step * self.DRAG_SCROLL))) or (1 if step > 0 else -1))
        stride = self._stride()
        moving = False
        for index in self._visible_rows(self.visibleRegion().boundingRect().adjusted(0, -stride, 0, stride)):
            goal = self._shift_for(index) * stride
            current = self._shifts.get(index, 0.0)
            if abs(goal - current) < 0.5:
                if current != goal:
                    self._shifts[index] = goal
                continue
            self._shifts[index] = current + (goal - current) * 0.35
            moving = True
        if moving:
            self.update()

    def _finish_drag(self) -> None:
        source, target = self._drag_index, self._drag_target
        self._end_drag()
        if 0 <= source != target >= 0:
            self.moveRequested.emit(source, target)

    def _end_drag(self) -> None:
        self._drag_press = None
        if not self.dragging:
            return
        self._drag_index = self._drag_target = -1
        self._shifts = {}
        self._drag_timer.stop()
        self.releaseKeyboard()
        self.unsetCursor()
        self.update()
        self._update_hover()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_pulse()

    def _tip_text(self) -> tuple[str, QRect] | None:
        index, area = self._hover
        if index < 0 or not area:
            return None
        row = self.slot_rect(index)
        episode = self._episodes[index]
        if area == "rename":
            if self._editing is not None:
                return None
            hint = _t("点击修改合集内标题")
            title = self.episode_title(episode)
            line, _detail = self._line_rects(row)
            if QFontMetrics(self._font("title")).horizontalAdvance(title) > line.width():
                hint = f"{title}\n{hint}"  # the full title, which the row cuts short
            return hint, self._rename_rect(row, index)
        if area == "title":
            line, detail = self._line_rects(row)
            text = self._detail_text(episode)
            if QFontMetrics(self._font("detail")).horizontalAdvance(text) <= detail.width():
                return None
            return text, detail
        position = next(i for i, (key, _icon, _tip) in enumerate(_EPISODE_ACTIONS) if key == area)
        return _t(_EPISODE_ACTIONS[position][2]), self._button_rect(row, position)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and self._tip and self._tip.isVisible():
            self._show_tip()

    def _show_tip(self) -> None:
        tip = self._tip_text()
        if tip is None or not self.isVisible():
            return
        text, rect = tip
        if self._tip is None:
            self._tip = ToolTip("", self.window())
            self._tip.setDuration(-1)
        self._tip.setText(text)
        corner = self.mapToGlobal(rect.topLeft())
        self._tip.move(corner.x() + rect.width() // 2 - self._tip.width() // 2, corner.y() - self._tip.height())
        self._tip.show()

    def _hide_tip(self) -> None:
        self._tip_timer.stop()
        if self._tip is not None:
            self._tip.hide()

    # -- painting ------------------------------------------------------------------------------

    def _font(self, role: str) -> QFont:
        size, weight = {"title": (14, QFont.Weight.Normal), "detail": (12, QFont.Weight.Normal),
                        "index": (12, QFont.Weight.DemiBold)}[role]
        return windows_ui_font(getFont(size, weight), device=self)

    def _icon(self, icon: FIF) -> QPixmap:
        ratio = self.devicePixelRatioF()
        key = (icon, isDarkTheme(), ratio)
        pixmap = self._icons.get(key)
        if pixmap is None:
            pixmap = icon.icon().pixmap(QSize(16, 16), ratio)
            self._icons[key] = pixmap
        return pixmap

    def _sync_pulse(self) -> None:
        if self._skeletons and not self._episodes and self.isVisible():
            self._pulse.start()
        else:
            self._pulse.stop()

    def _update_skeletons(self) -> None:
        visible = self.visibleRegion().boundingRect()
        if visible.isEmpty():
            return
        self.update(visible)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        clip = event.rect()
        painter.fillRect(clip, QColor(p.card_bg))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rows = self._visible_rows(clip)
        if self._episodes:
            fonts = {role: self._font(role) for role in ("title", "detail", "index")}
            if self.dragging:
                self._paint_drag(painter, clip, p, fonts)
            else:
                for index in rows:
                    self._paint_row(painter, index, p, fonts)
        else:
            self._paint_skeletons(painter, rows, p)
        painter.end()

    def _paint_card(self, painter: QPainter, row: QRect, background: str, p) -> None:
        painter.setPen(QColor(p.card_border))
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(QRectF(row).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

    def _paint_drag(self, painter: QPainter, clip: QRect, p, fonts: dict[str, QFont]) -> None:
        stride = self._stride()
        for index in self._visible_rows(clip.adjusted(0, -stride, 0, stride)):
            if index == self._drag_index:
                continue
            row = self.slot_rect(index).translated(0, round(self._shifts.get(index, 0.0)))
            if row.intersects(clip):
                self._paint_row(painter, index, p, fonts, rect=row, number=index + self._shift_for(index))
        # The dragged row floats above the others, numbered where it would land.
        row = self.slot_rect(self._drag_index)
        row.moveTop(self._dragged_top())
        painter.setPen(Qt.PenStyle.NoPen)
        for spread, alpha in ((6, 10), (4, 14), (2, 20)):
            painter.setBrush(QColor(16, 24, 40, alpha))
            painter.drawRoundedRect(QRectF(row).adjusted(-spread, -spread + 3, spread, spread + 3),
                                    8 + spread, 8 + spread)
        self._paint_row(painter, self._drag_index, p, fonts, rect=row, number=self._drag_target, lifted=True)

    def _paint_row(self, painter: QPainter, index: int, p, fonts: dict[str, QFont], *,
                   rect: QRect | None = None, number: int | None = None, lifted: bool = False) -> None:
        episode = self._episodes[index]
        row = rect if rect is not None else self.slot_rect(index)
        hovered = lifted or (not self.dragging and self._hover[0] == index)
        self._paint_card(painter, row, p.table_row_hover if hovered else p.card_bg, p)

        badge = QRect(row.x() + 10, row.center().y() - 11, 38, 24)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(p.table_header_bg))
        painter.drawRoundedRect(QRectF(badge), 6, 6)
        painter.setFont(fonts["index"])
        painter.setPen(QColor(p.text_secondary))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str((index if number is None else number) + 1))

        # Top: the title inside the collection (click to edit). Below: the archive's own title.
        line, detail_line = self._line_rects(row)
        title_metrics = QFontMetrics(fonts["title"])
        editing = self._editing is not None and self._editing.id == episode.id and rect is None
        if not editing:
            title = self.episode_title(episode)
            if not self.dragging and self._hover == (index, "rename") and self._editing is None:
                wash = self._rename_rect(row, index)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 15) if isDarkTheme() else QColor(0, 0, 0, 9))
                painter.drawRoundedRect(QRectF(wash), 5, 5)
                room = line.width() - self.EDIT_ICON - 6
                shown = title_metrics.elidedText(title, Qt.TextElideMode.ElideRight, room)
                icon_x = line.x() + title_metrics.horizontalAdvance(shown) + 5
                painter.setOpacity(0.6)
                painter.drawPixmap(QRect(icon_x, line.center().y() - self.EDIT_ICON // 2 + 1,
                                         self.EDIT_ICON, self.EDIT_ICON), self._icon(FIF.EDIT))
                painter.setOpacity(1.0)
            else:
                shown = title_metrics.elidedText(title, Qt.TextElideMode.ElideRight, line.width())
            painter.setFont(fonts["title"])
            painter.setPen(QColor(p.text_primary))
            painter.drawText(line, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown)
        detail_metrics = QFontMetrics(fonts["detail"])
        painter.setFont(fonts["detail"])
        painter.setPen(QColor(p.text_hint))
        painter.drawText(detail_line, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         detail_metrics.elidedText(self._detail_text(episode), Qt.TextElideMode.ElideRight,
                                                   detail_line.width()))

        dark = isDarkTheme()
        for position, (action, icon, _tip) in enumerate(_EPISODE_ACTIONS):
            button = self._button_rect(row, position)
            enabled = self.action_enabled(index, action)
            pressed = self._pressed == (index, action)
            if enabled and not self.dragging and (pressed or self._hover == (index, action)):
                # The same hover/press washes as Fluent's TransparentToolButton.
                alpha = (11 if pressed else 15) if dark else (6 if pressed else 9)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, alpha) if dark else QColor(0, 0, 0, alpha))
                painter.drawRoundedRect(QRectF(button), 5, 5)
            if self.dragging:
                enabled = True  # the buttons' states are about to change; don't flicker them
            painter.setOpacity(0.43 if not enabled else 0.63 if pressed else 1.0)
            painter.drawPixmap(QRect(button.center().x() - 7, button.center().y() - 7, 16, 16), self._icon(icon))
            painter.setOpacity(1.0)

    def _paint_skeletons(self, painter: QPainter, rows: range, p) -> None:
        # A slow pulse between the bar colour and a lighter shade, like web placeholders.
        wave = (math.sin(time.monotonic() * 4.0) + 1) / 2
        bar = QColor(p.table_header_bg)
        light = QColor(p.card_border)
        shade = QColor(
            round(bar.red() + (light.red() - bar.red()) * wave),
            round(bar.green() + (light.green() - bar.green()) * wave),
            round(bar.blue() + (light.blue() - bar.blue()) * wave),
        )
        for index in rows:
            row = self.slot_rect(index)
            self._paint_card(painter, row, p.card_bg, p)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade)
            middle = row.center().y()
            painter.drawRoundedRect(QRectF(row.x() + 10, middle - 11, 38, 24), 6, 6)
            text = self._text_rect(row)
            painter.drawRoundedRect(QRectF(text.x(), middle - 13, text.width() * 0.55, 12), 4, 4)
            painter.drawRoundedRect(QRectF(text.x(), middle + 4, text.width() * 0.25, 9), 4, 4)
            for position in range(len(_EPISODE_ACTIONS)):
                button = self._button_rect(row, position)
                painter.drawRoundedRect(QRectF(button.center().x() - 8, button.center().y() - 8, 16, 16), 4, 4)


class CollectionsPanel(QWidget):
    """The 合集管理 tab. Background work and the account come from the step 7 page."""

    collectionsChanged = Signal(list)
    editArchiveRequested = Signal(object)  # CollectionEpisode, independent of the current archive list page

    def __init__(self, page: "BilibiliPublishPage", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._page = page
        self._collections: list[Collection] = []
        self._cards: list[CollectionCard] = []
        self._selected_id = 0
        self._section: CollectionSection | None = None
        self._episodes: list[CollectionEpisode] = []
        self._saved_order: list[int] = []
        self._covers: dict[str, bytes] = {}
        self._loading = False
        self._episodes_loading = False
        self._loaded_once = False
        self._state_generation = 0
        # Episode renames waiting for their turn, the one being sent, and when the next may go.
        self._renames: list[_PendingRename] = []
        self._renaming: _PendingRename | None = None
        self._next_edit_at = 0.0
        self._rename_timer = QTimer(self)
        self._rename_timer.setSingleShot(True)
        self._rename_timer.timeout.connect(self._pump_renames)
        self._build_ui()
        self._render_collections()

    # -- page contract -------------------------------------------------------

    def api(self) -> CreatorApi:
        return CreatorApi(self._page._session())

    def run(self, runner, ok, fail=None) -> None:
        self._page._run(runner, ok, fail)

    def account_mid(self) -> int:
        return self._page._account_mid()

    def thumbnail(self, url: str) -> bytes:
        return self._covers.get(url) or self._page._thumbnails.get(url, b"")

    def ensure_loaded(self) -> None:
        if not self._loaded_once and self._page._metadata is not None and not self._loading:
            self.reload()

    def is_busy(self) -> bool:
        return bool(self._renames or self._renaming)

    def reset_workflow_state(self) -> None:
        self._state_generation += 1
        self._rename_timer.stop()
        self._renames.clear()
        self._renaming = None
        self._next_edit_at = 0.0
        self._collections = []
        self._selected_id = 0
        self._section = None
        self._episodes = []
        self._saved_order = []
        self._covers.clear()
        self._loading = False
        self._episodes_loading = False
        self._loaded_once = False
        self.reload_button.setEnabled(True)
        self.save_order_button.setEnabled(True)
        self.add_button.setEnabled(True)
        self.section_combo.blockSignals(True)
        self.section_combo.clear()
        self.section_combo.blockSignals(False)
        self.section_combo.hide()
        self.episode_list.set_episodes([], skeletons=0)
        self._render_order_bar()
        self._render_collections()
        self._list_scroll.verticalScrollBar().setValue(0)
        self.episode_scroll.verticalScrollBar().setValue(0)

    def on_account_changed(self) -> None:
        if self._page._metadata is None:
            self._collections = []
            self._selected_id = 0
            self._loaded_once = False
            self._render_collections()
        elif self.isVisible():
            self.reload()

    def retranslate(self) -> None:
        for card in self._cards:
            card.retranslate()
        self._render_collections_header()
        self._render_detail_header()
        self._render_empty_states()

    # -- ui --------------------------------------------------------------------

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.detail and event.type() in _SHADOW_EVENTS:
            self.update()  # the shadow lies outside the card, where Qt would not repaint by itself
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self.detail.isVisible():
            return
        rect = self.detail.geometry()
        ratio = self.devicePixelRatioF()
        cached = self._detail_shadow
        if cached is None or cached[0] != rect.size() or cached[1] != ratio:
            cached = self._detail_shadow = (rect.size(), ratio, _card_shadow(rect.size(), ratio))
        painter = QPainter(self)
        painter.drawPixmap(rect.x() - _SHADOW_SPREAD, rect.y() - _SHADOW_SPREAD, cached[2])
        painter.end()

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.list_title = StrongBodyLabel(self)
        header.addWidget(self.list_title)
        self.list_count = CaptionLabel(self)
        themed(self.list_count, lambda: f"color: {palette().text_hint}; background: transparent;")
        header.addWidget(self.list_count)
        header.addStretch(1)
        self.reload_button = ToolButton(FIF.SYNC, self)
        bind_text(self.reload_button.setToolTip, CONTEXT, "刷新")
        self.reload_button.clicked.connect(self.reload)
        header.addWidget(self.reload_button)
        self.create_button = PrimaryPushButton(FIF.ADD, "", self)
        bind_text(self.create_button.setText, CONTEXT, "新建合集")
        self.create_button.clicked.connect(self._create_collection)
        header.addWidget(self.create_button)
        left.addLayout(header)
        list_body = QWidget()
        list_body.setObjectName("PublishCollectionList")
        self.card_layout = QVBoxLayout(list_body)
        self.card_layout.setContentsMargins(0, 0, 6, 4)
        self.card_layout.setSpacing(8)
        self.list_empty = EmptyState(FIF.LIBRARY, "还没有合集", "", list_body)
        self.card_layout.addWidget(self.list_empty)
        self.card_layout.addStretch(1)
        self._list_scroll = _transparent_scroll(list_body)
        left.addWidget(self._list_scroll, 1)
        left_host = QWidget(self)
        left_host.setLayout(left)
        left_host.setFixedWidth(360)
        layout.addWidget(left_host)

        # No graphics-effect shadow here: the effect re-renders and re-blurs the whole card on
        # every scroll step of the episode list (~12 ms). The panel paints a cached one instead.
        self.detail = CardWidget(radius=10, padding=(18, 16, 18, 14), spacing=10)
        self.detail.installEventFilter(self)
        self._detail_shadow: tuple[QSize, float, QPixmap] | None = None
        detail = self.detail.createVBoxLayout()
        top = QHBoxLayout()
        top.setSpacing(16)
        self.detail_cover = ArchiveThumbnail(0, self.detail, size=QSize(192, 120), icon=FIF.LIBRARY)
        top.addWidget(self.detail_cover, 0, Qt.AlignmentFlag.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(4)
        self.detail_title = SubtitleLabel(self.detail)
        self.detail_title.setWordWrap(True)
        title_row = QHBoxLayout()
        title_row.setSpacing(12)
        title_row.addWidget(self.detail_title, 1, Qt.AlignmentFlag.AlignTop)
        # Undo / save for a changed episode order, top right. The space stays reserved while
        # they are hidden, so showing them never shifts the title or pushes the list down.
        self.order_bar = QWidget(self.detail)
        bar = QHBoxLayout(self.order_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        self.undo_order_button = TransparentPushButton(FIF.CANCEL, "", self.order_bar)
        bind_text(self.undo_order_button.setText, CONTEXT, "撤销")
        self.undo_order_button.clicked.connect(self._undo_order)
        self.save_order_button = PrimaryPushButton(FIF.SAVE, "", self.order_bar)
        bind_text(self.save_order_button.setText, CONTEXT, "保存顺序")
        bind_text(self.save_order_button.setToolTip, CONTEXT, "顺序已调整，保存后才会生效。")
        self.save_order_button.clicked.connect(self._save_order)
        bar.addWidget(self.undo_order_button)
        bar.addWidget(self.save_order_button)
        policy = self.order_bar.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.order_bar.setSizePolicy(policy)
        self.order_bar.hide()
        title_row.addWidget(self.order_bar, 0, Qt.AlignmentFlag.AlignTop)
        info.addLayout(title_row)
        self.detail_meta = CaptionLabel(self.detail)
        themed(self.detail_meta, lambda: f"color: {palette().text_secondary}; background: transparent;")
        info.addWidget(self.detail_meta)
        self.detail_desc = CaptionLabel(self.detail)
        self.detail_desc.setWordWrap(True)
        themed(self.detail_desc, lambda: f"color: {palette().text_hint}; background: transparent;")
        info.addWidget(self.detail_desc)
        info.addStretch(1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.edit_button = PushButton(FIF.EDIT, "", self.detail)
        bind_text(self.edit_button.setText, CONTEXT, "编辑信息")
        self.edit_button.clicked.connect(self._edit_collection)
        self.add_button = PushButton(FIF.ADD, "", self.detail)
        bind_text(self.add_button.setText, CONTEXT, "添加稿件")
        self.add_button.clicked.connect(self._add_archives)
        self.web_button = TransparentPushButton(FIF.LINK, "", self.detail)
        bind_text(self.web_button.setText, CONTEXT, "在浏览器中打开")
        self.web_button.clicked.connect(lambda: webbrowser.open(SEASON_MANAGER_URL))
        self.delete_button = TransparentPushButton(FIF.DELETE, "", self.detail)
        bind_text(self.delete_button.setText, CONTEXT, "删除合集")
        self.delete_button.clicked.connect(self._delete_collection)
        for button in (self.edit_button, self.add_button):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self.web_button)
        actions.addWidget(self.delete_button)
        info.addLayout(actions)
        top.addLayout(info, 1)
        detail.addLayout(top)

        self.section_combo = ComboBox(self.detail)
        self.section_combo.currentIndexChanged.connect(lambda _index: self._select_section())
        detail.addWidget(self.section_combo)


        self.episode_list = EpisodeList()
        self.episode_list.actionTriggered.connect(self._on_episode_action)
        self.episode_list.moveRequested.connect(self._move_to)
        self.episode_list.renameRequested.connect(self._rename)
        self.episode_list.setObjectName("PublishEpisodeList")
        self.episodes_empty = EmptyState(FIF.VIDEO, "合集里还没有稿件", "", self.episode_list)
        self.episode_list.empty = self.episodes_empty
        # Not _transparent_scroll: a stylesheet on the list would clear its opaque attribute.
        self.episode_scroll = QScrollArea()
        self.episode_scroll.setWidgetResizable(True)
        self.episode_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.episode_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.episode_scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
        self.episode_scroll.viewport().setAutoFillBackground(False)
        self.episode_scroll.setWidget(self.episode_list)
        enable_middle_button_scrolling(self.episode_scroll)
        detail.addWidget(self.episode_scroll, 1)

        self.no_selection = EmptyState(FIF.LIBRARY, "选择一个合集", "", self)
        right = QVBoxLayout()
        right.addWidget(self.detail, 1)
        right.addWidget(self.no_selection, 1)
        layout.addLayout(right, 1)
        themed(self.list_title, lambda: f"color: {palette().text_primary}; background: transparent;")

    # -- collections list ------------------------------------------------------

    def reload(self) -> None:
        if self._page._metadata is None or self._loading:
            return
        generation = self._state_generation
        self._loading = True
        self._loaded_once = True
        self.reload_button.setEnabled(False)
        self._render_empty_states()

        def done(collections: list[Collection]) -> None:
            if generation != self._state_generation:
                return
            self._loading = False
            self.reload_button.setEnabled(True)
            self._collections = collections
            if not any(c.id == self._selected_id for c in collections):
                self._selected_id = collections[0].id if collections else 0
                self._section = None
            self._render_collections()
            self.collectionsChanged.emit(collections)
            self.load_thumbnails([c.cover for c in collections], self._apply_covers)

        def failed(message: str) -> None:
            if generation != self._state_generation:
                return
            self._loading = False
            self.reload_button.setEnabled(True)
            self._render_empty_states()
            show_fluent_error(self, message)

        self.run(lambda _log: self.api().all_collections(), done, failed)

    def load_thumbnails(self, urls: list[str], after: Callable[[], None]) -> None:
        wanted = [url for url in dict.fromkeys(urls) if url and not self.thumbnail(url)]
        if not wanted:
            return
        generation = self._state_generation
        session = self._page._session

        def runner(_log):
            http = session()

            def fetch(url: str) -> bytes:
                try:
                    return http.request("GET", url + COVER_SUFFIX, timeout=20).content
                except Exception:  # noqa: BLE001 - pictures are decoration only
                    return b""

            with ThreadPoolExecutor(max_workers=6) as pool:
                return dict(zip(wanted, pool.map(fetch, wanted)))

        def done(images: dict[str, bytes]) -> None:
            if generation != self._state_generation:
                return
            self._covers.update({url: data for url, data in images.items() if data})
            after()

        self.run(runner, done, lambda _message: None)

    def _apply_covers(self) -> None:
        for card in self._cards:
            data = self.thumbnail(card.collection.cover)
            if data:
                card.thumbnail.set_image(data)
        current = self._current()
        if current is not None and self.thumbnail(current.cover):
            self.detail_cover.set_image(self.thumbnail(current.cover))

    def _current(self) -> Collection | None:
        return next((c for c in self._collections if c.id == self._selected_id), None)

    def _render_collections_header(self) -> None:
        self.list_title.setText(_t("我的合集"))
        self.list_count.setText(str(len(self._collections)) if self._collections else "")

    def _render_collections(self) -> None:
        for card in self._cards:
            self.card_layout.removeWidget(card)
            card.hide()
            card.deleteLater()
        self._cards = []
        for index, collection in enumerate(self._collections):
            card = CollectionCard(collection, self)
            card.clicked.connect(lambda c=collection: self._select(c.id))
            card.set_selected(collection.id == self._selected_id)
            data = self.thumbnail(collection.cover)
            if data:
                card.thumbnail.set_image(data)
            self.card_layout.insertWidget(index, card)
            self._cards.append(card)
        self._render_collections_header()
        self.create_button.setEnabled(self._page._metadata is not None)
        self._render_empty_states()
        self._render_detail_header()
        if self._current() is not None and self._section is None:
            self._select(self._selected_id, force=True)

    def _render_empty_states(self) -> None:
        if self._page._metadata is None:
            self.list_empty.set_text("登录后管理合集", "登录 B 站后，这里会列出你的合集。")
        elif self._loading and not self._collections:
            self.list_empty.set_text("正在加载合集…")
        else:
            self.list_empty.set_text("还没有合集", "点击「新建合集」创建第一个合集。")
        self.list_empty.setVisible(not self._collections)
        has_selection = self._current() is not None
        self.detail.setVisible(has_selection)
        self.no_selection.setVisible(not has_selection)
        self.no_selection.set_text("选择一个合集", "在左侧选择合集后，可以修改信息、调整顺序或添加稿件。")
        if self._episodes_loading:
            self.episodes_empty.set_text("正在加载稿件…")
        else:
            self.episodes_empty.set_text("合集里还没有稿件", "点击「添加稿件」把已投稿的视频加入合集。")
        self.episodes_empty.setVisible(not self._episodes and not self._episodes_loading)

    def _select(self, collection_id: int, *, force: bool = False) -> None:
        if collection_id == self._selected_id and not force:
            return
        if not force and not self._confirm_drop_order():
            return
        self._selected_id = collection_id
        for card in self._cards:
            card.set_selected(card.collection.id == collection_id)
        current = self._current()
        self.section_combo.blockSignals(True)
        self.section_combo.clear()
        for section in (current.sections if current else ()):
            self.section_combo.addItem(section.title, userData=section.id)
        self.section_combo.blockSignals(False)
        self.section_combo.setVisible(bool(current) and len(current.sections) > 1)
        self._render_detail_header()
        self._section = None
        self._select_section()

    def _render_detail_header(self) -> None:
        current = self._current()
        if current is None:
            self._render_empty_states()
            return
        self.detail_title.setText(current.title)
        meta = [_t("{count} 个视频", count=current.episode_count),
                _t("已完结") if current.is_end else _t("连载中"),
                _t("播放 {count}", count=f"{current.views:,}"),
                _t("订阅 {count}", count=f"{current.subscriptions:,}")]
        self.detail_meta.setText(" · ".join(meta))
        self.detail_desc.setText(current.desc or _t("没有简介"))
        self.detail_cover.set_image(self.thumbnail(current.cover))
        self._render_empty_states()

    # -- episodes --------------------------------------------------------------

    def _select_section(self) -> None:
        current = self._current()
        if current is None or not current.sections:
            self._section = None
            self._set_episodes([])
            return
        section_id = self.section_combo.currentData() or current.sections[0].id
        self._section = next((s for s in current.sections if s.id == section_id), current.sections[0])
        self._load_episodes()

    def _load_episodes(self) -> None:
        section = self._section
        if section is None:
            return
        generation = self._state_generation
        self._episodes_loading = True
        self._set_episodes([], skeletons=min(section.episode_count, 50) or EpisodeList.LOADING_SLOTS)

        def done(episodes: list[CollectionEpisode]) -> None:
            if generation != self._state_generation or self._section is not section:
                return
            self._episodes_loading = False
            self._set_episodes(episodes)

        def failed(message: str) -> None:
            if generation != self._state_generation or self._section is not section:
                return
            self._episodes_loading = False
            self._set_episodes([])
            show_fluent_error(self, message)

        self.run(lambda _log: self.api().collection_episodes(section.id), done, failed)

    def _set_episodes(self, episodes: list[CollectionEpisode], *, skeletons: int = 0) -> None:
        self._episodes = list(episodes)
        self._saved_order = [episode.id for episode in episodes]
        self.episode_list.set_episodes(self._episodes, skeletons=skeletons)
        self._render_order_bar()
        self._render_empty_states()

    def _on_episode_action(self, index: int, action: str) -> None:
        episode = self._episodes[index]
        if action == "open":
            if episode.bvid:
                webbrowser.open(f"https://www.bilibili.com/video/{episode.bvid}")
        elif action == "edit":
            self.editArchiveRequested.emit(episode)
        elif action == "up":
            self._move(index, -1)
        elif action == "down":
            self._move(index, 1)
        elif action == "remove":
            self._remove(episode)

    def _move_to(self, source: int, target: int) -> None:
        if not 0 <= source < len(self._episodes) or not 0 <= target < len(self._episodes) or source == target:
            return
        self._episodes.insert(target, self._episodes.pop(source))
        self.episode_list.refresh()
        self._render_order_bar()

    def _move(self, index: int, offset: int) -> None:
        target = index + offset
        if not 0 <= index < len(self._episodes) or not 0 <= target < len(self._episodes):
            return
        self._episodes[index], self._episodes[target] = self._episodes[target], self._episodes[index]
        self.episode_list.refresh()
        rect = self.episode_list.slot_rect(target)
        self.episode_scroll.ensureVisible(0, rect.center().y(), 0, rect.height() // 2 + EpisodeList.SPACING)
        self._render_order_bar()

    def _order_changed(self) -> bool:
        return [episode.id for episode in self._episodes] != self._saved_order

    def _render_order_bar(self) -> None:
        self.order_bar.setVisible(self._order_changed())

    def _undo_order(self) -> None:
        by_id = {episode.id: episode for episode in self._episodes}
        self._set_episodes([by_id[episode_id] for episode_id in self._saved_order if episode_id in by_id])

    def _confirm_drop_order(self) -> bool:
        if not self._order_changed():
            return True
        return ask_fluent_confirm(self, _t("调整后的顺序还没有保存，确定放弃吗？"), yes_text=_t("放弃修改"))

    def _save_order(self) -> None:
        section = self._section
        if section is None:
            return
        order = [episode.id for episode in self._episodes]
        self.save_order_button.setEnabled(False)

        def done(result) -> None:
            self.save_order_button.setEnabled(True)
            if result is _CAPTCHA:
                self._offer_web(_t("B 站要求先完成人机验证，请在创作中心网页完成这项操作。"))
                return
            self._saved_order = order
            self._render_order_bar()

        def failed(message: str) -> None:
            self.save_order_button.setEnabled(True)
            show_fluent_error(self, message)

        self.run(lambda _log: _guard_captcha(lambda: self.api().reorder_episodes(section, order)), done, failed)

    def _rename(self, index: int, title: str) -> None:
        """Queue an episode's new title; the row shows it at once, Bilibili gets it in turn.

        Bilibili refuses collection edits that follow each other too closely (20111), so the
        renames go out one at a time, RENAME_INTERVAL apart, and one that is refused anyway is
        tried again a little later before the row goes back to the old title.
        """

        section = self._section
        if section is None or not 0 <= index < len(self._episodes):
            return
        shown = self._episodes[index]
        waiting = next((item for item in self._renames if item.episode.id == shown.id), None)
        if waiting is not None:
            waiting.title = title  # not sent yet: send only the latest title
        else:
            self._renames.append(_PendingRename(section, shown, title, list(self._saved_order)))
        self._replace_episode(replace(shown, title=title))
        self._pump_renames()

    def _pump_renames(self) -> None:
        if self._renaming is not None or not self._renames:
            return
        wait = self._next_edit_at - time.monotonic()
        if wait > 0:
            self._rename_timer.start(math.ceil(wait * 1000))
            return
        item = self._renames.pop(0)
        self._renaming = item
        order = list(self._saved_order) if item.section is self._section else item.saved_order

        def runner(_log):
            try:
                return _guard_captcha(lambda: self.api().rename_episode(item.section, item.episode, item.title, order))
            except EditTooFrequentError:
                return _TOO_FREQUENT

        def done(result) -> None:
            self._renaming = None
            self._next_edit_at = time.monotonic() + RENAME_INTERVAL
            if result is _TOO_FREQUENT and item.retries < len(RENAME_RETRY_WAITS):
                self._next_edit_at = time.monotonic() + RENAME_RETRY_WAITS[item.retries]
                item.retries += 1
                self._renames.insert(0, item)
            elif result is _TOO_FREQUENT:
                self._undo_rename(item)
                show_fluent_error(self, _t("B 站提示合集编辑过于频繁，请过一会儿再试。"))
            elif result is _CAPTCHA:
                self._undo_rename(item)
                self._offer_web(_t("B 站要求先完成人机验证，请在创作中心网页完成这项操作。"))
            self._pump_renames()

        def failed(message: str) -> None:
            self._renaming = None
            self._next_edit_at = time.monotonic() + RENAME_INTERVAL
            self._undo_rename(item)
            show_fluent_error(self, message)
            self._pump_renames()

        self.run(runner, done, failed)

    def _undo_rename(self, item: "_PendingRename") -> None:
        """Show the title from before a rename that did not go through, unless it was edited again."""

        current = next((episode for episode in self._episodes if episode.id == item.episode.id), None)
        if current is not None and current.title == item.title:
            self._replace_episode(item.episode)

    def _replace_episode(self, episode: CollectionEpisode) -> None:
        """Put ``episode`` where the episode with its id is; gone (another section loaded) is fine."""

        for i, item in enumerate(self._episodes):
            if item.id == episode.id:
                self._episodes[i] = episode
                self.episode_list.refresh()
                return

    def _remove(self, episode: CollectionEpisode) -> None:
        if not self._confirm_drop_order():
            return
        title = episode.archive_title or episode.title
        if not ask_fluent_confirm(self, _t("把「{title}」移出这个合集吗？稿件本身不会被删除。", title=title),
                                  yes_text=_t("移出合集")):
            return
        self.run(lambda _log: self.api().remove_episode(episode.id), lambda _r: self._after_change(), self._fail)

    def _add_archives(self) -> None:
        section = self._section
        if section is None:
            return
        dialog = ArchivePickerDialog(self, {episode.aid for episode in self._episodes})
        if not dialog.exec():
            return
        chosen = dialog.chosen()
        if not chosen:
            return
        self.add_button.setEnabled(False)

        def done(_result) -> None:
            self.add_button.setEnabled(True)
            self._after_change()

        def failed(message: str) -> None:
            self.add_button.setEnabled(True)
            show_fluent_error(self, message)

        self.run(lambda _log: self.api().add_archives_to_section(section.id, chosen), done, failed)

    def _after_change(self) -> None:
        self._section = None
        self.reload()

    def _fail(self, message: str) -> None:
        show_fluent_error(self, message)

    def _offer_web(self, message: str) -> None:
        if ask_fluent_confirm(self, message, yes_text=_t("打开网页")):
            webbrowser.open(SEASON_MANAGER_URL)

    # -- collection create / edit / delete --------------------------------------

    def _create_collection(self) -> None:
        dialog = CollectionEditDialog(self)
        if not dialog.exec():
            return
        title, desc, cover = dialog.title(), dialog.desc(), dialog.cover_image

        def runner(_log):
            api = self.api()
            url = api.upload_cover(cover) if cover else ""
            return _guard_captcha(lambda: api.create_collection(title, desc, url))

        def done(result) -> None:
            if result is _CAPTCHA:
                self._offer_web(_t("B 站要求先完成人机验证，请在创作中心网页完成这项操作。"))
                return
            if result:
                self._selected_id = int(result)
            self._after_change()

        self.run(runner, done, self._fail)

    def _edit_collection(self) -> None:
        current = self._current()
        if current is None:
            return
        dialog = CollectionEditDialog(self, current, self.thumbnail(current.cover))
        if not dialog.exec():
            return
        title, desc, cover, is_end = dialog.title(), dialog.desc(), dialog.cover_image, dialog.end_switch.isChecked()

        def runner(_log):
            api = self.api()
            url = api.upload_cover(cover) if cover else current.cover
            return _guard_captcha(lambda: api.edit_collection(current, title=title, desc=desc, cover=url, is_end=is_end))

        def done(result) -> None:
            if result is _CAPTCHA:
                self._offer_web(_t("B 站要求先完成人机验证，请在创作中心网页完成这项操作。"))
                return
            self._after_change()

        self.run(runner, done, self._fail)

    def _delete_collection(self) -> None:
        current = self._current()
        if current is None:
            return
        text = _t("删除合集「{title}」吗？里面的 {count} 个稿件不会被删除，只是不再属于这个合集。删除后无法恢复。",
                  title=current.title, count=current.episode_count)
        if not ask_fluent_confirm(self, text, yes_text=_t("删除合集")):
            return

        def done(_result) -> None:
            self._selected_id = 0
            self._section = None
            self.reload()

        self.run(lambda _log: self.api().delete_collection(current.id), done, self._fail)
