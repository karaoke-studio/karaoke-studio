"""特效设置区的排版件：一个特效一块，块里按组排列，每项设置占一格。"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import QEvent, QPointF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QBoxLayout, QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.ui_kit import ElidedLabel
from ..text import bind, caption
from .layout import ResponsiveFieldGrid, style_property_section
from .widgets import Disclosure, ToggleSwitch

_ROW_HEIGHT = 32
_LABEL_WIDTHS = 58, 108
_TITLE_WIDTH = 72
_STACK_BELOW = 520
_COMFORTABLE_WIDTH = 160


class EffectField(QWidget):
    """一项设置：名称在左，控件在右。控件被隐藏时整格一起收起，不留下空标题。"""

    def __init__(self, title: Optional[str], *controls: QWidget, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.controls = controls
        self.label: Optional[QLabel] = None
        self._row = row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        if title is not None:
            self.label = caption(QLabel(title, self))
            self.label.setWordWrap(True)
            self.label.setMinimumHeight(_ROW_HEIGHT)
            themed(self.label, lambda: f"color: {palette().text_secondary}; font-size: 9.5pt;")
            row.addWidget(self.label, 0, Qt.AlignmentFlag.AlignTop)
        for control in controls:
            if title is not None and len(controls) == 1 and not control.accessibleName():
                bind(control.setAccessibleName, title)
            align = Qt.AlignmentFlag.AlignTop
            if control.minimumWidth() == control.maximumWidth() or (
                control.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Fixed
            ):
                align |= Qt.AlignmentFlag.AlignLeft  # 宽度固定的控件靠左，不在格内居中
            row.addWidget(control, 1, align)
            control.installEventFilter(self)
        self._follow_controls()

    @staticmethod
    def _hidden(control: QWidget) -> bool:
        return control.isHidden() and control.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)

    def _follow_controls(self) -> None:
        if self.controls:
            self.setVisible(not all(map(self._hidden, self.controls)))

    def _control_width(self, *, comfortable: bool = False) -> int:
        """控件的最小宽度；下拉框可以压得很窄，舒适宽度至少留出常见选项的长度。"""
        widths = []
        for control in self.controls:
            if self._hidden(control):
                continue
            width = self._row.itemAt(self._row.indexOf(control)).minimumSize().width()
            if comfortable:
                width = max(width, min(control.minimumSizeHint().width(), _COMFORTABLE_WIDTH))
            widths.append(width)
        return sum(widths) + self._row.spacing() * max(0, len(widths) - 1)

    def full_width(self) -> int:
        """名称和控件并排时需要的宽度。"""
        label = self.label.width() + self._row.spacing() if self.label is not None else 0
        return label + self._control_width(comfortable=True)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # 实在太窄时名称可以移到控件上方，所以最小宽度只看控件。
        return QSize(self._control_width(), super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        direction = (QBoxLayout.Direction.TopToBottom
                     if len(self.controls) == 1 and self.width() < self.full_width()
                     else QBoxLayout.Direction.LeftToRight)
        if self._row.direction() != direction:
            self._row.setDirection(direction)
        super().resizeEvent(event)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self._follow_controls()
        return super().eventFilter(watched, event)


class _FieldGrid(ResponsiveFieldGrid):
    """有格子显示或收起时自动补位；列宽至少放得下最宽的一格。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, min_column_width=236, max_columns=2)
        self.set_spacing(18, 6)
        self._shown: tuple[QWidget, ...] = ()

    def has_widget(self, widget: QWidget) -> bool:
        return widget in self._items

    def take_widget(self, widget: QWidget) -> None:
        if widget in self._items:
            self._items.remove(widget)
            self._grid.removeWidget(widget)
            self._relayout(force=True)

    def _target_columns(self) -> int:
        spacing = self._grid.horizontalSpacing()
        visible = self._visible_items()
        need = max([self._min_column_width, *(
            item.full_width() if isinstance(item, EffectField) else item.minimumSizeHint().width()
            for item in visible)])
        return max(1, min((max(self.width(), 1) + spacing) // (need + spacing), self._max_columns))

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            shown = tuple(self._visible_items())
            if shown != self._shown:
                self._shown = shown
                self.parentWidget().fit_labels()
                self._relayout(force=True)
            else:
                self._relayout()
        return super().event(event)


class EffectGroup(QWidget):
    """一组设置：组名在左；窄面板里组名移到上方，把宽度留给控件。"""

    def __init__(self, title: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(0, 9, 0, 9)
        self._box.setSpacing(12)
        self.title = caption(QLabel(title, self))
        self.title.setWordWrap(True)
        themed(self.title, lambda: f"color: {palette().text_primary}; font-size: 9.5pt; font-weight: 600;")
        self._box.addWidget(self.title, 0, Qt.AlignmentFlag.AlignTop)
        self._body = QVBoxLayout()
        self._body.setSpacing(6)
        self.fields = _FieldGrid(self)
        self._body.addWidget(self.fields)
        self._box.addLayout(self._body, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._stacked: Optional[bool] = None
        self._arrange()

    def add(self, title: Optional[str], *controls: QWidget, wide: bool = False) -> EffectField:
        field = EffectField(title, *controls, parent=self)
        self.add_widget(field, wide=wide)
        return field

    def add_widget(self, widget: QWidget, *, wide: bool = False) -> QWidget:
        self.fields.add_widget(widget)
        if wide:
            self.fields.set_span(widget, 2)
        self.fit_labels()
        return widget

    def add_block(self, widget: QWidget) -> QWidget:
        """占满整行、没有名称的内容，例如预览图和说明文字。"""
        self._body.addWidget(widget)
        return widget

    def fit_labels(self) -> None:
        """同组的名称等宽，控件左缘对齐；译文较长时加宽，再长就换行。"""
        labels = [item.label for item in self.fields._visible_items() if getattr(item, "label", None) is not None]
        if not labels:
            return
        low, high = _LABEL_WIDTHS
        width = max(label.fontMetrics().horizontalAdvance(label.text()) + 4 for label in labels)
        for label in labels:
            label.setFixedWidth(max(low, min(width, high)))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # 按上下排列报告宽度，否则并排的宽度会把面板撑住，永远收不窄。
        return QSize(self.fields.minimumSizeHint().width(), super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._arrange()
        super().resizeEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.fit_labels()

    def _arrange(self) -> None:
        stacked = self.width() < _STACK_BELOW
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self._box.setDirection(
            QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        )
        self._box.setSpacing(2 if stacked else 12)
        self.title.setMinimumHeight(24 if stacked else _ROW_HEIGHT)
        self.title.setMinimumWidth(0 if stacked else _TITLE_WIDTH)
        self.title.setMaximumWidth(16777215 if stacked else _TITLE_WIDTH)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        parent = self.parentWidget()
        if parent is None or parent.layout() is None or self.y() <= parent.layout().contentsRect().top():
            return
        painter = QPainter(self)
        painter.setPen(QPen(QColor(palette().card_border), 0))
        painter.drawLine(QPointF(0, .5), QPointF(self.width(), .5))
        painter.end()


class EffectSection(QFrame):
    """一个特效的全部设置：标题、总开关、附注，下面依次是各组设置。"""

    def __init__(self, title: str, parent: Optional[QWidget] = None, *, switch: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("SubtitlePropertySection")
        self.title_source = title
        header_row = QWidget(self)
        header_row.setObjectName("SubtitlePropertySectionHeaderRow")
        header_row.setMinimumHeight(38)
        header = QHBoxLayout(header_row)
        header.setContentsMargins(12, 8, 12, 8)
        header.setSpacing(10)
        self.header = caption(QLabel(title, header_row))
        themed(self.header, lambda: f"color: {palette().title_text}; font-size: 10.5pt; font-weight: 700;")
        header.addWidget(self.header, 0)
        self.header_switch: Optional[ToggleSwitch] = None
        if switch:
            self.header_switch = ToggleSwitch(header_row)
            self.header_switch.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            bind(self.header_switch.setAccessibleName, title)
            header.addWidget(self.header_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.note = ElidedLabel(parent=header_row)
        self.note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        themed(self.note, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        header.addWidget(self.note, 1)
        self.header_layout = header

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(header_row)
        content = QWidget(self)
        content.setObjectName("SubtitlePropertySectionContent")
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(14, 2, 14, 6)
        self.content_layout.setSpacing(0)
        root.addWidget(content)
        style_property_section(self)
        self.groups: dict[str, EffectGroup] = {}
        self.more: Optional[Disclosure] = None

    def group(self, title: str) -> EffectGroup:
        group = self.groups[title] = EffectGroup(title, self)
        self.content_layout.addWidget(group)
        return group

    def more_group(self, title: str) -> EffectGroup:
        """少用的设置收在卡片末尾的「更多」里，默认收起。"""
        if self.more is None:
            self.more = Disclosure("更多", self)
            self.more.fields.setContentsMargins(0, 0, 0, 0)
            self.more.fields.setSpacing(0)
            self.content_layout.addWidget(self.more)
        group = self.groups[title] = EffectGroup(title, self.more.body)
        self.more.fields.addWidget(group)
        return group

    def slot(self) -> QVBoxLayout:
        """留给几个特效共用的设置组：选中哪个特效，就把组搬到它的这个位置。"""
        slot = QVBoxLayout()
        slot.setContentsMargins(0, 0, 0, 0)
        slot.setSpacing(0)
        self.content_layout.addLayout(slot)
        return slot


def effect_section(
    title: str, *, switch: bool = False, parent: Optional[QWidget] = None,
) -> tuple[EffectSection, QVBoxLayout]:
    section = EffectSection(title, parent, switch=switch)
    return section, section.content_layout
