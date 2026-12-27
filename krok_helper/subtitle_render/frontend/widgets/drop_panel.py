"""三种素材区共用的"空态拖拽面板"基类。

每个素材面板有两个状态：

- **empty**：居中显示拖入提示 + 图标，点击 / 拖入都触发加载
- **populated**：显示真实内容（歌词列表 / 预览画面 / 波形）

子类只需要在 ``_init_content`` 里实例化"内容 widget"并塞进 ``content_layout``，
基类负责拖拽接受 / 拒绝 / 点击浏览 / 切页 / 主题刷新。

风格沿用 :class:`krok_helper.gui_qt.DropZoneCard`，但更轻量——本模块的卡片是
"嵌入工作台 / 嵌在 splitter 里"的子面板，不是顶层投放区。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QRectF, QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QLabel,
    QLayout,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import FluentIcon, PushButton

from krok_helper.localization import refresh_bound_text
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed, themed_container
from krok_helper.ui_motion import FeedbackMotion
from .text import caption


class _CenteredFlowLayout(QLayout):
    """Lay buttons out in centered rows, wrapping when the panel is narrow."""

    def __init__(self, parent: QWidget | None = None, *, h_spacing: int = 6, v_spacing: int = 6) -> None:
        super().__init__(parent)
        self._items = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 - Qt API
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 - Qt API
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802 - Qt API
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802 - Qt API
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt API
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt API
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt API
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt API
        width = max((item.sizeHint().width() for item in self._items), default=0)
        margins = self.contentsMargins()
        return QSize(width + margins.left() + margins.right(),
                     max((item.sizeHint().height() for item in self._items), default=0)
                     + margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, *, move: bool) -> int:
        margins = self.contentsMargins()
        left = rect.x() + margins.left()
        top = rect.y() + margins.top()
        available = max(0, rect.width() - margins.left() - margins.right())
        rows: list[list] = []
        row: list = []
        used = 0
        for item in self._items:
            size = item.sizeHint()
            needed = size.width() if not row else used + self._h_spacing + size.width()
            if row and needed > available:
                rows.append(row)
                row, used = [], 0
                needed = size.width()
            row.append((item, size))
            used = needed
        if row:
            rows.append(row)
        y = top
        for entries in rows:
            total = sum(size.width() for _, size in entries) + self._h_spacing * (len(entries) - 1)
            x = left + max(0, (available - total) // 2)
            row_height = max(size.height() for _, size in entries)
            for item, size in entries:
                if move:
                    item.setGeometry(QRect(QPoint(x, y), size))
                x += size.width() + self._h_spacing
            y += row_height + self._v_spacing
        return y - top - (self._v_spacing if rows else 0) + margins.bottom()


class _DropIcon(QWidget):
    """Draw the same vector glyph at every scale without loading an emoji font."""

    def __init__(self, icon: FluentIcon, parent: QWidget):
        super().__init__(parent)
        self._icon = icon
        self._lift: FeedbackMotion | None = None
        self.setFixedSize(72, 68)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_hovered(self, hovered: bool, *, animate: bool) -> None:
        if self._lift is None:
            if not hovered:
                return
            self._lift = FeedbackMotion(self, 150)
        self._lift.set_active(hovered, animate=animate)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.set_hovered(False, animate=False)
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = palette()
        lift = self._lift.currentValue() if self._lift else 0.0
        tile = QRectF(self.rect()).adjusted(7, 5, -7, -5).translated(0, -3 * lift)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if lift:
            painter.setPen(Qt.PenStyle.NoPen)
            shadow = QColor(p.accent_primary)
            for spread, alpha in ((4, 9), (2, 16), (0, 24)):
                shadow.setAlpha(round(alpha * lift))
                painter.setBrush(shadow)
                bounds = tile.adjusted(-spread, -spread, spread, spread).translated(0, 4 * lift)
                painter.drawRoundedRect(bounds, 16 + spread, 16 + spread)
        painter.setPen(QColor(p.input_border))
        painter.setBrush(QColor(p.accent_subtle_bg))
        painter.drawRoundedRect(tile, 16, 16)
        if lift:
            surface = QLinearGradient(tile.topLeft(), tile.bottomRight())
            surface.setColorAt(0, QColor(p.accent_hover))
            surface.setColorAt(1, QColor(p.accent_primary))
            painter.setOpacity(lift)
            painter.setBrush(surface)
            painter.setPen(QPen(QColor(p.accent_primary), 1))
            painter.drawRoundedRect(tile, 16, 16)
            painter.setOpacity(1)
        glyph = tile.adjusted(15, 15, -15, -15)
        self._icon.render(painter, glyph, fill=p.on_accent if lift >= 0.5 else p.result_accent_text)


class DropPanel(QFrame):
    """单文件拖拽接收面板，含 empty / populated 双状态。"""

    pathDropped = Signal(Path)
    """文件被拖入或选中（路径校验通过）时发出。"""

    browseRequested = Signal()
    """点击空态区时发出，宿主用 QFileDialog 选文件，再调 :meth:`set_populated`。"""

    def __init__(
        self,
        *,
        extensions: Iterable[str],
        empty_title: str,
        empty_hint: str,
        empty_icon: Optional[FluentIcon] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._extensions = {ext.lower() for ext in extensions}
        self._drag_state: str = "idle"  # idle / accept / reject
        self._populated: bool = False
        self._hovered: bool = False

        self.setObjectName("DropPanel")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._stack = QStackedWidget(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._stack)

        # 第 0 页：空态提示
        self._empty_page = QWidget(self._stack)
        empty_layout = QVBoxLayout(self._empty_page)
        empty_layout.setContentsMargins(20, 20, 20, 20)
        empty_layout.setSpacing(8)
        empty_layout.addStretch(1)

        if empty_icon:
            # Reserve the lift and shadow inside the icon, keeping the original
            # 60px tile slot and the text below it at their resting positions.
            empty_layout.setContentsMargins(20, 16, 20, 20)
            self._icon_label = _DropIcon(empty_icon, self._empty_page)
            empty_layout.addWidget(
                self._icon_label, 0, Qt.AlignmentFlag.AlignHCenter
            )
        else:
            self._icon_label = None  # type: ignore[assignment]

        self._title_label = caption(QLabel(empty_title, self._empty_page))
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_font = self.font()
        title_font.setPointSize(11)
        title_font.setBold(True)
        self._title_label.setFont(title_font)
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        themed(
            self._title_label,
            lambda: f"color: {palette().title_text};",
        )
        empty_layout.addWidget(self._title_label)

        self._hint_label = caption(QLabel(empty_hint, self._empty_page))
        self._hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint_label.setWordWrap(True)
        self._hint_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        themed(
            self._hint_label,
            lambda: f'color: {palette().text_hint}; font-size: 9pt;',
        )
        empty_layout.addWidget(self._hint_label)

        self._empty_actions = _CenteredFlowLayout(h_spacing=6, v_spacing=6)
        empty_layout.addLayout(self._empty_actions)
        empty_layout.addStretch(1)

        # 第 1 页：真实内容（由子类 / 调用方塞进来）
        self._content_page = QWidget(self._stack)
        self._content_layout = QVBoxLayout(self._content_page)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(0)

        self._stack.addWidget(self._empty_page)
        self._stack.addWidget(self._content_page)
        self._stack.setCurrentIndex(0)

        self.setProperty("dropState", self._panel_state())
        themed_container(self, self._panel_qss)

    # ------------------------------------------------------------------ public

    def retranslate_empty_state(self) -> None:
        refresh_bound_text(self._empty_page)

    def content_parent(self) -> QWidget:
        """Parent for large subtrees that should not be reparented after construction."""
        return self._content_page

    def set_content(self, widget: QWidget) -> None:
        """嵌入真实内容 widget。调用 :meth:`set_populated(True)` 才会切到这一页。"""
        # 清掉之前的
        while self._content_layout.count():
            item = self._content_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
        self._content_layout.addWidget(widget)

    def add_empty_action(self, text: str, callback) -> PushButton:
        """在空态提示下增加一个可直接发现的素材操作按钮。"""
        button = caption(PushButton(text, self._empty_page))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(callback)
        self._empty_actions.addWidget(button)
        return button

    def set_populated(self, populated: bool) -> None:
        """切换到内容页 / 空态页。"""
        populated = bool(populated)
        if populated == getattr(self, "_populated", None):
            # 重复设置只会整子树重刷 QSS（实测 ~200ms），空态切换必须幂等。
            return
        self._populated = populated
        self._stack.setCurrentIndex(1 if populated else 0)
        # 空态整块可点击浏览 → 手型；载入内容后恢复箭头，避免误导
        self.setCursor(
            Qt.CursorShape.ArrowCursor
            if populated
            else Qt.CursorShape.PointingHandCursor
        )
        self._apply_panel_style()

    def is_populated(self) -> bool:
        return self._populated

    def accepts(self, path: Path) -> bool:
        try:
            return path.is_file() and path.suffix.lower() in self._extensions
        except OSError:
            return False

    # ------------------------------------------------------------------ events

    def mousePressEvent(self, event):  # noqa: N802 — Qt API
        if event.button() == Qt.MouseButton.LeftButton and not self._populated:
            self.browseRequested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def dragEnterEvent(self, event):  # noqa: N802
        urls = event.mimeData().urls()
        if not urls:
            event.ignore()
            return
        path = Path(urls[0].toLocalFile()).expanduser()
        if self.accepts(path):
            self._drag_state = "accept"
            self._apply_panel_style()
            event.acceptProposedAction()
        else:
            self._drag_state = "reject"
            self._apply_panel_style()
            event.ignore()

    def dragLeaveEvent(self, event):  # noqa: N802
        self._drag_state = "idle"
        self._apply_panel_style()
        super().dragLeaveEvent(event)

    def enterEvent(self, event):  # noqa: N802
        self._hovered = True
        if not self._populated:
            self._apply_panel_style()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hovered = False
        if not self._populated:
            self._apply_panel_style()
        super().leaveEvent(event)

    def hideEvent(self, event):  # noqa: N802
        if self._hovered:
            self._hovered = False
            if not self._populated:
                self._apply_panel_style()
        super().hideEvent(event)

    def dropEvent(self, event):  # noqa: N802
        urls = event.mimeData().urls()
        self._drag_state = "idle"
        self._apply_panel_style()
        if not urls:
            event.ignore()
            return
        path = Path(urls[0].toLocalFile()).expanduser()
        if not self.accepts(path):
            event.ignore()
            return
        self.pathDropped.emit(path)
        event.acceptProposedAction()

    # ------------------------------------------------------------------ style

    def _panel_state(self) -> str:
        if self._drag_state != "idle":
            return self._drag_state
        if self._populated:
            return "populated"
        return "hover" if self._hovered else "empty"

    def _apply_panel_style(self) -> None:
        state = self._panel_state()
        if self.property("dropState") == state:
            return
        if self._icon_label is not None:
            self._icon_label.set_hovered(state == "hover", animate=state in ("empty", "hover"))
        # 面板可能包住整个属性编辑器。只清本控件的选择器缓存。
        self.setProperty("dropState", state)
        self.style().unpolish(self)
        self.style().polish(self)
        # QFrame 在 StyleChange 时才重新计算边框占用的布局空间。
        QCoreApplication.sendEvent(self, QEvent(QEvent.Type.StyleChange))
        self.update()

    def _panel_style_spec(self) -> tuple[str, int, str, str, int]:
        return self._style_for_state(self._panel_state(), palette())

    def _style_for_state(self, state: str, p) -> tuple[str, int, str, str, int]:
        """返回 (边框色, 边框宽, 边框线型, 背景色, 圆角)。"""
        if state == "accept":
            return p.accent_primary, 2, "dashed", p.table_row_hover, 8
        if state == "reject":
            return p.error_text, 2, "dashed", p.error_bg, 8
        if state == "hover":
            wash = (
                "qradialgradient(cx:0.5, cy:0.43, radius:0.58, fx:0.5, fy:0.43, "
                f"stop:0 {p.accent_subtle_bg}, stop:1 {p.card_bg})"
            )
            return p.input_border_focus, 1, "solid", wash, 10
        if state == "empty":
            return p.input_border_hover, 1, "dashed", p.card_bg, 10
        return p.card_border, 1, "solid", p.card_bg, 8

    def _panel_qss(self, selector: str, p) -> str:
        rules = []
        for state in ("empty", "hover", "accept", "reject", "populated"):
            color, width, style, bg, radius = self._style_for_state(state, p)
            rules.append(
                f'DropPanel{selector}[dropState="{state}"] {{ background-color: {bg}; '
                f"border: {width}px {style} {color}; border-radius: {radius}px; }}"
            )
        return "\n".join(rules)
