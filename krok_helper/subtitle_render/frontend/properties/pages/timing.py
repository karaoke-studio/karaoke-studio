"""Timing-property page construction isolated from the property panel host."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any, Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QSizePolicy, QVBoxLayout, QWidget

from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    WheelFocusedComboBox,
    WheelFocusedSpinBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    ResponsiveFieldGrid,
    compact_property_control,
    plain_property_card,
    property_section,
)
from krok_helper.subtitle_render.frontend.properties.controls.line_window import (
    LineWindowEditor,
)
from krok_helper.subtitle_render.frontend.properties.controls.timing_help import (
    install_timing_help_hover,
)
from krok_helper.subtitle_render.frontend.properties.controls.widgets import (
    SettingRow,
    ToggleSwitch,
)
from krok_helper.subtitle_render.frontend.widgets.workspace_switcher import (
    WorkspaceSwitcher,
)
from ..text import add_choice, bind, caption

#: Number boxes and short lists share one width.
_FIELD_WIDTH = 112

SECTION_ENDING_OPTIONS = (("hold", "保持"), ("clear", "段末清屏"))
SYNC_RANGE_OPTIONS = (("edges", "仅段首 / 段尾"), ("pages", "每一页"))
OVERLAP_FALLBACK_OPTIONS = (
    ("displace", "吃掉走字时长"),
    ("lift", "抬升避让"),
)
RUBY_PROGRESS_OPTIONS = (
    ("checkpoint_segments", "按已有时间点"),
    ("reading_units", "按注音字数（N3）"),
)


def timing_spin(
    minimum: int,
    maximum: int,
    *,
    suffix: str = "",
) -> WheelFocusedSpinBox:
    """Create the compact integer input used by timing properties."""
    spin = WheelFocusedSpinBox()
    spin.setRange(minimum, maximum)
    spin.setSuffix(suffix)
    spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    compact_property_control(spin)
    spin._sync_text_minimum()
    return spin


class TimingPropertyPageBuilder:
    """Build timing controls while leaving style transitions with the host.

    Every setting is a row, grouped by the question it answers: when one line is
    shown, how neighbouring lines hand over, and what happens when they collide.
    Rows that have no effect in the current state are hidden.
    """

    def __init__(
        self,
        host: Any,
        *,
        spin_factory: Callable[..., Any] = timing_spin,
    ) -> None:
        self._host = host
        self._spin_factory = spin_factory

    def make_sections(self) -> Generator[QWidget, None, None]:
        """Yield the cards of the page from top to bottom."""
        host = self._host
        host._timing_help_hover_filters = {}
        # 跟随主字幕时整体只读的控件清单（轴下拉与跟随开关不在此列）。
        host._timing_scope_managed_controls = ()
        yield self._make_scope_card()
        yield self._make_window_section()
        yield self._make_handover_section()
        yield self._make_avoidance_section()
        yield self._make_ruby_card()

    def _make_scope_card(self) -> QFrame:
        """字幕轴：只有主字幕时整张卡片由宿主隐藏。"""
        host = self._host
        card, layout = plain_property_card()
        host._timing_scope_card = card
        layout.setSpacing(0)
        layout.setContentsMargins(12, 4, 12, 4)

        combo = WheelFocusedComboBox(card)
        compact_property_control(combo)
        bind(combo.setToolTip, "选择要编辑时间的字幕轴（主字幕 / 副字幕源）；标题轴不参与。")
        # 初始项在构造期静默加入：宿主的 scope 处理器此时可能尚未就绪。
        combo.blockSignals(True)
        add_choice(combo, "主字幕")
        combo.blockSignals(False)
        combo.currentIndexChanged.connect(
            lambda index: host._on_timing_scope_selected(index)
        )
        host._timing_scope_combo = combo
        grid = host._timing_scope_grid = self._grid(min_column_width=300, max_columns=2)
        layout.addWidget(grid)
        row = SettingRow("字幕轴", combo)
        # The names come from lyric files and can be long.
        row.label.setWordWrap(False)
        row.layout().setStretch(0, 0)
        row.layout().setStretch(1, 1)
        grid.add_widget(row)

        description = (
            "开启时该轴的时间数值由主字幕轴推送、不可编辑；\n"
            "关闭时快照主轴当前值，此后该轴独立设置、不受主轴影响；\n"
            "重新开启会清空该轴自定义值，回到跟随。"
        )
        follow = self._switch(description)
        follow.toggled.connect(lambda checked: host._update_track_timing_follow(checked))
        host._timing_follow_switch = follow
        host._timing_follow_row = SettingRow("跟随主字幕时间策略", follow)
        bind(host._timing_follow_row.setToolTip, description)
        grid.add_widget(host._timing_follow_row)
        card.hide()
        return card

    def _make_window_section(self) -> QFrame:
        host = self._host
        section, layout = self._section("一句歌词的显示时段")
        window = LineWindowEditor(self._spin_factory, section)
        layout.addWidget(window)
        host._line_lead_slider, host._line_tail_slider = window.lead, window.tail
        for value, slider, model_field in (
            (window.lead_value, window.lead, "line_lead_in_ms"),
            (window.tail_value, window.tail, "line_tail_ms"),
        ):
            slider.valueChanged.connect(
                lambda ms, field=model_field: host._update_style(**{field: ms})
            )
            value.label.setCursor(Qt.CursorShape.WhatsThisCursor)
            self._install_help(value.label, model_field)
            self._manage(slider)
        host._line_offset_spin = self._add_spin(
            window.set_middle, "整体偏移", -10_000, 10_000, "timing_offset_ms",
        )
        host._line_offset_spin.parentWidget().label.setWordWrap(False)

        # This source-loading option remains available for state synchronization,
        # but its visible editor lives in the lyrics-list toolbar settings.
        host._section_gap_spin = self._spin_factory(0, 60_000, suffix=" ms")
        host._section_gap_spin.setParent(section)
        host._section_gap_spin.valueChanged.connect(
            lambda value: host._update_style(section_gap_ms=value)
        )
        host._section_gap_spin.setVisible(False)
        return section

    def _make_handover_section(self) -> QFrame:
        host = self._host
        section, layout = self._section("前后句衔接")
        grid = self._grid(min_column_width=180, max_columns=4)
        layout.addWidget(grid)
        place = grid.add_widget
        host._lane_gap_spin = self._add_spin(
            place, "同轨间隔", 0, 5_000, "line_lane_gap_ms",
        )
        bind(host._lane_gap_spin.setToolTip, "同一显示轨上相邻两句之间保留的时间间隔。")

        host._auto_fill_section_time_switch = self._add_switch(
            place, "自动填充段内时间", "auto_fill_section_time",
            "开启时，段内非段尾页的每句挂到下一页同视觉行句子的入场前"
            "（隔一个同轨间隔），下一页没有同行句子则不挂；段尾页填充到"
            "本页自然结束。\n"
            "关闭时，每句仅保留自己的退场窗口。",
        )
        host._allow_animation_overlap_switch = self._add_switch(
            place, "允许出入场动画重叠", "allow_entry_exit_animation_overlap",
            "开启时，同轨间隔只约束主文字的稳定显示段，入场和退场动画可以互相重叠；\n"
            "关闭时，完整的入场、稳定显示和退场窗口都必须满足同轨间隔。",
        )
        # A short list: two buttons side by side would need two columns.
        combo = host._section_ending_combo = WheelFocusedComboBox()
        compact_property_control(combo)
        combo.setMaximumWidth(_FIELD_WIDTH)
        for key, label in SECTION_ENDING_OPTIONS:
            add_choice(combo, label, key)
        combo.currentIndexChanged.connect(
            lambda _index: host._update_style(section_ending_mode=combo.currentData())
        )
        self._add_row(place, "段落结束", combo, "section_ending_mode")

        host._sync_entry_switch = self._add_switch(
            place, "同步入场", "sync_entry",
            "未手工调整上屏时间的 T 会尽量提前到同步页的最早边界；默认只处理段首页，\n"
            "同步范围选“每一页”后处理每一页。"
            "提前量以“同位邻句消失时间 + 同轨间隔”为下界：够得着就与页内最早的 T "
            "对齐，够不着就停在该下界，绝不会为了提前而压缩上一页的消失时间。",
        )
        host._sync_ending_switch = self._add_switch(
            place, "同步退场", "sync_ending",
            "未手工调整消失时间的 T 会尽量延长到同步页的最晚边界；默认只处理段尾页，\n"
            "同步范围选“每一页”后处理每一页。"
            "发生像素碰撞时，各个 T 独立按先压缩前句退场、再压缩后句入场的"
            "顺序处理；不会改动未参与该次碰撞的页内兄弟行。",
        )
        host._sync_range_switch = self._add_choice(
            place, "同步范围", SYNC_RANGE_OPTIONS, "sync_each_page",
            "仅段首 / 段尾：同步入场只作用于每段第一页，同步退场只作用于每段最后一页；\n"
            "每一页：每一页都会分别执行同步入场和同步退场。",
            to_model=lambda key: key == "pages",
        )
        range_row = host._sync_range_switch.parentWidget()

        def show_range(*_args) -> None:
            range_row.setVisible(
                host._sync_entry_switch.isChecked() or host._sync_ending_switch.isChecked()
            )
            grid.refresh_layout()

        grid.set_span(range_row, 2)
        host._sync_entry_switch.toggled.connect(show_range)
        host._sync_ending_switch.toggled.connect(show_range)
        show_range()
        return section

    def _make_avoidance_section(self) -> QFrame:
        """「自动避让」：总开关在标题上，内容是压缩下限和压缩不够时的去处。"""
        host = self._host
        section, layout = self._section("自动避让", switch=True)
        # The model stores the opposite: whether lines may cover each other.
        avoid = section.header_switch
        avoid.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        bind(avoid.setAccessibleName, "自动避让")
        bind(avoid.setAccessibleDescription, "开启时，系统按每一行不含注音、描边、阴影和发光的主文字字形"
            "像素范围检测真实跨页冲突，只缩短发生冲突的两行的提前入场和延迟"
            "退场时间，不会截断任何走字区间或改变页内上屏顺序。自动压缩可以"
            "缩短动画时段，但非零的入场和退场动画不会被压到「入场动画保护时间」"
            "和「出场动画保护时间」以下；若动画时长或上屏时间由用户手工设定，"
            "则保留用户值。是否允许入场和退场动画"
            "互相重叠，由“允许出入场动画重叠”单独控制。"
            "时间压缩仍无法消除冲突时，按「时间不够时」选择的策略处理。"
            "入场、退场和字符动画允许互相"
            "穿越，不因页面排版变化而扩大碰撞时间。关闭后不执行跨页时间压缩"
            "或空间避让，允许跨页字幕直接重叠，适合需要刻意叠放的特殊效果。"
            "同一页内部的负行间距或手工重叠不受此开关影响。")
        avoid.setChecked(True)
        avoid.toggled.connect(
            lambda checked: host._update_style(allow_inter_page_line_overlap=not checked)
        )
        host._avoid_overlap_switch = avoid
        self._manage(avoid)
        self._install_help(section.header, "allow_inter_page_line_overlap")

        # The minimums stay available without avoidance: the order in which the
        # lines of one page leave respects them too.
        limits = self._grid(min_column_width=180, max_columns=3)
        layout.addWidget(limits)
        host._line_protect_spin = self._add_spin(
            limits.add_widget, "保护时间", 0, 10_000, "line_protect_ms",
        )
        bind(host._line_protect_spin.setToolTip, "自动避让压缩显示时间时，必须在走字两侧留下的最小余量：每句演唱结束后\n"
            "至少保留这么久才消失，上屏也至少提前这么久。\n"
            "0 = 不保护，提前入场 / 延迟退场可以被压光。实际生效值不会超过"
            "「提前入场」与「延迟退场」中较小的那个。\n"
            "手工拖动过上屏 / 消失时间的句子不受此限制。")
        host._entry_anim_protect_spin = self._add_spin(
            limits.add_widget, "入场动画保护时间", 0, 10_000, "entry_anim_protect_ms",
        )
        bind(host._entry_anim_protect_spin.setToolTip, "自动避让压缩显示时间时，入场动画最多被压到这么短"
            "（整段动画按窗口加速播放，不会被截断）。\n"
            "默认 250ms；0 = 不设下限，入场动画可以被完全压掉。\n"
            "实际压缩底线为 max(本值, 保护时间)；关「允许出入场动画重叠」时"
            "动画才参与压缩，开启时动画互相穿越、不压缩。")
        host._exit_anim_protect_spin = self._add_spin(
            limits.add_widget, "出场动画保护时间", 0, 10_000, "exit_anim_protect_ms",
        )
        bind(host._exit_anim_protect_spin.setToolTip, "自动避让压缩显示时间时，退场动画至少保留的可见时长"
            "（整段动画按窗口加速播放，不会被截断）。\n"
            "默认 100ms；0 = 不设下限，退场动画可以被完全压掉。\n"
            "实际压缩底线为 max(本值, 保护时间)；关「允许出入场动画重叠」时"
            "动画才参与压缩，开启时动画互相穿越、不压缩。")

        # Compression stops at the minimums above; this decides what happens then.
        host._overlap_fallback_switch = self._add_choice(
            layout.addWidget, "时间不够时", OVERLAP_FALLBACK_OPTIONS, "overlap_fallback_mode",
            "时间压缩（含两侧保护时间底线）仍无法消除跨页冲突时的收尾策略：\n"
            "吃掉走字时长（默认）= 由将要演唱的下一句直接顶掉还在走字的上一句："
            "被顶掉的句子按其「出场动画保护时间」播放退场动画，动画恰好在下一句"
            "上屏时刻结束（走字显示到退场开始为止，退场动画充当交接过渡）；手工"
            "拖过消失时间的句子不参与自动压缩、时间保持原值，顶掉只发生在渲染层。"
            "该模式不移动整页字幕（无页面平移避让）；单行页的行位上移"
            "（强制顶底 N3）照常。\n"
            "抬升避让 = 移动后进入的整页字幕：避让优先吸附到"
            "已有布局行位，再沿布局方向寻找画布内空间，跨页空隙采用被重叠页面"
            "布局的行间距；放不下时改向反方向寻找，两边都放不下则保持原布局"
            "位置和绘制优先级；页面一旦移动，会保持位置直到本页播放完毕。",
        )
        fallback_row = host._overlap_fallback_switch.parentWidget()
        avoid.toggled.connect(fallback_row.setVisible)
        return section

    def _make_ruby_card(self) -> QFrame:
        host = self._host
        card, layout = plain_property_card()
        layout.setContentsMargins(12, 4, 12, 4)
        host._ruby_main_progress_switch = self._add_choice(
            layout.addWidget, "注音词的走字", RUBY_PROGRESS_OPTIONS, "ruby_main_progress_mode",
            "按注音字数：连词注音组按注音可视字符数切分正文，覆盖组内逐字时间点；"
            "按已有时间点：保留已有的正文逐字时间点，缺失时按注音时间段数切分。",
        )
        return card

    def _section(self, title: str, *, switch: bool = False) -> tuple[QFrame, QVBoxLayout]:
        section, layout = property_section(title, switch=switch)
        layout.setContentsMargins(12, 0, 12, 4)
        layout.setSpacing(0)
        return section, layout

    def _grid(self, *, min_column_width: int, max_columns: int) -> ResponsiveFieldGrid:
        """Rows side by side: the panel is much wider than high in the workspace."""
        grid = ResponsiveFieldGrid(min_column_width=min_column_width, max_columns=max_columns)
        grid.set_spacing(24, 0)
        return grid

    def _manage(self, *controls: QWidget) -> None:
        self._host._timing_scope_managed_controls += controls

    def _install_help(self, target: QWidget, help_key: str) -> None:
        self._host._timing_help_hover_filters[help_key] = install_timing_help_hover(
            target, help_key,
        )

    def _add_row(
        self, place: Callable[[QWidget], Any], title: str, control: QWidget, help_key: str,
    ) -> SettingRow:
        row = SettingRow(title, control)
        if control.maximumWidth() == _FIELD_WIDTH:
            # The style sheet resets minimum widths, so the box grows to its
            # maximum before the name gets any of the remaining space.
            row.layout().setStretch(1, 100)
        place(row)
        self._install_help(row.label, help_key)
        if not isinstance(control, ToggleSwitch):
            row.label.setCursor(Qt.CursorShape.WhatsThisCursor)
        self._manage(control)
        return row

    def _add_spin(
        self, place: Callable[[QWidget], Any], title: str, minimum: int, maximum: int, model_field: str,
    ) -> Any:
        spin = self._spin_factory(minimum, maximum, suffix=" ms")
        spin.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        spin.setMaximumWidth(_FIELD_WIDTH)
        spin.valueChanged.connect(
            lambda value: self._host._update_style(**{model_field: value})
        )
        self._add_row(place, title, spin, model_field)
        return spin

    def _switch(self, description: str) -> ToggleSwitch:
        switch = ToggleSwitch()
        switch.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        bind(switch.setAccessibleDescription, description)
        return switch

    def _add_switch(
        self, place: Callable[[QWidget], Any], title: str, model_field: str, description: str,
    ) -> ToggleSwitch:
        switch = self._switch(description)
        switch.toggled.connect(
            lambda checked: self._host._update_style(**{model_field: checked})
        )
        self._add_row(place, title, switch, model_field)
        return switch

    def _add_choice(
        self,
        place: Callable[[QWidget], Any],
        title: str,
        options: tuple[tuple[str, str], ...],
        model_field: str,
        description: str = "",
        *,
        to_model: Callable[[str], Any] = str,
    ) -> WorkspaceSwitcher:
        choice = WorkspaceSwitcher()
        for key, label in options:
            caption(choice.addItem(key, label)).setFocusPolicy(Qt.FocusPolicy.TabFocus)
        if description:
            bind(choice.setAccessibleDescription, description)
        choice.currentItemChanged.connect(
            lambda key: self._host._update_style(**{model_field: to_model(key)})
        )
        self._add_row(place, title, choice, model_field)
        return choice
