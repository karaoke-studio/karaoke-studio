"""在特效卡片标题滚出视口时，把同一行标题和开关停靠到滚区上沿。"""

from PyQt6.QtCore import QMargins, QPoint, Qt
from PyQt6.QtWidgets import QApplication, QFrame, QScrollArea, QWIDGETSIZE_MAX

from .widgets import CollapsibleSection


class EffectsHeaderDock:
    """标题在卡中时沿用原布局，吸顶时借用视口上边距。"""

    def __init__(self, scroll: QScrollArea) -> None:
        self._scroll = scroll
        self._base_margins = scroll.viewportMargins()
        self._card: CollapsibleSection | None = None
        self._limited: CollapsibleSection | None = None
        self._height = 0
        self.adjusting = False
        self._host = QFrame(scroll)
        self._host.setObjectName("SubtitlePropertySection")
        self._host.hide()

    @staticmethod
    def arrange_switch(card: CollapsibleSection) -> None:
        """特效卡片的开关紧随标题，右侧空间留给导航；仍使用原来接好信号的控件。"""
        switch = card.header_switch
        if switch is None:
            return
        # 标题按钮原先右侧的留白用于整行展开；现在由开关前的间距分隔两个点击区。
        card.header.setStyleSheet("QToolButton#SubtitlePropertySectionHeader { padding-right: 0px; }")
        row = card.header.parentWidget().layout()
        row.removeWidget(switch)
        after_title = row.indexOf(card.header) + 1
        row.insertSpacing(after_title, 6)
        row.insertWidget(after_title + 1, switch, 0, Qt.AlignmentFlag.AlignVCenter)

    def logical_top(self, card: CollapsibleSection) -> int:
        """返回标题未移出时的卡片坐标，保证前后两张卡之间的切换边界不变。"""
        top = card.y()
        if self._card is not None and top > self._card.y():
            top += self._height
        return top

    def _header_width(self, card: CollapsibleSection) -> int:
        """部分旧参数有较大的最小宽度；标题与开关始终收在可见卡片的两侧边距内。"""
        if self._limited is not None and self._limited is not card:
            self._limited.header.parentWidget().setMaximumWidth(QWIDGETSIZE_MAX)
            self._limited.layout().activate()
            self._limited = None
        rect = card.contentsRect()
        left = card.mapTo(self._scroll, rect.topLeft()).x()
        gutter = self._scroll.widget().layout().contentsMargins().right()
        right = self._scroll.viewport().geometry().right() - gutter - (card.rect().right() - rect.right())
        width = max(0, min(rect.width(), right - left + 1))
        limit = width if width < rect.width() else QWIDGETSIZE_MAX
        row = card.header.parentWidget()
        if row.maximumWidth() != limit:
            row.setMaximumWidth(limit)
            card.layout().activate()
            self._limited = card if width < rect.width() else None
        return width

    def sync(self, active: CollapsibleSection) -> None:
        """原卡头仍可见时归位；向上滚出以后，同时为标题和开关预留空间。"""
        if self.adjusting:
            return
        scroll = self._scroll
        bar = scroll.verticalScrollBar()
        value = bar.value()
        title_top = self.logical_top(active) + active.contentsRect().top()
        pinned = active if value > title_top else None
        self.adjusting = True
        try:
            if pinned is not self._card:
                focus = QApplication.focusWidget()
                if self._card is not None:
                    old_row = self._card.header.parentWidget()
                    self._card.layout().insertWidget(0, old_row)
                    old_row.show()
                    self._card.layout().activate()
                self._card = pinned
                self._height = 0
                if pinned is not None:
                    row = pinned.header.parentWidget()
                    self._height = row.height()
                    pinned.layout().removeWidget(row)
                    row.setParent(self._host)
                    row.show()
                    pinned.layout().activate()
                # 拿出一行后，正文和视口等量缩短，保留鼠标原本浏览的位置。
                scroll.widget().layout().activate()
                margins = QMargins(self._base_margins)
                margins.setTop(margins.top() + self._height)
                scroll.setViewportMargins(margins)
                bar.setValue(value)
                self._host.setVisible(pinned is not None)
                if focus is not None and focus.isVisible() and QApplication.focusWidget() is None:
                    focus.setFocus(Qt.FocusReason.OtherFocusReason)
            width = self._header_width(active)
            if pinned is not None:
                # 复用卡片样式，保证吸顶前后的字体、主题和标题高亮一致。
                if self._host.styleSheet() != pinned.styleSheet():
                    self._host.setStyleSheet(pinned.styleSheet())
                viewport = scroll.viewport().geometry()
                x = pinned.mapTo(scroll, QPoint()).x()
                contents = pinned.contentsRect()
                frame_width = pinned.width() - contents.width()
                self._host.setGeometry(x, viewport.top() - self._height, width + frame_width, self._height)
                pinned.header.parentWidget().setGeometry(contents.left(), 0, width, self._height)
                self._host.raise_()
            active.header.parentWidget().layout().activate()
        finally:
            self.adjusting = False
