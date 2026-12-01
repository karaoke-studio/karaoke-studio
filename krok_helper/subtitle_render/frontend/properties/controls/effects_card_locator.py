"""特效页的浮动卡片标签；切换标签仅改变界面位置和展开状态。"""

from PyQt6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLayout, QScrollArea,
    QSizePolicy, QToolButton, QWidget,
)

from krok_helper.subtitle_render.frontend.widgets.theme import palette
from .page_navigation import PropertyNavigationScrollArea, PropertyNavigationScrollButton
from .widgets import CollapsibleSection
from ..text import bind


class _CardTextTab(QToolButton):
    """二级页签用文字和短线表示选中，保留整块区域响应点击。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        font = self.font()
        font.setPixelSize(13)
        self.setFont(font)
        self.setMouseTracking(True)
        self._keyboard_focus = False

    def focusInEvent(self, event) -> None:  # noqa: N802
        """用 Tab 或 Shift+Tab 到达标签时显示键盘焦点框。"""
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        super().focusInEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """鼠标再次点中已有焦点的标签时，也要收起键盘焦点框。"""
        self._keyboard_focus = False
        self.update()
        super().mousePressEvent(event)

    def show_keyboard_focus(self) -> None:
        """方向键停在边界或空格激活当前项时，焦点对象可能不变。"""
        self._keyboard_focus = True
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        """始终按选中时的字重留宽，来回切换时相邻标签不会移动。"""
        font = self.font()
        font.setWeight(QFont.Weight.DemiBold)
        return QSize(QFontMetrics(font).horizontalAdvance(self.text()) + 22, 30)

    def paintEvent(self, event) -> None:  # noqa: N802
        """点击后只保留选中标记；键盘用户另有独立的焦点提示。"""
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect())
        surface = bounds.adjusted(1, 1, -1, -1)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.underMouse() or self.isDown():
            color = p.secondary_button_pressed_bg if self.isDown() else p.secondary_button_hover_bg
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(surface, 5, 5)

        font = self.font()
        if self.isChecked():
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(p.text_primary if self.isChecked() else p.text_secondary))
        painter.drawText(bounds.adjusted(0, 0, 0, -2), Qt.AlignmentFlag.AlignCenter, self.text())
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.accent_primary))
            underline = QRectF(bounds.center().x() - 9, bounds.bottom() - 4, 18, 2.5)
            painter.drawRoundedRect(underline, 1.25, 1.25)

        if self.hasFocus() and self._keyboard_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.input_border_focus), 1.5))
            painter.drawRoundedRect(surface, 5, 5)
        painter.end()


class EffectsCardTabs(QFrame):
    """按现有卡片的顺序生成一行标签，宽度不足时单独横向浏览。"""

    def __init__(self, scroll: QScrollArea, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("EffectsCardTabs")
        bind(self.setAccessibleName, "特效卡片导航")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(34)
        self._scroll = scroll
        self._tabs: dict[CollapsibleSection, _CardTextTab] = {}
        self._pending: CollapsibleSection | None = None
        self._anchor: CollapsibleSection | None = None
        self._highlighted: CollapsibleSection | None = None
        self._position_timer = QTimer(self)
        self._position_timer.setSingleShot(True)
        self._position_timer.timeout.connect(self._scroll_to_target)
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.timeout.connect(self._clear_highlight)

        self._strip = QWidget()
        strip_layout = QHBoxLayout(self._strip)
        strip_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        strip_layout.setContentsMargins(0, 0, 0, 0)
        strip_layout.setSpacing(2)
        cards = scroll.widget().layout()
        short_labels = {"入退场/唱字动画": "动画", "粒子设置": "粒子"}
        for i in range(cards.count()):
            card = cards.itemAt(i).widget()
            if isinstance(card, CollapsibleSection):
                title = card.title_source
                button = _CardTextTab(self._strip)
                bind(button.setText, short_labels.get(title, title))
                bind(button.setToolTip, title)
                bind(button.setAccessibleName, title)
                button.setCheckable(True)
                button.setAutoExclusive(True)
                button.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _checked, target=card: self._locate(target))
                button.installEventFilter(self)
                strip_layout.addWidget(button)
                self._tabs[card] = button

        self._rail = PropertyNavigationScrollArea(self)
        self._rail.setFixedHeight(30)
        self._rail.setWidget(self._strip)
        self._previous = self._arrow(-1, "EffectsCardTabsPrevious", "向左浏览卡片")
        self._next = self._arrow(1, "EffectsCardTabsNext", "向右浏览卡片")
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(2)
        row.addWidget(self._previous)
        row.addWidget(self._rail, 1)
        row.addWidget(self._next)

        bar = self._rail.horizontalScrollBar()
        bar.valueChanged.connect(self._update_arrows)
        bar.rangeChanged.connect(self._update_arrows)
        vertical = self._scroll.verticalScrollBar()
        vertical.valueChanged.connect(self._track_scroll)
        vertical.rangeChanged.connect(self._reposition_after_layout)
        self._select(next(iter(self._tabs)))

    def _arrow(self, direction: int, name: str, label: str) -> PropertyNavigationScrollButton:
        """箭头仅翻看标签，不切换效果卡片。"""
        button = PropertyNavigationScrollButton(direction, self)
        button.setObjectName(name)
        bind(button.setAccessibleName, label)
        bind(button.setToolTip, label)
        button.setFixedSize(22, 24)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda: self._rail.scroll_by(direction * self._rail.viewport().width() // 2))
        button.hide()
        return button

    def sizeHint(self) -> QSize:  # noqa: N802
        """宽屏只占七个标签的实际宽度，剩余空间留给左侧。"""
        return QSize(self._strip.sizeHint().width() + 8, self.height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        overflow = self.width() < self.sizeHint().width()
        self._previous.setVisible(overflow)
        self._next.setVisible(overflow)
        self._update_arrows()

    def _update_arrows(self, *_args) -> None:
        """到达横向边界后禁用相应箭头。"""
        bar = self._rail.horizontalScrollBar()
        self._previous.setEnabled(bar.value() > bar.minimum())
        self._next.setEnabled(bar.value() < bar.maximum())

    def _select(self, card: CollapsibleSection) -> None:
        """更新标签选中态，保持当前项可见；此处不展开或修改卡片。"""
        button = self._tabs[card]
        for tab in self._tabs.values():
            tab.setFocusPolicy(Qt.FocusPolicy.StrongFocus if tab is button else Qt.FocusPolicy.ClickFocus)
        button.setChecked(True)
        self._rail.ensureWidgetVisible(button, 1, 0)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        """左右键与首末键可直接切换到屏幕外的卡片；空格沿用按钮点击行为。"""
        if event.type() == QEvent.Type.KeyPress:
            tabs = list(self._tabs.values())
            index = tabs.index(watched)
            destinations = {
                Qt.Key.Key_Left: max(0, index - 1), Qt.Key.Key_Right: min(len(tabs) - 1, index + 1),
                Qt.Key.Key_Home: 0, Qt.Key.Key_End: len(tabs) - 1,
                Qt.Key.Key_Return: index, Qt.Key.Key_Enter: index,
            }
            destination = destinations.get(event.key())
            if destination is not None:
                button = tabs[destination]
                button.click()
                button.setFocus(Qt.FocusReason.TabFocusReason)
                button.show_keyboard_focus()
                return True
            if event.key() == Qt.Key.Key_Space:
                watched.show_keyboard_focus()
        return super().eventFilter(watched, event)

    def _track_scroll(self, value: int) -> None:
        """手动滚动时按视口顶端同步标签，不触发卡片的点击行为。"""
        if self._pending is not None or not self.isVisible():
            return
        bar = self._scroll.verticalScrollBar()
        content = self._scroll.widget()
        margin = content.layout().contentsMargins().top()
        if self._anchor is not None:
            # 页尾的几张卡可能共用同一落点，展开后异步更新滚动范围时仍认准所选卡。
            anchor_y = max(0, min(self._anchor.y() - margin, bar.maximum()))
            if value == anchor_y:
                return
            self._anchor = None
        top = value + margin
        if value == bar.maximum() and value > 0:
            card = next(reversed(self._tabs))
        else:
            card = next((c for c in reversed(self._tabs) if c.y() <= top), next(iter(self._tabs)))
        if not self._tabs[card].isChecked():
            self._select(card)

    def _reposition_after_layout(self, *_args) -> None:
        """较长卡片在窄屏会再次换行；等滚动范围更新后按新布局校正一次。"""
        if self._anchor is not None and self.isVisible():
            self._pending = self._anchor
            self._position_timer.start(0)

    def _locate(self, card: CollapsibleSection) -> None:
        """只展开目标卡片；页尾多张卡同时可见时以用户点击的标签为准。"""
        self._clear_highlight()
        self._anchor = card
        self._pending = card
        self._select(card)
        card.set_expanded(True)
        # 等待展开和窄屏重排完成后再定位，连续选择时只处理最后一个目标。
        self._position_timer.start(0)

    def _scroll_to_target(self) -> None:
        """对齐目标卡片顶部，接近页尾时由滚动条自然限位。"""
        card = self._pending
        if card is not None and self.isVisible():
            content = self._scroll.widget()
            layout = content.layout()
            layout.activate()
            top = card.mapTo(content, QPoint()).y() - layout.contentsMargins().top()
            self._scroll.verticalScrollBar().setValue(top)
            if self._highlighted is not card:
                self._mark_title(card, True)
                self._highlighted = card
                self._highlight_timer.start(900)
        if not self._position_timer.isActive():
            self._pending = None

    @staticmethod
    def _mark_title(card: CollapsibleSection, highlighted: bool) -> None:
        """短暂强调实际定位的卡头，便于在页尾同时出现多张卡时辨认。"""
        header = card.header
        header.setProperty("cardLocated", highlighted)
        header.style().unpolish(header)
        header.style().polish(header)
        header.update()

    def _clear_highlight(self) -> None:
        """清除上一张卡的标题提示。"""
        self._highlight_timer.stop()
        if self._highlighted is not None:
            self._mark_title(self._highlighted, False)
            self._highlighted = None
