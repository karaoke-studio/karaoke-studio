"""One title in a larger window, edited row by row.

The title page stays as it is behind it. Both show the same project, so an edit
goes straight there and there is no draft to lose.
"""
from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QShortcut, QTextCursor, QTextFormat
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QTextEdit, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF, ScrollArea

from ....domain.timing import TimingTrack
from ....engine.style.title_semantics import title_place
from ...widgets.theme import control_qss, palette, themed
from ..controls.inputs import WheelFocusedComboBox
from ..controls.layout import compact_property_control, plain_property_card
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot
from ..controls.widgets import style_pills
from ..layout_stage import button, check
from ..pages.effect_lines import row_ranges
from ..text import PropertyDialog, bind
from .board import TitleBoard
from .picture import sprites
from .row_canvas import TitleRowCanvas
from .row_settings import RowSettings
from .rows import TitleRows
from .settings import ContentGroup, small_button, tool_button

_SETTINGS_WIDTH = 416


def _stylesheet():
    p = palette()
    return control_qss("#TitleEditor") + f"""
        QDialog#TitleEditor {{ background: {p.panel_bg}; }}
        #TitleEditor QLabel, #TitleEditor QCheckBox {{ color: {p.text_primary}; }}
    """


class TitleEditor(PropertyDialog):
    undoRequested = pyqtSignal()
    redoRequested = pyqtSignal()

    def __init__(self, board: TitleBoard, parent: QWidget, *,
                 weights: Callable[[str], tuple[tuple[int, str], ...]]) -> None:
        super().__init__(parent)
        self._weights_of = weights
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setObjectName("TitleEditor")
        bind(self.setWindowTitle, "标题编辑器")
        available = self.screen().availableGeometry()
        self.setMinimumWidth(960)
        self.resize(min(1360, round(available.width() * .93)), min(850, round(available.height() * .91)))
        self.board = board
        self.view: TitleRows | None = None
        self.rows: set[int] = set()
        self._every = True  # The whole title is selected, and so are rows added to it.
        self._shown = -1
        self._asked = None  # What the picture on its way shows.
        self._drawn: TitleRows | None = None  # What the picture on the canvas shows.
        self._syncing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)
        root.addLayout(self._build_top())
        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_left(), 1)
        body.addWidget(self._build_right())
        root.addLayout(body, 1)
        bottom = QHBoxLayout()
        self.size_label = QLabel()
        bottom.addWidget(self.size_label)
        bottom.addStretch(1)
        bottom.addWidget(button("关闭", self.reject))
        root.addLayout(bottom)

        self._slot = SkiaThumbnailSlot(self.canvas, on_change=self._picture_ready)
        for sequence, target in (
            (QKeySequence.StandardKey.Undo, self.undo_button),
            (QKeySequence.StandardKey.Redo, self.redo_button),
            ("Ctrl+Shift+Z", self.redo_button),
        ):
            # The shortcuts of the workbench stop at its own window.
            QShortcut(QKeySequence(sequence), self, activated=target.click)
        board.refreshed.connect(self.refresh)
        board.drafted.connect(self.refresh)
        board.drawing.connect(self._draw)
        self.finished.connect(self._leave)
        themed(self, _stylesheet)
        self.refresh()
        board.attach(self.canvas)
        self.canvas.setFocus()

    # ------------------------------------------------------------------ widgets

    def _build_top(self) -> QHBoxLayout:
        top = QHBoxLayout()
        top.setSpacing(8)
        self.titles = WheelFocusedComboBox(self)
        compact_property_control(self.titles)
        self.titles.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.titles.setFixedWidth(240)
        bind(self.titles.setAccessibleName, "标题")
        self.titles.currentIndexChanged.connect(self._pick_title)
        top.addWidget(self.titles)
        self.undo_button = button("撤销", lambda: self.undoRequested.emit())
        self.redo_button = button("重做", lambda: self.redoRequested.emit())
        top.addWidget(self.undo_button)
        top.addWidget(self.redo_button)
        top.addStretch(1)
        for key, text in (("guides", "辅助线"), ("snap", "吸附")):
            top.addWidget(check(text, True, lambda on, name=key: self._show(name, on)))
        return top

    def _build_left(self) -> QWidget:
        host = QWidget(self)
        column = QVBoxLayout(host)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        card, layout = plain_property_card(host)
        layout.setContentsMargins(10, 10, 10, 10)
        self.canvas = TitleRowCanvas(self.board.output_size, card)
        layout.addWidget(self.canvas)
        self.canvas.picked.connect(self.pick)
        self.canvas.titlePicked.connect(self._pick_title)
        self.canvas.drafted.connect(self._show_settings)
        self.canvas.edited.connect(self._edit)
        self.canvas.textRequested.connect(self._edit_text)
        column.addWidget(card, 1)
        card, layout = plain_property_card(host)
        self.content = ContentGroup(card)
        self.content.text.max_rows = 9
        self.content.typed.connect(self._typed)
        self.content.finished.connect(self.board.commit_text)
        self.content.text.cursorPositionChanged.connect(self._follow_cursor)
        self.content.text.selectionChanged.connect(self._follow_cursor)
        layout.addWidget(self.content)
        column.addWidget(card)
        return host

    def _build_right(self) -> QWidget:
        host = QWidget(self)
        host.setFixedWidth(_SETTINGS_WIDTH)
        column = QVBoxLayout(host)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        heading = QWidget(host)
        heading.setFixedHeight(32)  # The buttons come and go.
        head = QHBoxLayout(heading)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.picked_label = QLabel(heading)
        themed(self.picked_label, lambda: f"color: {palette().title_text}; font-size: 11pt; font-weight: 600;")
        head.addWidget(self.picked_label)
        head.addStretch(1)
        self.group_button = small_button("选中整组", self._pick_group, host)
        self.every_button = small_button("全选", lambda: self.pick(self.view.shown), host)
        self.more_button = tool_button(
            FIF.MORE, "逐字样式和导唱符", lambda: self.board.row_menu(min(self.rows), self.more_button), host)
        for widget in (self.group_button, self.every_button, self.more_button):
            head.addWidget(widget)
        style_pills(host)
        column.addWidget(heading)
        area = ScrollArea(host)
        area.setWidgetResizable(True)
        area.setFrameShape(ScrollArea.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings = RowSettings(area, weights=self._weights_of)
        self.settings.edited.connect(self._edit)
        area.setWidget(self.settings)
        area.enableTransparentBackground()
        column.addWidget(area, 1)
        return host

    # ------------------------------------------------------------------ project

    def _pick_title(self, index: int) -> None:
        if not self._syncing and index >= 0:
            self.board.select(index)

    def _edit(self, view: TitleRows) -> None:
        self.board.put_rows(view)

    def _typed(self, text: str) -> None:
        self.board.type_text(text)

    def refresh(self) -> None:
        """Follow the project: an edit here or on the page, undo or another title."""
        board = self.board
        if not board.titles:
            self.reject()
            return
        title, track, size = board.title, board.context.track or TimingTrack(), board.output_size
        if board.current != self._shown:
            self._shown, self._every, self._drawn = board.current, True, None
        view = self._drawn or TitleRows(board.style_, title, track, size)
        self.view = view.follow(board.style_, title, track, size)
        self._syncing = True
        try:
            with QSignalBlocker(self.titles):
                names = [item.name for item in board.titles]
                if [self.titles.itemText(i) for i in range(self.titles.count())] != names:
                    self.titles.clear()
                    self.titles.addItems(names)
                self.titles.setCurrentIndex(board.current)
            self.content.sync(title.text_template, board.tags())
        finally:
            self._syncing = False
        self.size_label.setText(f"{size[0]} × {size[1]}")
        self.pick(self.view.shown if self._every else self.rows)

    # ------------------------------------------------------------------ selection

    def pick(self, rows) -> None:
        view = self.view
        self.rows = view.complete(rows) or set(view.shown)
        self._every = view.all(self.rows)
        self.canvas.show_rows(view, self.rows, current=self.board.current, faint=not view.title.enabled)
        self._show_settings(view)
        self._mark_text()

    def _pick_group(self) -> None:
        self.pick({row for group in self.view.groups for row in self.view.visible(group)
                   if group.start in {self.view.group(row).start for row in self.rows}})

    def _show_settings(self, view: TitleRows) -> None:
        """``view`` is ahead of the project while the mouse moves."""
        rows = sorted(self.rows)
        if self._every:
            bind(self.picked_label.setText, "整个标题")
        elif len(rows) == 1:
            bind(self.picked_label.setText, "第 {row} 行", row=rows[0] + 1)
        else:
            bind(self.picked_label.setText, "第 {rows} 行", rows=row_ranges(rows))
        whole = view.whole(self.rows)
        inside = {view.group(row).start for row in rows}
        self.group_button.setVisible(len(view.groups) > 1 and {group.start for group in whole} != inside)
        self.every_button.setVisible(not self._every)
        self.more_button.setVisible(len(rows) == 1)
        self.settings.show_rows(view, self.rows)

    def _follow_cursor(self) -> None:
        """The rows the text cursor or the marked text touches are selected."""
        text = self.content.text
        if self._syncing or not text.hasFocus() or self.view is None:
            return
        cursor, document = text.textCursor(), text.document()
        first, last = (document.findBlock(at).blockNumber() for at in (cursor.selectionStart(), cursor.selectionEnd()))
        rows = set(range(first, last + 1)) & set(self.view.shown)
        if rows and rows != self.rows:
            self.pick(rows)

    def _edit_text(self, row: int) -> None:
        text = self.content.text
        cursor = QTextCursor(text.document().findBlockByNumber(row))
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        text.setFocus()
        text.setTextCursor(cursor)

    def _mark_text(self) -> None:
        marks = []
        if not self._every:
            color = QColor(palette().accent_primary)
            color.setAlpha(46)
            document = self.content.text.document()
            for row in self.rows:
                mark = QTextEdit.ExtraSelection()
                mark.format.setBackground(color)
                mark.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                mark.cursor = QTextCursor(document.findBlockByNumber(row))
                marks.append(mark)
        self.content.text.setExtraSelections(marks)

    # ------------------------------------------------------------------ picture

    def _show(self, name: str, on: bool) -> None:
        setattr(self.canvas, name, on)
        self.canvas.update()

    def _draw(self) -> None:
        board = self.board
        others = [index for index in board.shown_titles() if index != board.current]
        self._asked = (TitleRows(board.style_, board.title, board.context.track or TimingTrack(), board.output_size),
                       others, [title_place(board.style_, board.titles[index]) for index in others])
        board.request(self._slot, self.canvas, [board.titles[index] for index in others], board.title)
        self._picture_ready()

    def _picture_ready(self) -> None:
        if self._slot.ready and self._asked is not None:
            loop, (asked, others, places) = self._slot.loop, self._asked
            found = sprites(loop, asked.size)
            if len(found) == len(others) + len(asked.shown):
                self._drawn = asked.measured(loop.title_row_heights)
                self.canvas.set_picture(
                    self._drawn, dict(zip(asked.shown, found[len(others):])),
                    list(zip(others, found, places)))
                self.view = self._drawn.follow(self.view.style, self.view.title, self.view.track, self.view.size)
                self.canvas.show_rows(self.view, self.rows, current=self.board.current,
                                      faint=not self.view.title.enabled)
        self.canvas.set_message(self.board.message(self._slot, bool(self.canvas.sprites)))

    # ------------------------------------------------------------------ events

    def _leave(self) -> None:
        board = self.board
        board.refreshed.disconnect(self.refresh)
        board.drafted.disconnect(self.refresh)
        board.drawing.disconnect(self._draw)
        board.commit_text()
        board.attach(None)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.view is not None:
            self.board.pull_style()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.board.redraw()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # Enter confirms the number being typed. A dialog would also press one of its buttons.
        if event.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            super().keyPressEvent(event)


__all__ = ["TitleEditor"]
