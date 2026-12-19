"""画面后期叠加链编辑器：滤镜列表（可拖动排序）与选中滤镜的参数区。

全局特效页和歌词列表的逐行编辑共用这一个控件；控件只编辑一组
:class:`PostFilterEntry`，保存与撤销由宿主负责。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Optional

from PyQt6.QtCore import QEvent, QPoint, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CheckBox,
    FluentIcon as FIF,
    PushButton as FluentPushButton,
    TransparentToolButton,
    isDarkTheme,
    themeColor,
)

from krok_helper.subtitle_render.domain.timing import (
    PINNED_POST_FILTER,
    POST_FILTER_CATEGORY_TABS,
    POST_FILTER_GRADIENT_COLORS,
    POST_FILTER_GROUPS,
    POST_FILTER_LABELS,
    POST_FILTER_SAMPLING_DEFAULTS,
    POST_FILTER_SAMPLING_MODES,
    POST_FILTER_STARBURST_MODES,
    POST_FILTER_TURBULENCE_PRESETS,
    PostFilterEntry,
    active_post_filters,
    default_post_filter,
    insert_post_filter,
    normalize_post_filters,
    post_filter_kind_selection,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import (
    POST_FILTER_META,
    directional_blur_angle_label,
    make_effect_preview_combo,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    CanvasSliderSpinBox,
    WheelFocusedComboBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    ResponsiveControlPair,
    ResponsiveFieldGrid,
    compact_property_control,
    property_field,
)
from krok_helper.subtitle_render.frontend.properties.controls.page_navigation import PropertyPageNavigation
from krok_helper.subtitle_render.frontend.properties.pages.timing import timing_spin
from krok_helper.localization import refresh_bound_text
from ..color_controls import _ColorSwatchButton, _select_color
from ..text import add_choice, bind, icon_tip, t


POST_FILTER_TRIGGER_OPTIONS = (
    ("全程", "always"),
    ("仅唱字时", "singing"),
    ("入退场", "transition"),
)

POST_FILTER_PARAM_LABELS: dict[str, str] = {
    "chromatic": "色散角度",
    "wave": "波动频率",
    "turbulence": "扰动范围",
    "glitch": "闪烁节奏",
    "bloom": "柔焦半径",
    "ink_bleed": "洇墨范围",
    "line_boil": "换帧节奏",
    "oil_paint": "笔触大小",
    "pixel_smear": "拖拽角度",
    "liquid_edge": "融合半径",
    "afterimage": "残像时长",
    "film_grain": "颗粒大小",
    "sand_diffusion": "扩散半径",
    "microlens": "透镜大小",
    "grain_clumping": "颗粒团大小",
    "film_wear": "磨损密度",
    "photocopy_loss": "缺损大小",
    "tape_distortion": "抖动节奏",
    "directional_blur": "拖尾角度",
    "starburst": "星芒长度",
    "pixel_sort": "排序范围",
    "fluted_glass": "玻璃条宽度",
    "radial_blur": "放射长度",
    "anamorphic_flare": "光带长度",
    "gradient_map": "中间调位置",
    "posterize": "色阶数",
}


def post_filter_param_label(kind: str, percent: int) -> str:
    """将工程的百分比换算为实际角度、中间调位置或色阶数。"""
    if kind == "pixel_smear":
        return t("拖拽角度 {angle:g}°", angle=(percent - 50) * 3.6)
    if kind == "afterimage":
        return t("残像时长 {ms} 毫秒", ms=3 * (16 + (104 * percent + 50) // 100))
    if kind == "posterize":
        return t("每通道 {count} 级", count=2 + (percent + 5) // 10)
    if kind == "gradient_map":
        return t("中间调位置 {value:g}%", value=5 + percent * 0.9)
    if kind == "directional_blur":
        return directional_blur_angle_label(percent)
    return t(POST_FILTER_PARAM_LABELS.get(kind, "细节参数"))


def make_post_filter_combo(parent: QWidget, style_provider: Callable):
    """逐行特效和全局属性面板使用同一目录、分类导航和悬停样片。"""
    combo = make_effect_preview_combo("post_filter", parent, style_provider=style_provider)
    compact_property_control(combo)
    tab_labels = dict(POST_FILTER_CATEGORY_TABS)
    for title, members in POST_FILTER_GROUPS:
        combo.add_group(title, members, tab_label=tab_labels[title])
    return combo


def make_post_filter_preset_combo(parent: QWidget, options: dict[str, str]) -> WheelFocusedComboBox:
    combo = WheelFocusedComboBox(parent)
    compact_property_control(combo)
    for key, label in options.items():
        add_choice(combo, label, key)
    return combo


def make_post_filter_sliders(
    spin_factory: Callable[..., Any] = timing_spin,
) -> tuple[CanvasSliderSpinBox, CanvasSliderSpinBox]:
    """全局面板和逐行弹窗共用强度、细节滑条，两处使用相同的百分比范围和提示。"""
    strength = CanvasSliderSpinBox(spin_factory(0, 100, suffix=" %"))
    param = CanvasSliderSpinBox(spin_factory(0, 100, suffix=" %"))
    for control in (strength, param):
        control.set_slider_range(0, 100)
        control.setValue(50)
    bind(strength.setToolTip, "画面后期总体强度（0% = 无效果，100% = 全强度）")
    bind(param.setToolTip, "细节参数随滤镜类型变化。拖尾角度 0% 为水平、25% 为 45°、50% 为竖直；"
        "星芒长度越大，亮点向四个方向延伸越远。扰动范围越大，一起偏移的笔画区域越宽。")
    return strength, param


_TRIGGER_LABELS = {key: label for label, key in POST_FILTER_TRIGGER_OPTIONS}


def post_filter_entry_summary(entry: PostFilterEntry) -> str:
    """列表行的副标题：触发时机与强度。"""
    return t("{trigger} · {strength}%", trigger=t(_TRIGGER_LABELS.get(entry.trigger, "全程")),
             strength=entry.strength_pct)


def post_filter_stack_label(entries) -> str:
    """一组滤镜的简称，例如「柔焦+颗粒」；没有启用的滤镜时返回空串。"""
    names = [str(t(post_filter_entry_name(entry))) for entry in entries
             if entry.enabled and entry.kind in POST_FILTER_LABELS]
    return "+".join(names)


def post_filter_entry_name(entry: PostFilterEntry) -> str:
    """滤镜的中文源名；热浪扰动预设单独称呼，与预设下拉一致。"""
    if entry.kind == "turbulence" and entry.turbulence_preset == "heat_haze":
        return POST_FILTER_TURBULENCE_PRESETS["heat_haze"]
    return POST_FILTER_LABELS.get(entry.kind, entry.kind)


class _FilterRow(QFrame):
    """叠加链中的一行：拖动柄、启用勾选、名称与摘要、移除按钮。"""

    def __init__(self, editor: "PostFilterStackEditor", entry: PostFilterEntry) -> None:
        super().__init__(editor._list_host)
        self.setObjectName("PostFilterStackRow")
        self._editor = editor
        self.kind = entry.kind
        self.selected = False
        self._hovered = False
        self._press: Optional[QPoint] = None
        self._dragging = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 2, 3)
        layout.setSpacing(6)
        pinned = entry.kind == PINNED_POST_FILTER
        self.handle = QLabel(self)
        self.handle.setPixmap((FIF.PIN if pinned else FIF.MENU).icon().pixmap(14, 14))
        self.handle.setFixedWidth(18)
        self.handle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if pinned:
            icon_tip(self.handle, "手绘跳线为正文和音量柱描边，固定最先处理，不参与排序")
        else:
            self.handle.setCursor(Qt.CursorShape.SizeVerCursor)
            icon_tip(self.handle, "拖动调整处理顺序：上面的滤镜先处理")
            self.handle.installEventFilter(self)
        self.enabled_box = CheckBox(self)
        self.enabled_box.setChecked(entry.enabled)
        self.enabled_box.setFixedWidth(28)
        icon_tip(self.enabled_box, "启用这个滤镜")
        self.enabled_box.toggled.connect(lambda checked: editor._set_entry_enabled(self.kind, checked))
        self.name_label = QLabel(self)
        self.summary_label = QLabel(self)
        self.summary_label.setObjectName("PostFilterStackSummary")
        self.delete_button = TransparentToolButton(FIF.DELETE, self)
        self.delete_button.setFixedSize(26, 26)
        icon_tip(self.delete_button, "移除滤镜")
        self.delete_button.clicked.connect(lambda: editor._remove_entry(self.kind))
        layout.addWidget(self.handle)
        layout.addWidget(self.enabled_box)
        layout.addWidget(self.name_label)
        layout.addStretch(1)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.delete_button)
        self.update_entry(entry)

    def update_entry(self, entry: PostFilterEntry) -> None:
        self.kind = entry.kind
        self.enabled_box.blockSignals(True)
        self.enabled_box.setChecked(entry.enabled)
        self.enabled_box.setFixedWidth(28)
        self.enabled_box.blockSignals(False)
        bind(self.name_label.setText, post_filter_entry_name(entry))
        bind(self.summary_label.setText, "{trigger} · {strength}%",
             trigger=t(_TRIGGER_LABELS.get(entry.trigger, "全程")), strength=entry.strength_pct)
        color = "#8A8A8A" if entry.enabled else "#6E6E6E"
        self.summary_label.setStyleSheet(f"color: {color};")
        self.name_label.setEnabled(entry.enabled)

    def set_selected(self, selected: bool) -> None:
        if self.selected != selected:
            self.selected = selected
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._editor.select_kind(self.kind)
        super().mousePressEvent(event)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        """按住拖动柄超过系统拖动距离才开始排序，松开时落位。"""
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._dragging = False
            self._editor.select_kind(self.kind)
            return True
        if kind == QEvent.Type.MouseMove and self._press is not None:
            point = event.globalPosition().toPoint()
            if not self._dragging and (point - self._press).manhattanLength() >= QApplication.startDragDistance():
                self._dragging = True
            if self._dragging:
                self._editor._drag_to(self.kind, point)
            return True
        if kind == QEvent.Type.MouseButtonRelease and self._press is not None:
            self._press = None
            if self._dragging:
                self._dragging = False
                self._editor._drop(self.kind)
            return True
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        accent = QColor(themeColor())
        if self.selected:
            fill = QColor(accent)
            fill.setAlpha(36)
            painter.setBrush(fill)
            painter.setPen(QPen(accent, 1))
        else:
            base = QColor(255, 255, 255) if isDarkTheme() else QColor(0, 0, 0)
            base.setAlpha(18 if self._hovered else 8)
            painter.setBrush(base)
            edge = QColor(base)
            edge.setAlpha(30)
            painter.setPen(QPen(edge, 1))
        painter.drawRoundedRect(rect, 5, 5)
        painter.end()
        super().paintEvent(event)


class PostFilterStackEditor(QWidget):
    """编辑一组画面后期：列表决定处理顺序，下方参数区编辑选中的滤镜。"""

    filtersChanged = pyqtSignal(object)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        style_provider: Optional[Callable[[], Any]] = None,
        spin_factory: Callable[..., Any] = timing_spin,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("PostFilterStackEditor")
        self._style_provider = style_provider
        self._filters: tuple[PostFilterEntry, ...] = ()
        self._selected_kind = ""
        self._rows: list[_FilterRow] = []
        self._drop_index: Optional[int] = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self._list_host = QWidget(self)
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(4)
        self._drop_line = QFrame(self._list_host)
        self._drop_line.setFixedHeight(2)
        self._drop_line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._drop_line.hide()
        root.addWidget(self._list_host)

        self._empty_label = QLabel(self)
        bind(self._empty_label.setText, "还没有滤镜。添加后，上面的滤镜先处理。")
        self._empty_label.setStyleSheet("color: #8A8A8A;")
        self._empty_label.setWordWrap(True)
        root.addWidget(self._empty_label)

        self._pin_note = QLabel(self)
        bind(self._pin_note.setText, "手绘跳线为正文和音量柱描边，固定最先处理，不参与排序。")
        self._pin_note.setStyleSheet("color: #8A8A8A;")
        self._pin_note.setWordWrap(True)
        root.addWidget(self._pin_note)

        add_row = QHBoxLayout()
        add_row.setContentsMargins(0, 0, 0, 0)
        self.add_button = FluentPushButton(self)
        self.add_button.setIcon(FIF.ADD)
        bind(self.add_button.setText, "添加滤镜")
        self.add_button.clicked.connect(self._show_add_menu)
        self._count_label = QLabel(self)
        self._count_label.setStyleSheet("color: #8A8A8A;")
        add_row.addWidget(self.add_button)
        add_row.addWidget(self._count_label)
        add_row.addStretch(1)
        root.addLayout(add_row)

        self._performance_note = QLabel(self)
        bind(self._performance_note.setText, "同时启用多个滤镜可能让预览卡顿、导出变慢。")
        self._performance_note.setStyleSheet("color: #8A8A8A;")
        self._performance_note.setWordWrap(True)
        root.addWidget(self._performance_note)

        # 「添加滤镜」沿用分组目录与悬停样片；选择框本身不显示，只用来生成菜单。
        self._picker = make_post_filter_combo(self, self._picker_style)
        self._picker.hide()
        self._picker.activated.connect(lambda index: self.add_kind(str(self._picker.itemData(index))))

        self.details = QWidget(self)
        detail = QVBoxLayout(self.details)
        detail.setContentsMargins(0, 4, 0, 0)
        detail.setSpacing(8)
        root.addWidget(self.details)

        self.kind_combo = make_post_filter_combo(self.details, self._picker_style)
        self.kind_combo.setMinimumWidth(120)
        bind(self.kind_combo.setToolTip, "画面后期滤镜（透明导出安全）：作用于文字本体、字内"
            "扫字高亮带和音量柱。行背景带、烈焰棒/水泡、粒子与指示灯不受影响。")
        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        self.trigger_pill = PropertyPageNavigation(self.details, compact=True)
        for label, trigger_key in POST_FILTER_TRIGGER_OPTIONS:
            self.trigger_pill.addItem(trigger_key, label)
        self.trigger_pill.setCurrentItem("always")
        bind(self.trigger_pill.setToolTip, "触发时机：全程=整句可见期常驻；仅唱字时=只在该句起唱期间生效；"
            "入退场=仅在入场与退场动画窗口峰值脉冲，定格演唱期恢复锐利")
        self.trigger_pill.currentItemChanged.connect(lambda trigger: self._edit_selected(trigger=trigger))
        trigger_row = QWidget(self.details)
        trigger_layout = QHBoxLayout(trigger_row)
        trigger_layout.setContentsMargins(0, 0, 0, 0)
        trigger_layout.setSpacing(6)
        trigger_layout.addWidget(self.trigger_pill)
        trigger_layout.addStretch(1)
        top_pair = ResponsiveControlPair(self.details)
        top_pair.set_widgets(
            property_field("滤镜类型", self.kind_combo),
            property_field("触发时机", trigger_row),
        )
        detail.addWidget(top_pair)

        # 两个预设共用一个滤镜 ID，切换时保留已有的强度、范围和触发时机。
        self.turbulence_combo = make_post_filter_preset_combo(self.details, POST_FILTER_TURBULENCE_PRESETS)
        self.turbulence_combo.currentIndexChanged.connect(
            lambda _index: self._edit_selected(turbulence_preset=self.turbulence_combo.currentData())
        )
        self.turbulence_field = property_field("扰动预设", self.turbulence_combo)
        detail.addWidget(self.turbulence_field)
        self.sampling_combo = make_post_filter_preset_combo(self.details, POST_FILTER_SAMPLING_MODES)
        self.sampling_combo.currentIndexChanged.connect(
            lambda _index: self._edit_selected(sampling_mode=self.sampling_combo.currentData())
        )
        self.sampling_field = property_field("采样模式", self.sampling_combo)
        detail.addWidget(self.sampling_field)
        self.starburst_combo = make_post_filter_preset_combo(self.details, POST_FILTER_STARBURST_MODES)
        self.starburst_combo.currentIndexChanged.connect(
            lambda _index: self._edit_selected(starburst_mode=self.starburst_combo.currentData())
        )
        self.starburst_field = property_field("星芒模式", self.starburst_combo)
        detail.addWidget(self.starburst_field)

        self.gradient_field = ResponsiveFieldGrid(self.details, min_column_width=118, max_columns=3)
        self.gradient_buttons = []
        for index, label in enumerate(("暗部", "中间调", "高光")):
            button = _ColorSwatchButton(POST_FILTER_GRADIENT_COLORS[index], self.gradient_field)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            bind(button.setAccessibleName, label)
            button.clicked.connect(lambda _checked=False, i=index: self._choose_gradient_color(i))
            self.gradient_field.add_field(label, button)
            self.gradient_buttons.append(button)
        detail.addWidget(self.gradient_field)

        self.strength_control, self.param_control = make_post_filter_sliders(spin_factory)
        self.strength_control.valueChanged.connect(lambda value: self._edit_selected(strength_pct=value))
        self.param_control.valueChanged.connect(lambda value: self._edit_selected(param_pct=value))
        self.param_field = property_field(POST_FILTER_PARAM_LABELS["chromatic"], self.param_control)
        self.param_label = self.param_field.findChild(QLabel)
        self.param_control.valueChanged.connect(lambda _value: self._sync_param_label())
        grid = ResponsiveFieldGrid(self.details, min_column_width=220, max_columns=2)
        grid.add_field("效果强度", self.strength_control)
        grid.add_widget(self.param_field)
        detail.addWidget(grid)
        self._refresh()

    # ---- 对外接口 ---------------------------------------------------------

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        # 逐行滤镜编辑器挂在歌词列表的对话框里，不经过属性面板的重译入口。
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)
            self.trigger_pill.refresh_caption_widths()

    def filters(self) -> tuple[PostFilterEntry, ...]:
        return self._filters

    def selected_kind(self) -> str:
        return self._selected_kind

    def selected_entry(self) -> Optional[PostFilterEntry]:
        return next((entry for entry in self._filters if entry.kind == self._selected_kind), None)

    def set_filters(self, entries) -> None:
        """回填宿主的滤镜列表，不发出修改信号；尽量保留当前选中的滤镜。"""
        self._filters = normalize_post_filters(entries)
        if not any(entry.kind == self._selected_kind for entry in self._filters):
            self._selected_kind = self._filters[0].kind if self._filters else ""
        self._refresh()

    def select_kind(self, kind: str) -> None:
        if kind != self._selected_kind and any(entry.kind == kind for entry in self._filters):
            self._selected_kind = kind
            self._refresh()

    def add_kind(self, kind: str) -> None:
        """按建议处理位置插入新滤镜并选中它。"""
        filters, index = insert_post_filter(self._filters, default_post_filter(kind))
        if index < 0:
            return
        self._selected_kind = kind
        self._commit(filters)

    # ---- 列表编辑 ---------------------------------------------------------

    def _commit(self, filters) -> None:
        self._filters = normalize_post_filters(filters)
        if not any(entry.kind == self._selected_kind for entry in self._filters):
            self._selected_kind = self._filters[0].kind if self._filters else ""
        self._refresh()
        self.filtersChanged.emit(self._filters)

    def _replace(self, kind: str, **changes) -> None:
        self._commit(tuple(replace(entry, **changes) if entry.kind == kind else entry
                           for entry in self._filters))

    def _set_entry_enabled(self, kind: str, enabled: bool) -> None:
        self._selected_kind = kind
        self._replace(kind, enabled=enabled)

    def _remove_entry(self, kind: str) -> None:
        index = next((i for i, entry in enumerate(self._filters) if entry.kind == kind), -1)
        if index < 0:
            return
        remaining = self._filters[:index] + self._filters[index + 1:]
        if kind == self._selected_kind and remaining:
            self._selected_kind = remaining[min(index, len(remaining) - 1)].kind
        self._commit(remaining)

    def _choose_gradient_color(self, index: int) -> None:
        entry = self.selected_entry()
        if entry is None or entry.kind != "gradient_map":
            return
        color = _select_color(QColor(entry.gradient_colors[index]), self, t("选择颜色"), rgb_only=True)
        if color.isValid() and self.selected_entry() == entry and color != QColor(entry.gradient_colors[index]):
            colors = list(entry.gradient_colors)
            colors[index] = color.name().upper()
            self._edit_selected(gradient_colors=tuple(colors))

    def _edit_selected(self, **changes) -> None:
        entry = self.selected_entry()
        if entry is None or getattr(self, "_refreshing", False):
            return
        if all(getattr(entry, key) == value for key, value in changes.items()):
            return
        self._replace(entry.kind, **changes)

    def _on_kind_changed(self, _index: int) -> None:
        """换类型时保留强度与触发时机；方向性和径向模糊沿用默认的入退场触发。"""
        entry = self.selected_entry()
        kind = str(self.kind_combo.currentData() or "")
        if entry is None or getattr(self, "_refreshing", False) or kind == entry.kind:
            return
        if any(other.kind == kind for other in self._filters):
            self._refresh()
            return
        changed = replace(entry, **post_filter_kind_selection(entry.kind, kind))
        self._selected_kind = kind
        self._commit(tuple(changed if item.kind == entry.kind else item for item in self._filters))

    def _picker_style(self) -> Any:
        """悬停样片沿用工程样式与选中滤镜的参数，只换成悬停的滤镜类型。"""
        style = self._style_provider() if self._style_provider is not None else None
        if style is None:
            return None
        entry = self.selected_entry() or PostFilterEntry()
        try:
            return replace(style, post_filter_enabled=True, post_filters=(replace(entry, enabled=True),))
        except TypeError:
            return style

    def _show_add_menu(self) -> None:
        used = {entry.kind for entry in self._filters}
        for index in range(self._picker.count()):
            self._picker.setItemEnabled(index, self._picker.itemData(index) not in used)
        menu = self._picker.build_preview_menu()
        menu.view.setMinimumWidth(max(menu.view.minimumWidth(), self.add_button.width()))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.exec(self.add_button.mapToGlobal(QPoint(0, self.add_button.height())))

    # ---- 拖动排序 ---------------------------------------------------------

    def _movable_rows(self) -> list[_FilterRow]:
        return [row for row in self._rows if row.kind != PINNED_POST_FILTER]

    def _drag_to(self, kind: str, global_point: QPoint) -> None:
        rows = self._movable_rows()
        if not rows:
            return
        y = self._list_host.mapFromGlobal(global_point).y()
        index = len(rows)
        for position, row in enumerate(rows):
            if y < row.geometry().center().y():
                index = position
                break
        self._drop_index = index
        if index < len(rows):
            line_y = rows[index].geometry().top() - 3
        else:
            line_y = rows[-1].geometry().bottom() + 1
        self._drop_line.setStyleSheet(f"background: {QColor(themeColor()).name()}; border-radius: 1px;")
        self._drop_line.setGeometry(0, max(0, line_y), self._list_host.width(), 2)
        self._drop_line.show()
        self._drop_line.raise_()

    def _drop(self, kind: str) -> None:
        self._drop_line.hide()
        index = self._drop_index
        self._drop_index = None
        if index is None:
            return
        pinned = [entry for entry in self._filters if entry.kind == PINNED_POST_FILTER]
        movable = [entry for entry in self._filters if entry.kind != PINNED_POST_FILTER]
        source = next((i for i, entry in enumerate(movable) if entry.kind == kind), -1)
        if source < 0:
            return
        entry = movable.pop(source)
        if index > source:
            index -= 1
        movable.insert(index, entry)
        reordered = tuple(pinned + movable)
        if reordered != self._filters:
            self._commit(reordered)

    # ---- 显示同步 ---------------------------------------------------------

    def _rebuild_rows(self) -> None:
        kinds = [entry.kind for entry in self._filters]
        if [row.kind for row in self._rows] == kinds:
            for row, entry in zip(self._rows, self._filters):
                row.update_entry(entry)
            return
        for row in self._rows:
            self._list_layout.removeWidget(row)
            row.deleteLater()
        self._rows = [_FilterRow(self, entry) for entry in self._filters]
        for row in self._rows:
            self._list_layout.addWidget(row)

    def _refresh(self) -> None:
        self._refreshing = True
        try:
            self._rebuild_rows()
            for row in self._rows:
                row.set_selected(row.kind == self._selected_kind)
            self._list_host.setVisible(bool(self._filters))
            self._empty_label.setVisible(not self._filters)
            self._pin_note.setVisible(any(entry.kind == PINNED_POST_FILTER for entry in self._filters))
            full = len(self._filters) == len(POST_FILTER_LABELS)
            self.add_button.setEnabled(not full)
            bind(self._count_label.setText, "{count}/{limit}", count=len(self._filters),
                 limit=len(POST_FILTER_LABELS))
            self._performance_note.setVisible(len(active_post_filters(True, self._filters)) > 4)
            if full:
                bind(self.add_button.setToolTip, "已添加全部滤镜")
            else:
                bind(self.add_button.setToolTip, "添加一个滤镜，按建议的处理顺序插入列表")
            entry = self.selected_entry()
            self.details.setVisible(entry is not None)
            if entry is None:
                return
            used = {item.kind for item in self._filters if item.kind != entry.kind}
            for index in range(self.kind_combo.count()):
                self.kind_combo.setItemEnabled(index, self.kind_combo.itemData(index) not in used)
            self.kind_combo.setCurrentIndex(max(0, self.kind_combo.findData(entry.kind)))
            self.trigger_pill.setCurrentItem(entry.trigger)
            self.turbulence_combo.setCurrentIndex(max(0, self.turbulence_combo.findData(entry.turbulence_preset)))
            self.starburst_combo.setCurrentIndex(max(0, self.starburst_combo.findData(entry.starburst_mode)))
            self.turbulence_field.setVisible(entry.kind == "turbulence")
            self.sampling_combo.setCurrentIndex(max(0, self.sampling_combo.findData(entry.sampling_mode)))
            self.sampling_field.setVisible(entry.kind in POST_FILTER_SAMPLING_DEFAULTS)
            self.starburst_field.setVisible(entry.kind == "starburst")
            self.gradient_field.setVisible(entry.kind == "gradient_map")
            if entry.kind == "gradient_map":
                for button, color in zip(self.gradient_buttons, entry.gradient_colors):
                    button.set_color(color)
            bind(self.param_control.setToolTip, POST_FILTER_META[entry.kind].summary)
            self.strength_control.setValue(entry.strength_pct)
            self.param_control.setValue(entry.param_pct)
            self._sync_param_label()
        finally:
            self._refreshing = False

    def _sync_param_label(self) -> None:
        if self.param_label is None:
            return
        kind = self._selected_kind or "chromatic"
        # 同时更新翻译绑定，打开页面切换语言后仍显示当前滤镜的参数。
        bind(self.param_label.setText, post_filter_param_label(kind, self.param_control.value()))
