"""The title page: timeline on top, the picture and the settings of one title below."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

from PyQt6.QtCore import QPoint, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader
from PyQt6.QtWidgets import QBoxLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import Action, FlowLayout, FluentIcon as FIF, RoundMenu

from ....domain.background import BackgroundSource, background_sequence_frame_path
from ....domain.models import (
    TITLE_SCHEME_NAME,
    Style,
    TitleOverlay,
    assign_role_to_title_rows,
    normalize_title_char_role_labels,
    title_fallback_layout,
    title_uniform_role_label,
)
from ....domain.timing import TimingTrack
from ....domain.title_rows import title_group_starts
from ....engine.style.title_semantics import (
    resolve_title_text,
    resolve_title_timing,
    title_available_tags,
    title_place,
)
from ....engine.value_signature import value_signature
from ....settings.property_controllers import TitleOverlaysController
from ....settings.title_templates import (
    InMemoryTitleTemplates,
    apply_template,
    capture_title,
    with_template,
    without_template,
)
from ...dialogs.fluent_dialogs import fluent_get_text, fluent_question
from ...widgets.theme import palette, themed
from ..controls.grouped_animation_combo import ANIMATION_DIRECTION_TITLES
from ..controls.layout import plain_property_card
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot
from ..controls.widgets import style_pills
from ..layout_preview import LayoutSource, VideoStill
from ..text import bind, caption, icon_tip, t
from . import placement, segments
from .add_button import AddButton
from .canvas import TitleCanvas
from .picture import sprites, titles_clip
from .purposes import PURPOSES, opening_title, unique_name
from .rows import TitleRows
from .settings import ContentGroup, LookGroup, PlaceGroup, TimeGroup, small_button, tool_button
from .track import TitleTrack, TrackRow

_TYPING_MS = 200
_WIDTHS = (640, 960, 1280, 1920)


@dataclass(frozen=True)
class TitleContext:
    """What the project plays under its titles. Times are on the title timeline."""

    track: TimingTrack | None = None
    duration_ms: int = 0
    lyrics: tuple[tuple[int, int], ...] = ()  # Every line from the start of its entry to the end of its exit.
    playhead_ms: int = 0
    background: BackgroundSource | None = None
    lead_in_ms: int = 0  # Black before the background starts.
    ffmpeg_dir: Path | None = None


class _SideBySide(QWidget):
    """Two widgets next to each other, or one below the other when there is no room."""

    def __init__(self, first, second, parent=None, *, enough: int, spacing: int):
        super().__init__(parent)
        self._enough = enough
        self._row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(spacing)
        self._row.addWidget(first, 1)
        self._row.addWidget(second, 1)
        self._narrowest = max(first.minimumSizeHint().width(), second.minimumSizeHint().width())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._narrowest, super().minimumSizeHint().height())

    def resizeEvent(self, event):  # noqa: N802
        wide = self.width() >= self._enough
        direction = QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
        if self._row.direction() != direction:
            self._row.setDirection(direction)
            self.updateGeometry()
        super().resizeEvent(event)


class TitleBoard(QWidget):
    drafted = pyqtSignal(object)  # The style while text is being typed.
    edited = pyqtSignal(object)  # The style after a change, ready to preview and undo.
    schemeRequested = pyqtSignal(str)
    rowRequested = pyqtSignal(int, int, str)  # title, template row, "chars", "guide" or "unguide"
    currentChanged = pyqtSignal(int)
    enlargeRequested = pyqtSignal()
    refreshed = pyqtSignal()  # The titles, the selected one or the lyrics changed.
    drawing = pyqtSignal()  # The pictures are out of date.

    def __init__(self, parent=None, *, populate_layouts: Callable | None = None):
        super().__init__(parent)
        self.style_ = Style(title_overlays=[])
        self.current = -1
        self.key = ""
        self.context = TitleContext()
        self.context_provider: Callable[[], TitleContext] | None = None
        self.style_provider: Callable[[], Style] | None = None
        self.blank_provider: Callable[[], TitleOverlay] | None = None
        self.fades_provider: Callable[[], tuple[int, int]] | None = None
        self.templates = InMemoryTitleTemplates()
        self._populate_layouts = populate_layouts or (lambda combo: combo.clear())
        self._controller = TitleOverlaysController()
        self._size = (1920, 1080)
        self._drawn: tuple[int, ...] = ()  # Titles in the picture that was asked for last.
        self._images: dict[tuple, QImage] = {}
        self._larger = None  # The canvas of the title editor while that is open.
        self._typing = QTimer(self, interval=_TYPING_MS, singleShot=True)
        self._typing.timeout.connect(self.commit_text)
        self._redraw = QTimer(self, interval=40, singleShot=True)
        self._redraw.timeout.connect(self._draw)
        self._reload = QTimer(self, interval=0, singleShot=True)
        self._reload.timeout.connect(self._read_context)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.addWidget(self._build_track())
        root.addWidget(self._build_empty())
        self.editor = _SideBySide(self._build_picture(), self._build_settings(), self, enough=620, spacing=10)
        root.addWidget(self.editor)
        self._slot = SkiaThumbnailSlot(self.canvas, on_change=self._drawn_ready)
        self._video = VideoStill(LayoutSource(), self)
        self._video.finished.connect(self._video_ready)
        self._connect()
        self.refresh()

    # ------------------------------------------------------------------ widgets

    def _build_track(self) -> QWidget:
        self.track_card, layout = plain_property_card(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)
        actions = QWidget(self.track_card)
        tools = QHBoxLayout(actions)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(4)
        self.add_button = caption(AddButton(FIF.ADD, "添加标题", self.track_card))
        self.add_button.setFixedHeight(32)
        self.add_button.clicked.connect(lambda: self.add_purpose("blank"))
        icon_tip(self.add_button.arrow, "选择要添加的标题")
        self.add_button.arrow.clicked.connect(lambda: self._popup(
            self.add_menu(), self.add_button.mapToGlobal(QPoint(0, self.add_button.height() + 4))))
        self.copy_button = tool_button(FIF.COPY, "复制标题", lambda: self.duplicate(self.current), self.track_card)
        self.delete_button = tool_button(FIF.DELETE, "删除标题", lambda: self.remove(self.current), self.track_card)
        self.more_button = tool_button(FIF.MORE, "更多", lambda: self._popup(
            self.title_menu(self.current),
            self.more_button.mapToGlobal(QPoint(0, self.more_button.height()))), self.track_card)
        for widget in (self.add_button, self.copy_button, self.delete_button, self.more_button):
            tools.addWidget(widget)
        tools.addStretch(1)
        views = QWidget(self.track_card)
        row = QHBoxLayout(views)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addStretch(1)
        for text, tip, part in (("整首", "时间条显示整首歌", "whole"), ("片头", "放大歌曲开头", "head"),
                                ("片尾", "放大歌曲结尾", "tail")):
            button = small_button(text, lambda name=part: self.track.set_view(name), views)
            bind(button.setToolTip, tip)
            row.addWidget(button)
        style_pills(views)
        layout.addWidget(_SideBySide(actions, views, self.track_card, enough=400, spacing=4))
        self.track = TitleTrack(self.track_card)
        layout.addWidget(self.track)
        return self.track_card

    def _build_empty(self) -> QWidget:
        self.empty, layout = plain_property_card(self)
        label = caption(QLabel("还没有标题", self.empty))
        themed(label, lambda: f"color: {palette().text_secondary}; font-size: 10pt;")
        layout.addWidget(label)
        host = QWidget(self.empty)
        flow = FlowLayout(host, needAni=False)
        flow.setContentsMargins(0, 0, 0, 0)
        for key, text in PURPOSES:
            button = small_button(text, lambda name=key: self.add_purpose(name), host)
            button.setMinimumHeight(34)
            flow.addWidget(button)
        style_pills(host)
        layout.addWidget(host)
        return self.empty

    def _build_picture(self) -> QWidget:
        card, layout = plain_property_card(self)
        layout.setContentsMargins(10, 10, 10, 10)
        self.canvas = TitleCanvas(self._size, card)
        layout.addWidget(self.canvas)
        self.place = PlaceGroup(card)
        self.enlarge = small_button("放大编辑", self.enlargeRequested.emit, card)
        bind(self.enlarge.setToolTip, "在大窗口里逐行调整位置、大小和配色方案")
        style_pills(self.enlarge)
        self.place.heading.addWidget(self.enlarge)
        layout.addWidget(self.place)
        layout.addStretch(1)
        return card

    def _build_settings(self) -> QWidget:
        card, layout = plain_property_card(self)
        layout.setSpacing(14)
        self.content = ContentGroup(card)
        self.look = LookGroup(card)
        self.time = TimeGroup(card)
        for group in (self.content, self.look, self.time):
            layout.addWidget(group)
        layout.addStretch(1)
        return card

    def _connect(self) -> None:
        self.track.selected.connect(self.select)
        self.track.toggled.connect(lambda i: self._change(i, enabled=not self.titles[i].enabled))
        self.track.placed.connect(self._place_segment)
        self.track.renameRequested.connect(self.rename)
        self.track.removeRequested.connect(self.remove)
        self.track.menuRequested.connect(lambda index, at: self._popup(self.title_menu(index), at))
        self.canvas.picked.connect(self.select)
        self.canvas.moved.connect(self._moved)
        self.canvas.scaled.connect(self._scaled)
        self.canvas.textRequested.connect(self.content.edit)
        self.content.typed.connect(self.type_text)
        self.content.finished.connect(self.commit_text)
        self.place.cornerPicked.connect(self._pick_corner)
        self.place.xChanged.connect(lambda v: self._set_place(placement.set_distance_x(self._place(), v)))
        self.place.yChanged.connect(lambda v: self._set_place(placement.set_distance_y(self._place(), v)))
        self.place.gapChanged.connect(self._set_gap)
        self.place.scaleChanged.connect(lambda v: self._change(self.current, scale_pct=v))
        self.place.layoutPicked.connect(self._pick_layout)
        self.look.schemePicked.connect(self._pick_scheme)
        self.look.schemeEditRequested.connect(
            lambda: self.schemeRequested.emit(self._scheme_name(self.title)))
        self.look.rolePicked.connect(self._pick_role)
        self.look.rowMenuRequested.connect(self._row_menu)
        self.time.modePicked.connect(lambda mode: self._set_time(
            segments.set_mode(self.title, mode, self.total)))
        self.time.sourcePicked.connect(self._pick_source)
        self.time.segmentPicked.connect(lambda key: self.select(self.current, key))
        self.time.segmentAdded.connect(self._add_segment)
        self.time.segmentRemoved.connect(lambda key: self._set_time(segments.remove(self.title, key)))
        self.time.placed.connect(lambda key, begin, end: self._place_segment(self.current, key, begin, end))
        self.time.tailChanged.connect(
            lambda offset, length: self._set_time(segments.set_tail(self.title, offset, length)))
        self.time.entryChanged.connect(lambda effect, ms: self._transition("in", effect, ms))
        self.time.exitChanged.connect(lambda effect, ms: self._transition("out", effect, ms))
        self.time.directionPicked.connect(
            lambda side, way: self._set_time(replace(self.title, **{f"{side}_direction": way})))

    # ------------------------------------------------------------------ model

    @property
    def titles(self) -> list[TitleOverlay]:
        return self.style_.title_overlays

    @property
    def title(self) -> TitleOverlay:
        return self.titles[self.current]

    @property
    def output_size(self) -> tuple[int, int]:
        return self._size

    @property
    def total(self) -> int:
        return self.context.duration_ms

    def _segments(self, index):
        return segments.segments(resolve_title_timing(self.style_, self.titles[index]), self.total)

    def _place(self):
        return title_place(self.style_, self.title)

    def _scheme_name(self, title) -> str:
        name = title.scheme_name
        return name if name and name in self.style_.custom_style_schemes else TITLE_SCHEME_NAME

    def set_style(self, style: Style) -> None:
        """Show the project's titles and keep the selected one selected."""
        self._typing.stop()
        previous = self.title if 0 <= self.current < len(self.titles) else None
        self.style_ = style
        titles = style.title_overlays
        if previous is not None and not (self.current < len(titles) and titles[self.current].name == previous.name):
            self.current = next((i for i, title in enumerate(titles) if title.name == previous.name), self.current)
        self.refresh()

    def set_output_size(self, size) -> None:
        self._size = tuple(size)
        self.canvas.set_output(self._size)
        self._redraw.start()

    def refresh_context(self) -> None:
        """The lyrics, the background or the length changed. A hidden page reads them when it is shown."""
        if self.context_provider is not None and self._watched():
            self._reload.start()

    def _read_context(self) -> None:
        if self.context_provider is None:
            return
        self.context = self.context_provider()
        source = self.context.background
        video = Path(source.path) if source is not None and source.kind == "video" and source.path else None
        self._video.set_source(LayoutSource(video=video, ffmpeg_dir=self.context.ffmpeg_dir))
        self.refresh()

    def _apply(self, style: Style, current: int | None = None, key: str | None = None) -> None:
        """One finished change."""
        self._typing.stop()
        self.style_ = style
        before = self.current
        if current is not None:
            self.current = current
        if key is not None:
            self.key = key
        self.refresh()
        self.edited.emit(style)
        if self.current != before:
            self.currentChanged.emit(self.current)

    def _replace(self, index: int, title: TitleOverlay) -> Style:
        titles = list(self.titles)
        titles[index] = title
        return replace(self.style_, title_overlays=titles)

    def _change(self, index: int, **changes) -> None:
        if 0 <= index < len(self.titles):
            title = replace(self.titles[index], **changes)
            if title != self.titles[index]:
                self._apply(self._replace(index, title))

    # ------------------------------------------------------------------ titles

    def select(self, index: int, key: str = "") -> None:
        if not 0 <= index < len(self.titles):
            return
        self.commit_text()
        changed = index != self.current
        self.current, self.key = index, key
        self.refresh()
        self.track.reveal(index, self.key, readable=False)
        self._reload.start()  # The playhead may have moved.
        if changed:
            self.currentChanged.emit(index)

    def add_purpose(self, purpose: str) -> None:
        self._read_context()
        # The unused title of a new project goes away, so its name is free.
        others = [] if self._only_an_unused_one() else self.titles
        if purpose == "blank":
            changes, added = self._controller.add_changes(
                replace(self.style_, title_overlays=others),
                self.blank_provider() if self.blank_provider is not None else None)
            title = changes["title_overlays"][added]
            title = replace(title, enabled=True, text_template=title.name)
        else:
            lyrics = segments.joined(self.context.lyrics)
            title = replace(opening_title(size=self._size, first_lyric=lyrics[0][0] if lyrics else None),
                            name=unique_name(str(t(dict(PURPOSES)[purpose])), others))
        self._insert(self.style_, title, len(self.titles))

    def add_template(self, template) -> None:
        self._read_context()
        style, title = apply_template(self.style_, template, self.total)
        self._insert(style, replace(title, name=unique_name(template.name, self.titles)), len(self.titles))

    def _only_an_unused_one(self) -> bool:
        """A new project starts with a blank title that is switched off. The first real title takes its place."""
        if len(self.titles) != 1 or self.titles[0].enabled or self.blank_provider is None:
            return False
        title = self.titles[0]
        if any(any(row) for row in title.char_role_labels):
            return False
        blank = replace(self.blank_provider(), name=title.name, enabled=False, title_id=title.title_id)
        return blank == replace(title, char_role_labels=blank.char_role_labels)

    def duplicate(self, index: int) -> None:
        if not 0 <= index < len(self.titles):
            return
        self.commit_text()
        source = self.titles[index]
        layout = title_place(self.style_, source)
        # Next to the original, so both can be seen and grabbed.
        ink = self.canvas.ink(index)
        distance = round(ink.height() if ink is not None else 40) + layout.line_gap_px
        distance = -distance if layout.line_y_position == "bottom" else distance
        if source.row_styles:
            rows = self.rows(index)
            copy = deepcopy(rows.move(rows.shown, 0, distance).title)
        else:
            copy = replace(deepcopy(source), layout_index=None, own_layout=placement.move(layout, 0, distance))
        self._insert(self.style_, replace(copy, name=unique_name(source.name, self.titles), title_id=""), index + 1)

    def _insert(self, style: Style, title: TitleOverlay, position: int) -> None:
        titles = list(style.title_overlays)
        if self._only_an_unused_one():
            titles, position = [], 0
        titles.insert(position, title)
        self._apply(replace(style, title_overlays=titles), position, "")
        self.track.reveal(position, self.key)
        self.content.edit()

    def remove(self, index: int) -> None:
        if not 0 <= index < len(self.titles):
            return
        style = replace(self.style_, **self._controller.delete_changes(self.style_, index))
        current = self.current - (index < self.current)
        self._apply(style, min(current, len(style.title_overlays) - 1), "")

    def rename(self, index: int) -> None:
        name, accepted = fluent_get_text(self, t("重命名标题"), t("名称"), text=self.titles[index].name)
        name = name.strip()
        if accepted and name and index < len(self.titles):
            self._change(index, name=name)

    def shift(self, index: int, step: int) -> None:
        """Later titles are drawn over earlier ones."""
        target = index + step
        if 0 <= target < len(self.titles):
            titles = list(self.titles)
            titles[index], titles[target] = titles[target], titles[index]
            self._apply(replace(self.style_, title_overlays=titles), target)

    def save_template(self, index: int) -> None:
        self.commit_text()
        title = self.titles[index]
        name, accepted = fluent_get_text(self, t("存为标题模板"), t("模板名称"), text=title.name)
        name = name.strip()
        if not accepted or not name:
            return
        if any(item.name == name for item in self.templates.load()) and not fluent_question(
                self, t("替换标题模板"), t("已经有名为「{name}」的模板，要替换它吗？", name=name)):
            return
        template = capture_title(self.style_, title, name, self.total)
        self.templates.update(lambda rows: with_template(rows, template))

    def delete_template(self, name: str) -> None:
        if fluent_question(self, t("删除标题模板"), t("确定删除模板「{name}」吗？已经添加到工程里的标题不受影响。", name=name)):
            self.templates.update(lambda rows: without_template(rows, name))

    # ------------------------------------------------------------------ menus

    def _popup(self, menu: RoundMenu, at: QPoint) -> None:
        menu.exec(at)

    def add_menu(self) -> RoundMenu:
        menu = RoundMenu(parent=self)
        for key, text in PURPOSES:
            menu.addAction(Action(t(text), triggered=lambda _=False, name=key: self.add_purpose(name)))
        saved = self.templates.load()
        if saved:
            menu.addSeparator()
            for template in saved:
                menu.addAction(Action(template.name, triggered=lambda _=False, item=template: self.add_template(item)))
            old = RoundMenu(t("删除模板"), menu)
            for template in saved:
                old.addAction(Action(template.name, triggered=lambda _=False, name=template.name: self.delete_template(name)))
            menu.addMenu(old)
        return menu

    def title_menu(self, index: int) -> RoundMenu:
        menu = RoundMenu(parent=self)
        for text, enabled, slot in (
            ("重命名…", True, lambda: self.rename(index)),
            ("复制标题", True, lambda: self.duplicate(index)),
            ("上移", index > 0, lambda: self.shift(index, -1)),
            ("下移", index + 1 < len(self.titles), lambda: self.shift(index, 1)),
            ("存为模板…", True, lambda: self.save_template(index)),
            ("删除标题", True, lambda: self.remove(index)),
        ):
            action = Action(t(text), triggered=lambda _=False, run=slot: run())
            action.setEnabled(enabled)
            menu.addAction(action)
        return menu

    def _row_menu(self, row: int, button: QWidget) -> None:
        menu = RoundMenu(parent=self)
        line = self.title.text_template.split("\n")[row]
        shown = bool(self._text(replace(self.title, text_template=line)).strip())
        for text, name, enabled in (("逐字样式…", "chars", shown), ("导入图片导唱符…", "guide", shown),
                                    ("移除导唱符", "unguide", shown and row in self.title.guide_symbols)):
            action = Action(t(text), triggered=lambda _=False, what=name: self.ask_row(row, what))
            action.setEnabled(enabled)
            menu.addAction(action)
        self._popup(menu, button.mapToGlobal(QPoint(0, button.height())))

    def ask_row(self, row: int, what: str) -> None:
        """Open the window for the characters or the symbol of one row."""
        self.commit_text()
        self.rowRequested.emit(self.current, row, what)

    # ------------------------------------------------------------------ text

    def type_text(self, text: str) -> None:
        if self.current < 0:
            return
        self.style_ = self._controller.update(self.style_, self.current, {"text_template": text})
        self.drafted.emit(self.style_)
        self._typing.start()
        self._sync_track()
        self._redraw.start()

    def commit_text(self) -> None:
        if self._typing.isActive():
            self._typing.stop()
            self.refresh()
            self.edited.emit(self.style_)

    def tags(self):
        return title_available_tags(self.context.track) if self.context.track is not None else []

    # ------------------------------------------------------------------ place

    def rows(self, index: int | None = None) -> TitleRows:
        title = self.titles[self.current if index is None else index]
        return TitleRows(self.style_, title, self.context.track or TimingTrack(), self._size)

    def put_rows(self, rows: TitleRows) -> None:
        """One finished change of the selected title."""
        if rows.title != self.title:
            self._apply(self._replace(self.current, rows.title))

    def _set_place(self, layout) -> None:
        self._change(self.current, own_layout=layout, layout_index=None)

    def _pick_corner(self, vertical: str, side: str) -> None:
        if self.title.row_styles:
            rows = self.rows()
            self.put_rows(rows.corner(rows.shown, vertical, side))
        else:
            self._set_place(placement.set_anchor(self._place(), vertical, side, self._size))

    def _set_gap(self, value: int) -> None:
        if self.title.row_styles:
            rows = self.rows()
            self.put_rows(rows.set_gap(rows.shown, value))
        else:
            self._set_place(replace(self._place(), line_gap_px=value))

    def _pick_layout(self, value) -> None:
        if value == "own":
            self._set_place(self._place())
        elif value is not None:
            self._change(self.current, own_layout=None, layout_index=int(value))

    def _moved(self, layout, finished: bool) -> None:
        rows = self.rows()
        if len(rows.groups) > 1:
            if finished:
                self.put_rows(rows.move(rows.shown, *self.canvas.shift))
            return
        self.place.show_place(layout, self._row_count())
        if finished:
            self._set_place(layout)

    def _scaled(self, percent: int, finished: bool) -> None:
        self.place.show_scale(percent)
        if finished:
            self._change(self.current, scale_pct=percent)

    def _row_count(self) -> int:
        return len(self._text(self.title).split("\n"))

    # ------------------------------------------------------------------ look

    def _pick_scheme(self, name) -> None:
        title = self.title
        changes = {"scheme_name": name}
        if title_uniform_role_label(title.text_template, title.char_role_labels):
            # One role covers every character, so the scheme would change nothing.
            changes["char_role_labels"] = []
        self._change(self.current, **changes)

    def _pick_role(self, row: int, role: str) -> None:
        assigned = assign_role_to_title_rows(self.title, [row], role)
        if assigned is not None:
            self._apply(self._replace(self.current, assigned.title))

    def _row_roles(self, title):
        labels = normalize_title_char_role_labels(title.text_template, title.char_role_labels)
        for template, row in zip(title.text_template.split("\n"), labels, strict=True):
            text = self._text(replace(title, text_template=template)).strip() or template
            used = set(row)
            yield text, (next(iter(used)) or "") if len(used) == 1 else "" if not used else None

    # ------------------------------------------------------------------ time

    def _set_time(self, title: TitleOverlay, key: str | None = None) -> None:
        if title != self.title:
            self._apply(self._replace(self.current, title), key=key)

    def _place_segment(self, index: int, key: str, begin: int, end: int) -> None:
        title = segments.place(self.titles[index], key, begin, end, self.total)
        # Shortening "always" turns it into a segment of its own.
        self._set_time(title, "0" if key == "whole" else key)

    def _add_segment(self) -> None:
        fades = (self.fades_provider() if self.fades_provider is not None
                 else (self.title.fade_in_ms, self.title.fade_out_ms))
        title, key = segments.add(self.title, self.total, fades)
        self._set_time(title, key)
        self.track.reveal(self.current, key)

    def _transition(self, side: str, effect: str, ms: int) -> None:
        title = self.title
        if self._controller.time_source_index(self.style_, self.current) is None:
            title = segments.set_fade(title, self.key, side, ms)
        if effect != "none":
            title = replace(title, **{"entry_effect" if side == "in" else "exit_effect": effect})
        if title == self.title:
            self._sync_time()  # The length belongs to the title it follows.
        else:
            self._set_time(title)

    def _pick_source(self, source) -> None:
        style = self._controller.set_time_source(self.style_, self.current, source)
        if style != self.style_:
            self._apply(style, key="")

    # ------------------------------------------------------------------ display

    def _text(self, title) -> str:
        return resolve_title_text(title, self.context.track or TimingTrack())

    def refresh(self) -> None:
        count = len(self.titles)
        self.current = min(max(self.current, 0), count - 1)
        self.track_card.setVisible(count > 0)
        self.empty.setVisible(count == 0)
        self.editor.setVisible(count > 0)
        if not count:
            self.key = ""
            self.canvas.set_sprites({})
            self.refreshed.emit()
            return
        found = self._segments(self.current)
        if self.key not in [s.key for s in found]:
            self.key = found[0].key
        title = self.title
        self._sync_track()
        self.content.sync(title.text_template, self.tags())
        self.place.show_place(self._place(), self._row_count(), len(title_group_starts(
            title.row_styles, title.text_template.count("\n") + 1)))
        self.place.show_scale(title.scale_pct)
        self.place.sync_layouts(self._populate_layouts, title, title_fallback_layout(self.style_).name)
        self.look.sync(title, [name for name in self.style_.custom_style_schemes if name != TITLE_SCHEME_NAME],
                       list(self._row_roles(title)))
        self._sync_time()
        self._sync_canvas()
        self._redraw.start()
        self.refreshed.emit()

    def _sync_track(self) -> None:
        self.track.set_song(self.total, segments.joined(self.context.lyrics))
        rows = []
        for index, title in enumerate(self.titles):
            source = self._controller.time_source_index(self.style_, index)
            text = " / ".join(filter(None, (line.strip() for line in self._text(title).split("\n"))))
            rows.append(TrackRow(text or title.text_template.strip().replace("\n", " / "), title.name, title.enabled,
                                 tuple(self._segments(index)), self.titles[source].name if source is not None else ""))
        self.track.set_rows(rows, self.current, self.key)

    def _sync_time(self) -> None:
        source = self._controller.time_source_index(self.style_, self.current)
        self.time.sync(
            segments.explicit(resolve_title_timing(self.style_, self.title)), self._segments(self.current), self.key,
            self.total, [(self.titles[i].name, i)
                         for i in self._controller.time_source_candidates(self.style_, self.current)],
            source, self.titles[source].name if source is not None else "",
            {name: getattr(self.style_, name) for name in ANIMATION_DIRECTION_TITLES})

    def _sync_canvas(self) -> None:
        title = self.title
        self.canvas.show_titles(
            self.current,
            {i: title_place(self.style_, item) for i, item in enumerate(self.titles)},
            scale_pct=title.scale_pct, single_row=self._row_count() == 1, faint=not title.enabled)

    # ------------------------------------------------------------------ picture

    def _moment(self) -> int:
        """The playhead if the title is on screen there, or else the middle of the segment."""
        segment = next((s for s in self._segments(self.current) if s.key == self.key), None)
        if segment is None:
            return 0
        playhead = self.context.playhead_ms
        at = playhead if segment.begin <= playhead < segment.end else (segment.begin + segment.end) // 2
        return at // 100 * 100

    def attach(self, canvas) -> None:
        """The title editor shows the same titles. ``None`` when it closes."""
        self._larger = canvas
        if canvas is not None:
            self._reload.start()
        elif not self.isVisible():
            self._rest()

    def pull_style(self) -> None:
        """Colors and fonts are edited on other pages."""
        if self.style_provider is not None and not self._typing.isActive():
            self.style_ = self.style_provider()
            self.refresh()

    def _watched(self) -> bool:
        return self.isVisible() or self._larger is not None

    def shown_titles(self) -> list[int]:
        """The selected title and those on screen with it."""
        at = self._moment()
        return [i for i, title in enumerate(self.titles) if i == self.current or (
            title.enabled and any(s.begin <= at < s.end for s in self._segments(i)))]

    def redraw(self) -> None:
        self._redraw.start()

    def _draw(self) -> None:
        if not self.titles or not self._watched():
            return
        self._show_background(self._moment())
        if self.isVisible():
            shown = self.shown_titles()
            self._drawn = tuple(shown)
            self.request(self._slot, self.canvas, [self.titles[i] for i in shown])
            self._drawn_ready()
        self.drawing.emit()

    def request(self, slot, canvas, titles, rows=None) -> None:
        """Ask for pictures of the titles, large enough for ``canvas``."""
        width = canvas.screen()[0].width() * canvas.devicePixelRatioF()
        clip = titles_clip(self.style_, titles, self.context.track, self._size,
                           next((w for w in _WIDTHS if w >= width), _WIDTHS[-1]), rows)
        key = ("titles", value_signature(clip))
        if key != slot.key or not slot.active:
            slot.show(key, lambda: clip)

    def _drawn_ready(self) -> None:
        if self._slot.ready:
            found = sprites(self._slot.loop, self._size)
            self.canvas.set_sprites(dict(zip(self._drawn, found, strict=True)))
        self._say()

    def _say(self) -> None:
        self.canvas.set_message(self.message(self._slot, self.canvas.ink(self.current) is not None))

    def message(self, slot, drawn: bool) -> str:
        title = self.title
        if not title.text_template.strip():
            return t("先输入标题文字")
        if not self._text(title).strip():
            return t("用到的标签在字幕文件里是空的，这个标题不会显示")
        if slot.ready or slot.loading and drawn:
            return ""
        return t("正在排版…") if slot.loading else t("标题画面不可用，可以用数值调整位置")

    def _set_background(self, *background) -> None:
        for canvas in filter(None, (self.canvas, self._larger)):
            canvas.set_background(*background)

    def _show_background(self, at: int) -> None:
        source = self.context.background
        at -= self.context.lead_in_ms
        if source is None or at < 0:
            self._set_background("black")
        elif source.kind == "solid":
            self._set_background(source.color)
        elif source.kind == "video":
            image = self._video.frame(at)
            if image is not None:  # Keep the last frame while the next one is decoded.
                self._set_background("black", image)
        else:
            path = Path(source.path) if source.kind == "image" else background_sequence_frame_path(source, at)
            self._set_background("black", self._still(path), source.image_fit == "cover")

    def _still(self, path) -> QImage | None:
        try:
            key = str(path), path.stat().st_mtime_ns
        except (OSError, AttributeError):
            return None
        if key not in self._images:
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            size = reader.size()
            if size.width() > 1920:
                reader.setScaledSize(size * (1920 / size.width()))
            if len(self._images) > 4:
                self._images.clear()
            self._images[key] = reader.read()
        return self._images[key]

    def _video_ready(self, ok: bool) -> None:
        if ok and self._watched() and self.titles:
            self._show_background(self._moment())

    # ------------------------------------------------------------------ events

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if self.style_provider is not None:
            self.style_ = self.style_provider()  # Colors and fonts are edited on other pages.
        if self.context_provider is not None:
            self._reload.start()
        self._redraw.start()

    def hideEvent(self, event):  # noqa: N802
        self.commit_text()
        if self._larger is None:
            self._rest()
        super().hideEvent(event)

    def _rest(self) -> None:
        self._redraw.stop()
        self._video.stop()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._redraw.start()


__all__ = ["TitleBoard", "TitleContext"]
