"""Categorized entry/exit animation combo box with pinned category filter tabs.

Keeps the underlying ``ComboBox`` item list and index ordering completely
intact (preserving all existing model bindings, ``findData`` lookups, and
index-based tests) while organizing the popup menu into clear semantic groups
with one-click category filtering.
"""

from __future__ import annotations

from typing import Any, Literal, NamedTuple, Optional, Sequence

from PyQt6 import sip
from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRect,
    QTimer,
    Qt,
)
from PyQt6.QtGui import QAction, QCursor
from PyQt6.QtWidgets import QWidget
from qfluentwidgets.components.widgets.menu import MenuAnimationType

from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import (
    AnimationPreviewPopover,
    HoverPreviewComboBox,
    MenuGroupHeader,
    animation_preview_meta,
)
from .effect_variants import EffectChoiceComboBox, EffectFamilyPreview
from .inputs import SearchableComboMenu
from .menu_category_tabs import MenuCategoryTabs
from ..text import bind
from krok_helper.localization import refresh_bound_text
from krok_helper.subtitle_render.domain.effect_catalog import (
    AnimationGroupSpec, ENTRY_ANIMATION_GROUPS, EXIT_ANIMATION_GROUPS, effect_family, effect_label,
)
from krok_helper.subtitle_render.domain.timing import resolved_wind_direction, visual_direction_field


# 全局设置与选中行的设置共用标题和字段，菜单样片分别读取当前阶段的风向或火线方向。
ANIMATION_DIRECTION_TITLES = {
    "wind_entry_direction": "风化入场方向", "burn_entry_direction": "燃烧入场方向",
    "wind_exit_direction": "风化退场方向", "burn_exit_direction": "燃烧退场方向",
}
DIRECTION_PREVIEW_PROPERTIES = {"wind_dissolve": "windDirection", "burn_erosion": "burnDirection"}


def _infer_animation_direction(groups: Sequence[AnimationGroupSpec]) -> str:
    """Infer ``'exit'`` vs ``'entry'`` from a group specification tuple."""
    values = {val for group in groups for val in group.values}
    if values & {"slide_out", "scatter_out", "converge_out", "stretch_out", "glow_out", "dissolve_out"}:
        return "exit"
    return "entry"


class _AnimationRow(NamedTuple):
    category: str
    kind: Literal["empty", "header", "option", "family", "variant"]
    key: str = ""
    index: int = -1


class GroupedComboBoxMenu(SearchableComboMenu):
    """Stable Fluent dropdown menu with pinned category tabs and group headers."""

    _PREVIEW_SHOW_DELAY_MS = 110
    _PREVIEW_HIDE_DELAY_MS = 60
    _PREVIEW_CURSOR_POLL_MS = 50

    def __init__(
        self,
        groups: Sequence[AnimationGroupSpec],
        parent: Optional[QWidget] = None,
        *,
        direction: Optional[str] = None,
        family_scope: str = "",
    ) -> None:
        super().__init__(parent, placeholder="输入以筛选特效", empty_hint="未找到匹配的特效")
        self._groups = tuple(groups)
        self._direction = direction or _infer_animation_direction(self._groups)
        self._family_scope = family_scope
        self._family_preview = EffectFamilyPreview(self)
        self._active_category = "all"
        self._rows = [_AnimationRow("", "empty")]
        self._default_row = -1

        self._preview_popover: Optional[AnimationPreviewPopover] = None
        self._hovered_row: int = -1
        self._pending_preview_row: int = -1
        self._preview_show_timer = QTimer(self)
        self._preview_show_timer.setSingleShot(True)
        self._preview_show_timer.setInterval(self._PREVIEW_SHOW_DELAY_MS)
        self._preview_show_timer.timeout.connect(self._show_pending_preview)

        self._preview_hide_timer = QTimer(self)
        self._preview_hide_timer.setSingleShot(True)
        self._preview_hide_timer.setInterval(self._PREVIEW_HIDE_DELAY_MS)
        self._preview_hide_timer.timeout.connect(self.hide_preview)

        # QMenu popup grabs swallow child viewport Leave events on Windows;
        # poll QCursor.pos() only while a real hover preview is active/pending.
        self._preview_cursor_timer = QTimer(self)
        self._preview_cursor_timer.setInterval(self._PREVIEW_CURSOR_POLL_MS)
        self._preview_cursor_timer.timeout.connect(self._sync_preview_with_cursor)

        tabs = tuple((group.key, group.tab_label, group.header_label) for group in self._groups)
        self._tab_strip = MenuCategoryTabs(tabs, self.view, top=self.view.viewportMargins().top())
        self._tab_strip.categoryChanged.connect(self.set_category)
        self._tab_strip.installEventFilter(self)

        self.setMouseTracking(True)
        self.view.setMouseTracking(True)
        self.view.viewport().setMouseTracking(True)
        self.view.installEventFilter(self)
        self.view.viewport().installEventFilter(self)
        self.view.itemEntered.connect(self._on_list_item_entered)
        self.view.verticalScrollBar().valueChanged.connect(
            lambda _v: self._reposition_active_preview()
        )
        self.aboutToHide.connect(self.hide_preview)

        self.setMaxVisibleItems(12)

    @property
    def direction(self) -> str:
        return self._direction

    @property
    def active_category(self) -> str:
        return self._active_category

    @property
    def tab_strip(self) -> MenuCategoryTabs:
        return self._tab_strip

    def preview_popover(self) -> Optional[AnimationPreviewPopover]:
        if self._preview_popover is not None and sip.isdeleted(self._preview_popover):
            self._preview_popover = None
        return self._preview_popover

    def _ensure_preview_popover(self) -> AnimationPreviewPopover:
        pop = self.preview_popover()
        if pop is None:
            pop = AnimationPreviewPopover(None)
            self._preview_popover = pop

            def _cleanup(_obj: Any = None, target: AnimationPreviewPopover = pop) -> None:
                if not sip.isdeleted(target):
                    target.hide()
                    target.close()
                    target.deleteLater()

            self.destroyed.connect(_cleanup)
        return pop

    def add_group_header(self, category_key: str, title: str, count: int) -> None:
        header = MenuGroupHeader(title, count, self)
        self.addWidget(header, selectable=False)
        self._rows.append(_AnimationRow(category_key, "header"))

    def add_grouped_action(self, row: _AnimationRow, action: QAction) -> None:
        self.addAction(action)
        self._rows.append(row)
        if row.kind == "variant":
            self.view.item(len(self._rows) - 1).setHidden(True)

    def row_animation_key(self, row: int) -> str:
        return self._rows[row].key if 0 <= row < len(self._rows) else ""

    def _row_global_rect(self, row: int) -> QRect:
        item = self.view.item(row)
        if item is None or item.isHidden():
            return QRect()
        rect = self.view.visualItemRect(item)
        top_left = self.view.viewport().mapToGlobal(rect.topLeft())
        return QRect(top_left, rect.size())

    def _menu_global_rect(self) -> QRect:
        return QRect(self.mapToGlobal(QPoint(0, 0)), self.size())

    def _row_under_cursor(self) -> int:
        """Return the selectable animation row currently under ``QCursor.pos()``, or -1."""
        if not self.isVisible():
            return -1
        viewport = self.view.viewport()
        local_pos = viewport.mapFromGlobal(QCursor.pos())
        if not viewport.rect().contains(local_pos):
            return -1
        item = self.view.itemAt(local_pos)
        if item is None or item.isHidden():
            return -1
        row = self.view.row(item)
        return row if self.row_animation_key(row) else -1

    def preview_for_row(
        self,
        row: int,
        *,
        track_cursor: bool = False,
    ) -> Optional[AnimationPreviewPopover]:
        """Immediately show the hover animation preview for ``row`` (also used in tests)."""
        self._preview_show_timer.stop()
        self._preview_hide_timer.stop()
        anim_key = self.row_animation_key(row)
        item = self.view.item(row)
        if not anim_key or item is None or item.isHidden():
            self.hide_preview()
            return None
        label = item.text()
        self._hovered_row = row
        pop = self._ensure_preview_popover()

        def play_variant(key: str, title: str) -> int:
            """播放当前样式的完整周期，只更新预览窗，保留菜单选择和工程参数。"""
            if key == "wind_dissolve":
                pop.canvas.wind_direction = self.property("windDirection") or "writing"
            elif key == "burn_erosion":
                pop.canvas.burn_direction = self.property("burnDirection") or "writing"
            # 方向效果的元数据保留可翻译源文，可在样片打开时切换语言；
            # 菜单行的 label 可能已经是打开菜单时的语言。
            display_label = "" if key in DIRECTION_PREVIEW_PROPERTIES else title or label
            pop.set_animation(self._direction, key, display_label=display_label)
            pop.show_beside(self._menu_global_rect(), self._row_global_rect(row))
            return animation_preview_meta(self._direction, key).cycle_ms

        # 搜索具体样式时只预览该项，普通菜单仍轮播同族样式。
        scope = self._family_scope if self._rows[row].kind == "family" else ""
        self._family_preview.show(row, scope, anim_key, play_variant, slot=pop.canvas._skia)
        if track_cursor and not self._preview_cursor_timer.isActive():
            self._preview_cursor_timer.start()
        return pop

    def hide_preview(self) -> None:
        self._family_preview.stop()
        self._preview_show_timer.stop()
        self._preview_hide_timer.stop()
        self._preview_cursor_timer.stop()
        self._hovered_row = -1
        self._pending_preview_row = -1
        pop = self.preview_popover()
        if pop is not None and pop.isVisible():
            pop.hide()

    def _clear_viewport_hover(self) -> None:
        viewport = self.view.viewport()
        if viewport is not None and not sip.isdeleted(viewport):
            from PyQt6.QtWidgets import QApplication
            QApplication.sendEvent(viewport, QEvent(QEvent.Type.Leave))
            viewport.update()

    def _schedule_preview_for_row(self, row: int) -> None:
        anim_key = self.row_animation_key(row)
        item = self.view.item(row)
        if not anim_key or item is None or item.isHidden():
            self._schedule_hide_preview()
            return
        self._preview_hide_timer.stop()
        if not self._preview_cursor_timer.isActive():
            self._preview_cursor_timer.start()
        if row == self._hovered_row:
            pop = self.preview_popover()
            if pop is not None and pop.isVisible():
                return
        pop = self.preview_popover()
        if pop is not None and pop.isVisible():
            # Already open: switch immediately without flicker.
            self.preview_for_row(row, track_cursor=True)
            return
        self._pending_preview_row = row
        self._preview_show_timer.start()

    def _schedule_hide_preview(self) -> None:
        self._preview_show_timer.stop()
        self._pending_preview_row = -1
        pop = self.preview_popover()
        if pop is not None and pop.isVisible():
            self._preview_hide_timer.start()
        else:
            self._preview_cursor_timer.stop()

    def _show_pending_preview(self) -> None:
        row = self._pending_preview_row
        self._pending_preview_row = -1
        if row >= 0 and self.isVisible() and self._row_under_cursor() == row:
            self.preview_for_row(row, track_cursor=True)
        else:
            self.hide_preview()

    def _sync_preview_with_cursor(self) -> None:
        row = self._row_under_cursor()
        if row < 0:
            self.hide_preview()
            self._clear_viewport_hover()
            return
        pop = self.preview_popover()
        if pop is not None and pop.isVisible():
            if row != self._hovered_row:
                self.preview_for_row(row, track_cursor=True)
        elif self._pending_preview_row >= 0 and row != self._pending_preview_row:
            self._pending_preview_row = row

    def _reposition_active_preview(self) -> None:
        pop = self.preview_popover()
        if pop is None or not pop.isVisible() or self._hovered_row < 0:
            return
        row_rect = self._row_global_rect(self._hovered_row)
        if row_rect.isNull():
            self.hide_preview()
            return
        pop.move(pop._compute_position(self._menu_global_rect(), row_rect))

    def _on_list_item_entered(self, item: Any) -> None:
        if item is None:
            self._schedule_hide_preview()
            return
        row = self.view.row(item)
        self._schedule_preview_for_row(row)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self.view.viewport():
            etype = event.type()
            if etype == QEvent.Type.MouseMove:
                item = self.view.itemAt(event.position().toPoint())
                if item is None:
                    self.hide_preview()
                else:
                    self._schedule_preview_for_row(self.view.row(item))
            elif etype in (QEvent.Type.Leave, QEvent.Type.HoverLeave):
                self.hide_preview()
        elif watched in (self.view, self._tab_strip):
            if event.type() in (QEvent.Type.Leave, QEvent.Type.HoverLeave):
                self.hide_preview()
            elif watched is self._tab_strip and event.type() in (
                QEvent.Type.Enter,
                QEvent.Type.HoverEnter,
            ):
                self.hide_preview()
        return super().eventFilter(watched, event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._row_under_cursor() < 0:
            self.hide_preview()
            self._clear_viewport_hover()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self.hide_preview()
        self._clear_viewport_hover()
        super().leaveEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.hide_preview()
        super().hideEvent(event)

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self.hide_preview()
        super().closeEvent(event)

    def action_for_combo_index(self, combo_index: int) -> Optional[QAction]:
        for row, meta in enumerate(self._rows):
            if meta.index == combo_index and meta.key and not self.view.item(row).isHidden():
                return self.view.item(row).data(Qt.ItemDataRole.UserRole)
        return None

    def visible_row_count(self) -> int:
        return sum(
            1
            for row in range(self.view.count())
            if not self.view.item(row).isHidden()
        )

    def visible_option_texts(self) -> list[str]:
        return [
            self.view.item(row).text() for row, meta in enumerate(self._rows)
            if meta.key and not self.view.item(row).isHidden()
        ]

    def set_category(self, category_key: str) -> None:
        self._active_category = category_key
        self._tab_strip.set_category(category_key)
        self._apply_filter(self._search.text())

    def _apply_filter(self, text: str) -> None:
        self.hide_preview()
        needle = text.strip().casefold()
        show_all = self._active_category == "all"
        matches = 0
        for row, meta in enumerate(self._rows):
            if meta.kind == "empty":
                continue
            item = self.view.item(row)
            if meta.kind == "header":
                visible = show_all and not needle
            else:
                visible = show_all or meta.category == self._active_category
                if needle:
                    visible = visible and meta.kind != "family" and needle in item.text().casefold()
                else:
                    visible = visible and meta.kind != "variant"
                matches += int(visible)
            item.setHidden(not visible)
        self.view.item(self._EMPTY_HINT_ROW).setHidden(matches > 0)
        rows = self._visible_item_rows()
        if not needle and self._default_row in rows:
            self.view.setCurrentRow(self._default_row)
        else:
            self.view.setCurrentRow(rows[0] if rows else -1)
            self.view.scrollToTop()
        # 向上展开时保持搜索框和分类按钮在原位，避免输入中途移动。
        if self._ani_type == MenuAnimationType.DROP_DOWN:
            self._fit_view()
            self._keep_anchored()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)
            owner = self.parentWidget()
            self.view.setMinimumWidth(max(owner.width() if owner else 0, self._tab_strip.minimum_menu_width()))
            self._apply_filter(self._search.text())
            if self._exec_pos is not None and self._ani_type == MenuAnimationType.PULL_UP:
                self.view.adjustSize(self._exec_pos, self._ani_type)
                self.adjustSize()
                self._place_search()
                self._keep_anchored()


class GroupedAnimationComboBox(EffectChoiceComboBox):
    """Animation combo box whose popup groups options by animation category.

    Underlying ``self.items`` preserve insertion order so ``count()``,
    ``itemData(i)``, ``findData(...)``, and ``setCurrentIndex(...)`` behave
    identically to :class:`WheelFocusedComboBox`.
    """

    def __init__(
        self,
        groups: Sequence[AnimationGroupSpec],
        parent: Optional[QWidget] = None,
        *,
        direction: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self._suppress_combo_reopen = False
        self._animation_groups = tuple(groups)
        self._direction = direction or _infer_animation_direction(self._animation_groups)

    @property
    def animation_groups(self) -> tuple[AnimationGroupSpec, ...]:
        return self._animation_groups

    @property
    def direction(self) -> str:
        return self._direction

    def make_variant_combo(self, parent: QWidget) -> HoverPreviewComboBox:
        """样式下拉中的每个具体 ID 都沿用相应入场或退场样片。"""
        def configure(popover, key, label):
            popover.set_animation(self._direction, key, display_label=label)

        return HoverPreviewComboBox(lambda: AnimationPreviewPopover(None), configure, parent)

    def set_preview_directions(self, directions: dict[str, str], vertical: bool) -> None:
        """下拉可悬停未选中的效果，因此同时准备本阶段风化和燃烧的样片方向。"""
        for kind, prop in DIRECTION_PREVIEW_PROPERTIES.items():
            field = visual_direction_field(kind, self._direction == "entry")
            self.setProperty(prop, resolved_wind_direction(directions[field], vertical))

    def build_grouped_menu(self) -> GroupedComboBoxMenu:
        """Build the categorized popup menu (exposed for testing and reuse)."""
        scope = self.variant_field.scope if self.variant_field is not None else ""
        menu = GroupedComboBoxMenu(
            self._animation_groups,
            self,
            direction=self._direction,
            family_scope=scope,
        )
        for prop in DIRECTION_PREVIEW_PROPERTIES.values():
            menu.setProperty(prop, self.property(prop))
        index_by_data: dict[str, int] = {}
        for i, item in enumerate(self.items):
            if item.userData is not None:
                index_by_data[str(item.userData)] = i

        placed: set[int] = set()

        def add_option(category: str, index: int, *, variant: bool = False) -> None:
            item = self.items[index]
            key = str(item.userData or "")
            family = effect_family(scope, key) if scope else None
            collapsed = family is not None and not variant
            action = QAction(item.icon, item.text, menu, triggered=lambda _c=False: self._onItemClicked(index))
            if collapsed:
                bind(action.setText, family.title)
            elif scope and (source := effect_label(scope, key)) != key:
                bind(action.setText, source)
            action.setEnabled(item.isEnabled)
            kind = "family" if collapsed else "variant" if variant else "option"
            menu.add_grouped_action(_AnimationRow(category, kind, key, index), action)
            if collapsed:
                for member, _label in family.variants:
                    if member in index_by_data:
                        add_option(category, index_by_data[member], variant=True)

        # Pin "none" (无) directly at the top when present.
        none_idx = index_by_data.get("none")
        if none_idx is not None:
            add_option("none", none_idx)
            placed.add(none_idx)

        # Populate each configured category group.
        for group in self._animation_groups:
            member_indices = [
                index_by_data[val]
                for val in group.values
                if val in index_by_data and index_by_data[val] not in placed
            ]
            if not member_indices:
                continue
            choices = self.popup_choices(member_indices)
            menu.add_group_header(group.key, group.header_label, len(choices))
            for idx, _label in choices:
                add_option(group.key, idx)
            placed.update(member_indices)

        # Defensive fallback: include any uncategorized item so nothing is ever lost.
        remaining = [i for i in range(len(self.items)) if i not in placed]
        if remaining:
            menu.add_group_header("other", "其他", len(remaining))
            for idx in remaining:
                add_option("other", idx)

        min_w = max(self.width(), menu.tab_strip.minimum_menu_width())
        menu.view.setMinimumWidth(min_w)
        menu.adjustSize()

        current = self.currentIndex()
        if current >= 0:
            default_action = menu.action_for_combo_index(current)
            if default_action is not None:
                menu.setDefaultAction(default_action)
                menu._default_row = menu.view.currentRow()

        return menu

    def _onDropMenuClosed(self) -> None:  # noqa: N802
        # 键盘确认或取消时鼠标可能仍在组合框上，不能保留已销毁的菜单。
        self.dropMenu = None

    def _showComboMenu(self) -> None:  # noqa: N802 - qfluentwidgets override
        if self._suppress_combo_reopen:
            self._suppress_combo_reopen = False
            return
        if not self.items:
            return

        menu = self.build_grouped_menu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.closedSignal.connect(self._onDropMenuClosed)
        self.dropMenu = menu

        x = -menu.width() // 2 + menu.layout().contentsMargins().left() + self.width() // 2
        pd = self.mapToGlobal(QPoint(x, self.height()))
        hd = menu.view.heightForAnimation(pd, MenuAnimationType.DROP_DOWN)

        pu = self.mapToGlobal(QPoint(x, 0))
        hu = menu.view.heightForAnimation(pu, MenuAnimationType.PULL_UP)

        if hd >= hu:
            menu.exec(pd, aniType=MenuAnimationType.DROP_DOWN)
        else:
            menu.exec(pu, aniType=MenuAnimationType.PULL_UP)


__all__ = [
    "ANIMATION_DIRECTION_TITLES",
    "DIRECTION_PREVIEW_PROPERTIES",
    "AnimationGroupSpec",
    "ENTRY_ANIMATION_GROUPS",
    "EXIT_ANIMATION_GROUPS",
    "GroupedAnimationComboBox",
    "GroupedComboBoxMenu",
]
