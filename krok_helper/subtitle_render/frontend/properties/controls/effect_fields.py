"""特效设置区的排版件：一个特效一块，块里按组排列，每项设置占一格。"""

from __future__ import annotations

import re
from typing import Optional

from PyQt6.QtCore import QEvent, QPointF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QBoxLayout, QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.ui_kit import ElidedLabel
from ..text import bind, caption
from .inputs import CanvasSliderSpinBox
from .layout import ResponsiveFieldGrid, style_property_section
from .widgets import Disclosure, ToggleSwitch

_ROW_HEIGHT = 32
_LABEL_WIDTHS = 58, 108
_TITLE_WIDTH = 72
_TITLE_GAP = 12
_STACK_BELOW = 520
_COMFORTABLE_WIDTH = 160
_LABEL_GAP = 8
_MIN_COLUMN = 236
_COLUMN_GAP = 18


class EffectField(QWidget):
    """一项设置：名称在左，控件在右。控件被隐藏时整格一起收起，不留下空标题。

    没有名称的一格（勾选框、按钮）也从控件那一列开始，和上下的输入框对齐。
    """

    def __init__(self, title: Optional[str], *controls: QWidget, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.controls = controls
        self.label: Optional[QLabel] = None
        self._row = row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(_LABEL_GAP)
        if title is not None:
            self.label = caption(QLabel(title, self))
            self.label.setWordWrap(True)
            self.label.setMinimumHeight(_ROW_HEIGHT)
            self._label_size = 9.5
            themed(self.label, self._label_qss)
            row.addWidget(self.label, 0, Qt.AlignmentFlag.AlignTop)
        for control in controls:
            if title is not None and len(controls) == 1 and not control.accessibleName():
                bind(control.setAccessibleName, title)
            align = Qt.AlignmentFlag.AlignVCenter
            if control.minimumWidth() == control.maximumWidth() or (
                control.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Fixed
            ):
                align |= Qt.AlignmentFlag.AlignLeft  # 宽度固定的控件靠左，不在格内居中
            row.addWidget(control, 1, align)
            control.installEventFilter(self)
        if title is None:
            row.addStrut(_ROW_HEIGHT)
        self._follow_controls()

    @staticmethod
    def _hidden(control: QWidget) -> bool:
        return control.isHidden() and control.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)

    def _follow_controls(self) -> None:
        if self.controls:
            self.setVisible(not all(map(self._hidden, self.controls)))

    def control_width(self, *, comfortable: bool = False) -> int:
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

    def _label_qss(self) -> str:
        return f"color: {palette().text_secondary}; font-size: {self._label_size}pt;"

    def put_label_above(self) -> None:
        """单独放进别的页面时，名称固定在控件上方，和 ``property_field`` 一样。"""
        self._row.setDirection(QBoxLayout.Direction.TopToBottom)
        self._row.setSpacing(4)
        self._label_size = 9
        self.label.setStyleSheet(self._label_qss())
        self.label.setWordWrap(False)
        self.label.setMinimumHeight(0)

    def place(self, label_width: int, column_width: int, *, stacked: bool) -> None:
        """由整块设置统一决定名称宽度，以及名称放在控件左边还是上面。"""
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        if self.label is not None:
            if stacked:
                label_width = column_width
            if self.label.minimumWidth() != label_width or self.label.maximumWidth() != label_width:
                self.label.setFixedWidth(label_width)
            if self._row.direction() != direction:
                self._row.setDirection(direction)
            return
        indent = label_width + _LABEL_GAP if label_width and not stacked else 0
        if indent + self.control_width(comfortable=True) > column_width:
            indent = 0
        if self._row.contentsMargins().left() != indent:
            self._row.setContentsMargins(indent, 0, 0, 0)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # 实在太窄时名称可以移到控件上方，所以最小宽度只看控件。
        return QSize(self.control_width(), super().minimumSizeHint().height())

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self._follow_controls()
        return super().eventFilter(watched, event)


class _FieldGrid(ResponsiveFieldGrid):
    """有格子显示或收起时自动补位；分几列由整块设置统一决定。"""

    _item_alignment = Qt.AlignmentFlag.AlignTop

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, min_column_width=_MIN_COLUMN, max_columns=2)
        self.set_spacing(_COLUMN_GAP, 6)
        self._shown: tuple[QWidget, ...] = ()
        self._wanted = 1
        # 第二列没有内容时也占住位置，各组的右边缘才对得齐。
        self._filler = QWidget(self)
        self._filler.setFixedHeight(0)

    def has_widget(self, widget: QWidget) -> bool:
        return widget in self._items

    def take_widget(self, widget: QWidget) -> None:
        if widget in self._items:
            self._items.remove(widget)
            self._grid.removeWidget(widget)
            self._relayout(force=True)

    def is_wide(self, widget: QWidget) -> bool:
        return self._spans.get(widget, 1) > 1

    def set_columns(self, columns: int) -> None:
        shown = tuple(self._visible_items())
        self._wanted = columns
        self._relayout(force=shown != self._shown)
        self._shown = shown

    def _target_columns(self) -> int:
        return self._wanted

    def _relayout(self, *, force: bool = False) -> None:
        super()._relayout(force=force)
        if self._columns == 2:
            self._grid.addWidget(self._filler, 0, 1)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self.parentWidget().arrange()
        return super().event(event)


class EffectGroup(QWidget):
    """一组设置：组名在左；窄面板里组名移到上方，把宽度留给控件。"""

    def __init__(self, title: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(0, 9, 0, 9)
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
        self.stack_title(False)

    def add(self, title: Optional[str], *controls: QWidget, wide: bool = False) -> EffectField:
        field = EffectField(title, *controls, parent=self)
        self.add_widget(field, wide=wide)
        return field

    def add_widget(self, widget: QWidget, *, wide: bool = False) -> QWidget:
        self.fields.add_widget(widget)
        if wide:
            self.fields.set_span(widget, 2)
        return widget

    def add_block(self, widget: QWidget) -> QWidget:
        """占满整行、没有名称的内容，例如预览图和说明文字。"""
        self._body.addWidget(widget)
        return widget

    def arrange(self) -> None:
        """显示的内容变了：让整块设置重新对齐。"""
        section = self.parentWidget()
        while section is not None and not isinstance(section, EffectSection):
            section = section.parentWidget()
        if section is not None:
            section.arrange()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # 按上下排列报告宽度，否则并排的宽度会把面板撑住，永远收不窄。
        return QSize(self.fields.minimumSizeHint().width(), super().minimumSizeHint().height())

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.arrange()

    def stack_title(self, stacked: bool) -> None:
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self._box.setDirection(
            QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        )
        self._box.setSpacing(2 if stacked else _TITLE_GAP)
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
    """一个特效的全部设置：标题、总开关、附注，下面依次是各组设置。

    名称宽度、列数和名称的位置按整块统一，各组的输入框左右都对得齐。
    """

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
        group = self.groups[title] = EffectGroup(title, self)
        self.more_slot().addWidget(group)
        return group

    def more_slot(self) -> QVBoxLayout:
        if self.more is None:
            self.more = Disclosure("更多", self)
            self.more.fields.setContentsMargins(0, 0, 0, 0)
            self.more.fields.setSpacing(0)
            self.content_layout.addWidget(self.more)
        return self.more.fields

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.arrange()

    def arrange(self) -> None:
        """按现在显示的全部内容，统一决定怎么排。"""
        groups = [group for group in self.findChildren(EffectGroup) if group.isVisibleTo(self)]
        shown = [(group.fields, item) for group in groups for item in group.fields._visible_items()
                 if isinstance(item, EffectField)]
        if not shown:
            return
        margins = self.content_layout.contentsMargins()
        width = self.contentsRect().width() - margins.left() - margins.right()
        stack_titles = width < _STACK_BELOW
        if not stack_titles:
            width -= _TITLE_WIDTH + _TITLE_GAP
        low, high = _LABEL_WIDTHS
        labels = [item.label for _grid, item in shown if item.label is not None]
        # 名称里带着当前数值的，按三位数预留，拖动时输入框不会左右跳。
        label_width = min(max([low, *(
            label.fontMetrics().horizontalAdvance(re.sub(r"[\d.]+", "000", label.text())) + 4
            for label in labels)]), high) if labels else 0

        sliders = [control for _grid, item in shown for control in item.controls
                   if isinstance(control, CanvasSliderSpinBox)]
        value_width = max((slider.value_width() for slider in sliders), default=0)
        for slider in sliders:
            slider.set_value_width(value_width)

        def need(item: EffectField) -> int:
            return item.control_width(comfortable=True) + (label_width + _LABEL_GAP if item.label is not None else 0)

        # 占满整行的内容不参与分列；分不成两列时，任何一格放不下就全部把名称移到上面。
        column = max([_MIN_COLUMN, *(need(item) for grid, item in shown if not grid.is_wide(item))])
        columns = 2 if width >= 2 * column + _COLUMN_GAP else 1
        stacked = columns == 1 and any(need(item) > width for _grid, item in shown if item.label is not None)
        column_width = width if columns == 1 else (width - _COLUMN_GAP) // 2
        for group in groups:
            group.stack_title(stack_titles)
            labelled = any(item.label is not None for grid, item in shown if grid is group.fields)
            for grid, item in shown:
                if grid is group.fields:
                    item.place(label_width if labelled else 0, width if grid.is_wide(item) else column_width,
                               stacked=stacked)
            group.fields.set_columns(columns)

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
