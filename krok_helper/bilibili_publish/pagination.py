"""Page navigation as on websites: ‹ 1 … 4 5 [6] 7 8 … 30 ›, plus jumping to a typed page."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QIntValidator, QPainter
from PyQt6.QtWidgets import QAbstractButton, QHBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, FluentIcon as FIF, LineEdit, getFont

from krok_helper.localization import bind_text
from krok_helper.qt_ui_font import windows_ui_font

from .widgets import CONTEXT, _t, palette, themed

JUMP = 5  # pages an ellipsis skips
BACK, FORWARD = "back", "forward"  # the two ellipses in ``page_items``
MAX_SLOTS = 9  # first, ellipsis, five around the current page, ellipsis, last


def page_items(page: int, pages: int) -> list[int | str]:
    """The page buttons to show: every page when few, else the first, the last, the five around
    ``page``, and an ellipsis (``BACK`` / ``FORWARD``) wherever more than one page is left out."""

    if pages <= MAX_SLOTS:
        return list(range(1, pages + 1))
    start = max(2, min(page - 2, pages - 5))
    end = start + 4
    items: list[int | str] = [1]
    if start > 3:
        items.append(BACK)
    elif start == 3:
        items.append(2)  # one hidden page is shown rather than replaced by an ellipsis
    items.extend(range(start, end + 1))
    if end < pages - 2:
        items.append(FORWARD)
    elif end == pages - 2:
        items.append(pages - 1)
    items.append(pages)
    return items


class _PageButton(QAbstractButton):
    """A page number, an ellipsis or a ‹ › arrow, painted like a light web pager button."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.item: int | str = 0
        self.current = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def show_item(self, item: int | str, *, current: bool = False) -> None:
        self.item = item
        self.current = current
        tips = {BACK: "向前 5 页", FORWARD: "向后 5 页", "prev": "上一页", "next": "下一页"}  # 5 = JUMP
        self.setToolTip(_t(tips[item]) if isinstance(item, str) else "")
        self.setText(str(item) if isinstance(item, int) else "")
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        if not isinstance(self.item, int):
            return QSize(32, 32)
        width = QFontMetrics(self._font()).horizontalAdvance(str(self.item)) + 18
        return QSize(max(32, width), 32)

    def _font(self):
        weight = QFont.Weight.DemiBold if self.current else QFont.Weight.Normal
        return windows_ui_font(getFont(14, weight), device=self)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        hovered = self.underMouse() and self.isEnabled()
        if self.current:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.accent_primary))
            painter.drawRoundedRect(rect, 6, 6)
        elif hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.secondary_button_hover_bg))
            painter.drawRoundedRect(rect, 6, 6)
        if self.item in ("prev", "next"):
            painter.setOpacity(1.0 if self.isEnabled() else 0.35)
            icon = FIF.LEFT_ARROW if self.item == "prev" else FIF.RIGHT_ARROW
            icon.icon().paint(painter, self.rect().adjusted(9, 9, -9, -9))
            painter.end()
            return
        if self.current:
            color = QColor(p.on_accent)
        elif hovered:
            color = QColor(p.accent_primary)
        else:
            color = QColor(p.text_primary if isinstance(self.item, int) else p.text_hint)
        painter.setPen(color)
        painter.setFont(self._font())
        if isinstance(self.item, int):
            text = str(self.item)
        else:
            text = ("«" if self.item == BACK else "»") if hovered else "…"  # hover shows where it jumps
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)
        painter.end()


class Pagination(QWidget):
    """‹ 1 … 4 5 [6] 7 8 … 30 ›  跳至 [  ] 页 — asks for pages through ``pageRequested``."""

    pageRequested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page = 1
        self.pages = 1
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.prev_button = _PageButton(self)
        self.prev_button.show_item("prev")
        self.prev_button.clicked.connect(lambda: self._request(self.page - 1))
        layout.addWidget(self.prev_button)
        self.slots: list[_PageButton] = []
        for _ in range(MAX_SLOTS):
            slot = _PageButton(self)
            slot.clicked.connect(lambda _checked=False, s=slot: self._clicked(s))
            layout.addWidget(slot)
            self.slots.append(slot)
        self.next_button = _PageButton(self)
        self.next_button.show_item("next")
        self.next_button.clicked.connect(lambda: self._request(self.page + 1))
        layout.addWidget(self.next_button)
        layout.addSpacing(10)
        self.jump_prefix = CaptionLabel(self)
        bind_text(self.jump_prefix.setText, CONTEXT, "跳至")
        self.jump_edit = LineEdit(self)
        self.jump_edit.setFixedWidth(58)
        self.jump_edit.setValidator(QIntValidator(1, 999_999, self.jump_edit))
        self.jump_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bind_text(self.jump_edit.setToolTip, CONTEXT, "输入页码，按回车跳转")
        self.jump_edit.returnPressed.connect(self._jump)
        self.jump_suffix = CaptionLabel(self)
        bind_text(self.jump_suffix.setText, CONTEXT, "页")
        for label in (self.jump_prefix, self.jump_suffix):
            themed(label, lambda: f"color: {palette().text_secondary}; background: transparent;")
        layout.addWidget(self.jump_prefix)
        layout.addWidget(self.jump_edit)
        layout.addWidget(self.jump_suffix)
        self._render()

    def set_pages(self, page: int, pages: int) -> None:
        self.pages = max(1, pages)
        self.page = max(1, min(page, self.pages))
        self._render()

    def _render(self) -> None:
        items = page_items(self.page, self.pages)
        for slot, item in zip(self.slots, items + [0] * (len(self.slots) - len(items))):
            slot.setVisible(item != 0)
            if item != 0:
                slot.show_item(item, current=item == self.page)
        self.prev_button.show_item("prev")
        self.next_button.show_item("next")
        self.prev_button.setEnabled(self.page > 1)
        self.next_button.setEnabled(self.page < self.pages)
        self.jump_edit.setEnabled(self.pages > 1)

    def _clicked(self, slot: _PageButton) -> None:
        if slot.item == BACK:
            self._request(self.page - JUMP)
        elif slot.item == FORWARD:
            self._request(self.page + JUMP)
        elif isinstance(slot.item, int):
            self._request(slot.item)

    def _jump(self) -> None:
        text = self.jump_edit.text().strip()
        self.jump_edit.clear()
        if text.isdigit():
            self._request(int(text))

    def _request(self, page: int) -> None:
        page = max(1, min(page, self.pages))
        if page != self.page:
            self.pageRequested.emit(page)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.LanguageChange:
            self._render()  # the arrows' and ellipses' tooltips
        super().changeEvent(event)
