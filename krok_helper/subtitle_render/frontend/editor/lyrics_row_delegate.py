"""歌词列表的行绘制与列宽测量。

单元格里始终存着完整数据（每行都有页号、特效摘要和布局名），哪些要画出来由
这里决定：同一页的页号和布局只画在首行，特效只画本行单独改过的部分，其余在
鼠标悬停时才浮现。文字内边距、色点、下拉箭头的尺寸也只在这里定义，绘制和
列宽测量共用同一组数值，列宽不会再比实际画出来的内容窄。
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPolygonF
from PyQt6.QtWidgets import QStyle, QStyledItemDelegate
from qfluentwidgets import FluentIcon as FIF

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.frontend.widgets.text import t
from krok_helper.subtitle_render.frontend.widgets.theme import palette

COL_LANE = 0
COL_ROLE = 1
COL_CONTENT = 2
COL_EFFECT = 3
COL_LAYOUT = 4

ROW_HEIGHT = 34
SECTION_ROW_HEIGHT = 30
BLANK_ROW_HEIGHT = 18

#: 特效单元格存本行单独改过的摘要，段标题单元格存页数和行数。
DETAIL_ROLE = Qt.ItemDataRole.UserRole + 1

# 特效列自动测量的有界宽（2026-10-07 栈溢出闪退修复）：摘要文本变长后，经条目
# sizeHint 参与 Qt 布局几何测量，会与 qframeless 主窗的 win32 几何路径构成
# resize 反馈环（user32→qwindows→Qt 信号→PyQt 槽→pywin32，纯 C 栈溢出
# 0xC000041D，无 Python 帧、递归上限不设防）。用户拖动后仍按实际列宽绘制。
EFFECT_HINT_W = 160

_PAD = 10
_SWATCH = 14
_GAP = 6
_CHEVRON = 10
_PLAY_MARK = 8
_BAND = 3
_BAND_GAP = 9
_GUIDE_ICON = 16
_BADGE_PAD = 7
#: 内容列比最长的歌词多留的宽度，让这样的长句也看得出靠左还是靠右。
_ALIGN_SLACK = 36
_CONTENT_EXTRA_PT = 1.5

_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


class LyricsRowDelegate(QStyledItemDelegate):
    """按行状态（选中、悬停、正在播放、页首）绘制歌词列表的全部列。"""

    def __init__(self, panel, table) -> None:
        super().__init__(table)
        self._panel = panel
        self._table = table
        self._fonts: dict[tuple, QFont] = {}

    def createEditor(self, parent, option, index):  # type: ignore[override]
        return None

    # ------------------------------------------------------------ 测量

    def sizeHint(self, option, index):  # noqa: N802
        return QSize(self.natural_width(index.row(), index.column()), ROW_HEIGHT)

    def natural_width(self, row: int, column: int) -> int:
        """完整画出这个单元格需要的宽度；特效列有上限，见 ``EFFECT_HINT_W``。"""
        item = self._table.item(row, column)
        if item is None or self._panel.row_kind(row) != "lyric":
            return 0
        if column == COL_EFFECT:
            badge = str(item.data(DETAIL_ROLE) or "")
            return min(self.text_width(column, badge), EFFECT_HINT_W) if badge else 0
        width = self.text_width(column, item.text())
        return width + _ALIGN_SLACK if column == COL_CONTENT else width

    def text_width(self, column: int, text: str) -> int:
        """``text`` 放进 ``column`` 所需的列宽，含内边距、图标和箭头。"""
        if column == COL_CONTENT:
            advance = QFontMetrics(self._font("content"), self._table).horizontalAdvance(text)
            return _PAD + _BAND + _BAND_GAP + advance + _PAD
        advance = self._table.fontMetrics().horizontalAdvance(text)
        extra = {
            COL_LANE: _GAP + _PLAY_MARK,
            COL_ROLE: _SWATCH + _GAP + _GAP + _CHEVRON,
            COL_EFFECT: 2 * _BADGE_PAD,
            COL_LAYOUT: _GAP + _CHEVRON,
        }.get(column, 0)
        # 省略号按字宽取整判断，多留 1px 免得刚好放下时仍被截断。
        return _PAD + advance + extra + _PAD + 1

    def _font(self, kind: str) -> QFont:
        base = self._table.font()
        key = (kind, base.key(), self._table.devicePixelRatioF())
        font = self._fonts.get(key)
        if font is None:
            font = QFont(base)
            if kind == "content":
                font.setPointSizeF(max(base.pointSizeF(), 1.0) + _CONTENT_EXTRA_PT)
            elif kind == "section":
                font.setWeight(QFont.Weight.DemiBold)
            font = windows_ui_font(font, device=self._table)
            if len(self._fonts) > 16:
                self._fonts.clear()
            self._fonts[key] = font
        return font

    # ------------------------------------------------------------ 绘制

    def paint(self, painter, option, index):  # type: ignore[override]
        row, column, rect = index.row(), index.column(), option.rect
        item = self._table.item(row, column)
        if item is None:
            return
        p = palette()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setClipRect(rect)
        kind = self._panel.row_kind(row)
        if kind != "lyric":
            self._paint_marker_row(painter, rect, item, kind, selected, p)
            painter.restore()
            return

        hovered = self._table.delegate.hoverRow == row
        if selected:
            painter.fillRect(rect, QColor(p.preview_selection_bg))
        elif hovered:
            painter.fillRect(rect, QColor(p.table_row_hover))
        elif (tint := self._panel._group_bg_for_row(row)) is not None:
            painter.fillRect(rect, tint)
        if self._panel.starts_page(row):
            painter.fillRect(rect.left(), rect.top(), rect.width(), 1, QColor(p.card_border))
        if selected and column == self._first_column():
            painter.fillRect(rect.left(), rect.top() + 4, 3, rect.height() - 8, QColor(p.accent_primary))

        line = self._panel._presentation_row_line(row)
        if line is not None and line.hidden:
            painter.setOpacity(0.5)
        painter.setFont(self._table.font())
        paint_cell = {
            COL_LANE: self._paint_lane,
            COL_ROLE: self._paint_role,
            COL_CONTENT: self._paint_content,
            COL_EFFECT: self._paint_effect,
            COL_LAYOUT: self._paint_layout,
        }.get(column)
        if paint_cell is not None:
            paint_cell(painter, rect, item, row, selected, hovered, p)
        painter.restore()

    def _first_column(self) -> int:
        return COL_ROLE if self._table.isColumnHidden(COL_LANE) else COL_LANE

    @staticmethod
    def _draw_text(painter: QPainter, rect: QRect, text: str, color: str) -> int:
        """单行左对齐绘制，放不下时省略；返回实际画出的宽度。"""
        if rect.width() <= 0 or not text:
            return 0
        metrics = painter.fontMetrics()
        shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.setPen(QColor(color))
        painter.drawText(rect, int(_LEFT | Qt.TextFlag.TextSingleLine), shown)
        return metrics.horizontalAdvance(shown)

    def _paint_marker_row(self, painter, rect, item, kind, selected, p) -> None:
        if kind != "section_marker":
            # 没有分页计划的字幕把空行显示成间奏。
            painter.setFont(self._table.font())
            painter.setPen(QColor(p.text_hint))
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), item.text())
            return
        painter.fillRect(rect, QColor(p.preview_selection_bg if selected else p.workflow_bar_bg))
        painter.setFont(self._font("section"))
        body = rect.adjusted(_PAD, 0, -_PAD, 0)
        used = self._draw_text(painter, body, item.text(), p.text_primary)
        painter.setFont(self._table.font())
        self._draw_text(
            painter, body.adjusted(used + _PAD, 0, 0, 0), str(item.data(DETAIL_ROLE) or ""),
            p.text_secondary if selected else p.text_hint,
        )

    def _paint_lane(self, painter, rect, item, row, selected, hovered, p) -> None:
        playing = self._panel.is_playing_row(row)
        if self._panel.shows_page_value(row):
            self._draw_text(
                painter, rect.adjusted(_PAD, 0, 0, 0), item.text(),
                p.accent_primary if playing else p.text_secondary,
            )
        if playing:
            left = rect.right() + 1 - _PAD - _PLAY_MARK
            middle = rect.top() + rect.height() / 2
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.accent_primary))
            painter.drawPolygon(QPolygonF([
                QPointF(left, middle - 5), QPointF(left + _PLAY_MARK, middle), QPointF(left, middle + 5),
            ]))

    def _paint_role(self, painter, rect, item, row, selected, hovered, p) -> None:
        swatch = QRect(
            rect.left() + _PAD, rect.top() + (rect.height() - _SWATCH) // 2, _SWATCH, _SWATCH,
        )
        item.icon().paint(painter, swatch)
        self._draw_text(
            painter, rect.adjusted(_PAD + _SWATCH + _GAP, 0, -(_PAD + _CHEVRON + _GAP), 0),
            item.text(), p.text_primary if selected else p.text_secondary,
        )
        if hovered:
            self._paint_chevron(painter, rect, p)

    def _paint_content(self, painter, rect, item, row, selected, hovered, p) -> None:
        left = rect.left() + _PAD
        colors = self._panel.band_colors(row)
        band_height = 18
        top = rect.top() + (rect.height() - band_height) // 2
        for index, color in enumerate(colors):
            # 逐字混合角色的行按前两种角色上下各占一半。
            part = band_height // len(colors)
            painter.fillRect(left, top + index * part, _BAND, part, color)
        left += _BAND + _BAND_GAP
        painter.setFont(self._font("content"))
        icon = item.icon()
        lead = 0 if icon.isNull() else _GUIDE_ICON + _GAP
        # 色带固定在列的左缘，文字按这一行在画面上的位置靠左、居中或靠右。
        spare = rect.right() + 1 - _PAD - left - lead - painter.fontMetrics().horizontalAdvance(item.text())
        alignment = item.textAlignment()
        if spare > 0 and alignment & Qt.AlignmentFlag.AlignRight:
            left += spare
        elif spare > 0 and alignment & Qt.AlignmentFlag.AlignHCenter:
            left += spare // 2
        if not icon.isNull():
            icon.paint(painter, QRect(
                left, rect.top() + (rect.height() - _GUIDE_ICON) // 2, _GUIDE_ICON, _GUIDE_ICON,
            ))
            left += lead
        self._draw_text(
            painter, QRect(left, rect.top(), rect.right() + 1 - _PAD - left, rect.height()), item.text(),
            p.result_accent_text if self._panel.is_playing_row(row) else p.text_primary,
        )

    def _paint_effect(self, painter, rect, item, row, selected, hovered, p) -> None:
        body = rect.adjusted(_PAD, 0, -_PAD, 0)
        badge = str(item.data(DETAIL_ROLE) or "")
        if not badge:
            if hovered:
                self._draw_text(painter, body, t("跟随全局"), p.text_secondary if selected else p.text_hint)
            return
        advance = painter.fontMetrics().horizontalAdvance(badge) + 1
        chip = QRectF(
            body.left(), rect.top() + (rect.height() - 22) / 2,
            min(advance + 2 * _BADGE_PAD, body.width()), 22,
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(p.accent_subtle_bg))
        painter.drawRoundedRect(chip, 4, 4)
        self._draw_text(
            painter, chip.toRect().adjusted(_BADGE_PAD, 0, 1 - _BADGE_PAD, 0), badge, p.result_accent_text,
        )

    def _paint_layout(self, painter, rect, item, row, selected, hovered, p) -> None:
        if hovered or self._panel.shows_layout_name(row):
            self._draw_text(
                painter, rect.adjusted(_PAD, 0, -(_PAD + _CHEVRON + _GAP), 0), item.text(),
                p.text_secondary if selected else p.text_hint,
            )
        if hovered and self._panel.layout_editable():
            self._paint_chevron(painter, rect, p)

    @staticmethod
    def _paint_chevron(painter: QPainter, rect: QRect, p) -> None:
        FIF.ARROW_DOWN.render(
            painter,
            QRectF(
                rect.right() + 1 - _PAD - _CHEVRON, rect.top() + (rect.height() - _CHEVRON) / 2,
                _CHEVRON, _CHEVRON,
            ),
            fill=p.text_secondary,
        )
