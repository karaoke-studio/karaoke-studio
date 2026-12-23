"""The layout canvas with the lyric page and video frame behind it.

The layout page owns it and may lend it to a larger window. It never touches
the project: ``edited`` hands every change to the owner.
"""
from __future__ import annotations

import sys
from copy import deepcopy
from dataclasses import replace

from PyQt6.QtCore import QEvent, QSignalBlocker, QTimer, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget, QWIDGETSIZE_MAX
from qfluentwidgets import CheckBox, FluentIcon as FIF, TransparentToolButton

from ...engine.style.title_semantics import title_layout_source
from ...engine.value_signature import value_signature
from ..widgets.theme import palette, themed
from .controls.inputs import WheelFocusedComboBox
from .controls.skia_thumbnail_service import SkiaThumbnailSlot
from .layout_canvas import LayoutCanvas
from .layout_preview import LayoutSource, VideoStill, page_clip, page_video_ms, preview_pages
from .text import add_choice, bind, caption, icon_tip

_WIDTHS = (640, 960, 1280, 1920)  # Rendered page widths, so resizing rarely renders again.


def button(text, slot):
    widget = caption(QPushButton(text))
    widget.setAutoDefault(False)
    widget.setMinimumHeight(32)
    widget.clicked.connect(slot)
    return widget


def choices(items, slot):
    widget = WheelFocusedComboBox()
    widget.setMinimumHeight(32)
    for text, key in items:
        add_choice(widget, text, key)
    widget.currentIndexChanged.connect(lambda: slot(widget.currentData()))
    return widget


def check(text, initial, slot):
    widget = caption(CheckBox(text))
    widget.setChecked(initial)
    widget.toggled.connect(slot)
    return widget


class LayoutStage(QWidget):
    edited = pyqtSignal(object, bool)  # layout, end of gesture
    changed = pyqtSignal()  # selection, page or measured rows
    expandRequested = pyqtSignal()

    def __init__(self, layout, style, size, parent=None):
        super().__init__(parent)
        self.enlarged = False
        self.appearance = style
        self.source = LayoutSource()
        self.provider = None
        self._lines = ()  # Lyric lines to turn to with the next reload.
        self.height_limit = 440
        self.pages, self.page = [], 0
        self._requested = None  # Layout of the newest render request.
        self._show_video = True  # The user's own choice, kept when a video fails.
        self._show = "lyrics"  # The same for a layout without lyrics.
        self.canvas = LayoutCanvas(size, style, self)
        self.canvas.draft = layout
        self.slot = SkiaThumbnailSlot(self.canvas, on_change=self._preview_ready)
        self.timer = QTimer(self, interval=100, singleShot=True)
        self.timer.timeout.connect(self._request)
        self.reload_timer = QTimer(self, interval=0, singleShot=True)
        self.reload_timer.timeout.connect(self._reload)
        self.video = VideoStill(self.source, self)
        self.video.finished.connect(self._video_ready)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.addWidget(self.canvas, 1)
        display = QHBoxLayout()
        display.setSpacing(3)
        self.view = choices([("真实歌词", "lyrics"), ("布局示意", "blocks")], self._view)
        self.view.hide()
        display.addWidget(self.view)
        self.video_box = check("视频背景", True, self._sync_video)
        self.video_box.clicked.connect(self._choose_video)
        bind(self.video_box.setToolTip, "显示当前页第一句开始时的视频画面。")
        display.addWidget(self.video_box)
        self.prev = self._tool(FIF.LEFT_ARROW, "上一页", lambda: self.go_to(self.page - 1))
        self.next = self._tool(FIF.RIGHT_ARROW, "下一页", lambda: self.go_to(self.page + 1))
        self.page_label = QLabel()
        self.longest = button("最长歌词", self._longest)
        bind(self.longest.setToolTip, "跳到字数最多的歌词所在页")
        for item in (self.prev, self.page_label, self.next, self.longest):
            display.addWidget(item)
        display.addStretch()
        self.fit = self._tool(FIF.FIT_PAGE, "适应窗口", lambda: self.canvas.set_zoom(1.))
        self.expand = self._tool(FIF.FULL_SCREEN, "放大编辑", lambda: self.expandRequested.emit())
        display.addWidget(self.fit)
        display.addWidget(self.expand)
        self.canvas.zoomChanged.connect(self._sharpen)
        root.addLayout(display)
        self.status = QLabel()
        self.status.setWordWrap(True)
        for label in (self.status, self.page_label):
            themed(label, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        root.addWidget(self.status)
        self.canvas.edited.connect(self._canvas_edited)
        self.canvas.selectionChanged.connect(self.changed)
        self._sync_pages()
        self._status()

    @staticmethod
    def _tool(icon, tip, slot):
        widget = TransparentToolButton(icon)
        widget.setFixedSize(30, 30)
        icon_tip(widget, tip)
        widget.clicked.connect(slot)
        return widget

    # ------------------------------------------------------------------ owner

    @property
    def draft(self):
        return self.canvas.draft

    @property
    def lyrics(self):
        return bool(self.pages) and self._show == "lyrics"

    def switch_to(self, index, layout):
        """Edit this layout of the project, with the lyrics that use it."""
        if index != self.source.layout_index:
            # Lyrics of the previous layout never appear in this one, not even
            # until the reload.
            self.source = replace(self.source, layout_index=index)
            self.pages, self.page = [], 0
            if self.canvas.frame is not None:
                self.canvas.show_page(None, None)
                self.canvas.waiting = True
            self.reload()
        self.set_layout(layout)

    def set_layout(self, layout, commit=True):
        """Show ``layout`` at once by moving the rows, then render it after a commit."""
        count = len(layout.line_alignments)
        resized = count != len(self.draft.line_alignments)
        self.canvas.draft = layout
        if any(i >= count for i in self.canvas.selection):
            self.canvas.selection = set()
        if resized:
            self._paginate()
        if commit and layout != self._requested:
            self._schedule()
        self.canvas.update()

    def set_appearance(self, style):
        if style is not self.appearance:
            self.appearance = style
            self.canvas.font_px = max(style.font_size_px, 1)
            self.canvas.vertical = style.vertical
            self._schedule()

    def set_output_size(self, size):
        if size != self.canvas.output:
            self.canvas.output = size
            self.canvas.show_page(None, None)
            self._fit_height()
            self._schedule()

    def set_provider(self, provider):
        """Follow the project's lyrics and video from now on."""
        self.provider = provider
        self.reload()

    def reload(self):
        """Read the lyrics and video again. A hidden canvas does it when it is shown."""
        if self.provider is not None and self.isVisible():
            self.reload_timer.start()

    def set_enlarged(self, on):
        """Fill a window, or go back to the height that fits the layout page."""
        self.enlarged = on
        canvas = self.canvas
        canvas.margins = (106, 100) if on else (76, 60)
        canvas.scroll_pans = on
        canvas.set_zoom(1.)
        self.video.keep = 8 if on else 3
        self.view.setVisible(on)
        self.expand.setVisible(not on)
        if not on:  # The page has no controls for these.
            self.view.setCurrentIndex(self.view.findData("lyrics"))
            canvas.guides = canvas.snap = True
            canvas.rulers = False
        self._fit_height()
        self._status()

    def show_lines(self, lines):
        """Turn to the page of these lyric lines. A hidden canvas does it when it is shown."""
        self._lines = tuple(lines)
        self.reload()

    def stop(self):
        self.timer.stop()
        self.reload_timer.stop()
        self.video.stop()

    # ------------------------------------------------------------------ pages

    def _reload(self):
        source, before = self.provider(), self.source
        self.source = source
        self.video.set_source(source)
        if source.video != before.video:
            self.video_box.setChecked(self._show_video)
        if source.track is before.track:
            self._paginate()
        else:
            self.pages, self.page = preview_pages(source, self.appearance, len(self.draft.line_alignments))
        turned = self._turn_to_lines()
        self._sync_pages()
        if turned or self.canvas.frame is None or not self.lyrics:
            self._request()
        else:
            self._schedule()

    def _turn_to_lines(self):
        """Stay on the current page if it already has one of the lines."""
        # Lines are compared by identity: those of another source are not on any page.
        wanted, self._lines = {id(line) for line in self._lines}, ()
        found = [i for i, page in enumerate(self.pages)
                 if any(id(self.source.track.lines[j]) in wanted for j in page)] if wanted else []
        if not found or self.page in found:
            return False
        self.page = found[0]
        return True

    def _paginate(self):
        """Split the pages again and stay on the lyrics that are on screen."""
        first = self.pages[self.page][0] if self.pages else None
        self.pages, current = preview_pages(self.source, self.appearance, len(self.draft.line_alignments))
        self.page = next((i for i, page in enumerate(self.pages) if first in page), current)
        self._sync_pages()

    def go_to(self, index):
        self.page = min(max(index, 0), len(self.pages) - 1)
        if self.lyrics:
            self._request()
        else:
            self.view.setCurrentIndex(self.view.findData("lyrics"))
        self._sync_pages()

    def _longest(self):
        lines = self.source.track.lines
        self.go_to(max(range(len(self.pages)), key=lambda i: max(
            sum(len(c.text) for c in lines[j].chars) for j in self.pages[i])))

    def _sync_pages(self):
        with QSignalBlocker(self.view):
            self.view.setCurrentIndex(self.view.findData(self._show if self.pages else "blocks"))
        self.view.setEnabled(bool(self.pages))
        for item in (self.prev, self.page_label, self.next, self.longest):
            item.setVisible(bool(self.pages))
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < len(self.pages))
        self.page_label.setText(f"{self.page + 1} / {len(self.pages)}")
        self.video_box.setEnabled(self.lyrics and self.source.video is not None)
        self._sync_video()

    # ------------------------------------------------------------------ lyrics

    def _view(self, key):
        self._show = key
        if self.lyrics:
            self._request()
        else:
            self._requested = None
            self.canvas.waiting = False
            self.canvas.show_page(None, None)
        self._sync_pages()
        self._status()
        self.changed.emit()

    def _schedule(self):
        if self.isVisible():
            self.timer.start()

    def _render_width(self):
        need = self.canvas.viewport()[0].width() * self.devicePixelRatioF()
        return next((width for width in _WIDTHS if width >= need), _WIDTHS[-1])

    def _request(self):
        self.timer.stop()
        if not self.lyrics:
            self.canvas.waiting = False
            self.canvas.show_page(None, None)
            self._status()
            self.changed.emit()
            return
        self._requested = self.draft
        clip = page_clip(self.source.track, self.pages[self.page], self.appearance, self.draft,
                         self.canvas.output, self._render_width())
        key = ("layout-page", value_signature(clip))
        if key != self.slot.key or not self.slot.active:
            # The worker reads the clip while the workbench stays editable.
            self.slot.show(key, lambda: replace(clip, track=deepcopy(clip.track)))
        self._preview_ready()

    def _preview_ready(self):
        """Keep the last picture until the next one is there. Only failures drop it."""
        if not self.lyrics:
            return
        if self.slot.ready:
            self.canvas.show_page(self.slot.loop, self._requested)
        elif not self.slot.loading:
            self.canvas.show_page(None, None)
        self.canvas.waiting = self.slot.loading
        self.canvas.update()
        self._status()
        self.changed.emit()

    def _sharpen(self):
        if self.canvas.frame is not None and self._render_width() > self.canvas.frame.pixel_size[0]:
            self._schedule()

    def _status(self):
        loading = self.slot.loading or self.timer.isActive()
        if self.lyrics and self.canvas.frame is None and loading:
            text = "正在排版…"
        elif self.lyrics and not self.slot.ready and not loading:
            text = "歌词预览不可用，已显示示意图。"
        elif self.source.track is not None and not self.pages and self._places_title():
            text = "标题正在使用这个布局，没有歌词使用它，已显示布局示意。标题不受智能水平影响。"
        elif self.source.track is not None and not self.pages:
            text = "没有歌词使用这个布局，已显示布局示意。把它指定给歌词页后，这里会显示真实歌词和智能水平的效果。"
        elif self.enlarged and sys.platform == "darwin":
            text = "点击歌词行或注音显示它的设置，框选或按 ⌘A 可整组拖动，松手生效。双击距离可输入数值。⌥ 暂停吸附，捏合或 ⌘ + 滚轮缩放，双指滑动或按住空格拖动来平移。"
        elif self.enlarged:
            text = "点击歌词行或注音显示它的设置，框选或按 Ctrl + A 可整组拖动，松手生效。双击距离可输入数值。Alt 暂停吸附，Ctrl + 滚轮缩放，空格拖动画布。"
        elif sys.platform == "darwin":
            text = "点击歌词行或注音显示它的设置，拖动后松手生效。双击距离可输入数值，捏合或 ⌘ + 滚轮缩放。"
        else:
            text = "点击歌词行或注音显示它的设置，拖动后松手生效。双击距离可输入数值，Ctrl + 滚轮缩放。"
        bind(self.status.setText, text)

    def _places_title(self):
        """Whether a title that is switched on uses the layout being edited."""
        style = self.appearance
        layout = title_layout_source(style, self.source.layout_index)
        return any(title.enabled and title_layout_source(style, title.layout_index) is layout
                   for title in style.title_overlays)

    # ------------------------------------------------------------------ video

    def _choose_video(self, on):
        self._show_video = on

    def _sync_video(self):
        """Follow the current page. Layout blocks never get a video behind them."""
        if self.video_box.isEnabled() and self.video_box.isChecked():
            if not self.isVisible():
                return
            image = self.video.frame(page_video_ms(self.source, self.pages[self.page]))
            if image is None:
                return  # Hold the previous page's frame instead of flashing black.
            self.canvas.background = None if image.isNull() else image
        else:
            self.canvas.background = None
        self.canvas.update()

    def _video_ready(self, ok):
        if ok:
            self._sync_video()
        elif self.video_box.isChecked():
            self.video_box.setChecked(False)
            bind(self.status.setText, "无法读取当前视频帧。")

    # ------------------------------------------------------------------ events

    def _canvas_edited(self, layout, commit):
        self.set_layout(layout, commit)
        self.edited.emit(layout, commit)

    def _fit_height(self):
        if self.enlarged:
            self.canvas.setMinimumHeight(260)
            self.canvas.setMaximumHeight(QWIDGETSIZE_MAX)
            return
        w, h = self.canvas.output
        across, along = self.canvas.margins
        height = round((self.width() - across) * h / w) + along
        self.canvas.setFixedHeight(max(200, min(height, self.height_limit)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_height()
        self._sharpen()

    def showEvent(self, event):
        super().showEvent(event)
        if self.provider is not None:
            self.canvas.waiting = True
            self.reload_timer.start()
        else:
            self._sync_video()
            self._request()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.canvas.update()  # Block labels are translated while painting.
            self.changed.emit()

    def hideEvent(self, event):
        self.stop()
        super().hideEvent(event)


__all__ = ["LayoutStage", "button", "check", "choices"]
