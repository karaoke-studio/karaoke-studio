"""Responsive layout primitives shared by subtitle property pages."""

from __future__ import annotations

from typing import Any, Optional

from ..text import bind

from PyQt6.QtCore import (
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWIDGETSIZE_MAX,
)

from krok_helper.subtitle_render.frontend.properties.controls.widgets import (
    CollapsibleSection,
    subgroup_label,
)
from krok_helper.subtitle_render.frontend.widgets.theme import control_qss, palette, themed, themed_container


_COMPACT_CONTROL_HEIGHT = 32


def property_field(
    label_text: str,
    control: QWidget,
    *,
    parent: Optional[QWidget] = None,
    wrap_label: bool = False,
    label_suffix: Optional[QWidget] = None,
) -> QWidget:
    """Wrap one property control with its standard vertical label.

    ``wrap_label`` lets a label that enumerates several controls (and is
    therefore long) break onto a second line instead of becoming the field's
    minimum width, which would keep a responsive grid from narrowing.
    ``label_suffix`` optionally places a compact inline widget (such as a help
    badge) immediately after the label text.
    """
    box = QWidget(parent)
    box.setObjectName("SubtitlePropertyField")
    themed(box, lambda: "#SubtitlePropertyField { background: transparent; }")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    label = QLabel(box)
    bind(label.setText, label_text)
    label.setWordWrap(wrap_label)
    themed(label, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
    control.setParent(box)
    if label_suffix is None:
        layout.addWidget(label)
    else:
        label_suffix.setParent(box)
        label_row = QHBoxLayout()
        label_row.setContentsMargins(0, 0, 0, 0)
        label_row.setSpacing(4)
        label_row.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        label_row.addWidget(label_suffix, 0, Qt.AlignmentFlag.AlignVCenter)
        label_row.addStretch(1)
        layout.addLayout(label_row)
    layout.addWidget(control)
    return box


def compact_property_control(widget: QWidget) -> None:
    """Apply the shared compact sizing and focus contract to one input."""
    widget.setMinimumWidth(0)
    widget.setFixedHeight(_COMPACT_CONTROL_HEIGHT)
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)


def style_property_section(frame: QFrame) -> None:
    """Bind the card and its detached header host to the same theme rules."""
    themed_container(frame, lambda selector, p: _card_qss(
        f"QFrame#SubtitlePropertySection{selector}", p, header=True,
    ))


def property_section(
    title: str,
    *,
    switch: bool = False,
    parent: Optional[QWidget] = None,
) -> tuple[CollapsibleSection, QVBoxLayout]:
    """Build one styled, titled and optionally switchable property card."""
    section = CollapsibleSection(title, parent, switch=switch)
    style_property_section(section)
    return section, section.content_layout


def plain_property_card(parent: Optional[QWidget] = None) -> tuple[QFrame, QVBoxLayout]:
    """Build an untitled, non-collapsible property card."""
    card = QFrame(parent)
    card.setObjectName("SubtitlePropertyCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(10)
    themed_container(card, lambda selector, p: _card_qss(
        f"QFrame#SubtitlePropertyCard{selector}", p, header=False,
    ))
    return card, layout


def _card_qss(scope: str, p, *, header: bool) -> str:
    header_qss = f"""
        {scope} QWidget#SubtitlePropertySectionHeaderRow {{
            background: {p.workflow_bar_brush};
            border-top-left-radius: 7px;
            border-top-right-radius: 7px;
        }}
        {scope} QToolButton#SubtitlePropertySectionHeader {{
            color: {p.title_text};
            border: 0;
            padding: 10px 12px;
            font-size: 10.5pt;
            font-weight: 700;
            text-align: left;
        }}
        {scope} QToolButton#SubtitlePropertySectionHeader:hover {{
            color: {p.result_accent_text};
        }}
    """ if header else ""
    return f"""
        {scope} {{
            background: {p.card_bg};
            border: 1px solid {p.card_border};
            {p.raised_edge_qss}
            border-radius: 8px;
        }}
        {header_qss}
        {scope} QWidget {{
            background: transparent;
        }}
        {control_qss(scope, colors=p)}
    """


def inline_property_section(
    title: str,
    parent: Optional[QWidget] = None,
) -> tuple[QWidget, QVBoxLayout]:
    """Build a nested untitled section identified by an accent subheading."""
    section = QWidget(parent)
    layout = QVBoxLayout(section)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)
    layout.addWidget(subgroup_label(title))
    return section, layout


class ResponsivePropertyPair(QWidget):
    """Place two property cards side by side only while they genuinely fit."""

    _UNSTACK_HYSTERESIS_PX = 6

    def __init__(
        self, parent: Optional[QWidget] = None, *, min_side_width: int = 0
    ) -> None:
        super().__init__(parent)
        self._first: Optional[QWidget] = None
        self._divider: Optional[QFrame] = None
        self._second: Optional[QWidget] = None
        self._stacked: Optional[bool] = None
        self._min_side_width = min_side_width

        self._layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(12)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_spacing(self, spacing: int) -> None:
        """Set the inter-card gap before/after ``set_widgets``.

        A tighter gap is used by the role colour/font row: at a 50/50
        workspace split the pair is only a few pixels short of the preferred
        width, and trimming the gap lets both cards stay side by side.
        """
        self._layout.setSpacing(max(0, int(spacing)))
        self.updateGeometry()

    def set_widgets(
        self, first: QWidget, divider: Optional[QFrame], second: QWidget
    ) -> None:
        self._first = first
        self._divider = divider
        self._second = second
        self._layout.addWidget(first)
        if divider is not None:
            self._layout.addWidget(divider)
        self._layout.addWidget(second)
        self._layout.setAlignment(first, Qt.AlignmentFlag.AlignTop)
        self._layout.setAlignment(second, Qt.AlignmentFlag.AlignTop)
        self._sync_direction(force=True)

    def is_stacked(self) -> bool:
        return bool(self._stacked)

    def _divider_width(self) -> int:
        if self._divider is None:
            return 0
        return max(1, self._divider.sizeHint().width())

    def _spacing_count(self) -> int:
        return 2 if self._divider is not None else 1

    def _stretch_width(self, widget: QWidget) -> int:
        """Side-by-side stretch must follow the preferred width, not 1:1.

        The color card and font card have very different preferred widths
        (324 vs 253). Equal stretch starves the wider card even when the pair
        is above the breakpoint computed from the sum of both preferred
        widths; the narrower card then keeps the unused space.
        """
        return max(
            1,
            widget.minimumSizeHint().width(),
            widget.sizeHint().width(),
        )

    def horizontal_width_hint(self) -> int:
        if self._first is None or self._second is None:
            return 0
        first_width = max(
            self._first.minimumSizeHint().width(), self._first.sizeHint().width()
        )
        second_width = max(
            self._second.minimumSizeHint().width(), self._second.sizeHint().width()
        )
        chrome = self._divider_width() + self._layout.spacing() * self._spacing_count()
        return max(
            first_width + second_width + chrome,
            self._min_side_width * 2 + chrome,
        )

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        if self._first is None or self._second is None:
            return super().minimumSizeHint()
        width = max(
            self._first.minimumSizeHint().width(),
            self._second.minimumSizeHint().width(),
        )
        if self.is_stacked():
            divider_height = 1 if self._divider is not None else 0
            height = (
                self._first.minimumSizeHint().height()
                + self._second.minimumSizeHint().height()
                + divider_height
                + self._layout.spacing() * self._spacing_count()
            )
        else:
            height = max(
                self._first.minimumSizeHint().height(),
                self._second.minimumSizeHint().height(),
            )
        return QSize(width, height)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        self._sync_direction()
        super().resizeEvent(event)

    def _sync_direction(self, *, force: bool = False) -> None:
        if self._first is None or self._second is None:
            return
        required = self.horizontal_width_hint()
        if not force and self._stacked is not None:
            # Delay only the *unstacking* transition.  When the pair is
            # stacked, a scrollbar/hover jitter of a few pixels must not make
            # it jump back to side-by-side; once the cards are at minimum
            # width, stacking must still happen immediately so they never
            # clip.
            if self._stacked:
                stacked = self.width() < required + self._UNSTACK_HYSTERESIS_PX
            else:
                stacked = self.width() < required
        else:
            stacked = self.width() < required
        if not force and stacked == self._stacked:
            return
        self._stacked = stacked

        if stacked:
            self._layout.setDirection(QBoxLayout.Direction.TopToBottom)
            self._layout.setStretchFactor(self._first, 0)
            self._layout.setStretchFactor(self._second, 0)
            if self._divider is not None:
                self._divider.setMinimumWidth(0)
                self._divider.setMaximumWidth(QWIDGETSIZE_MAX)
                self._divider.setFixedHeight(1)
                self._divider.setFrameShape(QFrame.Shape.HLine)
                self._divider.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
                )
        else:
            self._layout.setDirection(QBoxLayout.Direction.LeftToRight)
            self._layout.setStretchFactor(
                self._first, self._stretch_width(self._first)
            )
            self._layout.setStretchFactor(
                self._second, self._stretch_width(self._second)
            )
            if self._divider is not None:
                self._divider.setMinimumHeight(0)
                self._divider.setMaximumHeight(QWIDGETSIZE_MAX)
                self._divider.setFixedWidth(1)
                self._divider.setFrameShape(QFrame.Shape.VLine)
                self._divider.setSizePolicy(
                    QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding
                )
        self.updateGeometry()


def property_section_pair(first: QWidget, second: QWidget) -> ResponsivePropertyPair:
    """Build the standard two-card responsive property row."""
    pair = ResponsivePropertyPair(min_side_width=270)
    pair._layout.setSpacing(10)
    for card in (first, second):
        card.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
    pair.set_widgets(first, None, second)
    return pair


class ResponsiveControlPair(ResponsivePropertyPair):
    """Keep two compact controls side by side for as long as they genuinely fit.

    Same reflow contract as :class:`ResponsivePropertyPair`, but measured on
    each side's *minimum* width: input controls (spin boxes, colour slots) carry
    a very wide preferred size, so the card-oriented heuristic would stack them
    even when there is room to spare.
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._layout.setSpacing(4)

    def set_widgets(self, first: QWidget, second: QWidget) -> None:  # type: ignore[override]
        super().set_widgets(first, None, second)

    def _stretch_width(self, widget: QWidget) -> int:
        # Compact controls carry a very wide preferred size; their side-by-side
        # breakpoint already measures minimum widths, so stretch must do the
        # same or a slider/colour slot would hog the row.
        return max(1, widget.minimumSizeHint().width())

    def horizontal_width_hint(self) -> int:
        if self._first is None or self._second is None:
            return 0
        return (
            self._first.minimumSizeHint().width()
            + self._second.minimumSizeHint().width()
            + self._layout.spacing()
        )


class ResponsiveFieldGrid(QWidget):
    """Reflow property fields into 1–N columns for the available width."""

    _item_alignment = Qt.AlignmentFlag(0)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        min_column_width: int = 150,
        max_columns: int = 4,
    ) -> None:
        super().__init__(parent)
        self._min_column_width = max(1, min_column_width)
        self._max_columns = max(1, max_columns)
        self._items: list[QWidget] = []
        self._spans: dict[QWidget, int] = {}
        self._columns = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(8)
        self._grid.setVerticalSpacing(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def add_field(
        self,
        label_text: str,
        control: QWidget,
        *,
        label_suffix: Optional[QWidget] = None,
    ) -> None:
        self.add_widget(property_field(label_text, control, parent=self, label_suffix=label_suffix))

    def add_widget(self, widget: QWidget) -> None:
        if widget.parentWidget() is not self:
            widget.setParent(self)
        self._items.append(widget)
        self._relayout(force=True)

    def set_span(self, widget: QWidget, columns: int) -> None:
        """Let a wide field take several columns when there are that many."""
        self._spans[widget] = columns
        self._relayout(force=True)

    def set_spacing(self, horizontal: int, vertical: int) -> None:
        self._grid.setHorizontalSpacing(horizontal)
        self._grid.setVerticalSpacing(vertical)

    def refresh_layout(self) -> None:
        """Re-flow after a field was explicitly hidden or shown again."""
        self._relayout(force=True)

    def clear(self) -> None:
        while self._grid.count():
            self._grid.takeAt(0)
        for widget in self._items:
            widget.deleteLater()
        self._items.clear()
        self._spans.clear()
        self._columns = 0

    def _visible_items(self) -> list[QWidget]:
        """Fields currently shown: explicitly hidden ones may not leave a hole.

        2026-10-24 用户口径：不适用的控件直接隐藏（不是灰掉）。隐藏后网格要
        重排，否则会按原下标留出空格。
        """
        return [item for item in self._items if not item.isHidden()]

    def _target_columns(self) -> int:
        spacing = self._grid.horizontalSpacing()
        fit = (max(self.width(), 1) + spacing) // (self._min_column_width + spacing)
        visible = len(self._visible_items())
        return int(max(1, min(fit, self._max_columns, max(1, visible))))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        base = super().minimumSizeHint()
        items = self._visible_items()
        if not items:
            return base
        width = max(item.minimumSizeHint().width() for item in items)
        return QSize(width, base.height())

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        self._relayout()
        super().resizeEvent(event)

    def _relayout(self, *, force: bool = False) -> None:
        # 隐藏的字段排到可见字段之后：它们本身不占空间（Qt 不给隐藏控件分配
        # 尺寸），所以既不会有空洞，也不会因为被移出布局而在重新显示时丢失位置。
        visible = self._visible_items()
        hidden = [item for item in self._items if item.isHidden()]
        items = visible + hidden
        columns = self._target_columns()
        if not force and columns == self._columns:
            return
        previous = max(self._columns, columns)
        self._columns = columns
        while self._grid.count():
            self._grid.takeAt(0)
        row = column = 0
        for widget in items:
            span = min(self._spans.get(widget, 1), columns)
            if column + span > columns:
                row, column = row + 1, 0
            self._grid.addWidget(widget, row, column, 1, span, self._item_alignment)
            column += span
        for column in range(previous):
            self._grid.setColumnStretch(column, 1 if column < columns else 0)
        self.updateGeometry()


class ResponsiveRoleHeader(QWidget):
    """Keep role navigation left-aligned and its preview right-aligned."""

    _UNSTACK_HYSTERESIS_PX = 24

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._navigation: Optional[QWidget] = None
        self._preview: Optional[QWidget] = None
        self._stacked: Optional[bool] = None
        self._layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(12)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_widgets(self, navigation: QWidget, preview: QWidget) -> None:
        self._navigation = navigation
        self._preview = preview
        self._layout.addWidget(
            navigation, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        self._layout.addStretch(1)
        self._spacer = self._layout.itemAt(1).spacerItem()
        self._layout.addWidget(
            preview, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop
        )
        self._sync_direction(force=True)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        """Allow the parent to narrow us enough to trigger stacking.

        The box layout's own minimum is navigation + preview + spacing (550),
        so without this override the parent can never shrink the header to the
        breakpoint and the right-hand preview is simply clipped.  Mirror the
        ResponsivePropertyPair contract: report the widest visible child rather
        than the side-by-side sum, even while currently horizontal.
        """
        if self._navigation is None or self._preview is None:
            return super().minimumSizeHint()
        navigation_width = (
            0
            if self._navigation.isHidden()
            else max(0, self._navigation.minimumSizeHint().width())
        )
        preview_width = (
            0
            if self._preview.isHidden()
            else max(0, self._preview.minimumSizeHint().width())
        )
        base = super().minimumSizeHint()
        return QSize(max(navigation_width, preview_width), base.height())

    def is_stacked(self) -> bool:
        return bool(self._stacked)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        self._sync_direction()
        super().resizeEvent(event)

    def _sync_direction(self, *, force: bool = False) -> None:
        if self._navigation is None or self._preview is None:
            return
        required = (
            self._navigation.sizeHint().width()
            + self._preview.sizeHint().width()
            + self._layout.spacing()
        )
        if not force and self._stacked is not None:
            if self._stacked:
                stacked = self.width() < required + self._UNSTACK_HYSTERESIS_PX
            else:
                stacked = self.width() < required
        else:
            stacked = self.width() < required
        if not force and stacked == self._stacked:
            return
        self._stacked = stacked
        self._layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if stacked
            else QBoxLayout.Direction.LeftToRight
        )
        if self._spacer is not None:
            self._spacer.changeSize(
                0,
                0,
                QSizePolicy.Policy.Minimum
                if stacked
                else QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )
        self._layout.setAlignment(
            self._navigation,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
        )
        self._layout.setAlignment(
            self._preview,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
        )
        self.updateGeometry()


class _GlyphToggleButton(QToolButton):
    """Self-painted icon toggle: glyph colors always follow the live palette,
    so no pixmap regeneration is needed on theme switch."""

    def __init__(self, glyph: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._glyph = glyph
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFixedSize(38, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event: Any) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: Any) -> None:
        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.isChecked():
            bg = QColor(p.accent_primary)
            border = QColor(p.accent_primary)
            fg = QColor(p.on_accent)
        elif self.underMouse():
            bg = QColor(p.secondary_button_hover_bg)
            border = QColor(p.secondary_button_hover_border)
            fg = QColor(p.text_secondary)
        else:
            bg = QColor(p.secondary_button_bg)
            border = QColor(p.secondary_button_border)
            fg = QColor(p.text_secondary)
        painter.setPen(QPen(border, 1))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 6, 6)
        self._draw_glyph(painter, fg)
        painter.end()

    def _draw_glyph(self, painter: QPainter, color: QColor) -> None:
        inner = QRectF(self.rect()).adjusted(11, 9, -11, -9)
        pen = QPen(color, 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        if self._glyph.startswith("align_"):
            # 三条横线，按左/中/右对齐——文本对齐的通用隐喻
            painter.setPen(pen)
            widths = (1.0, 0.6, 0.85)
            for index, ratio in enumerate(widths):
                y = inner.top() + inner.height() * index / (len(widths) - 1)
                line_w = inner.width() * ratio
                if self._glyph == "align_left":
                    x = inner.left()
                elif self._glyph == "align_right":
                    x = inner.right() - line_w
                else:
                    x = inner.center().x() - line_w / 2
                painter.drawLine(QPointF(x, y), QPointF(x + line_w, y))
        else:
            # pos_top / pos_middle / pos_bottom：屏幕框 + 一条粗线标出位置
            frame_pen = QPen(color, 1.2)
            painter.setPen(frame_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            frame = inner.adjusted(-2, -2, 2, 2)
            painter.drawRoundedRect(frame, 2, 2)
            painter.setPen(pen)
            if self._glyph == "pos_top":
                y = inner.top() + 1
            elif self._glyph == "pos_middle":
                y = inner.center().y()
            else:
                y = inner.bottom() - 1
            painter.drawLine(
                QPointF(inner.left() + 1, y), QPointF(inner.right() - 1, y)
            )


_ALIGN_SEGMENT_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("left", "align_left", "左对齐"),
    ("center", "align_center", "居中"),
    ("right", "align_right", "右对齐"),
)

_POSITION_SEGMENT_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("top", "pos_top", "顶部"),
    ("center", "pos_middle", "居中"),
    ("bottom", "pos_bottom", "底部"),
)


class _GlyphSegment(QWidget):
    """互斥图标按钮组（借鉴 N3 的对齐按钮）：三值枚举用下拉要点开才能看到
    选项，图标组当前值一眼可见、切换只要一次点击。

    ``setValue`` 在值变化时发射 ``valueChanged``，与 ComboBox 的
    ``setCurrentIndex`` 语义一致（面板同步路径靠 ``_syncing`` 防环）。
    """

    valueChanged = Signal(str)

    def __init__(
        self,
        options: tuple[tuple[str, str, str], ...],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self._buttons: dict[str, _GlyphToggleButton] = {}
        self._value = options[0][0]
        for value, glyph, tooltip in options:
            btn = _GlyphToggleButton(glyph, self)
            bind(btn.setToolTip, tooltip)
            bind(btn.setAccessibleName, tooltip)
            btn.clicked.connect(lambda _checked=False, v=value: self._on_clicked(v))
            layout.addWidget(btn, 0)
            self._buttons[value] = btn
        layout.addStretch(1)
        self._buttons[self._value].setChecked(True)

    def value(self) -> str:
        return self._value

    def setValue(self, value: str) -> None:  # noqa: N802 (Qt 风格)
        if value not in self._buttons or value == self._value:
            return
        self._value = value
        self._buttons[value].setChecked(True)
        self.valueChanged.emit(value)

    def _on_clicked(self, value: str) -> None:
        # autoExclusive 保证选中态互斥；重复点击已选中项不发信号
        if value == self._value:
            return
        self._value = value
        self.valueChanged.emit(value)


class SideBySide(QWidget):
    """Two widgets next to each other, or one below the other when there is no room.

    ``widest`` limits the second one, so that a wide page leaves the rest to the first.
    """

    def __init__(self, first: QWidget, second: QWidget, parent: Optional[QWidget] = None, *,
                 enough: int, spacing: int, widest: int = QWIDGETSIZE_MAX) -> None:
        super().__init__(parent)
        self._enough, self._widest = enough, widest
        self._second = second
        self._row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(spacing)
        self._row.addWidget(first, 1)
        self._row.addWidget(second, 1)
        second.setMaximumWidth(widest)
        self._narrowest = max(first.minimumSizeHint().width(), second.minimumSizeHint().width())

    @property
    def beside(self) -> bool:
        return self._row.direction() == QBoxLayout.Direction.LeftToRight

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # The wide arrangement must not keep the page from becoming narrow enough to leave it.
        return QSize(self._narrowest, super().minimumSizeHint().height())

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        wide = self.width() >= self._enough
        if self.beside != wide:
            self._row.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)
            self._second.setMaximumWidth(self._widest if wide else QWIDGETSIZE_MAX)
            self.updateGeometry()
        super().resizeEvent(event)


class LayoutBoard(QWidget):
    """The layout canvas with its settings: beside it on a wide panel, below it on a narrow one."""

    _SPACING = 12
    _CANVAS_WIDTH = 420  # Narrower than this, the canvas gets a row of its own.
    _SETTINGS_WIDTH = 312
    _HEIGHTS = (440, 340)  # Tallest canvas beside and above the settings.

    def __init__(self, navigation: QWidget, actions: QWidget, stage: QWidget,
                 settings: QWidget, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._navigation, self._actions = navigation, actions
        self.stage, self._settings = stage, settings
        self._mode: Optional[tuple[bool, int]] = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        self._header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._header.addWidget(navigation, 0, Qt.AlignmentFlag.AlignLeft)
        self._header.addWidget(actions, 0, Qt.AlignmentFlag.AlignRight)
        root.addLayout(self._header)
        self._body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._body.setSpacing(self._SPACING)
        self._body.addWidget(stage, 1, Qt.AlignmentFlag.AlignTop)
        self._body.addWidget(settings, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(self._body, 1)
        self._arrange()

    def set_enlarged(self, on: bool) -> None:
        """Fill a window of its own, or follow the width of the page."""
        self.stage.set_enlarged(on)
        self._body.setAlignment(self.stage, Qt.AlignmentFlag(0) if on else Qt.AlignmentFlag.AlignTop)

    @staticmethod
    def _width(widget: QWidget) -> int:
        return max(widget.minimumSizeHint().width(), widget.sizeHint().width())

    @property
    def beside(self) -> bool:
        """The settings are to the right of the canvas."""
        return bool(self._mode and self._mode[1])

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # Report the stacked width. The wide arrangement would keep the panel
        # from ever becoming narrow enough to leave it.
        width = max(widget.minimumSizeHint().width() for widget in
                    (self._navigation, self._actions, self.stage, self._settings))
        return QSize(width, super().minimumSizeHint().height())

    def event(self, event: Any) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self._arrange()  # Another language or number of rows needs other widths.
        return super().event(event)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        self._arrange()
        super().resizeEvent(event)

    def _arrange(self) -> None:
        width, spacing = self.width(), self._SPACING
        header = width >= self._width(self._navigation) + self._width(self._actions) + spacing
        settings = max(self._SETTINGS_WIDTH, self._settings.minimumSizeHint().width())
        if width < settings + spacing + self._CANVAS_WIDTH:
            settings = 0  # Below the canvas, over the full width.
        mode = header, settings
        if mode == self._mode:
            return
        self._mode = mode
        across, down = QBoxLayout.Direction.LeftToRight, QBoxLayout.Direction.TopToBottom
        self._header.setDirection(across if header else down)
        self._header.setAlignment(self._actions, Qt.AlignmentFlag.AlignRight if header else Qt.AlignmentFlag.AlignLeft)
        self._body.setDirection(across if settings else down)
        self.stage.height_limit = self._HEIGHTS[0 if settings else 1]
        self._settings.setMinimumWidth(settings)
        self._settings.setMaximumWidth(settings or QWIDGETSIZE_MAX)
        self.updateGeometry()
