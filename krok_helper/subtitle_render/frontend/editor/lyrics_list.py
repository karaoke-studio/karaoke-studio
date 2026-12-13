"""左侧歌词面板（拖拽 + qfluentwidgets 表格列表）。

UI 设计：

- **空态**：居中显示"拖入字幕文件 / 点击此处选择"，受 :class:`DropPanel` 接管
- **载入后**：``TableWidget``（qfluentwidgets），五列——轨 / 角色 / 特效 / 内容 / 布局。

  - **轨**：多行布局下按实际渲染 lane（非空行序号 % 行数）标 T1 / T2 / …，
    同一组行共享一个浅色底，直观呈现"按页贴在一起"的显示分组
  - **角色**：可编辑（下拉选择配色方案），名字前带该方案的颜色色点
  - **特效**：双击编辑逐行入场/退场动画；右键可批量设置选中行
  - **内容**：只读；水平对齐跟随布局设置（asymmetric 按每行对齐列表 / center
    居中 / per_row 按行独立对齐），布局改动即时反映到列表
  - 有页计划时只显示段落/分页提示行；无页计划的兼容输入才把空行显示为间奏 ♪
"""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import EditorDialogLanguage, bind, caption, choice, property_text, t
from krok_helper.localization import LocalizedText, refresh_bound_text
from krok_helper.qt_ui_font import windows_ui_font

import contextlib
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Optional

from dataclasses import dataclass, replace as _dataclass_replace

from PyQt6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QSignalBlocker,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QSize,
    QTimer,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import QColor, QFont, QIcon, QKeySequence, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStylePainter,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CheckBox,
    ComboBox as FluentComboBox,
    FlowLayout,
    FluentIcon as FIF,
    TableWidget as FluentTableWidget,
    PrimaryPushButton as FluentPrimaryPushButton,
    PushButton as FluentPushButton,
    RoundMenu,
    SpinBox as FluentSpinBox,
    SubtitleLabel,
    ToggleButton as FluentToggleButton,
    TransparentToolButton,
)
from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu
from qfluentwidgets.components.widgets.menu import MenuAnimationType

from krok_helper.qfluent_compat import ModelessDialog, hide_fluent_tooltip, show_fluent_tooltip
from krok_helper.subtitle_render.frontend.widgets.role_colors import (
    role_swatch_icon as _swatch_icon_uncached,
    scheme_swatch_color as _scheme_swatch_color,
    role_swatch_state,
    scheme_color_tooltip,
    swatch_key,
    swatch_icon_from_pixmap,
)
from krok_helper.subtitle_render.domain.paint import KaraokeColorState
from krok_helper.subtitle_render.engine.layout.display.section_edges import (
    apply_section_edge_animation,
    section_edge_line_flags,
)
from krok_helper.subtitle_render.engine.timing.timeline import (
    assign_lanes,
)
from krok_helper.subtitle_render.engine.layout.page.plan import (
    ResolvedPagePlan,
    resolve_page_plan,
)
from krok_helper.subtitle_render.engine.guide.metrics import bitmap_guide_image
from krok_helper.subtitle_render.engine.guide.semantics import guide_symbol_is_bitmap
from krok_helper.subtitle_render.sources.guide_symbols import (
    scaled_guide_symbol_path,
)
from krok_helper.subtitle_render.frontend.dialogs.guide_replacement import (
    GuideBitmapSettingsDialog,
    guide_symbol_from_bitmap_dialog,
)
from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (
    fluent_get_text,
    fluent_question,
)
from krok_helper.subtitle_render.domain.effect_catalog import effect_label, effect_options
from krok_helper.subtitle_render.domain.timing import (
    WIND_DIRECTION_LABELS,
    visual_direction_field,
    GuideSymbol,
    LineAnimationOverride,
    LinePostFilterOverride,
    TimingChar,
    TimingLine,
    TimingTrack,
    guide_symbol_has_visual,
    guide_symbol_replacement_count,
    guide_symbol_role_labels,
    line_visible_chars,
)
from krok_helper.subtitle_render.domain.models import (
    POST_FILTER_LABELS,
    POST_FILTER_TURBULENCE_PRESETS,
    LYRICS_LAYOUT_FIELDS,
    Style,
    TITLE_SCHEME_NAME,
    TitleOverlay,
    normalize_title_char_role_labels,
    normalize_title_guide_symbols,
    layout_capacity,
    layout_index_for_id,
    title_line_units,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import make_effect_preview_combo
from krok_helper.subtitle_render.frontend.properties.controls.effect_variants import make_variant_field
from krok_helper.subtitle_render.frontend.properties.controls.grouped_animation_combo import (
    ANIMATION_DIRECTION_TITLES,
    DIRECTION_PREVIEW_PROPERTIES,
    ENTRY_ANIMATION_GROUPS,
    EXIT_ANIMATION_GROUPS,
    GroupedAnimationComboBox,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.editor.line_post_filter import LinePostFilterEditor
from krok_helper.subtitle_render.frontend.properties.controls.page_navigation import PropertyPageNavigation
from krok_helper.subtitle_render.frontend.properties.text import bind as bind_property_text, caption as property_caption

COL_LANE = 0
COL_ROLE = 1
COL_EFFECT = 2
COL_CONTENT = 3
COL_LAYOUT = 4

_COLUMN_HEADERS = ["轨", "角色", "特效", "内容", "布局"]


def layout_display_name(style: Style, layout_id: str) -> str:
    index = layout_index_for_id(style, layout_id)
    if index > 0:
        return style.layouts[index - 1].name
    return t("{lines} 行布局（默认）", lines=layout_capacity(style, "default"))


def _release_dialog(dialog: QDialog) -> None:
    """Free a per-use dialog; exec() alone leaves it parented to its opener."""
    try:
        dialog.deleteLater()
    except RuntimeError:
        pass  # Parent destruction may already have ended the nested loop.

_ROW_HEIGHT = 34
_BLANK_ROW_HEIGHT = 18
#: 大列表填充时每多少行让出一次事件循环（进度动画保活）。
_LOAD_YIELD_ROWS = 8
#: 只有列表足够大时才值得插入让出点，普通歌曲保持既有同步时序与速度。
_LOAD_YIELD_MIN_ROWS = 400
_DEFAULT_ROLE_TEXT = "（默认）"


@dataclass(frozen=True)
class LyricsPresentationRow:
    kind: str
    track_line_index: Optional[int] = None
    render_line_index: Optional[int] = None
    section_index: Optional[int] = None
    page_index: Optional[int] = None
    global_page_index: Optional[int] = None
    lane: Optional[int] = None
    layout_id: Optional[str] = None

#: 唱字特效比入退场多一档「跟随全局」——覆盖这一行的入退场时，唱字往往仍想跟着
#: 主字幕走，不该被迫二选一。
_KARAOKE_EFFECTS = (
    ("inherit", "跟随全局"),
    ("none", "无"),
    ("no_wipe", "无 Wipe"),
    ("utopia", "Utopia"),
    ("zoom_pulse", "整字放大"),
)
_KARAOKE_LABELS = dict(_KARAOKE_EFFECTS)
# 快捷组合只改入场和退场；名称、两侧的旧 ID 同表保存，回填时也使用这张表。
_LINE_ANIMATION_PRESETS = {
    "none": ("无特效", "none", "none"),
    "fade": ("淡入淡出", "fade", "fade"),
    "slide": ("滑入滑出", "slide_in", "slide_out"),
    "char_fade": ("逐字淡入淡出", "char_fade", "char_fade"),
    "char_drip": ("逐字垂落", "char_drip", "char_drip"),
    "utopia": ("Utopia", "utopia", "utopia"),
    "sparkle": ("星光闪烁", "sparkle", "sparkle"),
    "fx_ripple": ("涟漪光环", "ripple", "ripple"),
    "fx_note": ("音符飘出", "note", "note"),
    "assemble": ("粒子拼散", "assemble_in", "dissolve_out"),
    "glow": ("辉光浮现", "glow_in", "glow_out"),
    "wave": ("波浪上浮", "wave_in", "fade"),
    "stretch": ("逐字拉伸", "stretch_in", "stretch_out"),
}


def _animation_summary(
    style: Style,
    override: Optional[LineAnimationOverride],
    edge_flags: tuple[bool, bool] = (False, False),
    wipe_reverse: bool = False,
    volume_host: object = None,
    lit_host: object = None,
    post_filter: Optional[LinePostFilterOverride] = None,
) -> str:
    prefix = t("全局：") if override is None else ""
    entry = style.entry_anim if override is None else override.entry_anim
    exit_ = style.exit_anim if override is None else override.exit_anim
    if override is None and any(edge_flags):
        # 段首页/段尾页替换与渲染端共用同一套替换逻辑，列表显示的就是实际生效值。
        effective = apply_section_edge_animation(style, *edge_flags)
        entry = effective.entry_anim
        exit_ = effective.exit_anim
    summary = f"{prefix}{property_text(effect_label('entry', entry))} / {property_text(effect_label('exit', exit_))}"
    if post_filter is not None:
        label = POST_FILTER_LABELS.get(post_filter.kind, t("关闭"))
        if post_filter.kind == "turbulence" and post_filter.turbulence_preset == "heat_haze":
            label = POST_FILTER_TURBULENCE_PRESETS["heat_haze"]
        summary += t(" · 后期{label}", label=property_text(label))
    # 唱字只在这一行真的改了它时才标出来，免得每行都拖一截重复文字。
    if override is not None and override.karaoke_anim != "inherit":
        summary += t(" · 唱字{karaoke_anim}", karaoke_anim=t(_KARAOKE_LABELS.get(override.karaoke_anim, override.karaoke_anim)))
    if override is not None and override.scanline_enabled is True:
        summary += t(" · 扫字线强制开")
    elif override is not None and override.scanline_enabled is False:
        summary += t(" · 扫字线强制关")
    if override is not None and override.sing_fx != "inherit":
        summary += t(" · 装饰粒子{value}", value=property_text(effect_label('sing_fx', override.sing_fx)))
    if override is not None and override.karaoke_stroke_flash is True:
        summary += t(" · 唱字闪光强制开")
    elif override is not None and override.karaoke_stroke_flash is False:
        summary += t(" · 唱字闪光强制关")
    if wipe_reverse:
        summary += t(" · 反向走字")
    # 挂载行开关只在覆盖时标出（None = 默认段首模式，不占版面）。
    if volume_host is True:
        summary += t(" · 音量柱特效强制开")
    elif volume_host is False:
        summary += t(" · 音量柱特效强制关")
    if lit_host is True:
        summary += t(" · 指示灯特效强制开")
    elif lit_host is False:
        summary += t(" · 指示灯特效强制关")
    return summary


# 特效列条目 sizeHint 的有界宽（2026-10-07 栈溢出闪退修复）：摘要文本
# 变长后，经条目 sizeHint 参与 Qt 布局几何测量，会与 qframeless 主窗的
# win32 几何路径构成 resize 反馈环（user32→qwindows→Qt 信号→PyQt 槽→
# pywin32，纯 C 栈溢出 0xC000041D，无 Python 帧、递归上限不设防）。
# 钉住条目 sizeHint 切断该通路；列宽语义测量由 _cell_width_hint 字体直测
# 另行供给，不受影响。
_EFFECT_HINT_W = 160


# 挂载行开关三档选项（value, label）——与右键菜单同口径；首项即中性档
# （跟随默认），多行混合态未命中任何值时代为缺省。反向走字是二态布尔，
# 用复选框承载（勾选 = 反向）。
_HOST_SWITCH_ITEMS = (
    (None, "跟随默认（段首）"),
    (True, "强制开启"),
    (False, "强制关闭"),
)


class _LineAnimationDialog(EditorDialogLanguage, ModelessDialog):
    """歌词列表逐行动画的紧凑编辑弹窗。

    除入退场/唱字动画外，还以独立分栏承载三个行级开关——音量柱特效、
    指示灯特效（挂载行三态覆盖）与反向走字。开关与「继承全局设置」无关，
    恒按选中值应用；多行混合时由调用方按中性档（跟随默认/正向）传入。
    """

    def __init__(
        self,
        style: Style,
        override: Optional[LineAnimationOverride],
        parent: Optional[QWidget] = None,
        *,
        wipe_reverse: bool = False,
        volume_host: object = None,
        lit_host: object = None,
        scanline_host: object = None,
        post_filter: Optional[LinePostFilterOverride] = None,
        mixed_post_filters: bool = False,
    ) -> None:
        super().__init__(parent)
        bind(self.setWindowTitle, "逐行特效")
        self.setMinimumWidth(360)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # 后期与动画分别继承全局，分页可保持原弹窗宽度和常用动画控件的位置。
        self._navigation = PropertyPageNavigation(self, compact=True)
        for key, source in (("animation", "动画与开关"), ("post_filter", "画面后期")):
            self._navigation.addItem(key, source)
            bind(self._navigation.items[key].setText, source)
        root.addWidget(self._navigation)
        self._pages = QStackedWidget(self)
        root.addWidget(self._pages)
        # 三组样式均展开时允许滚动动画内容，底部的应用按钮始终可见。
        animation_scroll = QScrollArea(self._pages)
        animation_scroll.setWidgetResizable(True)
        animation_scroll.setFrameShape(QFrame.Shape.NoFrame)
        animation_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        animation_page = QWidget()
        animation_layout = QVBoxLayout(animation_page)
        animation_layout.setContentsMargins(0, 0, 0, 0)
        animation_scroll.setWidget(animation_page)
        self._pages.addWidget(animation_scroll)
        self._post_filter = LinePostFilterEditor(style, post_filter, mixed_post_filters, self._pages)
        self._pages.addWidget(self._post_filter)
        self._navigation.currentItemChanged.connect(
            lambda key: self._pages.setCurrentWidget(self._post_filter if key == "post_filter" else animation_scroll)
        )
        self._navigation.setCurrentItem("animation")
        self._inherit_check = caption(CheckBox("继承全局设置", self))
        self._inherit_check.setChecked(override is None)
        animation_layout.addWidget(self._inherit_check)

        form = QFormLayout()
        form.setSpacing(10)
        self._preset_combo = _StableFluentComboBox(self)
        choice(self._preset_combo, "自定义", userData="custom")
        for value, (label, _entry, _exit) in _LINE_ANIMATION_PRESETS.items():
            choice(self._preset_combo, label, userData=value)
        self._entry_combo = GroupedAnimationComboBox(ENTRY_ANIMATION_GROUPS, self)
        self._exit_combo = GroupedAnimationComboBox(EXIT_ANIMATION_GROUPS, self)
        self._animation_direction_combos = {}
        for label, value in effect_options("entry"):
            choice(self._entry_combo, label, context="RenderProperties", userData=value)
        for label, value in effect_options("exit"):
            choice(self._exit_combo, label, context="RenderProperties", userData=value)
        self._karaoke_combo = _StableFluentComboBox(self)
        for value, label in _KARAOKE_EFFECTS:
            choice(self._karaoke_combo, label, userData=value)
        self._sing_combo = make_effect_preview_combo(
            "sing_fx", self, style_provider=lambda: style, inherit_key_provider=lambda: style.sing_fx,
        )
        choice(self._sing_combo, "跟随全局", userData="inherit")
        for label, value in effect_options("sing_fx"):
            choice(self._sing_combo, label, context="RenderProperties", userData=value)
        bind(self._sing_combo.setToolTip, "唱字装饰粒子：唱到哪个字就在那个字上生效——星光闪烁=按伪随机位置冒星、音符飘出=自字框升起、涟漪光环=每字两圈细环扩散；粒子尺寸/数量/颜色仍用全局设置（属性面板·动画页）")
        self._volume_host_combo = _StableFluentComboBox(self)
        self._lit_host_combo = _StableFluentComboBox(self)
        self._scanline_host_combo = _StableFluentComboBox(self)
        self._stroke_flash_combo = _StableFluentComboBox(self)
        for combo in (self._volume_host_combo, self._lit_host_combo):
            for value, label in _HOST_SWITCH_ITEMS:
                choice(combo, label, userData=value)
            bind(combo.setToolTip, "本行挂载覆盖（总开关未开启时仅记录、不生效）：跟随默认（段首）= 只挂每段第一行；强制开启 = 非段首行也挂；强制关闭 = 段首行也不挂")
        for value, label in (
            (None, "跟随全局"),
            (True, "强制开启"),
            (False, "强制关闭"),
        ):
            choice(self._scanline_host_combo, label, userData=value)
            choice(self._stroke_flash_combo, label, userData=value)
        bind(self._scanline_host_combo.setToolTip, "本行扫字线覆盖：跟随全局按总开关与应用范围；强制开启/关闭则只改本行")
        bind(self._stroke_flash_combo.setToolTip, "本行唱字闪光覆盖：跟随全局，或仅对本行强制开启或关闭")
        self._select_by_data(self._volume_host_combo, volume_host)
        self._select_by_data(self._lit_host_combo, lit_host)
        self._select_by_data(
            self._scanline_host_combo,
            scanline_host if scanline_host is not None else (
                None if override is None else override.scanline_enabled
            ),
        )
        self._select_by_data(
            self._stroke_flash_combo,
            None if override is None else override.karaoke_stroke_flash,
        )
        self._wipe_check = caption(CheckBox("反向走字", self))
        self._wipe_check.setChecked(bool(wipe_reverse))
        bind(self._wipe_check.setToolTip, "勾选 = 反向消费本行时间戳（横排从右往左、竖排从下往上走字）；不勾 = 按正常顺序走字")
        self._entry_duration = FluentSpinBox(self)
        self._exit_duration = FluentSpinBox(self)
        for spin in (self._entry_duration, self._exit_duration):
            spin.setRange(0, 10_000)
            spin.setSuffix(" ms")
            spin.setSingleStep(50)

        entry = style.entry_anim if override is None else override.entry_anim
        exit_ = style.exit_anim if override is None else override.exit_anim
        entry_ms = style.entry_lead_ms if override is None else override.entry_duration_ms
        exit_ms = style.exit_fade_ms if override is None else override.exit_duration_ms
        karaoke = style.karaoke_anim if override is None else override.karaoke_anim
        sing_fx = style.sing_fx if override is None else override.sing_fx
        self._set_combo_value(self._entry_combo, entry)
        self._set_combo_value(self._exit_combo, exit_)
        self._set_combo_value(self._karaoke_combo, karaoke)
        self._set_combo_value(self._sing_combo, sing_fx)
        self._entry_duration.setValue(max(int(entry_ms), 0))
        self._exit_duration.setValue(max(int(exit_ms), 0))
        def add_animation_row(label, combo, scope):
            """将样式放在所属动画名下，单一效果不占用第二行。"""
            choices = QVBoxLayout()
            choices.setContentsMargins(0, 0, 0, 0)
            choices.setSpacing(4)
            choices.addWidget(combo)
            choices.addWidget(make_variant_field(combo, scope))
            form.addRow(caption(QLabel(label)), choices)

        def add_direction_rows(is_entry: bool) -> None:
            """本行可以分别覆盖每个效果的入退场方向，未设置时随当前全局值。"""
            for kind in DIRECTION_PREVIEW_PROPERTIES:
                name = visual_direction_field(kind, is_entry)
                picker = _StableFluentComboBox(self)
                choice(picker, "跟随全局", userData="inherit")
                for key, label in WIND_DIRECTION_LABELS.items():
                    choice(picker, label, context="RenderProperties", userData=key)
                self._set_combo_value(picker, getattr(override, name, None) or "inherit")
                form.addRow(property_caption(QLabel(ANIMATION_DIRECTION_TITLES[name])), picker)
                self._animation_direction_combos[name] = picker

        form.addRow(caption(QLabel("快捷组合")), self._preset_combo)
        add_animation_row("入场", self._entry_combo, "entry")
        add_direction_rows(True)
        form.addRow(caption(QLabel("入场时长")), self._entry_duration)
        add_animation_row("退场", self._exit_combo, "exit")
        add_direction_rows(False)
        self._wind_combo = self._animation_direction_combos["wind_exit_direction"]
        bind_property_text(self._wind_combo.setToolTip, "选择退场时笔画碎屑飘向的方向。")

        def sync_directions(*_):
            """只显示选中动画的方向，悬停其他效果时也读它自己的逐行或全局设置。"""
            visible_fields = {
                visual_direction_field(self._entry_combo.currentData(), True),
                visual_direction_field(self._exit_combo.currentData(), False),
            }
            directions = {}
            for name, picker in self._animation_direction_combos.items():
                form.setRowVisible(picker, name in visible_fields)
                value = picker.currentData()
                directions[name] = getattr(style, name) if value == "inherit" else value
            for combo in (self._entry_combo, self._exit_combo):
                combo.set_preview_directions(directions, style.vertical)

        for combo in (self._entry_combo, self._exit_combo, *self._animation_direction_combos.values()):
            combo.currentIndexChanged.connect(sync_directions)
        sync_directions()
        form.addRow(caption(QLabel("退场时长")), self._exit_duration)
        form.addRow(caption(QLabel("唱字特效")), self._karaoke_combo)
        add_animation_row("唱字装饰粒子", self._sing_combo, "sing_fx")
        form.addRow(caption(QLabel("唱字闪光")), self._stroke_flash_combo)
        animation_layout.addLayout(form)

        animation_layout.addSpacing(2)
        switch_title = caption(SubtitleLabel("本行开关", self))
        animation_layout.addWidget(switch_title)
        switch_form = QFormLayout()
        switch_form.setSpacing(10)
        switch_form.addRow(caption(QLabel("音量柱特效")), self._volume_host_combo)
        switch_form.addRow(caption(QLabel("指示灯特效")), self._lit_host_combo)
        switch_form.addRow(caption(QLabel("扫字线")), self._scanline_host_combo)
        switch_form.addRow(caption(QLabel("反向走字")), self._wipe_check)
        animation_layout.addLayout(switch_form)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = caption(FluentPushButton("取消", self))
        self.apply_button = caption(FluentPrimaryPushButton("应用", self))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)

        self._inherit_check.toggled.connect(self._sync_enabled)
        self._preset_combo.activated.connect(self._apply_preset)
        self._entry_combo.currentIndexChanged.connect(self._sync_preset)
        self._exit_combo.currentIndexChanged.connect(self._sync_preset)
        self._sync_preset()
        self._sync_enabled(self._inherit_check.isChecked())
        # 正常屏幕按内容给出初始高度，较矮屏幕中的附加样式通过滚动访问。
        chrome_height = self.sizeHint().height() - self._pages.sizeHint().height()
        target_height = animation_page.sizeHint().height() + chrome_height
        self.resize(self.sizeHint().width(), min(target_height, self.screen().availableGeometry().height() - 64))

    @staticmethod
    def _set_combo_value(combo: FluentComboBox, value: str) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    @staticmethod
    def _select_by_data(combo: FluentComboBox, value: object) -> None:
        for index in range(combo.count()):
            if combo.itemData(index) is value:
                combo.setCurrentIndex(index)
                return
        combo.setCurrentIndex(0)

    def volume_host_value(self) -> object:
        """音量柱特效挂载行的目标值（None/True/False）。"""
        return self._volume_host_combo.currentData()

    def lit_host_value(self) -> object:
        """指示灯特效挂载行的目标值（None/True/False）。"""
        return self._lit_host_combo.currentData()

    def scanline_value(self) -> object:
        """本行扫字线覆盖值（None/True/False）。"""
        return self._scanline_host_combo.currentData()

    def wipe_reverse_value(self) -> object:
        """反向走字目标值（True/False）。"""
        return bool(self._wipe_check.isChecked())

    def _sync_enabled(self, inherit: bool) -> None:
        for widget in (
            self._entry_combo,
            self._preset_combo,
            self._entry_duration,
            self._exit_combo,
            *self._animation_direction_combos.values(),
            self._exit_duration,
            self._karaoke_combo,
            self._sing_combo,
            self._stroke_flash_combo,
            self._scanline_host_combo,
        ):
            widget.setEnabled(not inherit)

    def retranslate_ui(self):
        super().retranslate_ui()
        if hasattr(self, "_post_filter"):
            self._post_filter._sync_fields()
        if hasattr(self, "_navigation"):
            self._navigation.refresh_caption_widths()

    def _apply_preset(self, _index: int) -> None:
        preset = str(self._preset_combo.currentData() or "custom")
        if preset in _LINE_ANIMATION_PRESETS:
            _label, entry, exit_ = _LINE_ANIMATION_PRESETS[preset]
            self._set_combo_value(self._entry_combo, entry)
            self._set_combo_value(self._exit_combo, exit_)

    def _sync_preset(self) -> None:
        """回显实际入退场组合；单独换了某个方向或图案后，显示匹配项或自定义。"""
        pair = (self._entry_combo.currentData(), self._exit_combo.currentData())
        key = next((key for key, (_, entry, exit_) in _LINE_ANIMATION_PRESETS.items()
                    if (entry, exit_) == pair), "custom")
        self._set_combo_value(self._preset_combo, key)

    def animation_override(self) -> Optional[LineAnimationOverride]:
        if self._inherit_check.isChecked():
            return None
        return LineAnimationOverride(
            entry_anim=str(self._entry_combo.currentData() or "none"),
            entry_duration_ms=self._entry_duration.value(),
            exit_anim=str(self._exit_combo.currentData() or "none"),
            exit_duration_ms=self._exit_duration.value(),
            karaoke_anim=str(self._karaoke_combo.currentData() or "inherit"),
            sing_fx=str(self._sing_combo.currentData() or "inherit"),
            karaoke_stroke_flash=self._stroke_flash_combo.currentData(),
            scanline_enabled=self.scanline_value(),
            **{name: picker.currentData() for name, picker in self._animation_direction_combos.items()
               if picker.currentData() != "inherit"},
        )


class _StableComboBoxMenu(ComboBoxMenu):
    """避开 qfluentwidgets 1.11.2 的菜单关闭动画销毁竞争。"""

    def exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        # ComboBoxMenu 带 WA_DeleteOnClose。若用户在 250 ms 弹出动画结束前
        # 选中项目，菜单 view 会先销毁，但动画的 valueChanged 仍会调用
        # MenuAnimationManager._updateMenuViewport()，导致包装 C++ 对象已删除异常。
        # NONE manager 不启动 QPropertyAnimation，因此关闭菜单时没有悬空回调。
        return super().exec(pos, ani, MenuAnimationType.NONE)


class _StableFluentComboBox(FluentComboBox):
    def _createComboMenu(self):
        return _StableComboBoxMenu(self)


class _SourceComboBox(_StableFluentComboBox):
    """Source names consume the allocated width, never determine panel width."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)

    def sizeHint(self):  # noqa: N802
        return QSize(120, super().sizeHint().height())

    def minimumSizeHint(self):  # noqa: N802
        return QSize(0, self.sizeHint().height())

    def setText(self, text):  # noqa: N802
        # Fluent's implementation calls adjustSize(), expanding to the full name.
        QPushButton.setText(self, text)
        self.setToolTip(text or t("切换列表显示的字幕源（预览与导出始终同时渲染全部源）"))

    def paintEvent(self, event):  # noqa: N802
        option = QStyleOptionButton()
        self.initStyleOption(option)
        contents = self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, self,
        )
        text = self.fontMetrics().elidedText(
            option.text, Qt.TextElideMode.ElideRight, max(0, contents.width()),
        )
        option.text = ""
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        p = palette()
        painter.setFont(self.font())
        painter.setPen(QColor(p.text_primary if self.isEnabled() else p.text_disabled))
        painter.drawText(contents, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.isHover:
            painter.setOpacity(0.8)
        elif self.isPressed:
            painter.setOpacity(0.7)
        FIF.ARROW_DOWN.render(
            painter,
            QRectF(self.width() - 22, self.height() / 2 - 5 + self.arrowAni.y, 10, 10),
            fill=p.text_secondary,
        )


class _StableRoundMenu(RoundMenu):
    """Fluent context menu without the close-animation teardown race."""

    def exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        return super().exec(pos, ani, MenuAnimationType.NONE)


# 色点只由颜色决定。整表刷新会逐行重建它们（68 行 = 68 个新 QPixmap），
# 而全新的图标 Qt 一个都缓存不上，之后那次视口重绘就变得很贵：实测表格平时
# 重绘 9ms，紧接一次编辑之后要 44ms 起，是编辑卡顿的直接来源。按颜色缓存后，
# 一次改色只需要重建真正变了色的那一两个。
_SWATCH_ICON_CACHE: "OrderedDict[tuple, QIcon]" = OrderedDict()
_SWATCH_ICON_CACHE_MAX = 256
_SWATCH_REFRESH_DEBOUNCE_MS = 250


def _cached_icon(key: tuple, build) -> QIcon:
    icon = _SWATCH_ICON_CACHE.get(key)
    if icon is None:
        icon = build()
        _SWATCH_ICON_CACHE[key] = icon
        while len(_SWATCH_ICON_CACHE) > _SWATCH_ICON_CACHE_MAX:
            _SWATCH_ICON_CACHE.popitem(last=False)
    else:
        _SWATCH_ICON_CACHE.move_to_end(key)
    return icon


def _swatch_icon(color: KaraokeColorState | QColor | None) -> QIcon:
    """圆形配色色点；``None``（未定义方案）画空心灰圈。"""
    return _cached_icon(("single", swatch_key(color)), lambda: _swatch_icon_uncached(color))


def _mixed_swatch_icon(colors: list[KaraokeColorState | None]) -> QIcon:
    """行内前两个角色各占半圆，两侧分别保留自己的文字色和描边色。"""
    halves = (colors + [None, None])[:2]
    key = ("mixed", *(swatch_key(color) for color in halves))
    return _cached_icon(key, lambda: _mixed_swatch_icon_uncached(halves))


def _mixed_swatch_icon_uncached(halves: list[KaraokeColorState | None]) -> QIcon:
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for index, color in enumerate(halves):
        painter.save()
        painter.setClipRect(index * 12, 0, 12, 24)
        # 直接裁切同一个角色图标，保证混合行的渐变方向与单角色预览一致。
        _swatch_icon(color).paint(painter, 0, 0, 24, 24)
        painter.restore()
    painter.end()
    return swatch_icon_from_pixmap(pixmap)


def _guide_symbol_icon(symbol: GuideSymbol) -> QIcon:
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = scaled_guide_symbol_path(
        symbol, pixel_size=18, left=3, baseline_y=21
    )
    painter.fillPath(path, QColor(palette().title_text))
    painter.end()
    return QIcon(pixmap)


def _line_role_labels(line) -> list[str]:
    """行内非空白字符的角色标签序列（无角色为空串）。"""
    labels = []
    if line.guide_symbol is not None:
        labels.extend(
            str(label or "") for label in guide_symbol_role_labels(line.guide_symbol)
        )
    labels.extend(
        str(ch.role_label or "") for ch in line_visible_chars(line) if ch.text.strip()
    )
    return labels


def _line_content_text(line: TimingLine) -> str:
    """Preview source text while making persisted inline replacements visible.

    SVG 导唱符与 ``@Emoji`` 位图头像（含分色透明占位）都占着字符槽：这里一律
    显示 ``◆`` 占位标记，位图没有 ``path_commands``，不能放原始触发标签文本
    出来（否则歌词列表会看到【演唱者名】原样漏出）。
    """
    start = guide_symbol_replacement_count(line)
    return "".join(
        "◆"
        if (
            (symbol := line.inline_guide_symbols.get(index)) is not None
            and guide_symbol_has_visual(symbol)
        )
        else char.text
        for index, char in enumerate(line.chars[start:], start=start)
    )


def _line_guide_tooltip(line: TimingLine) -> str:
    parts: list[str] = []
    if line.guide_symbol is not None:
        if line.guide_symbol.replacement_prefix:
            marker = "".join(line.guide_symbol.replacement_prefix)
            parts.append(
                t("行首标记替换：{marker} → {name} · {count} 个 · 保留原打轴时间", marker=marker, name=line.guide_symbol.name, count=line.guide_symbol.count)
            )
        else:
            parts.append(
                t("行前导唱符：{name} · {count} 个 · 间隔 {duration_ms} ms", name=line.guide_symbol.name, count=line.guide_symbol.count, duration_ms=line.guide_symbol.duration_ms)
            )
    inline_count = sum(
        1
        for index, symbol in line.inline_guide_symbols.items()
        if 0 <= index < len(line.chars) and guide_symbol_has_visual(symbol)
    )
    if inline_count:
        parts.append(t("行内导唱符：{inline_count} 个 · 保留原字符打轴时间", inline_count=inline_count))
    return "\n".join(parts)


def _line_guide_icon_symbol(line: TimingLine) -> Optional[GuideSymbol]:
    """Return the representative outline shown beside the lyrics preview text."""
    if line.guide_symbol is not None and line.guide_symbol.path_commands:
        return line.guide_symbol
    start = guide_symbol_replacement_count(line)
    for index in range(start, len(line.chars)):
        symbol = line.inline_guide_symbols.get(index)
        if symbol is not None and symbol.path_commands:
            return symbol
    return None


def _line_role_mixed(line) -> bool:
    """行内是否存在 ≥2 种不同角色（含「无角色」与具名角色混合）。"""
    return len(set(_line_role_labels(line))) > 1


class _GroupBackgroundDelegate(QStyledItemDelegate):
    """在 QSS item 背景之上自绘"双行组"底色的基类。

    qfluentwidgets 的 TableWidget QSS 会压制 item 的 ``BackgroundRole``，
    所以组底色不能走 ``setBackground``，改在这里 fillRect。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._group_bg_provider = None

    def set_group_bg_provider(self, provider) -> None:
        """``provider(row) -> Optional[QColor]``，返回该行的组底色。"""
        self._group_bg_provider = provider

    def paint(self, painter, option, index):  # type: ignore[override]
        # 选中态自己画：qfluentwidgets 表格 QSS 的 ::item:selected 会把文字刷成
        # 白色，压在浅底上完全看不清。剥掉 State_Selected（QSS 选中规则不再命中，
        # 文字保持正常颜色），底色换成主题选中色。
        opt = QStyleOptionViewItem(option)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        if selected:
            opt.state &= ~QStyle.StateFlag.State_Selected
        if self._group_bg_provider is not None:
            color = self._group_bg_provider(index.row())
            if color is not None:
                painter.fillRect(opt.rect, color)
        if selected:
            p = palette()
            painter.fillRect(opt.rect, QColor(p.preview_selection_bg))
            if index.column() == COL_LANE:
                marker = opt.rect.adjusted(0, 4, 0, -4)
                marker.setWidth(3)
                painter.fillRect(marker, QColor(p.accent_primary))
        # 角色 / 特效列把「色点图标 + 文本」整组水平居中。setTextAlignment
        # 只居中文字、图标仍钉在左缘，所以改为把绘制矩形收窄到内容理想宽
        # 后居中放置，再按默认左对齐绘制；空间不足时保持原样走省略号。
        if index.column() in (COL_ROLE, COL_EFFECT):
            hint = self.sizeHint(option, index).width()
            if 0 < hint < opt.rect.width():
                dx = (opt.rect.width() - hint) // 2
                opt.rect = opt.rect.adjusted(dx, 0, -dx, 0)
        super().paint(painter, opt, index)


class _ReadOnlyDelegate(_GroupBackgroundDelegate):
    """禁止编辑的委托。轨和特效列按当前配色绘制，不遍历整张表改色。"""

    def initStyleOption(self, option, index) -> None:  # noqa: N802
        super().initStyleOption(option, index)
        if index.column() not in (COL_LANE, COL_EFFECT):
            return
        p = palette()
        if index.column() == COL_EFFECT and not option.icon.isNull():
            # The item keeps an icon for width measurement. Only the effect
            # indicator follows the UI accent, never a role's actual fill.
            color = QColor(p.accent_primary)
            option.icon = _swatch_icon(color)
        else:
            color = QColor(p.text_hint)
        option.palette.setColor(QPalette.ColorRole.Text, color)

    def createEditor(self, parent, option, index):  # type: ignore[override]
        return None


_LAYOUT_PRESENTATION_FIELDS: tuple[str, ...] = (
    # lane / 分页
    "dual_line_layout",
    "line_alignments",
    "line_offsets_x",
    "section_gap_ms",
    # 内容列对齐
    "line_horizontal_layout",
    "row1_align",
    "row2_align",
    "smart_horizontal",
    # 布局列名称 + 逐行布局套用（_effective_layout_style）
    "layouts",
)
"""会改变行内容或列宽的字段——只有它们需要重新量列宽。"""

_SWATCH_PRESENTATION_FIELDS: tuple[str, ...] = (
    "base_color",
    "stroke_color",
    "fill_color",
    "karaoke_colors",
    "custom_style_schemes",
)
"""只改角色色点颜色的字段。"""

_ANIMATION_PRESENTATION_FIELDS: tuple[str, ...] = (
    "entry_anim",
    "exit_anim",
    "section_edge_anim_enabled",
    "section_edge_both_animations",
    "section_head_anim",
    "section_tail_anim",
)
"""会改「特效」列摘要文字的字段——段首/段尾页替换后的生效值要在列表里跟着变。"""


def _layout_presentation_signature(style: Style) -> tuple:
    """影响行内容 / 列宽的取值签名。

    角色名的集合也算在内：新增或改名会改变角色列里的文字，进而改变列宽；但同一
    个方案里换个颜色不会。
    """
    return tuple(getattr(style, name) for name in _LAYOUT_PRESENTATION_FIELDS) + (
        tuple(sorted(style.custom_style_schemes)),
    )


def _swatch_presentation_signature(style: Style) -> tuple:
    """只影响角色色点颜色的取值签名。"""
    return tuple(getattr(style, name) for name in _SWATCH_PRESENTATION_FIELDS)


def _animation_presentation_signature(style: Style) -> tuple:
    """只影响「特效」列摘要文字的取值签名。"""
    return tuple(getattr(style, name) for name in _ANIMATION_PRESENTATION_FIELDS)


def _effective_layout_style(style: Style, line: TimingLine) -> Style:
    """行引用的布局套用到 style 上（与渲染端 ``_layout_style_for_line`` 同语义）。"""
    index = int(getattr(line, "layout_index", 0) or 0)
    if index <= 0 or index > len(style.layouts):
        return style
    layout = style.layouts[index - 1]
    return _dataclass_replace(
        style, **{name: getattr(layout, name) for name in LYRICS_LAYOUT_FIELDS}
    )


_IMAGE_VISIBLE_CACHE: dict[int, bool] = {}
"""QImage.cacheKey() → 是否含可见像素。paintEvent 每 chip 都要判一次，
不能每次全图扫描；缓存键随图重新加载自动失效。"""


def _image_has_visible_pixels(image: QImage) -> bool:
    """是否存在任何非完全透明像素（全透明分色占位图视为"无内容"）。"""
    key = image.cacheKey()
    cached = _IMAGE_VISIBLE_CACHE.get(key)
    if cached is not None:
        return cached
    visible = False
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).alpha() > 0:
                visible = True
                break
        if visible:
            break
    if len(_IMAGE_VISIBLE_CACHE) > 256:
        _IMAGE_VISIBLE_CACHE.clear()
    _IMAGE_VISIBLE_CACHE[key] = visible
    return visible


_CHIP_THUMB_W, _CHIP_THUMB_H = 34, 36
_CHIP_THUMB_CACHE: dict[int, QImage | None] = {}
"""cacheKey → chip 尺寸缩略图（None = 缺图/全透明）。重绘只做 drawImage。"""


def _bitmap_chip_thumbnail(path: str | None) -> QImage | None:
    """取位图导唱符在字符块中央显示的缩略图；无可见内容返回 None。"""
    image = bitmap_guide_image(path)
    if image is None or image.isNull() or not _image_has_visible_pixels(image):
        return None
    key = image.cacheKey()
    cached = _CHIP_THUMB_CACHE.get(key)
    if cached is not None:
        return cached
    thumbnail = image.scaled(
        _CHIP_THUMB_W,
        _CHIP_THUMB_H,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    if len(_CHIP_THUMB_CACHE) > 128:
        _CHIP_THUMB_CACHE.clear()
    _CHIP_THUMB_CACHE[key] = thumbnail
    return thumbnail


class _CharChipsView(QWidget):
    """逐字符角色对话框的字符块视图：流式排布 + 拖选 / Ctrl 点选 / Shift 范围。

    每字一块，底色 = 该字符角色方案的代表色（浅），底缘一条实色角色条；
    无角色为中性块。选中块以主题色描边。纯自绘，块序即字符序。
    """

    selectionChanged = Signal()
    assignmentChanged = Signal()

    _CHIP_W = 46
    _CHIP_H = 56
    _GAP = 6

    def __init__(
        self,
        texts: list[str],
        labels: list[Optional[str]],
        style: Style,
        default_swatch_role: str = "",
        parent: Optional[QWidget] = None,
        *,
        default_role_text: str = _DEFAULT_ROLE_TEXT,
        vector_symbols: Optional[list[Optional[GuideSymbol]]] = None,
    ) -> None:
        super().__init__(parent)
        self._texts = list(texts)
        self._labels: list[Optional[str]] = [label or None for label in labels]
        self._style = style
        self._default_swatch_role = default_swatch_role
        self._default_role_text = default_role_text
        self._vector_symbols = list(vector_symbols or [None] * len(self._texts))
        self._vector_symbols.extend(
            [None] * max(len(self._texts) - len(self._vector_symbols), 0)
        )
        self._selected: set[int] = set()
        self._anchor: Optional[int] = None
        self._dragging = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ------------------------------------------------------------- 数据接口

    def labels(self) -> list[Optional[str]]:
        return list(self._labels)

    def vector_symbols(self) -> list[Optional[GuideSymbol]]:
        return list(self._vector_symbols[: len(self._texts)])

    def selected_indices(self) -> set[int]:
        return set(self._selected)

    def selected_role_labels(self) -> set[Optional[str]]:
        return {
            self._labels[index]
            for index in self._selected
            if 0 <= index < len(self._labels)
        }

    def selected_has_vector_symbol(self, *, minimum_index: int = 0) -> bool:
        return any(
            minimum_index <= index < len(self._vector_symbols)
            and self._vector_symbols[index] is not None
            for index in self._selected
        )

    def role_tooltip_text(self, index: int) -> str:
        if not 0 <= index < len(self._labels):
            return ""
        prefix = t("导唱符 · ") if self._vector_symbols[index] is not None else ""
        return t("{prefix}角色方案：{value}", prefix=prefix, value=self._labels[index] or t(self._default_role_text))

    def apply_role(self, label: Optional[str]) -> None:
        for index in self._selected:
            if 0 <= index < len(self._labels):
                self._labels[index] = label or None
        self.assignmentChanged.emit()
        self.update()

    def replace_selected_vector_symbol(
        self, symbol: GuideSymbol, *, minimum_index: int = 0
    ) -> None:
        for index in self._selected:
            if minimum_index <= index < len(self._vector_symbols):
                self._vector_symbols[index] = symbol
        self.assignmentChanged.emit()
        self.update()

    def clear_selected_vector_symbols(self, *, minimum_index: int = 0) -> None:
        changed = False
        for index in self._selected:
            if (
                minimum_index <= index < len(self._vector_symbols)
                and self._vector_symbols[index] is not None
            ):
                self._vector_symbols[index] = None
                changed = True
        if changed:
            self.assignmentChanged.emit()
            self.update()

    def select_all(self) -> None:
        self._selected = set(range(len(self._texts)))
        self.selectionChanged.emit()
        self.update()

    # ------------------------------------------------------------- 布局几何

    def _columns(self) -> int:
        return max(1, (self.width() + self._GAP) // (self._CHIP_W + self._GAP))

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt API
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt API
        columns = max(1, (width + self._GAP) // (self._CHIP_W + self._GAP))
        rows = max(1, -(-len(self._texts) // columns))
        return rows * (self._CHIP_H + self._GAP) - self._GAP

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(self._CHIP_W * 6 + self._GAP * 5, self._CHIP_H)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        width = self._CHIP_W * 12 + self._GAP * 11
        return QSize(width, self.heightForWidth(width))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        # 在 QScrollArea 里 heightForWidth 不会自动传导，按当前宽度钉住最小高。
        self.setMinimumHeight(self.heightForWidth(self.width()))
        self.updateGeometry()

    def _chip_rect(self, index: int) -> QRectF:
        columns = self._columns()
        row, col = divmod(index, columns)
        return QRectF(
            col * (self._CHIP_W + self._GAP),
            row * (self._CHIP_H + self._GAP),
            self._CHIP_W,
            self._CHIP_H,
        )

    def _index_at(self, pos) -> Optional[int]:
        columns = self._columns()
        col = int(pos.x()) // (self._CHIP_W + self._GAP)
        row = int(pos.y()) // (self._CHIP_H + self._GAP)
        if col >= columns:
            col = columns - 1
        index = row * columns + col
        if 0 <= index < len(self._texts) and self._chip_rect(index).adjusted(
            -self._GAP / 2, -self._GAP / 2, self._GAP / 2, self._GAP / 2
        ).contains(pos):
            return index
        return None

    # ------------------------------------------------------------- 交互

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        index = self._index_at(event.position())
        modifiers = event.modifiers()
        if index is None:
            if not modifiers & Qt.KeyboardModifier.ControlModifier:
                self._selected.clear()
                self.selectionChanged.emit()
                self.update()
            return
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            if index in self._selected:
                self._selected.discard(index)
            else:
                self._selected.add(index)
            self._anchor = index
        elif modifiers & Qt.KeyboardModifier.ShiftModifier and self._anchor is not None:
            low, high = sorted((self._anchor, index))
            self._selected = set(range(low, high + 1))
        else:
            self._anchor = index
            self._selected = {index}
            self._dragging = True
        self.selectionChanged.emit()
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        if not self._dragging or self._anchor is None:
            return
        index = self._index_at(event.position())
        if index is None:
            return
        low, high = sorted((self._anchor, index))
        new_selection = set(range(low, high + 1))
        if new_selection != self._selected:
            self._selected = new_selection
            self.selectionChanged.emit()
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._dragging = False
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
            return
        super().keyPressEvent(event)

    def event(self, event) -> bool:  # noqa: A003 - Qt API
        if event.type() == QEvent.Type.ToolTip:
            index = self._index_at(QPointF(event.pos()))
            text = self.role_tooltip_text(index) if index is not None else ""
            if text:
                show_fluent_tooltip(text, parent=self, global_pos=event.globalPos())
            else:
                hide_fluent_tooltip(parent=self)
            return True
        return super().event(event)

    # ------------------------------------------------------------- 绘制

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        text_color = QColor(palette().title_text)
        neutral_border = QColor(148, 163, 184, 150)
        accent = QColor(palette().accent_primary)
        font = QFont(self.font())
        font.setPixelSize(24)
        font.setBold(True)
        painter.setFont(windows_ui_font(font))
        for index, text in enumerate(self._texts):
            rect = self._chip_rect(index)
            label = self._labels[index] or ""
            swatch_role = label or self._default_swatch_role
            swatch = _scheme_swatch_color(self._style, swatch_role) if swatch_role else None
            # 底色：有角色 → 代表色浅化；无角色 → 透明中性块
            if swatch is not None:
                bg = QColor(swatch)
                bg.setAlpha(46)
                painter.setBrush(bg)
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
            if index in self._selected:
                painter.setPen(QPen(accent, 2))
            else:
                painter.setPen(QPen(neutral_border, 1))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)
            # 底缘角色条（实色），无角色不画
            if swatch is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(swatch)
                painter.drawRoundedRect(
                    QRectF(rect.left() + 5, rect.bottom() - 8, rect.width() - 10, 4), 2, 2
                )
            painter.setPen(text_color)
            symbol = self._vector_symbols[index]
            if symbol is not None and guide_symbol_is_bitmap(symbol):
                # @Emoji 位图头像没有轮廓路径，旧实现画空路径 → 整块空白。
                # 画真实头像缩略图；图片缺失或全透明（分色占位）时退 ◆ 占位。
                thumbnail = _bitmap_chip_thumbnail(
                    symbol.bitmap_before_path or symbol.bitmap_after_path
                )
                if thumbnail is not None:
                    target = rect.adjusted(6, 8, -6, -12)
                    painter.drawImage(
                        QPointF(
                            target.center().x() - thumbnail.width() / 2,
                            target.center().y() - thumbnail.height() / 2,
                        ),
                        thumbnail,
                    )
                else:
                    painter.drawText(
                        rect.adjusted(0, 2, 0, -8),
                        Qt.AlignmentFlag.AlignCenter,
                        "◆",
                    )
            elif symbol is not None:
                glyph_path = scaled_guide_symbol_path(
                    symbol,
                    pixel_size=30,
                    left=rect.center().x() - 15,
                    baseline_y=rect.center().y() + 13,
                )
                painter.fillPath(glyph_path, text_color)
            else:
                painter.drawText(
                    rect.adjusted(0, 2, 0, -8),
                    Qt.AlignmentFlag.AlignCenter,
                    text if text.strip() else "␣",
                )
        painter.end()


class _CharRoleDialog(EditorDialogLanguage, ModelessDialog):
    """行内逐字符角色编辑器：拖选字符块 → 点角色按钮应用 → 确定写回。"""

    def __init__(
        self,
        row: int,
        texts: list[str],
        labels: list[Optional[str]],
        role_options: list[str],
        style: Style,
        parent: Optional[QWidget] = None,
        *,
        default_role_text: str = _DEFAULT_ROLE_TEXT,
        default_swatch_role: str = "",
        vector_symbols: Optional[list[Optional[GuideSymbol]]] = None,
        protected_prefix_count: int = 0,
        allow_svg_replacement: bool = True,
    ) -> None:
        super().__init__(parent)
        bind(self.setWindowTitle, "逐字符角色 · 第 {row} 行", row=row + 1)
        self._style = style
        self._role_buttons: list[FluentToggleButton] = []
        self._default_role_text = default_role_text
        self._protected_prefix_count = max(int(protected_prefix_count), 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(10)

        hint = caption(QLabel("拖动选择字符（Ctrl 点选 / Shift 连选 / Ctrl+A 全选），再点下方角色应用。", self))
        hint.setWordWrap(True)
        themed(hint, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        layout.addWidget(hint)

        self._chips = _CharChipsView(
            texts,
            labels,
            style,
            default_swatch_role,
            self,
            default_role_text=default_role_text,
            vector_symbols=vector_symbols,
        )
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self._chips)
        scroll.setMinimumHeight(self._chips._CHIP_H + 24)
        scroll.setMaximumHeight((self._chips._CHIP_H + self._chips._GAP) * 4)
        layout.addWidget(scroll, 1)

        self._roles_label = caption(QLabel("分配为：", self))
        themed(
            self._roles_label,
            lambda: f"color: {palette().text_secondary}; font-size: 9pt;",
        )
        layout.addWidget(self._roles_label)

        roles_host = QWidget(self)
        self._roles_flow = FlowLayout(roles_host, needAni=False)
        self._roles_flow.setContentsMargins(0, 0, 0, 0)
        self._default_swatch_role = default_swatch_role
        self._add_role_button("", default_role_text)
        for name in role_options:
            self._add_role_button(name, name)
        new_button = caption(FluentPushButton("＋新建角色", roles_host))
        new_button.clicked.connect(self._create_role)
        self._roles_flow.addWidget(new_button)
        layout.addWidget(roles_host)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._replace_symbol_button = caption(FluentPushButton("替换为图片导唱符…", self))
        self._replace_symbol_button.setAutoDefault(False)
        self._replace_symbol_button.clicked.connect(self._replace_selected_with_symbol)
        self._replace_symbol_button.setVisible(bool(allow_svg_replacement))
        buttons.addWidget(self._replace_symbol_button)
        self._restore_symbol_button = caption(FluentPushButton("还原导唱符为原字符", self))
        self._restore_symbol_button.setAutoDefault(False)
        self._restore_symbol_button.clicked.connect(self._restore_selected_symbol)
        self._restore_symbol_button.setVisible(bool(allow_svg_replacement))
        buttons.addWidget(self._restore_symbol_button)
        cancel = caption(FluentPushButton("取消", self))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        ok = caption(FluentPrimaryPushButton("确定", self))
        ok.clicked.connect(self.accept)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

        self._chips.selectionChanged.connect(self._sync_role_buttons_enabled)
        self._chips.assignmentChanged.connect(self._sync_role_buttons_enabled)
        self._sync_role_buttons_enabled()
        self.resize(720, 380)

    def retranslate_ui(self):
        super().retranslate_ui()
        if hasattr(self, "_restore_symbol_button"):
            self._sync_role_buttons_enabled()

    def _add_role_button(self, label: str, text: str) -> None:
        button = FluentToggleButton(text, self)
        if not label:
            bind(button.setText, text)
        button.setProperty("roleLabel", label)
        swatch_role = label or self._default_swatch_role
        button.setIcon(_swatch_icon(role_swatch_state(self._style, swatch_role)))
        button.clicked.connect(
            lambda _checked=False, l=label: self._chips.apply_role(l or None)
        )
        self._roles_flow.insertWidget(len(self._role_buttons), button)
        self._role_buttons.append(button)

    def _sync_role_buttons_enabled(self) -> None:
        enabled = bool(self._chips.selected_indices())
        assigned = self._chips.selected_role_labels()
        current = next(iter(assigned)) if len(assigned) == 1 else None
        if not enabled:
            bind(self._roles_label.setText, "分配为：")
        elif len(assigned) == 1:
            bind(self._roles_label.setText, "当前分配：{value}", value=current or t(self._default_role_text))
        else:
            bind(self._roles_label.setText, "当前分配：混合（{assigned} 种方案）", assigned=len(assigned))
        for button in self._role_buttons:
            button.setEnabled(enabled)
            button.setChecked(
                enabled
                and len(assigned) == 1
                and str(button.property("roleLabel") or "") == str(current or "")
            )
        self._replace_symbol_button.setEnabled(
            any(
                index >= self._protected_prefix_count
                for index in self._chips.selected_indices()
            )
        )
        self._restore_symbol_button.setEnabled(
            self._chips.selected_has_vector_symbol(
                minimum_index=self._protected_prefix_count
            )
        )

    def _replace_selected_with_symbol(self) -> None:
        # 直接打开图片导唱符设置：走字前/后图片由用户自选槽位（不固定进
        # 走字前），走字前选 SVG 时保持原有矢量替换。
        dialog = GuideBitmapSettingsDialog(parent=self)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            symbol = guide_symbol_from_bitmap_dialog(dialog, count=1)
        finally:
            _release_dialog(dialog)
        if symbol is None:
            return
        self._chips.replace_selected_vector_symbol(
            symbol, minimum_index=self._protected_prefix_count
        )

    def _restore_selected_symbol(self) -> None:
        self._chips.clear_selected_vector_symbols(
            minimum_index=self._protected_prefix_count
        )

    def _create_role(self) -> None:
        name, ok = fluent_get_text(self, t("新建角色"), t("角色名称"))
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        existing = {button.text() for button in self._role_buttons}
        if name not in existing:
            self._add_role_button(name, name)
            self._sync_role_buttons_enabled()
        if self._chips.selected_indices():
            self._chips.apply_role(name)

    def char_labels(self) -> list[Optional[str]]:
        return self._chips.labels()

    def char_vector_symbols(self) -> list[Optional[GuideSymbol]]:
        return self._chips.vector_symbols()


class LyricsPanel(DropPanel):
    """左侧歌词面板（含空态拖拽 + 已加载表格两态）。"""

    roleChanged = Signal(int, str)
    roleChangeRequested = Signal(list, str)
    """批量整行角色覆盖：所选 track.lines 行号列表 + 角色名（空串为全局默认）。"""
    # Keep these Python payloads out of QVariantList conversion. A native crash
    # dump from confirming the character-role dialog stopped in QVariant's copy
    # constructor while PyQt converted this signal's labels back to Python.
    charRolesChanged = Signal(int, object)
    """逐字符角色编辑：track.lines 行号 + 与该行字符数等长的标签列表（str | None）。"""
    guideCharRolesChanged = Signal(int, object, object)
    """含导唱符行的逐字符结果：行号、各导唱符角色列表、可见歌词角色列表。"""
    inlineCharEditChanged = Signal(int, object, object, object)
    """逐字符 SVG/角色结果：行号、行前导唱角色、可见字符角色、可见字符 SVG。"""
    guideSymbolImportRequested = Signal(list)
    guideSymbolRemoveRequested = Signal(list)
    guidePrefixReplaceRequested = Signal()
    #: 右键「自动识别和声…」——整源操作，不带行号。
    autoChorusRequested = Signal()
    titleEditRequested = Signal()
    """标题模式打开逐字符编辑器前，请宿主把动态模板固定为当前实际文字。"""
    animationOverrideRequested = Signal(list, object)
    """逐行动画编辑请求：track.lines 行号列表 + ``LineAnimationOverride | None``。"""
    postFilterOverrideRequested = Signal(list, object)
    """单独更新选中行的画面后期；空值恢复继承。"""
    wipeReverseRequested = Signal(list, bool)
    """右键菜单批量设置/取消反向走字：(track.lines 行号列表, 目标值)。"""
    volumeHostRequested = Signal(list, object)
    """右键菜单批量设置音量柱特效挂载行：(行号列表, None/True/False)。

    None = 跟随默认段首模式；True = 本行强制挂柱组（非段首也挂）；
    False = 本行强制不挂（段首也不挂）。"""
    litHostRequested = Signal(list, object)
    """右键菜单批量设置指示灯特效挂载行：语义同 ``volumeHostRequested``。"""
    rowClicked = Signal(int)  # 用户点击歌词行时发出行号
    layoutChangeRequested = Signal(list, int)
    """右键菜单选择布局：(选中的 track.lines 行号列表, 布局 index)。宿主按页联动应用。"""
    sourceSelected = Signal(int)
    """字幕源下拉切换：0 = 主字幕，k >= 1 = 第 k 个副字幕源。"""
    sourceAddRequested = Signal()
    """「＋」按钮：请求添加副字幕源（N3 多歌词文件，如コーラス轨）。"""
    sourceRemoveRequested = Signal(int)
    """「－」按钮：请求移除当前选中的副字幕源（主字幕不可移除）。"""
    sourceReplaceRequested = Signal(int)
    """「文件」按钮：请求换掉当前选中源的歌词文件（0 = 主字幕）。"""
    sourceRefreshRequested = Signal()
    sourceSettingsRequested = Signal(object)
    pageBoundaryRequested = Signal(str, int)
    """insert_page/delete_page/insert_section/delete_section, track line index."""
    pageMoveRequested = Signal(int, int, int)
    """section index, page index, direction; lyric order is never changed."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            extensions={".sug", ".lrc", ".kra", ".yurika", ".n3proj"},
            empty_title="拖入字幕文件",
            empty_hint="拖入 SUG、LRC 等字幕文件\nYurika 工程（.yurika）或 N3 项目（.n3proj）",
            empty_icon=FIF.DOCUMENT,
            parent=parent,
        )
        # 色点只是配色的一个指示，不必跟住拖动配色时的每一个中间值。整表换色
        # 历史上要重写全部单元格并让 Qt 重绘整个视口（68 格时代屏幕实测 37ms，
        # 全在界面线程），现在 flush 走角色列窄刷新（只重画色点图标，其余列
        # 不碰），再配停手防抖：连续调色期间界面不被打断，视觉结果一致。
        self._swatch_refresh_timer = QTimer(self)
        self._swatch_refresh_timer.setSingleShot(True)
        self._swatch_refresh_timer.setInterval(_SWATCH_REFRESH_DEBOUNCE_MS)
        self._swatch_refresh_timer.timeout.connect(self._flush_swatch_refresh)
        # 窄刷新（布局列组 / 特效列）后的表格最小宽重算：尾沿合并，避免
        # 连续调参期间反复逐单元格量尺寸。
        self._min_width_refresh_timer = QTimer(self)
        self._min_width_refresh_timer.setSingleShot(True)
        self._min_width_refresh_timer.setInterval(400)
        self._min_width_refresh_timer.timeout.connect(self._update_minimum_width)
        self._swatch_refresh_pending = False
        self.setObjectName("LyricsPanel")

        self._style: Style = Style()
        self._role_swatch_states: dict[str, KaraokeColorState | None] = {}
        self._track: Optional[TimingTrack] = None
        self._title_mode = False
        self._role_options: list[str] = []
        # 每行元数据：(是否空行, 可渲染序号)；空行序号取 -1。
        # lane / 组号由序号 + 当前 Style 的行数动态推出（行数可随布局变化）。
        self._row_meta: list[tuple[bool, int]] = []
        self._presentation_rows: list[LyricsPresentationRow] = []
        self._resolved_page_plan: Optional[ResolvedPagePlan] = None
        # 段落最后一行标记（与渲染端 NKM3 式段落划分一致），随 style 阈值重算
        # 每个可渲染行的 lane / 页序号缓存（页首行布局定行数，与渲染端一致）
        self._render_lanes: list[int] = []
        self._render_groups: list[int] = []
        self._page_drag_row: Optional[int] = None
        self._page_drag_start = QPoint()
        self._page_drag_active = False
        self._header_drag: Optional[tuple[int, int]] = None
        """内容|布局边界把手的进行中拖动：(按下 x, 按下时布局列宽)。"""

        # ---- qfluentwidgets TableWidget ----
        self._table = FluentTableWidget(self)
        self._table.setObjectName("LyricsTable")
        self._table.setColumnCount(5)
        self._table.setHorizontalHeaderLabels([t(s) for s in _COLUMN_HEADERS])

        self._table.setFrameShape(FluentTableWidget.Shape.NoFrame)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_context_menu)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                    | QAbstractItemView.EditTrigger.EditKeyPressed)
        self._table.setShowGrid(False)
        self._table.setWordWrap(False)
        self._table.setTextElideMode(Qt.TextElideMode.ElideRight)
        # 列宽在下方被钳制到永不超出 viewport（内容列 Stretch 吸收余量、
        # 拖拽有上限），横向滚动没有存在意义；关掉以保证任何状态下
        # 都不会把内容列滚出可视区。
        self._table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._table.setIconSize(QSize(14, 14))
        self._page_drag_indicator = QFrame(self._table.viewport())
        self._page_drag_indicator.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        themed(
            self._page_drag_indicator,
            lambda: f"background: {palette().accent_primary}; border: none;",
        )
        self._page_drag_indicator.hide()

        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_ROW_HEIGHT)

        # 两级宽度策略：轨列按内容紧凑测量，角色 / 特效允许用户调整，内容列
        # Stretch 填满 viewport 剩余空间。这样拖宽角色 / 特效时由内容列吸收，
        # 不会把表格的绘制区域推到右侧属性面板下面。
        # Retain the Python wrapper for Qt's built-in header. Otherwise its
        # child theme listener can be collected while the C++ header lives on.
        self._lyrics_header = hh = self._table.horizontalHeader()
        themed(hh, lambda: f"""
            QHeaderView::section:horizontal {{
                background: {palette().workflow_bar_brush};
                color: {palette().text_secondary};
                border: 0;
                border-right: 1px solid {palette().card_border};
                border-bottom: 1px solid {palette().input_border};
                font-weight: 600;
                padding: 0 6px;
                height: 36px;
            }}
            QHeaderView::section:horizontal:last {{ border-right: 0; }}
        """)
        hh.setSectionResizeMode(COL_LANE, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_ROLE, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(COL_EFFECT, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(COL_CONTENT, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_LAYOUT, QHeaderView.ResizeMode.Interactive)
        # QHeaderView 只提供全局 minimumSectionSize。这里仅设置由当前 style
        # header margin 推导出的 DPI 感知技术下限；各列语义下限由下方字体与
        # 实际单元格 sizeHint 测量分别控制，不共享固定像素值。
        header_margin = self._table.style().pixelMetric(QStyle.PixelMetric.PM_HeaderMargin)
        hh.setMinimumSectionSize(max(1, header_margin * 2))
        self._setting_column_widths = False
        #: 防止 set_track 内部回调触发的嵌套重建覆盖半完成状态。
        self._filling = False
        self._user_sized_columns: set[int] = set()
        hh.sectionResized.connect(self._on_column_resized)
        # viewport 尺寸变化（拖 splitter / 缩放窗口 / 竖直滚动条出现）时重测列宽，
        # 是响应式的唯一可靠信号——resizeEvent 时机早于子布局落位。
        self._table.viewport().installEventFilter(self)
        # 内容列（Stretch）右缘的把手 Qt 会映射给内容列自己，而 Stretch 列不可
        # 拖，这条边界就成了死把手。接管它的把手区拖动，改为调整右邻的布局列。
        self._table.horizontalHeader().viewport().installEventFilter(self)

        # 表格内只展示角色，不再叠加半透明 ComboBox 编辑器。单击角色列时
        # 在单元格下方弹出 Fluent RoundMenu，避免底层文字 / 色点透出重影。
        self._role_delegate = _ReadOnlyDelegate(self)
        self._readonly_delegate = _ReadOnlyDelegate(self)
        for delegate in (self._role_delegate, self._readonly_delegate):
            delegate.set_group_bg_provider(self._group_bg_for_row)
        self._table.setItemDelegateForColumn(COL_LANE, self._readonly_delegate)
        self._table.setItemDelegateForColumn(COL_ROLE, self._role_delegate)
        self._table.setItemDelegateForColumn(COL_EFFECT, self._readonly_delegate)
        self._table.setItemDelegateForColumn(COL_CONTENT, self._readonly_delegate)
        self._table.setItemDelegateForColumn(COL_LAYOUT, self._readonly_delegate)

        # ---- 字幕源工具条（对标 N3 多歌词文件：メイン / コーラス1 / …）----
        self._syncing_sources = False
        self._removable_source_indices: set[int] = set()
        self._replaceable_source_indices: set[int] = set()
        self._source_bar = QWidget(self)
        source_layout = QHBoxLayout(self._source_bar)
        source_layout.setContentsMargins(8, 6, 8, 0)
        source_layout.setSpacing(6)
        self._source_names: tuple[str, ...] = ()
        self._source_combo = _SourceComboBox(self._source_bar)
        bind(self._source_combo.setToolTip, "切换列表显示的字幕源（预览与导出始终同时渲染全部源）")
        self._source_combo.currentIndexChanged.connect(self._on_source_combo_changed)
        self._add_source_btn = TransparentToolButton(FIF.ADD, self._source_bar)
        bind(self._add_source_btn.setToolTip, "添加副字幕源（SUG、LRC 等字幕文件，与主字幕同时显示）")
        self._add_source_btn.clicked.connect(self.sourceAddRequested)
        self._remove_source_btn = TransparentToolButton(FIF.REMOVE, self._source_bar)
        bind(self._remove_source_btn.setToolTip, "移除当前副字幕源")
        self._remove_source_btn.clicked.connect(self._on_remove_source_clicked)
        self._replace_source_btn = TransparentToolButton(FIF.FOLDER, self._source_bar)
        bind(self._replace_source_btn.setToolTip, "换掉当前选中字幕源的歌词文件（保留该源的其他设置槽位）。把文件直接拖到歌词列表上等效。")
        self._replace_source_btn.clicked.connect(self._on_replace_source_clicked)
        self._refresh_source_btn = TransparentToolButton(FIF.SYNC, self._source_bar)
        bind(self._refresh_source_btn.setToolTip, "使用已保存的加载设置重新读取当前字幕源，并重新生成段落、页面和按行数布局。歌词角色、逐行特效、导唱符及手动显示时间会在能够可靠匹配时保留；手工调整的分页将被覆盖。")
        self._refresh_source_btn.clicked.connect(
            lambda: self.sourceRefreshRequested.emit()
        )
        self._settings_source_btn = TransparentToolButton(FIF.SETTING, self._source_bar)
        bind(self._settings_source_btn.setToolTip, "设置字幕源的分段和分页方式。加载设置独立于字体、颜色、位置等渲染样式；保存后会自动重新加载受影响的字幕源。")
        self._settings_source_btn.clicked.connect(
            lambda: self.sourceSettingsRequested.emit(self._settings_source_btn)
        )
        for button in (
            self._add_source_btn,
            self._remove_source_btn,
            self._replace_source_btn,
            self._refresh_source_btn,
            self._settings_source_btn,
        ):
            button.setFixedSize(26, 26)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        source_layout.addWidget(self._source_combo, 1)
        source_layout.addWidget(self._add_source_btn)
        source_layout.addWidget(self._remove_source_btn)
        source_layout.addWidget(self._replace_source_btn)
        source_layout.addWidget(self._refresh_source_btn)
        source_layout.addWidget(self._settings_source_btn)
        self._source_bar.setVisible(False)

        container = QWidget(self)
        content_layout = QVBoxLayout(container)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(2)
        content_layout.addWidget(self._source_bar)
        content_layout.addWidget(self._table, 1)
        self.set_content(container)

        # 代理编辑后通知宿主
        self._table.itemChanged.connect(self._on_item_changed)
        # 点击行 → 跳转预览
        self._table.cellClicked.connect(self._on_cell_clicked)
        self._table.cellDoubleClicked.connect(self._on_cell_double_clicked)

        # 各列语义下限之和向上传给 splitter，面板不再能被压到布局散架
        self._update_minimum_width()

    # ------------------------------------------------------------------ public

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        headers = ["行", "角色", "", "内容", "布局"] if self._title_mode else _COLUMN_HEADERS
        self._table.setHorizontalHeaderLabels([t(s) for s in headers])
        self._refresh_presentation(update_widths=False)
        with QSignalBlocker(self._source_combo):
            for index, name in enumerate(self._source_names):
                if isinstance(name, LocalizedText):
                    self._source_combo.setItemText(index, name.render())
            self._source_combo.setText(self._source_combo.currentText())
        self._clamp_columns_to_viewport()

    def set_sources(
        self,
        names: list[str],
        active_index: int,
        removable_indices: Optional[set[int]] = None,
        replaceable_indices: Optional[set[int]] = None,
    ) -> None:
        """刷新字幕源下拉（首项 = 主字幕）；只有一个源时也显示，便于发现「＋」入口。

        ``replaceable_indices`` 是能换文件的源；「标题」这类没有歌词文件的伪源
        不在其中，宿主必须显式排除。
        """
        self._syncing_sources = True
        self._removable_source_indices = (
            set(removable_indices)
            if removable_indices is not None
            else set(range(1, len(names)))
        )
        self._replaceable_source_indices = (
            set(replaceable_indices)
            if replaceable_indices is not None
            else set(range(len(names)))
        )
        try:
            self._source_combo.clear()
            self._source_names = tuple(names)
            self._source_combo.addItems(list(names))
            if names:
                self._source_combo.setCurrentIndex(
                    max(0, min(int(active_index), len(names) - 1))
                )
        finally:
            self._syncing_sources = False
        self._source_bar.setVisible(bool(names))
        self._sync_source_buttons(self._source_combo.currentIndex())

    def current_source_index(self) -> int:
        return max(self._source_combo.currentIndex(), 0)

    def _sync_source_buttons(self, index: int) -> None:
        self._remove_source_btn.setEnabled(index in self._removable_source_indices)
        self._replace_source_btn.setEnabled(index in self._replaceable_source_indices)

    def _on_source_combo_changed(self, index: int) -> None:
        self._sync_source_buttons(index)
        if self._syncing_sources or index < 0:
            return
        self.sourceSelected.emit(index)

    def _on_remove_source_clicked(self) -> None:
        index = self._source_combo.currentIndex()
        if index in self._removable_source_indices:
            self.sourceRemoveRequested.emit(index)

    def _on_replace_source_clicked(self) -> None:
        index = self._source_combo.currentIndex()
        if index in self._replaceable_source_indices:
            self.sourceReplaceRequested.emit(index)

    def set_role_options(self, options: list[str]) -> None:
        """设置可选的配色方案 / 角色名列表。"""
        self._role_options = list(options)

    def set_style(self, style: Style) -> None:
        """样式（布局 / 配色方案）变化时刷新色点、对齐与双行分组。"""
        previous = self._style
        self._style = style
        self._role_swatch_states.clear()
        if not self._populated:
            return
        # 字号、描边、发光这类只影响画面的字段占了属性面板绝大多数控件，
        # 但对本表毫无影响，整表刷新不能被它们带着跑。
        layout_changed = _layout_presentation_signature(
            previous
        ) != _layout_presentation_signature(style)
        swatch_changed = _swatch_presentation_signature(
            previous
        ) != _swatch_presentation_signature(style)
        animation_changed = _animation_presentation_signature(
            previous
        ) != _animation_presentation_signature(style)
        if not layout_changed and not swatch_changed and not animation_changed:
            return
        if layout_changed or animation_changed:
            # 列语义/特效摘要变了：立即刷新，但窄化到受影响的列——整表刷新
            # 要重写 5 列 × 全部行并逐单元格量最小宽（屏幕 ~37ms，全在界面
            # 线程），改字号/边距/动画档这类高频调参每次都付不起。
            # 布局档只动 轨标/内容对齐/布局名 三组；动画档只动 特效列。
            # 两者同时变化（罕见，如预设切换）仍走整表。待处理的色点刷新
            # 由色点窄刷新就地吸收（与旧行为同样「立即生效」）。
            absorb_swatch = getattr(self, "_swatch_refresh_pending", False)
            self._swatch_refresh_timer.stop()
            self._swatch_refresh_pending = False
            if layout_changed and animation_changed:
                with self._frozen_lane_measurement():
                    self._refresh_presentation(update_widths=True)
            elif layout_changed:
                with self._frozen_lane_measurement():
                    self._refresh_layout_columns()
            else:
                self._refresh_effect_column()
            if (absorb_swatch or swatch_changed) and not (layout_changed and animation_changed):
                # 窄刷新也要吸收同一批样式里的改色，只有整表刷新会自行重画角色列。
                self._refresh_role_swatch_column()
            return
        # 只有色点变了：攒起来，停手后再刷一次。
        self._swatch_refresh_pending = True
        self._swatch_refresh_timer.start()

    def _flush_swatch_refresh(self) -> None:
        """停手后把攒下的色点刷新做掉（窄刷新：只重画角色列色点）。"""
        if not getattr(self, "_swatch_refresh_pending", False):
            return
        self._swatch_refresh_pending = False
        if self._populated:
            self._refresh_role_swatch_column()

    def _swatch_state_for(self, role: str) -> KaraokeColorState | None:
        """同一份样式中每个角色只解析一次，避免长歌词逐行合并旧方案。"""
        name = role or (TITLE_SCHEME_NAME if self._title_mode else "")
        if name not in self._role_swatch_states:
            self._role_swatch_states[name] = role_swatch_state(self._style, name)
        return self._role_swatch_states[name]

    def _role_swatch_icon_for(
        self, line: Optional[TimingLine], role: str
    ) -> QIcon:
        """角色色点图标：行内混合角色 → 双色点；否则取方案代表色。

        整表刷新与本列窄刷新共用同一取色口径，避免两处漂移。
        """
        if line is not None and _line_role_mixed(line):
            seen: list[str] = []
            for label in _line_role_labels(line):
                if label not in seen:
                    seen.append(label)
            return _mixed_swatch_icon([self._swatch_state_for(label) for label in seen[:2]])
        return _swatch_icon(self._swatch_state_for(role))

    def _role_swatch_tooltip_for(self, line: Optional[TimingLine], role: str) -> str:
        labels = list(dict.fromkeys(_line_role_labels(line))) if line is not None and _line_role_mixed(line) else [role]
        parts = []
        for label in labels:
            name = label or (TITLE_SCHEME_NAME if self._title_mode else "")
            scheme = self._style.custom_style_schemes.get(name) if name else self._style
            parts.append("\n".join((name or t("默认"), scheme_color_tooltip(scheme) if scheme is not None else t("未定义样式"))))
        if len(labels) > 1:
            parts.insert(0, t("混合角色 · 双击内容列编辑"))
        return "\n\n".join(parts)

    def _presentation_row_line(self, row: int) -> Optional[TimingLine]:
        """行号 → 对应轨道行；越界 / 未加载返回 ``None``。"""
        if (
            self._track is None
            or not 0 <= row < len(self._presentation_rows)
        ):
            return None
        track_index = self._presentation_rows[row].track_line_index
        if track_index is None or not 0 <= track_index < len(self._track.lines):
            return None
        return self._track.lines[track_index]

    def _schedule_min_width_refresh(self) -> None:
        """窄刷新后的表格最小宽重算：尾沿合并，停手 400ms 后算一次。

        最小宽要逐可见单元格量尺寸（很贵），且只是布局下限的滞后语义——
        连续调参期间用旧下限无感知，不值得每个 tick 付一次。
        """
        self._min_width_refresh_timer.start()

    def _refresh_layout_columns(self) -> None:
        """布局档变化的窄刷新：轨标 / 内容对齐 / 布局名（不动色点/特效列）。"""
        style = self._style
        dual = bool(style.dual_line_layout)
        self._table.setColumnHidden(
            COL_LANE, False if self._title_mode else not dual
        )
        self._recompute_render_lanes()
        page_sizes = Counter(self._render_groups)
        self._table.blockSignals(True)
        try:
            for row in range(self._table.rowCount()):
                if row >= len(self._row_meta) or self._row_meta[row][0]:
                    continue
                lane_item = self._table.item(row, COL_LANE)
                content_item = self._table.item(row, COL_CONTENT)
                layout_item = self._table.item(row, COL_LAYOUT)
                if (
                    lane_item is None
                    or content_item is None
                    or layout_item is None
                ):
                    continue
                line = self._presentation_row_line(row)
                if line is None:
                    continue
                presentation = self._presentation_rows[row]
                track_index = presentation.track_line_index
                render_index = presentation.render_line_index
                lane = (
                    self._render_lanes[render_index]
                    if 0 <= render_index < len(self._render_lanes)
                    else 0
                )
                line_style = _effective_layout_style(style, line)
                layout_ref = int(getattr(line, "layout_index", 0) or 0) if line else 0
                layout_name = (
                    style.layouts[layout_ref - 1].name
                    if 1 <= layout_ref <= len(style.layouts)
                    else layout_display_name(style, "default")
                )
                lane_item.setText(
                    str((track_index or 0) + 1)
                    if self._title_mode
                    else (f"T{lane + 1}" if dual else "")
                )
                lane_item.setToolTip(t("布局：{layout_name}", layout_name=layout_name))
                layout_item.setText(layout_name)
                layout_item.setToolTip(
                    t("当前页面使用“{value}”。单击可选择同容量或更大容量的布局。", value=layout_item.text())
                )
                lane_font = lane_item.font()
                lane_font.setPointSizeF(8.0)
                lane_item.setFont(lane_font)
                single_line_page = (
                    0 <= render_index < len(self._render_groups)
                    and page_sizes[self._render_groups[render_index]] == 1
                )
                content_item.setTextAlignment(
                    self._content_alignment(line_style, lane, dual, single_line_page)
                )
        finally:
            self._table.blockSignals(False)
        self._schedule_min_width_refresh()
        self._table.viewport().update()

    def _refresh_effect_column(self) -> None:
        """动画档变化的窄刷新：只重写「特效」列摘要（标题模式下该列隐藏）。"""
        if self._title_mode:
            return
        style = self._style
        edge_flags = self._section_edge_flags()
        self._table.blockSignals(True)
        try:
            for row in range(self._table.rowCount()):
                if row >= len(self._row_meta) or self._row_meta[row][0]:
                    continue
                effect_item = self._table.item(row, COL_EFFECT)
                if effect_item is None:
                    continue
                line = self._presentation_row_line(row)
                if line is None:
                    continue
                track_index = self._presentation_rows[row].track_line_index
                effect_item.setSizeHint(QSize(_EFFECT_HINT_W, -1))
                effect_item.setText(
                    _animation_summary(
                        style,
                        line.animation_override,
                        edge_flags.get(track_index, (False, False)),
                        wipe_reverse=bool(line.wipe_reverse),
                        volume_host=line.volume_head_override,
                        lit_host=line.lit_head_override,
                        post_filter=line.post_filter_override,
                    )
                )
                if line.animation_override is None and line.post_filter_override is None:
                    effect_item.setIcon(QIcon())
                else:
                    effect_item.setIcon(
                        _swatch_icon(QColor(palette().accent_primary))
                    )
                effect_item.setToolTip(t("双击编辑该行特效；右键可批量设置选中行。"))
        finally:
            self._table.blockSignals(False)
        self._schedule_min_width_refresh()
        self._table.viewport().update()

    def _refresh_role_swatch_column(self) -> None:
        """纯配色变化的窄刷新：只重画角色列色点图标，其余列一律不碰。

        旧路径复用整表 ``_refresh_presentation``：98 行 × 5 列全部重写 +
        整视口重绘（屏幕实测 ~37ms，全在界面线程）。色点只住在角色列，
        且角色分配属于轨道数据、不随配色变化，这里仅按行重算一个图标，
        脏区收敛到角色列一竖条。
        """
        self._table.blockSignals(True)
        try:
            for row in range(self._table.rowCount()):
                if row >= len(self._row_meta) or self._row_meta[row][0]:
                    continue
                role_item = self._table.item(row, COL_ROLE)
                if role_item is None:
                    continue
                line = self._presentation_row_line(row)
                role = _dominant_role(line) if line is not None else ""
                role_item.setIcon(self._role_swatch_icon_for(line, role))
                role_item.setToolTip(self._role_swatch_tooltip_for(line, role))
        finally:
            self._table.blockSignals(False)

    def refresh_role_labels(self) -> None:
        """角色方案增删 / 改名后重刷角色列文字、色点与当前值。

        角色引用是写在轨道数据上的，删除 / 改名会就地清空这些标签；但整表
        只在 ``set_track`` 时重写过，``set_style`` 的配色窄刷新只画色点。
        不补这一步，被删角色的名字会一直留在「角色」列里，看起来像还能选中。
        """
        if not self._populated:
            return
        self._table.blockSignals(True)
        try:
            for row in range(self._table.rowCount()):
                if row >= len(self._row_meta) or self._row_meta[row][0]:
                    continue
                role_item = self._table.item(row, COL_ROLE)
                if role_item is None:
                    continue
                line = self._presentation_row_line(row)
                role = _dominant_role(line) if line is not None else ""
                mixed = line is not None and _line_role_mixed(line)
                if line is not None:
                    role_item.setData(
                        Qt.ItemDataRole.UserRole, "" if mixed else role
                    )
                if mixed:
                    role_item.setText(t("混合"))
                    role_item.setToolTip(
                        t("该行包含逐字符角色分配（双击内容列或右键「逐字符分配角色…」编辑）。")
                    )
                elif line is not None:
                    role_item.setText(
                        role
                        if role
                        else (t("标题默认") if self._title_mode else t(_DEFAULT_ROLE_TEXT))
                    )
                    role_item.setToolTip("")
                role_item.setIcon(self._role_swatch_icon_for(line, role))
                role_item.setToolTip(self._role_swatch_tooltip_for(line, role))
        finally:
            self._table.blockSignals(False)
        self._table.viewport().update()

    def _layout_name_for_id(self, layout_id: Optional[str]) -> str:
        return layout_display_name(self._style, str(layout_id or "default"))

    def _build_presentation_rows(
        self, track: TimingTrack
    ) -> list[LyricsPresentationRow]:
        if track.page_plan is None:
            rows: list[LyricsPresentationRow] = []
            render_index = 0
            for track_index, line in enumerate(track.lines):
                if line.is_blank or not line.chars:
                    rows.append(
                        LyricsPresentationRow(
                            "source_blank", track_line_index=track_index
                        )
                    )
                else:
                    rows.append(
                        LyricsPresentationRow(
                            "lyric",
                            track_line_index=track_index,
                            render_line_index=render_index,
                        )
                    )
                    render_index += 1
            self._resolved_page_plan = None
            return rows

        resolved = resolve_page_plan(track, self._style)
        self._resolved_page_plan = resolved
        by_track = {item.track_line_index: item for item in resolved.lines}
        rows = []
        seen_sections: set[int] = set()
        seen_pages: set[int] = set()
        for track_index, _line in enumerate(track.lines):
            item = by_track.get(track_index)
            if item is None:
                # Once a page plan exists, section/page marker rows are the
                # sole structural presentation.  Source blanks remain in the
                # track for round-tripping but must not become operable table
                # rows or interfere with selection and page dragging.
                continue
            if item.section_index not in seen_sections:
                seen_sections.add(item.section_index)
                rows.append(
                    LyricsPresentationRow(
                        "section_marker",
                        section_index=item.section_index,
                    )
                )
            if item.global_page_index not in seen_pages:
                seen_pages.add(item.global_page_index)
                rows.append(
                    LyricsPresentationRow(
                        "page_marker",
                        section_index=item.section_index,
                        page_index=item.page_index_in_section,
                        global_page_index=item.global_page_index,
                        layout_id=item.layout_id,
                    )
                )
            rows.append(
                LyricsPresentationRow(
                    "lyric",
                    track_line_index=track_index,
                    render_line_index=item.render_line_index,
                    section_index=item.section_index,
                    page_index=item.page_index_in_section,
                    global_page_index=item.global_page_index,
                    lane=item.lane,
                    layout_id=item.layout_id,
                )
            )
        return rows

    def set_track(
        self,
        track: Optional[TimingTrack],
        *,
        yield_cb=None,
    ) -> None:
        """加载 / 清空字幕。``None`` / 无行时回到空态。

        ``yield_cb``（可选）在填充大列表时按批回调，让调用方把事件循环还给
        进度动画；默认不回调，保持既有同步语义与测试时序。

        填充/刷新期间把轨列临时切到 Fixed：``ResizeToContents`` 下逐项改写文本
        会让表头对整列反复重测（O(N²)，可见窗口 800 行可达秒级），而末尾恢复
        原模式仍会得到同样的紧凑宽度。
        """
        if self._filling:
            return
        self._filling = True
        try:
            with self._frozen_lane_measurement():
                self._set_track_impl(track, yield_cb=yield_cb)
        finally:
            self._filling = False

    @contextlib.contextmanager
    def _frozen_lane_measurement(self):
        """Temporarily pin the lane column so item rewrites do not re-measure it.

        ``ResizeToContents`` recalculates the whole column on every item text/font
        change; a full-table refresh on a visible panel is O(N²) there.  The
        pinned width equals the previous measurement, and the original mode is
        restored afterwards.
        """
        header = self._table.horizontalHeader()
        try:
            mode = header.sectionResizeMode(COL_LANE)
        except RuntimeError:  # table already destroyed
            yield
            return
        frozen = mode == QHeaderView.ResizeMode.ResizeToContents
        if frozen:
            header.setSectionResizeMode(COL_LANE, QHeaderView.ResizeMode.Fixed)
        try:
            yield
        finally:
            if frozen:
                try:
                    header.setSectionResizeMode(
                        COL_LANE, QHeaderView.ResizeMode.ResizeToContents
                    )
                except RuntimeError:  # table destroyed during the refresh
                    pass

    def _set_track_impl(
        self,
        track: Optional[TimingTrack],
        *,
        yield_cb=None,
    ) -> None:
        self._title_mode = False
        self._table.setHorizontalHeaderLabels([t(s) for s in _COLUMN_HEADERS])
        self._table.setColumnHidden(COL_EFFECT, False)
        self._track = track
        self._table.blockSignals(True)
        try:
            self._table.clearSpans()
            self._table.setRowCount(0)
            self._row_meta = []
            self._presentation_rows = []
            self._resolved_page_plan = None
            if track is None or not track.lines:
                self.set_populated(False)
                return

            self._presentation_rows = self._build_presentation_rows(track)
            edge_flags = self._section_edge_flags()
            num_rows = len(self._presentation_rows)
            yield_in_batches = (
                yield_cb is not None and num_rows >= _LOAD_YIELD_MIN_ROWS
            )
            self._table.setRowCount(num_rows)
            for row, presentation in enumerate(self._presentation_rows):
                line = (
                    track.lines[presentation.track_line_index]
                    if presentation.track_line_index is not None
                    else None
                )
                lyric = presentation.kind == "lyric" and line is not None
                blank = not lyric
                self._row_meta.append(
                    (
                        blank,
                        (
                            int(presentation.render_line_index)
                            if presentation.render_line_index is not None
                            else -1
                        ),
                    )
                )

                lane_item = QTableWidgetItem("")
                lane_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                lane_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                    if presentation.kind
                    in {"lyric", "page_marker", "section_marker"}
                    else Qt.ItemFlag.NoItemFlags
                )
                self._table.setItem(row, COL_LANE, lane_item)

                role = _dominant_role(line) if line is not None else ""
                mixed = lyric and line is not None and _line_role_mixed(line)
                role_item = QTableWidgetItem(
                    t("混合") if mixed else (role if role else t(_DEFAULT_ROLE_TEXT))
                )
                role_item.setData(Qt.ItemDataRole.UserRole, role)
                role_item.setFlags(
                    role_item.flags() & ~Qt.ItemFlag.ItemIsEditable
                )
                if blank:
                    role_item.setText("")
                    role_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self._table.setItem(row, COL_ROLE, role_item)

                effect_item = QTableWidgetItem(
                    _animation_summary(
                        self._style,
                        line.animation_override,
                        edge_flags.get(presentation.track_line_index, (False, False)),
                        wipe_reverse=bool(line.wipe_reverse),
                        volume_host=line.volume_head_override,
                        lit_host=line.lit_head_override,
                        post_filter=line.post_filter_override,
                    )
                    if line is not None
                    else ""
                )
                effect_item.setSizeHint(QSize(_EFFECT_HINT_W, -1))
                effect_item.setFlags(effect_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if blank:
                    effect_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self._table.setItem(row, COL_EFFECT, effect_item)

                content_item = QTableWidgetItem(
                    _line_content_text(line) if lyric and line is not None else ""
                )
                icon_symbol = _line_guide_icon_symbol(line) if lyric else None
                if icon_symbol is not None:
                    content_item.setIcon(_guide_symbol_icon(icon_symbol))
                if not blank:
                    content_item.setToolTip(_line_guide_tooltip(line))
                content_item.setFlags(
                    content_item.flags() & ~Qt.ItemFlag.ItemIsEditable
                )
                if blank:
                    content_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self._table.setItem(row, COL_CONTENT, content_item)
                layout_item = QTableWidgetItem(
                    self._layout_name_for_id(presentation.layout_id) if lyric else ""
                )
                layout_item.setTextAlignment(
                    Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter
                )
                layout_item.setFlags(
                    layout_item.flags() & ~Qt.ItemFlag.ItemIsEditable
                    if lyric
                    else Qt.ItemFlag.NoItemFlags
                )
                self._table.setItem(row, COL_LAYOUT, layout_item)

                if presentation.kind != "lyric":
                    self._table.setSpan(row, 0, 1, 5)
                    self._table.setRowHeight(row, _BLANK_ROW_HEIGHT)
                    if presentation.kind == "section_marker":
                        lane_item.setText(
                            f"♪♪♪ S{int(presentation.section_index or 0) + 1} ♪♪♪"
                        )
                    elif presentation.kind == "page_marker":
                        lane_item.setText(
                            "♪ "
                            f"S{int(presentation.section_index or 0) + 1} · "
                            f"P{int(presentation.page_index or 0) + 1} ♪"
                        )
                    else:
                        lane_item.setText("♪")
                else:
                    self._table.setRowHeight(row, _ROW_HEIGHT)
                if (
                    yield_in_batches
                    and row
                    and row % _LOAD_YIELD_ROWS == 0
                ):
                    yield_cb()
        finally:
            self._table.blockSignals(False)

        pump = (
            yield_cb
            if self._table.rowCount() >= _LOAD_YIELD_MIN_ROWS
            else None
        )
        self.set_populated(True)
        if pump is not None:
            pump()
        self._refresh_presentation(yield_cb=pump)
        if pump is not None:
            pump()
        self._apply_measured_column_widths()
        self._clamp_columns_to_viewport()

    def set_title(self, title: Optional[TitleOverlay]) -> None:
        """以无时间语义的行适配器显示标题，复用角色与逐字符编辑 UI。"""
        if title is None:
            self.set_track(None)
            return
        labels = normalize_title_char_role_labels(
            title.text_template, title.char_role_labels
        )
        # 展示文字可能已由宿主替换为解析后的实际内容（模板占位符展开）：
        # 导唱符键位与其对齐裁剪，未冻结模板时越界条目自然丢弃。
        row_symbols, inline_symbols = normalize_title_guide_symbols(
            title.text_template,
            title.guide_symbols,
            title.inline_guide_symbols,
        )
        lines = [
            TimingLine(
                chars=[
                    TimingChar(text=unit, start_ms=0, role_label=labels[row][index])
                    for index, unit in enumerate(title_line_units(text))
                ],
                end_ms=0,
                layout_index=int(title.layout_index or 0),
                guide_symbol=row_symbols.get(row),
                inline_guide_symbols={
                    index: symbol
                    for (symbol_row, index), symbol in inline_symbols.items()
                    if symbol_row == row
                },
            )
            for row, text in enumerate(title.text_template.split("\n"))
        ]
        self.set_track(TimingTrack(lines=lines))
        self._title_mode = True
        self._table.setHorizontalHeaderLabels([t("行"), t("角色"), "", t("内容"), t("布局")])
        with self._frozen_lane_measurement():
            self._refresh_presentation()
        self._apply_measured_column_widths()

    def refresh_row_role(self, row: int) -> None:
        """宿主改完 role_label 后刷新该行的色点（角色文本已由委托更新）。"""
        display_row = self._display_row_for_track_line(row)
        if display_row is not None:
            self._refresh_presentation(rows=[display_row])

    def refresh_layout_assignments(self) -> None:
        """行的布局变了之后刷新「布局」列。

        布局是写在 **track**（``line.layout_index``）上的，不是 ``Style``。宿主原先
        靠 ``set_style(self._style)`` 顺带触发重绘，但 ``set_style`` 后来加了"样式
        签名没变就直接返回"的优化 —— 样式本来就没变，于是这一列一直停在旧值：
        右键菜单里勾的已经是新布局、预览也按新布局渲染，只有表格还写着旧的。
        """
        if not self._populated:
            return
        with self._frozen_lane_measurement():
            self._refresh_presentation(update_widths=True)

    def refresh_row_effect(self, row: int) -> None:
        """逐行动画覆盖变化后刷新该行摘要。"""
        display_row = self._display_row_for_track_line(row)
        if display_row is not None:
            self._refresh_presentation(rows=[display_row])

    @property
    def list_widget(self):
        """向后兼容。"""
        return self._table

    @property
    def table_widget(self) -> FluentTableWidget:
        return self._table

    def select_row(self, row: int) -> bool:
        """Select and reveal one lyrics row without emitting a click action."""
        display_row = self._display_row_for_track_line(int(row))
        if display_row is None:
            return False
        row = display_row
        item = self._table.item(row, COL_CONTENT) or self._table.item(row, COL_LANE)
        if item is None:
            return False
        self._table.clearSelection()
        self._table.selectRow(row)
        self._table.setCurrentItem(item)
        self._table.scrollToItem(
            item,
            QAbstractItemView.ScrollHint.PositionAtCenter,
        )
        return True

    def _display_row_for_track_line(self, track_line_index: int) -> Optional[int]:
        return next(
            (
                row
                for row, item in enumerate(self._presentation_rows)
                if item.kind == "lyric"
                and item.track_line_index == int(track_line_index)
            ),
            None,
        )

    def _section_edge_flags(self) -> dict[int, tuple[bool, bool]]:
        """当前 track/style 的段首页/段尾页行标记；与渲染共用同一份判定。"""
        if self._track is None or self._title_mode:
            return {}
        heads, tails = section_edge_line_flags(
            self._track, self._style
        ) or (frozenset(), frozenset())
        return {
            index: (index in heads, index in tails)
            for index in range(len(self._track.lines))
            if index in heads or index in tails
        }

    def _track_rows_for_presentation_row(self, row: int) -> list[int]:
        if not 0 <= row < len(self._presentation_rows):
            return []
        item = self._presentation_rows[row]
        if item.kind == "lyric" and item.track_line_index is not None:
            return [item.track_line_index]
        resolved = self._resolved_page_plan
        if resolved is None:
            return []
        if item.kind == "page_marker" and item.global_page_index is not None:
            if 0 <= item.global_page_index < len(resolved.pages):
                return list(
                    resolved.pages[item.global_page_index].track_line_indices
                )
        if item.kind == "section_marker" and item.section_index is not None:
            if 0 <= item.section_index < len(resolved.sections):
                return [
                    track_index
                    for page in resolved.sections[item.section_index].pages
                    for track_index in page.track_line_indices
                ]
        return []

    # ------------------------------------------------------------------ private

    def _visible_rows(self) -> range:
        """Return rows intersecting the viewport, falling back to all rows.

        Qt delegate size hints include the active font, DPI, item padding and icons,
        so measuring only visible rows keeps widths responsive without scanning a
        large subtitle project or letting one distant outlier dominate the layout.
        """
        count = self._table.rowCount()
        if count <= 0:
            return range(0)
        viewport = self._table.viewport()
        first = self._table.rowAt(0)
        last = self._table.rowAt(max(viewport.height() - 1, 0))
        if first < 0:
            return range(count)
        if last < first:
            last = count - 1
        return range(first, min(last + 1, count))

    def _header_width_hint(self, column: int) -> int:
        return max(self._table.horizontalHeader().sectionSizeHint(column), 1)

    def _cell_width_hint(self, row: int, column: int) -> int:
        item = self._table.item(row, column)
        if item is None:
            index = self._table.model().index(row, column)
            hint = self._table.sizeHintForIndex(index)
            return max(hint.width(), 0)
        # 字体直测而非 sizeHintForIndex：特效列条目的 sizeHint 被钉成有界宽
        #（见 _EFFECT_HINT_W——2026-10-07 栈溢出闪退修复），列宽语义测量必须
        # 绕开被钉住的 sizeHint，仍按真实文本宽度供给最小宽逻辑。
        fm = self._table.fontMetrics()
        margin = 2 * self._table.style().pixelMetric(
            QStyle.PixelMetric.PM_FocusFrameHMargin
        ) + 2 * self._table.style().pixelMetric(
            QStyle.PixelMetric.PM_HeaderMargin
        )
        return max(fm.horizontalAdvance(item.text()) + margin, 0)

    def _visible_column_width_hint(self, column: int) -> int:
        return max(
            [self._header_width_hint(column)]
            + [self._cell_width_hint(row, column) for row in self._visible_rows()]
        )

    def _role_minimum_width(self) -> int:
        """Compact role width: header plus the color swatch affordance.

        Long role names may elide, but the column must retain room for its localized
        header and role color icon. Both values come from the live Qt style/DPI.
        """
        return max(
            self._header_width_hint(COL_ROLE),
            self._table.iconSize().width()
            + 2 * self._table.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin)
            + self._table.fontMetrics().horizontalAdvance(t(_DEFAULT_ROLE_TEXT)),
        )

    def _effect_minimum_width(self) -> int:
        """Measure the most common visible effect summary as the semantic minimum."""
        candidates: list[tuple[str, int]] = []
        for row in self._visible_rows():
            item = self._table.item(row, COL_EFFECT)
            if item is not None and item.text():
                candidates.append((item.text(), row))
        if not candidates:
            return self._header_width_hint(COL_EFFECT)
        typical = Counter(text for text, _row in candidates).most_common(1)[0][0]
        typical_width = max(
            self._cell_width_hint(row, COL_EFFECT)
            for text, row in candidates
            if text == typical
        )
        return max(self._header_width_hint(COL_EFFECT), typical_width)

    def _content_minimum_width(self) -> int:
        """内容列语义下限：表头 + 至少能看清几个 CJK 字，宽度随当前字体缩放。"""
        return max(
            self._header_width_hint(COL_CONTENT),
            self._table.fontMetrics().horizontalAdvance("中") * 6,
        )

    def _column_minimum_width(self, column: int) -> int:
        if column == COL_ROLE:
            return self._role_minimum_width()
        if column == COL_EFFECT:
            return self._effect_minimum_width()
        if column == COL_LANE:
            return self._visible_column_width_hint(COL_LANE)
        if column == COL_LAYOUT:
            return max(
                self._header_width_hint(COL_LAYOUT),
                self._table.fontMetrics().horizontalAdvance(t("2 行布局（默认）")) + 20,
            )
        return self._content_minimum_width()

    def _column_maximum_width(self, column: int) -> int:
        """交互列上限：拖宽到内容列只剩语义下限为止，表格总宽永不超 viewport。"""
        available = self._table.viewport().width()
        if available <= 0:
            return 16_777_215  # 布局未落位时不设限（QWIDGETSIZE_MAX）
        header = self._table.horizontalHeader()
        lane = 0 if header.isSectionHidden(COL_LANE) else header.sectionSize(COL_LANE)
        if column == COL_LAYOUT:
            maximum = (
                available
                - lane
                - header.sectionSize(COL_ROLE)
                - header.sectionSize(COL_EFFECT)
                - self._content_minimum_width()
            )
            return max(maximum, self._column_minimum_width(column))
        other = COL_EFFECT if column == COL_ROLE else COL_ROLE
        maximum = (
            available
            - lane
            - header.sectionSize(COL_LAYOUT)
            - header.sectionSize(other)
            - self._content_minimum_width()
        )
        return max(maximum, self._column_minimum_width(column))

    def _update_minimum_width(self) -> int:
        """把"各列语义下限 + 竖直滚动条"设为表格最小宽，经布局传给 splitter。"""
        header = self._table.horizontalHeader()
        lane = (
            0
            if header.isSectionHidden(COL_LANE)
            else self._visible_column_width_hint(COL_LANE)
        )
        minimum = (
            lane
            + self._role_minimum_width()
            + self._effect_minimum_width()
            + self._column_minimum_width(COL_LAYOUT)
            + self._content_minimum_width()
            + self._table.verticalScrollBar().sizeHint().width()
            + 2 * self._table.frameWidth()
        )
        self._table.setMinimumWidth(minimum)
        return minimum

    def _apply_measured_column_widths(self) -> None:
        """Choose initial fixed-column widths from live content and viewport space.

        Role/effect ideals come from visible delegate size hints. If both ideals do
        not fit, only their space above independently measured semantic minima is
        compressed; the content column keeps the remainder through Stretch mode.
        When even minima cannot fit, QTableView's own horizontal scrollbar handles
        the shortage while its viewport clips painting to the lyrics panel.
        """
        if self._table.rowCount() <= 0:
            return
        header = self._table.horizontalHeader()
        available = self._table.viewport().width()
        if available <= 0:
            return

        role_min = self._role_minimum_width()
        effect_min = self._effect_minimum_width()
        role_ideal = max(role_min, self._visible_column_width_hint(COL_ROLE))
        effect_ideal = max(effect_min, self._visible_column_width_hint(COL_EFFECT))
        lane_width = 0 if header.isSectionHidden(COL_LANE) else header.sectionSize(COL_LANE)
        layout_width = max(
            self._column_minimum_width(COL_LAYOUT),
            self._visible_column_width_hint(COL_LAYOUT),
        )
        content_min = self._column_minimum_width(COL_CONTENT)
        budget = max(available - lane_width - layout_width - content_min, 0)

        role_width, effect_width = role_ideal, effect_ideal
        minimum_total = role_min + effect_min
        ideal_total = role_ideal + effect_ideal
        if minimum_total < ideal_total and budget < ideal_total:
            distributable = max(budget - minimum_total, 0)
            extra_total = ideal_total - minimum_total
            role_width = role_min + round(
                distributable * (role_ideal - role_min) / extra_total
            )
            effect_width = effect_min + round(
                distributable * (effect_ideal - effect_min) / extra_total
            )

        self._setting_column_widths = True
        try:
            if COL_ROLE not in self._user_sized_columns:
                header.resizeSection(COL_ROLE, role_width)
            if COL_EFFECT not in self._user_sized_columns:
                header.resizeSection(COL_EFFECT, effect_width)
            if COL_LAYOUT not in self._user_sized_columns:
                header.resizeSection(COL_LAYOUT, layout_width)
        finally:
            self._setting_column_widths = False

    def _on_column_resized(self, column: int, _old: int, new: int) -> None:
        """交互列双向钳制：下限是语义最小宽，上限是 viewport 预算。

        上限保证拖宽角色 / 特效时内容列最多缩到自己的语义下限就顶住，
        表格总宽从不超过 viewport——内容列不可能被推到右侧属性面板后面。
        """
        if self._setting_column_widths or column not in (
            COL_ROLE,
            COL_EFFECT,
            COL_LAYOUT,
        ):
            return
        self._user_sized_columns.add(column)
        clamped = min(
            max(new, self._column_minimum_width(column)),
            self._column_maximum_width(column),
        )
        if clamped == new:
            return
        self._setting_column_widths = True
        try:
            self._table.horizontalHeader().resizeSection(column, clamped)
        finally:
            self._setting_column_widths = False

    def _clamp_columns_to_viewport(self) -> None:
        """面板变窄后按"先压特效、再压角色"回收超预算宽度，保住内容列下限。"""
        if self._table.rowCount() <= 0:
            return
        available = self._table.viewport().width()
        if available <= 0:
            return
        header = self._table.horizontalHeader()
        lane = 0 if header.isSectionHidden(COL_LANE) else header.sectionSize(COL_LANE)
        layout = header.sectionSize(COL_LAYOUT)
        budget = available - lane - layout - self._content_minimum_width()
        overflow = (
            header.sectionSize(COL_ROLE) + header.sectionSize(COL_EFFECT) - budget
        )
        for column in (COL_EFFECT, COL_ROLE):
            if overflow <= 0:
                return
            width = header.sectionSize(column)
            take = min(overflow, max(width - self._column_minimum_width(column), 0))
            if take <= 0:
                continue
            self._setting_column_widths = True
            try:
                header.resizeSection(column, width - take)
            finally:
                self._setting_column_widths = False
            overflow -= take

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        if obj is self._table.viewport() and event.type() == QEvent.Type.Resize:
            # 自动列跟随新宽度重测；用户手调列不重测，但重新钳制，
            # 变宽时把多出的空间自然还给 Stretch 的内容列。
            self._apply_measured_column_widths()
            self._clamp_columns_to_viewport()
        elif obj is self._table.viewport():
            if (
                event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
            ):
                point = event.position().toPoint()
                row = self._table.rowAt(point.y())
                if self._consume_press_for_batch_picker(point, event.modifiers()):
                    return True
                self._page_drag_row = (
                    row
                    if 0 <= row < len(self._presentation_rows)
                    and self._presentation_rows[row].kind == "lyric"
                    and self._resolved_page_plan is not None
                    and not self._title_mode
                    else None
                )
                self._page_drag_start = point
                self._page_drag_active = False
            elif (
                event.type() == QEvent.Type.MouseMove
                and self._page_drag_row is not None
                and event.buttons() & Qt.MouseButton.LeftButton
            ):
                if (
                    event.position().toPoint() - self._page_drag_start
                ).manhattanLength() >= QApplication.startDragDistance():
                    self._page_drag_active = True
                    self._table.viewport().setCursor(
                        Qt.CursorShape.ClosedHandCursor
                    )
                if self._page_drag_active:
                    self._update_page_drag_preview(
                        self._table.rowAt(event.position().toPoint().y()),
                        event.globalPosition().toPoint(),
                    )
                    return True
            elif (
                event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
            ):
                source_row = self._page_drag_row
                was_dragging = self._page_drag_active
                self._page_drag_row = None
                self._page_drag_active = False
                self._table.viewport().unsetCursor()
                self._page_drag_indicator.hide()
                if was_dragging and source_row is not None:
                    target_row = self._table.rowAt(event.position().toPoint().y())
                    move = self._page_boundary_move_for_drag(
                        source_row, target_row
                    )
                    if move is not None:
                        self.pageMoveRequested.emit(*move)
                    else:
                        show_fluent_tooltip(
                            t("拖动只调整分页：请将一页的首行拖入上一页，或将一页的末行拖入下一页。"),
                            parent=self._table,
                            global_pos=event.globalPosition().toPoint(),
                        )
                    return True
        elif obj is self._table.horizontalHeader().viewport():
            if self._handle_header_boundary_drag(event):
                return True
        return super().eventFilter(obj, event)

    def _layout_handle_hit(self, x: float) -> bool:
        """x 是否落在 内容|布局 边界的把手区内（不窄于 Qt 原生把手宽）。"""
        header = self._table.horizontalHeader()
        if header.isSectionHidden(COL_LAYOUT):
            return False
        boundary = (
            header.sectionViewportPosition(COL_CONTENT)
            + header.sectionSize(COL_CONTENT)
        )
        grip = max(
            int(
                header.style().pixelMetric(
                    QStyle.PixelMetric.PM_HeaderGripMargin, None, header
                )
            ),
            4,
        )
        return boundary - grip <= x <= boundary + grip

    def _handle_header_boundary_drag(self, event) -> bool:
        """接管 内容|布局 边界把手的按下 / 拖动 / 松开与悬停光标。

        QHeaderView 的 ``sectionHandleAt`` 非虚函数，无法覆写映射；在这里对
        表头 viewport 过滤事件：把手区内的左键按下改由面板自己拖，宽度直接
        写到布局列（Interactive），内容列作为 Stretch 自动吸收差值。
        """
        header = self._table.horizontalHeader()
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            x = int(event.position().x())
            if self._layout_handle_hit(x):
                self._header_drag = (x, header.sectionSize(COL_LAYOUT))
                self._user_sized_columns.add(COL_LAYOUT)
                return True
        elif event.type() == QEvent.Type.MouseMove:
            if self._header_drag is not None:
                if not event.buttons() & Qt.MouseButton.LeftButton:
                    self._header_drag = None
                    return True
                start_x, original = self._header_drag
                # 边界右移 = 压窄布局列，左移 = 放宽；与"把手属于左列"的
                # 直觉一致：拖的是布局列的左缘。
                desired = original - (int(event.position().x()) - start_x)
                header.resizeSection(
                    COL_LAYOUT,
                    min(
                        max(desired, self._column_minimum_width(COL_LAYOUT)),
                        self._column_maximum_width(COL_LAYOUT),
                    ),
                )
                return True
            if self._layout_handle_hit(event.position().x()):
                header.viewport().setCursor(Qt.CursorShape.SplitHCursor)
            else:
                header.viewport().unsetCursor()
        elif (
            event.type() == QEvent.Type.MouseButtonRelease
            and self._header_drag is not None
        ):
            self._header_drag = None
            return True
        elif event.type() == QEvent.Type.Leave:
            header.viewport().unsetCursor()
        return False

    def _update_page_drag_preview(self, target_row: int, global_pos: QPoint) -> None:
        source_row = self._page_drag_row
        move = (
            self._page_boundary_move_for_drag(source_row, target_row)
            if source_row is not None
            else None
        )
        if move is None or self._resolved_page_plan is None:
            self._page_drag_indicator.hide()
            show_fluent_tooltip(
                t("此处不能调整分页"),
                parent=self._table,
                global_pos=global_pos,
            )
            return
        section_index, page_index, direction = move
        page = self._resolved_page_plan.sections[section_index].pages[page_index]
        item = self._table.item(target_row, COL_CONTENT)
        if item is None:
            self._page_drag_indicator.hide()
            return
        rect = self._table.visualItemRect(item)
        y = rect.bottom() - 1 if direction > 0 else rect.top() - 1
        self._page_drag_indicator.setGeometry(
            0,
            max(y, 0),
            self._table.viewport().width(),
            3,
        )
        self._page_drag_indicator.show()
        self._page_drag_indicator.raise_()
        show_fluent_tooltip(
            t("目标页将变为 {line_count} 行", line_count=page.line_count + direction),
            parent=self._table,
            global_pos=global_pos,
        )

    def _page_boundary_move_for_drag(
        self, source_row: int, target_row: int
    ) -> Optional[tuple[int, int, int]]:
        """Translate a boundary-line drag into one deterministic page move."""

        resolved = self._resolved_page_plan
        if (
            resolved is None
            or not 0 <= source_row < len(self._presentation_rows)
            or not 0 <= target_row < len(self._presentation_rows)
        ):
            return None
        source_item = self._presentation_rows[source_row]
        if source_item.track_line_index is None:
            return None
        source = resolved.line_for_track_index(source_item.track_line_index)
        target_rows = self._track_rows_for_presentation_row(target_row)
        target = (
            resolved.line_for_track_index(target_rows[0])
            if target_rows
            else None
        )
        if source is None or target is None:
            return None
        page = resolved.pages[source.global_page_index]
        if (
            page.track_line_indices
            and source.track_line_index == page.track_line_indices[0]
            and source.page_index_in_section > 0
            and target.page_index_in_section == source.page_index_in_section - 1
        ):
            return source.section_index, target.page_index_in_section, 1
        if (
            page.track_line_indices
            and source.track_line_index == page.track_line_indices[0]
            and source.page_index_in_section == 0
            and source.section_index > 0
            and target.section_index == source.section_index - 1
            and target.page_index_in_section
            == len(resolved.sections[target.section_index].pages) - 1
        ):
            return target.section_index, target.page_index_in_section, 1
        if (
            page.track_line_indices
            and source.track_line_index == page.track_line_indices[-1]
            and source.section_index == target.section_index
            and target.page_index_in_section == source.page_index_in_section + 1
        ):
            return source.section_index, source.page_index_in_section, -1
        if (
            page.track_line_indices
            and source.track_line_index == page.track_line_indices[-1]
            and source.page_index_in_section
            == len(resolved.sections[source.section_index].pages) - 1
            and source.section_index + 1 < len(resolved.sections)
            and target.section_index == source.section_index + 1
            and target.page_index_in_section == 0
        ):
            return source.section_index, source.page_index_in_section, -1
        return None

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if not hasattr(self, "_table") or not hasattr(self, "_setting_column_widths"):
            return
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.ApplicationFontChange,
            QEvent.Type.StyleChange,
        ):
            # Re-measure with the new font/style. User-selected widths remain unless
            # the new semantic minimum requires clamping.
            self._update_minimum_width()
            self._apply_measured_column_widths()
            header = self._table.horizontalHeader()
            for column in (COL_ROLE, COL_EFFECT, COL_LAYOUT):
                minimum = self._column_minimum_width(column)
                if header.sectionSize(column) < minimum:
                    self._setting_column_widths = True
                    try:
                        header.resizeSection(column, minimum)
                    finally:
                        self._setting_column_widths = False
            self._clamp_columns_to_viewport()

    def _lane_count(self) -> int:
        """多行显示的默认行数（与渲染端 lane 分配一致）。"""
        if not self._style.dual_line_layout:
            return 1
        return max(len(self._style.line_alignments), 1)

    def _recompute_render_lanes(self) -> None:
        """按当前布局分配（页首行布局定行数）算出每个可渲染行的 lane / 页序号。"""
        self._render_lanes = []
        self._render_groups = []
        if self._track is None:
            return
        if self._track.page_plan is not None:
            resolved = resolve_page_plan(self._track, self._style)
            self._resolved_page_plan = resolved
            self._render_lanes = [0] * len(resolved.lines)
            self._render_groups = [0] * len(resolved.lines)
            for item in resolved.lines:
                self._render_lanes[item.render_line_index] = item.lane
                self._render_groups[item.render_line_index] = item.global_page_index
            return
        render_lines = [
            line for line in self._track.lines if not line.is_blank and line.chars
        ]
        row_count_of = None
        if self._style.dual_line_layout and self._style.layouts:
            style = self._style
            row_count_of = lambda line: max(  # noqa: E731
                len(_effective_layout_style(style, line).line_alignments), 1
            )
        lanes, page_starts, _page_rows = assign_lanes(
            render_lines,
            self._lane_count(),
            row_count_of,
            section_gap_ms=self._style.section_gap_ms,
        )
        self._render_lanes = lanes
        ordinal = -1
        seen_start: Optional[int] = None
        for start in page_starts:
            if start != seen_start:
                ordinal += 1
                seen_start = start
            self._render_groups.append(ordinal)

    def _group_bg_for_row(self, row: int) -> Optional[QColor]:
        """行组斑马纹：奇数页一层主题色薄底，同页行"贴在一起"。"""
        if not self._style.dual_line_layout:
            return None
        if row < 0 or row >= len(self._row_meta):
            return None
        presentation = self._presentation_rows[row]
        # Imported files without an explicit page plan still have computed
        # page groups. Use the same mapping as the lane column in both cases.
        index = presentation.render_line_index
        if presentation.kind != "lyric" or index is None or not 0 <= index < len(self._render_groups):
            return None
        if self._render_groups[index] % 2 == 0:
            return None
        color = QColor(palette().accent_primary)
        color.setAlpha(24 if palette().is_dark else 16)
        return color

    def _refresh_presentation(
        self,
        rows: Optional[list[int]] = None,
        *,
        update_widths: bool = True,
        yield_cb=None,
    ) -> None:
        """按当前 Style 刷新：轨标 / 内容对齐 / 角色色点 / 单行页居中。"""
        style = self._style
        dual = bool(style.dual_line_layout)
        edge_flags = self._section_edge_flags()

        self._table.setColumnHidden(COL_LANE, False if self._title_mode else not dual)
        self._table.setColumnHidden(COL_EFFECT, self._title_mode)
        self._recompute_render_lanes()
        page_sizes = Counter(self._render_groups)

        self._table.blockSignals(True)
        try:
            target_rows = rows if rows is not None else range(self._table.rowCount())
            yield_in_batches = (
                yield_cb is not None
                and self._table.rowCount() >= _LOAD_YIELD_MIN_ROWS
            )
            for offset, row in enumerate(target_rows):
                if yield_in_batches and offset and offset % _LOAD_YIELD_ROWS == 0:
                    yield_cb()
                if row < 0 or row >= len(self._row_meta):
                    continue
                blank, render_index = self._row_meta[row]
                lane = (
                    self._render_lanes[render_index]
                    if 0 <= render_index < len(self._render_lanes)
                    else 0
                )
                lane_item = self._table.item(row, COL_LANE)
                role_item = self._table.item(row, COL_ROLE)
                content_item = self._table.item(row, COL_CONTENT)
                effect_item = self._table.item(row, COL_EFFECT)
                layout_item = self._table.item(row, COL_LAYOUT)
                if (
                    lane_item is None
                    or role_item is None
                    or effect_item is None
                    or content_item is None
                    or layout_item is None
                ):
                    continue
                if blank:
                    continue

                presentation = self._presentation_rows[row]
                track_index = presentation.track_line_index
                line = (
                    self._track.lines[track_index]
                    if self._track is not None
                    and track_index is not None
                    and 0 <= track_index < len(self._track.lines)
                    else None
                )
                line_style = (
                    _effective_layout_style(style, line) if line is not None else style
                )
                lane_item.setText(
                    str((track_index or 0) + 1)
                    if self._title_mode
                    else (f"T{lane + 1}" if dual else "")
                )
                layout_ref = int(getattr(line, "layout_index", 0) or 0) if line else 0
                layout_name = (
                    style.layouts[layout_ref - 1].name
                    if 1 <= layout_ref <= len(style.layouts)
                    else layout_display_name(style, "default")
                )
                lane_item.setToolTip(t("布局：{layout_name}", layout_name=layout_name))
                layout_item.setText(layout_name)
                layout_item.setToolTip(
                    t("当前页面使用“{value}”。单击可选择同容量或更大容量的布局。", value=layout_item.text())
                )
                lane_font = lane_item.font()
                lane_font.setPointSizeF(8.0)
                lane_item.setFont(lane_font)
                single_line_page = (
                    0 <= render_index < len(self._render_groups)
                    and page_sizes[self._render_groups[render_index]] == 1
                )
                content_item.setTextAlignment(
                    (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    if self._title_mode
                    else self._content_alignment(line_style, lane, dual, single_line_page)
                )
                if line is not None:
                    content_item.setText(_line_content_text(line))
                icon_symbol = _line_guide_icon_symbol(line) if line is not None else None
                if icon_symbol is not None:
                    content_item.setIcon(_guide_symbol_icon(icon_symbol))
                else:
                    content_item.setIcon(QIcon())
                content_item.setToolTip(
                    _line_guide_tooltip(line) if line is not None else ""
                )

                # ``role_label`` is the source of truth.  Whole-row/batch edits
                # mutate the TimingTrack in place, so keeping the old item
                # UserRole here makes the table continue displaying the role
                # that was present when set_track() first built the row.
                role = (
                    _dominant_role(line)
                    if line is not None
                    else str(role_item.data(Qt.ItemDataRole.UserRole) or "")
                )
                line_role_mixed = line is not None and _line_role_mixed(line)
                if line is not None:
                    # A mixed row has no single selected value.  Keeping its
                    # dominant role as the editor value would make choosing
                    # that same role a no-op instead of an explicit whole-row
                    # overwrite.
                    role_item.setData(
                        Qt.ItemDataRole.UserRole,
                        "" if line_role_mixed else role,
                    )
                if line_role_mixed:
                    # 行内混合角色：显示「混合」+ 双色点（前两种代表色）
                    role_item.setText(t("混合"))
                    role_item.setIcon(self._role_swatch_icon_for(line, role))
                    role_item.setToolTip(
                        t("该行包含逐字符角色分配（双击内容列或右键「逐字符分配角色…」编辑）。")
                    )
                else:
                    if line is not None:
                        role_item.setText(
                            role
                            if role
                            else (t("标题默认") if self._title_mode else t(_DEFAULT_ROLE_TEXT))
                        )
                        role_item.setToolTip("")
                    role_item.setIcon(self._role_swatch_icon_for(line, role))
                role_item.setToolTip(self._role_swatch_tooltip_for(line, role))
                if line is not None and not self._title_mode:
                    effect_item.setSizeHint(QSize(_EFFECT_HINT_W, -1))
                    effect_item.setText(
                        _animation_summary(
                            style,
                            line.animation_override,
                            edge_flags.get(track_index, (False, False)),
                            wipe_reverse=bool(line.wipe_reverse),
                            volume_host=line.volume_head_override,
                            lit_host=line.lit_head_override,
                            post_filter=line.post_filter_override,
                        )
                    )
                    if line.animation_override is None and line.post_filter_override is None:
                        effect_item.setIcon(QIcon())
                    else:
                        effect_item.setIcon(_swatch_icon(QColor(palette().accent_primary)))
                    effect_item.setToolTip(
                        t("双击编辑该行特效；右键可批量设置选中行。")
                    )
        finally:
            self._table.blockSignals(False)
        # 轨列显隐 / 特效摘要变化都会改变各列语义下限 → 重算表格最小宽。
        # 纯改色不会动任何列宽，跳过这一步（它会逐单元格量尺寸，很贵）。
        if update_widths:
            self._update_minimum_width()
        # 组底色由委托绘制，Style 变化后要触发一次重绘
        self._table.viewport().update()

    @staticmethod
    def _content_alignment(
        style: Style, lane: int, dual: bool, single_line_page: bool = False
    ) -> Qt.AlignmentFlag:
        vertical = Qt.AlignmentFlag.AlignVCenter
        if not dual:
            return Qt.AlignmentFlag.AlignLeft | vertical
        layout = style.line_horizontal_layout
        if layout == "center":
            return Qt.AlignmentFlag.AlignHCenter | vertical
        if layout == "per_row":
            align = style.row1_align if lane == 0 else style.row2_align
            mapping = {
                "left": Qt.AlignmentFlag.AlignLeft,
                "center": Qt.AlignmentFlag.AlignHCenter,
                "right": Qt.AlignmentFlag.AlignRight,
            }
            return mapping.get(align, Qt.AlignmentFlag.AlignLeft) | vertical
        # asymmetric（默认）：按每行对齐列表；仅单行页居中（与 N3
        # SmartHorizonOnePage 的 topLineIndex == bottomLineIndex 条件一致）。
        if single_line_page and style.smart_horizontal != "none":
            return Qt.AlignmentFlag.AlignHCenter | vertical
        alignments = style.line_alignments or ["left"]
        align = alignments[min(max(lane, 0), len(alignments) - 1)]
        mapping = {
            "left": Qt.AlignmentFlag.AlignLeft,
            "center": Qt.AlignmentFlag.AlignHCenter,
            "right": Qt.AlignmentFlag.AlignRight,
        }
        return mapping.get(align, Qt.AlignmentFlag.AlignLeft) | vertical

    def _show_context_menu(self, pos: QPoint) -> None:
        """右键菜单：把布局应用到选中行（宿主按页联动扩散到同页行）。"""
        if self._track is None:
            return
        display_rows = sorted({item.row() for item in self._table.selectedItems()})
        clicked = self._table.rowAt(pos.y())
        if clicked >= 0 and clicked not in display_rows:
            display_rows = [clicked]
        rows = list(
            dict.fromkeys(
                track_row
                for display_row in display_rows
                for track_row in self._track_rows_for_presentation_row(display_row)
            )
        )
        if not rows:
            return
        menu = _StableRoundMenu(parent=self._table)
        if len(rows) == 1:
            char_role_action = Action(t("逐字符分配角色…"), menu)
            char_role_action.triggered.connect(
                lambda _checked=False, r=rows[0]: self._edit_char_roles(r)
            )
            menu.addAction(char_role_action)
            menu.addSeparator()
        # 图片导唱符：歌词与标题共用同一条通道（标题恒显示「走字前」一侧）；
        # 行首标记批量识别依赖打轴前缀，标题没有前缀标记，仅歌词模式提供。
        guide_action = Action(t("导入图片导唱符…"), menu)
        guide_action.triggered.connect(
            lambda _checked=False, rs=list(rows): self.guideSymbolImportRequested.emit(rs)
        )
        menu.addAction(guide_action)
        if not self._title_mode:
            replace_prefix_action = Action(t("批量识别导唱标记…"), menu)
            replace_prefix_action.triggered.connect(
                lambda _checked=False: self.guidePrefixReplaceRequested.emit()
            )
            menu.addAction(replace_prefix_action)
        if any(self._track.lines[row].guide_symbol is not None for row in rows):
            remove_guide_action = Action(t("移除所选行导唱符"), menu)
            remove_guide_action.triggered.connect(
                lambda _checked=False, rs=list(rows): self.guideSymbolRemoveRequested.emit(rs)
            )
            menu.addAction(remove_guide_action)
        menu.addSeparator()
        if not self._title_mode:
            anchor_row = rows[0]
            insert_page = Action(t("在此行前插入分页"), menu)
            insert_page.triggered.connect(
                lambda _checked=False, r=anchor_row: self.pageBoundaryRequested.emit(
                    "insert_page", r
                )
            )
            menu.addAction(insert_page)
            insert_section = Action(t("在此行前插入分段"), menu)
            insert_section.triggered.connect(
                lambda _checked=False, r=anchor_row: self.pageBoundaryRequested.emit(
                    "insert_section", r
                )
            )
            menu.addAction(insert_section)
            if self._resolved_page_plan is not None:
                resolved_line = self._resolved_page_plan.line_for_track_index(anchor_row)
                if resolved_line is not None and resolved_line.render_line_index > 0:
                    if resolved_line.page_index_in_section > 0:
                        delete_page = Action(t("删除此分页"), menu)
                        delete_page.triggered.connect(
                            lambda _checked=False, r=anchor_row: (
                                self.pageBoundaryRequested.emit("delete_page", r)
                            )
                        )
                        menu.addAction(delete_page)
                    elif resolved_line.section_index > 0:
                        delete_section = Action(t("删除此分段"), menu)
                        delete_section.triggered.connect(
                            lambda _checked=False, r=anchor_row: (
                                self.pageBoundaryRequested.emit("delete_section", r)
                            )
                        )
                        menu.addAction(delete_section)
            menu.addSeparator()
        role_menu = _StableRoundMenu(t("应用角色方案"), menu)
        current_roles = {
            _dominant_role(self._track.lines[row]) for row in rows
        }
        has_mixed_rows = any(_line_role_mixed(self._track.lines[row]) for row in rows)
        default_role_text = t("标题默认") if self._title_mode else t(_DEFAULT_ROLE_TEXT)
        role_choices = [(default_role_text, "")] + [
            (name, name) for name in self._role_options
        ]
        for display, name in role_choices:
            action = Action(display, role_menu)
            action.setCheckable(True)
            action.setChecked(not has_mixed_rows and current_roles == {name})
            action.triggered.connect(
                lambda _checked=False, rs=list(rows), value=name: (
                    self._request_role_change(rs, value)
                )
            )
            role_menu.addAction(action)
        menu.addMenu(role_menu)
        if not self._title_mode:
            auto_chorus_action = Action(t("自动识别和声…"), menu)
            auto_chorus_action.setToolTip(t("按括号把和声部分整源分配到一个角色方案"))
            auto_chorus_action.triggered.connect(
                lambda _checked=False: self.autoChorusRequested.emit()
            )
            menu.addAction(auto_chorus_action)
        menu.addSeparator()
        if not self._title_mode:
            effect_action = Action(t("设置所选行特效…"), menu)
            effect_action.triggered.connect(
                lambda _checked=False, rs=list(rows): self._edit_animation_rows(rs)
            )
            menu.addAction(effect_action)
            reset_action = Action(t("所选行恢复全局特效"), menu)
            reset_action.triggered.connect(
                lambda _checked=False, rs=list(rows): self.animationOverrideRequested.emit(rs, None)
            )
            menu.addAction(reset_action)
            wipe_values = {
                bool(self._track.lines[row].wipe_reverse)
                for row in rows
                if row < len(self._track.lines)
            }
            wipe_action = Action(t("反向走字"), menu)
            wipe_action.setCheckable(True)
            wipe_action.setChecked(wipe_values == {True})
            wipe_action.setToolTip(t("反向消费所选行时间戳（横排从右往左、竖排从下往上走字）"))
            wipe_action.triggered.connect(
                lambda checked=False, rs=list(rows): self.wipeReverseRequested.emit(
                    rs, bool(checked)
                )
            )
            menu.addAction(wipe_action)
            # 挂载行开关（三态子菜单）：音量柱/指示灯各自独立，批量作用于
            # 所选行；勾选态 = 所选行全部一致（混合态显示为全不勾）。
            for fx_title, fx_field, fx_signal in (
                (t("音量柱特效"), "volume_head_override", self.volumeHostRequested),
                (t("指示灯特效"), "lit_head_override", self.litHostRequested),
            ):
                fx_menu = _StableRoundMenu(fx_title, menu)
                fx_values = {
                    getattr(self._track.lines[row], fx_field, None)
                    for row in rows
                    if row < len(self._track.lines)
                }
                for fx_label, fx_value, fx_tip in (
                    (
                        t("跟随默认（段首）"),
                        None,
                        t("默认模式：只挂每段第一行"),
                    ),
                    (
                        t("强制开启"),
                        True,
                        t("本行强制挂载（非段首行也生效）"),
                    ),
                    (
                        t("强制关闭"),
                        False,
                        t("本行强制不挂（段首行也不挂）"),
                    ),
                ):
                    fx_action = Action(fx_label, fx_menu)
                    fx_action.setCheckable(True)
                    fx_action.setChecked(fx_values == {fx_value})
                    fx_action.setToolTip(fx_tip)
                    fx_action.triggered.connect(
                        lambda _checked=False, rs=list(rows), sig=fx_signal, v=fx_value: (
                            sig.emit(rs, v)
                        )
                    )
                    fx_menu.addAction(fx_action)
                menu.addMenu(fx_menu)
            menu.addSeparator()
        layout_menu = _StableRoundMenu(t("应用布局"), menu)
        current_indices = {
            int(getattr(self._track.lines[row], "layout_index", 0) or 0)
            for row in rows
            if row < len(self._track.lines)
        }
        names = [layout_display_name(self._style, "default")] + [
            layout.name for layout in self._style.layouts
        ]
        selected_page_counts: list[int] = []
        selected_page_indices: set[int] = set()
        if self._resolved_page_plan is not None:
            selected_page_indices = {
                line.global_page_index
                for row in rows
                for line in [self._resolved_page_plan.line_for_track_index(row)]
                if line is not None
            }
            selected_page_counts = [
                self._resolved_page_plan.pages[index].line_count
                for index in selected_page_indices
            ]
        selected_layouts = (
            {
                self._resolved_page_plan.pages[index].layout_id
                for index in selected_page_indices
            }
            if self._resolved_page_plan is not None
            else set()
        )
        if len(selected_layouts) > 1:
            mixed = Action(t("当前：多个布局"), layout_menu)
            mixed.setEnabled(False)
            layout_menu.addAction(mixed)
            layout_menu.addSeparator()
        max_page_rows = max(selected_page_counts, default=1)
        affected_lines = sum(selected_page_counts)
        for index, name in enumerate(names):
            action = (
                Action(_swatch_icon(QColor("#FF5A6F")), name, layout_menu)
                if index in current_indices
                else Action(name, layout_menu)
            )
            layout_id = (
                "default"
                if index == 0
                else self._style.layouts[index - 1].layout_id
            )
            if layout_capacity(self._style, layout_id) < max_page_rows:
                action.setEnabled(False)
                action.setToolTip(
                    t("所选页面最多有 {max_page_rows} 行，此布局无法容纳。", max_page_rows=max_page_rows)
                )
            else:
                action.setToolTip(
                    t("应用到 {value} 页，共 {affected_lines} 行。", value=max(len(selected_page_indices), 1), affected_lines=max(affected_lines, len(rows)))
                )
            action.triggered.connect(
                lambda _checked=False, idx=index, rs=list(rows): (
                    self.layoutChangeRequested.emit(rs, idx)
                )
            )
            layout_menu.addAction(action)
        menu.addMenu(layout_menu)
        menu.exec(self._table.viewport().mapToGlobal(pos))

    def _request_role_change(self, rows: list[int], role_name: str) -> None:
        """确认可能的逐字符覆盖后，发出一次批量整行角色修改。"""
        if self._track is None or not rows:
            return
        mixed_count = sum(
            1
            for row in rows
            if 0 <= row < len(self._track.lines)
            and _line_role_mixed(self._track.lines[row])
        )
        if mixed_count:
            display = role_name or (
                t("标题默认") if self._title_mode else t(_DEFAULT_ROLE_TEXT)
            )
            confirmed = fluent_question(
                self,
                t("整行覆盖角色"),
                t("所选行中有 {mixed_count} 行包含逐字符角色分配，确定全部整行覆盖为“{display}”吗？", mixed_count=mixed_count, display=display),
                yes_text=t("覆盖"),
                no_text=t("取消"),
                default_cancel=True,
            )
            if not confirmed:
                return
        # 整行角色与字符数无关，标题不必先把 {title} / {artist} 固定成纯文字；
        # 只有逐字符编辑（_edit_char_roles）才需要展开模板。
        self.roleChangeRequested.emit(list(rows), role_name)

    def _on_cell_clicked(self, row: int, column: int) -> None:
        """跳转到歌词行；角色列单击直接弹出 Fluent 角色菜单。"""
        track_rows = self._track_rows_for_presentation_row(row)
        if not track_rows:
            return
        if (
            0 <= row < len(self._presentation_rows)
            and self._presentation_rows[row].kind
            in {"page_marker", "section_marker"}
        ):
            selection = self._table.selectionModel()
            selection.clearSelection()
            flags = (
                QItemSelectionModel.SelectionFlag.Select
                | QItemSelectionModel.SelectionFlag.Rows
            )
            display_rows = {
                display_row
                for track_row in track_rows
                for display_row in [self._display_row_for_track_line(track_row)]
                if display_row is not None
            }
            display_rows.add(row)
            for display_row in sorted(display_rows):
                selection.select(
                    self._table.model().index(display_row, COL_LANE),
                    flags,
                )
        track_row = track_rows[0]
        self.rowClicked.emit(track_row)
        if column == COL_ROLE:
            self._show_role_picker(track_row)
        elif column == COL_LAYOUT and not self._title_mode:
            self._show_layout_picker(track_row, row)

    def _consume_press_for_batch_picker(self, point, modifiers) -> bool:
        """选中多行后再点「角色 / 布局」列时，吃掉这次按下、保住选区。

        QTableWidget 是在**按下**时就把选区重置成点中的那一行的，``cellClicked``
        要等到松开才发 —— 等我们的代码跑起来多选早没了。所以在这里拦：无修饰键的
        左键、落在这两列、而且该行本来就在选区里，就不交给表格处理，自己把选择器
        弹出来，作用于整个选区。

        其余情况一律放行：点选区外的行、Ctrl / Shift 点选、其它列的框选起点，
        行为和以前完全一样。
        """
        if self._track is None:
            return False
        if modifiers & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        ):
            return False
        column = self._table.columnAt(point.x())
        if column == COL_ROLE:
            pass
        elif column == COL_LAYOUT and not self._title_mode:
            pass
        else:
            return False
        display_row = self._table.rowAt(point.y())
        if display_row < 0:
            return False
        track_rows = self._track_rows_for_presentation_row(display_row)
        if not track_rows:
            return False
        selected = self._selected_track_rows()
        # 只有"点在已选中的多行里"才需要特殊对待；单行还是走原来的路。
        if len(selected) <= 1 or track_rows[0] not in selected:
            return False
        track_row = track_rows[0]
        self.rowClicked.emit(track_row)
        # 菜单不能在事件派发中途 exec —— 等这一拍走完再弹。
        QTimer.singleShot(
            0,
            lambda: (
                self._show_role_picker(track_row)
                if column == COL_ROLE
                else self._show_layout_picker(track_row, display_row)
            ),
        )
        return True

    def _selected_track_rows(self) -> list[int]:
        """当前选中的歌词行（按 track 下标去重）。"""
        display_rows = sorted({item.row() for item in self._table.selectedItems()})
        return list(
            dict.fromkeys(
                track_row
                for display_row in display_rows
                for track_row in self._track_rows_for_presentation_row(display_row)
            )
        )

    def _picker_target_rows(self, track_row: int) -> list[int]:
        """单击「角色 / 布局」单元格时，这一下要作用到哪几行。

        点的是**已选中**的行 → 整个选区一起改（多选批量的入口）；点的是选区外的行
        → 只改它自己，和以前一样，否则"点一行却改了别处"会很怪。
        """
        rows = self._selected_track_rows()
        return rows if track_row in rows else [track_row]

    def _show_role_picker(self, row: int) -> None:
        if self._track is None or not 0 <= row < len(self._track.lines):
            return
        line = self._track.lines[row]
        if line.is_blank or not line.chars:
            return
        rows = self._picker_target_rows(row)
        menu = _StableRoundMenu(parent=self._table)
        current_roles = {
            _dominant_role(self._track.lines[r])
            for r in rows
            if r < len(self._track.lines)
        }
        current = next(iter(current_roles)) if len(current_roles) == 1 else None
        mixed = len(current_roles) > 1 or any(
            _line_role_mixed(self._track.lines[r])
            for r in rows
            if r < len(self._track.lines)
        )
        default_text = t("标题默认") if self._title_mode else t(_DEFAULT_ROLE_TEXT)
        default_swatch = TITLE_SCHEME_NAME if self._title_mode else ""
        choices = [(default_text, "", default_swatch)] + [
            (name, name, name) for name in self._role_options
        ]
        if len(rows) > 1:
            scope = Action(t("应用到所选 {rows} 行", rows=len(rows)), menu)
            scope.setEnabled(False)
            menu.addAction(scope)
            menu.addSeparator()
        for display, name, swatch_name in choices:
            action = Action(
                _swatch_icon(self._swatch_state_for(swatch_name)),
                display,
                menu,
            )
            action.setCheckable(True)
            action.setChecked(not mixed and current == name)
            action.triggered.connect(
                lambda _checked=False, value=name, rs=list(rows): (
                    self._request_role_change(rs, value)
                )
            )
            menu.addAction(action)
        display_row = self._display_row_for_track_line(row)
        if display_row is None:
            return
        item = self._table.item(display_row, COL_ROLE)
        if item is None:
            return
        rect = self._table.visualItemRect(item)
        popup_pos = self._table.viewport().mapToGlobal(
            QPoint(rect.left(), rect.bottom() + 1)
        )
        menu.exec(popup_pos)

    def _show_layout_picker(self, track_row: int, display_row: int) -> None:
        if self._track is None:
            return
        rows = self._picker_target_rows(track_row)
        # 容量按**选区里最大的那一页**判断，和右键菜单同一套口径 —— 否则会放出一个
        # 装不下其它选中页的布局。
        page_counts: list[int] = []
        if self._resolved_page_plan is not None:
            page_indices = {
                line.global_page_index
                for row in rows
                for line in [self._resolved_page_plan.line_for_track_index(row)]
                if line is not None
            }
            page_counts = [
                self._resolved_page_plan.pages[index].line_count
                for index in page_indices
            ]
        page_rows = max(page_counts, default=1)
        current_indices = {
            int(getattr(self._track.lines[row], "layout_index", 0) or 0)
            for row in rows
            if row < len(self._track.lines)
        }
        menu = _StableRoundMenu(parent=self._table)
        if len(rows) > 1:
            scope = Action(t("应用到所选 {rows} 行", rows=len(rows)), menu)
            scope.setEnabled(False)
            menu.addAction(scope)
            if len(current_indices) > 1:
                mixed = Action(t("当前：多个布局"), menu)
                mixed.setEnabled(False)
                menu.addAction(mixed)
            menu.addSeparator()
        names = [layout_display_name(self._style, "default")] + [
            layout.name for layout in self._style.layouts
        ]
        for index, name in enumerate(names):
            action = Action(name, menu)
            action.setCheckable(True)
            action.setChecked(len(current_indices) == 1 and index in current_indices)
            layout_id = (
                "default"
                if index == 0
                else self._style.layouts[index - 1].layout_id
            )
            if layout_capacity(self._style, layout_id) < page_rows:
                action.setEnabled(False)
                action.setToolTip(
                    t("所选页面最多有 {page_rows} 行，此布局无法容纳。", page_rows=page_rows)
                    if len(rows) > 1
                    else t("当前页面有 {page_rows} 行，此布局无法容纳。", page_rows=page_rows)
                )
            action.triggered.connect(
                lambda _checked=False, idx=index, rs=list(rows): (
                    self.layoutChangeRequested.emit(rs, idx)
                )
            )
            menu.addAction(action)
        item = self._table.item(display_row, COL_LAYOUT)
        if item is None:
            return
        rect = self._table.visualItemRect(item)
        menu.exec(
            self._table.viewport().mapToGlobal(
                QPoint(rect.left(), rect.bottom() + 1)
            )
        )

    def _on_cell_double_clicked(self, row: int, column: int) -> None:
        if column not in (COL_EFFECT, COL_CONTENT) or self._track is None:
            return
        track_rows = self._track_rows_for_presentation_row(row)
        if not track_rows:
            return
        track_row = track_rows[0]
        line = self._track.lines[track_row]
        if line.is_blank or not line.chars:
            return
        if column == COL_EFFECT and not self._title_mode:
            self._edit_animation_rows([track_row])
        elif column == COL_CONTENT:
            self._edit_char_roles(track_row)

    def _edit_animation_rows(self, rows: list[int]) -> None:
        if self._track is None or not rows:
            return
        valid_rows = [row for row in rows if 0 <= row < len(self._track.lines)]
        if not valid_rows:
            return
        lines = [self._track.lines[row] for row in valid_rows]
        first = lines[0].animation_override

        def uniform(getter, default):
            # 多行混合没有「不修改」档可显示：回退中性档（跟随默认/正向）。
            values = [getter(line) for line in lines]
            return (
                values[0]
                if all(value == values[0] for value in values)
                else default
            )

        dialog = _LineAnimationDialog(
            self._style,
            first,
            self,
            post_filter=lines[0].post_filter_override,
            mixed_post_filters=any(line.post_filter_override != lines[0].post_filter_override for line in lines),
            wipe_reverse=uniform(lambda line: line.wipe_reverse, False),
            volume_host=uniform(lambda line: line.volume_head_override, None),
            lit_host=uniform(lambda line: line.lit_head_override, None),
            scanline_host=uniform(
                lambda line: (
                    None
                    if line.animation_override is None
                    else line.animation_override.scanline_enabled
                ),
                None,
            ),
        )
        track = self._track
        source = self.current_source_index()
        filters = dialog._post_filter

        def animation_values():
            return (dialog.animation_override(), dialog.volume_host_value(),
                    dialog.lit_host_value(), dialog.wipe_reverse_value())

        before = animation_values()
        filter_before = (filters.mode.currentData(), filters.value())

        def apply_changes():
            nonlocal before, filter_before
            # 弹窗允许操作主窗口。换源或重排行后不能把旧行号应用到新内容。
            if (self._track is not track or self.current_source_index() != source or self._title_mode
                    or any(row >= len(track.lines) or track.lines[row] is not line
                           for row, line in zip(valid_rows, lines))):
                dialog.reject()
                return
            values = animation_values()
            filter_mode, post_filter = filters.mode.currentData(), filters.value()
            filter_changed = filter_mode != "keep" and (filter_mode, post_filter) != filter_before
            editing_filter = filter_changed or dialog._pages.currentWidget() is filters
            if filter_changed:
                self.postFilterOverrideRequested.emit(valid_rows, post_filter)
            # 只调后期时保留每行原有的动画与开关；动画页仍支持统一选中行。
            signals = (self.animationOverrideRequested, self.volumeHostRequested,
                       self.litHostRequested, self.wipeReverseRequested)
            for signal, value, previous in zip(signals, values, before):
                if not editing_filter or value != previous:
                    signal.emit(valid_rows, value)
            before = values
            filter_before = (filter_mode, post_filter)

        dialog.apply_button.clicked.connect(apply_changes)
        try:
            dialog.exec()
        finally:
            _release_dialog(dialog)

    def _edit_char_roles(self, row: int) -> None:
        """打开行内逐字符角色编辑器，确定后按整行标签列表发给宿主。"""
        if self._title_mode:
            self.titleEditRequested.emit()
        if self._track is None or not 0 <= row < len(self._track.lines):
            return
        line = self._track.lines[row]
        if line.is_blank or not line.chars:
            return
        guide = line.guide_symbol
        replacement_count = guide_symbol_replacement_count(line)
        if replacement_count:
            # 行首标记替换：替换区芯片并入正文序列（保留原字符文本，可再
            # 替换 / 还原）；只有「不占字符」的行前插入式导唱符才是保护前缀。
            texts = [ch.text for ch in line.chars]
            labels = [ch.role_label for ch in line.chars]
            vector_symbols = [
                line.inline_guide_symbols.get(index) or guide
                if index < replacement_count
                else line.inline_guide_symbols.get(index)
                for index in range(len(line.chars))
            ]
            original_vectors = list(vector_symbols)
            protected_count = 0
            guide_count = replacement_count
        else:
            visible_chars = line.chars[replacement_count:]
            texts = [ch.text for ch in visible_chars]
            labels = [ch.role_label for ch in visible_chars]
            vector_symbols = [
                line.inline_guide_symbols.get(index)
                for index in range(replacement_count, len(line.chars))
            ]
            original_vectors = list(vector_symbols)
            guide_count = 0
            if guide is not None:
                guide_count = max(int(guide.count), 1)
                texts[0:0] = ["导"] * guide_count
                labels[0:0] = list(guide_symbol_role_labels(guide))
                vector_symbols[0:0] = [guide] * guide_count
            protected_count = guide_count
        dialog = _CharRoleDialog(
            row,
            texts,
            labels,
            list(self._role_options),
            self._style,
            self,
            default_role_text="标题默认" if self._title_mode else _DEFAULT_ROLE_TEXT,
            default_swatch_role=TITLE_SCHEME_NAME if self._title_mode else "",
            vector_symbols=vector_symbols,
            protected_prefix_count=protected_count,
            allow_svg_replacement=True,
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            labels = dialog.char_labels()
            vectors = dialog.char_vector_symbols()
        finally:
            _release_dialog(dialog)
        if replacement_count:
            # 全序列模式：guide_labels=None 标记，labels/vectors 对齐全部源字符。
            if vectors != original_vectors:
                self.inlineCharEditChanged.emit(row, None, labels, vectors)
                return
            guide_labels = labels[:replacement_count]
            char_labels = labels[replacement_count:]
            if guide_labels == list(guide_symbol_role_labels(guide)) and char_labels == [
                ch.role_label for ch in line.chars[replacement_count:]
            ]:
                return
            self.guideCharRolesChanged.emit(row, guide_labels, char_labels)
            return
        guide_labels = labels[:guide_count] if guide is not None else None
        char_labels = labels[guide_count:]
        char_vectors = vectors[guide_count:]
        if char_vectors != original_vectors:
            self.inlineCharEditChanged.emit(
                row, guide_labels, char_labels, char_vectors
            )
            return
        if guide is not None:
            if guide_labels == list(guide_symbol_role_labels(guide)) and char_labels == [
                ch.role_label for ch in line.chars[replacement_count:]
            ]:
                return
            self.guideCharRolesChanged.emit(row, guide_labels, char_labels)
            return
        if labels == [ch.role_label for ch in line.chars]:
            return
        self.charRolesChanged.emit(row, labels)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != COL_ROLE:
            return
        role_name = str(item.data(Qt.ItemDataRole.UserRole) or "")
        display_row = item.row()
        rows = self._track_rows_for_presentation_row(display_row)
        if not rows:
            return
        row = rows[0]
        # 混合行整行覆盖前确认，避免误抹掉行内逐字符分配。
        if (
            self._track is not None
            and 0 <= row < len(self._track.lines)
            and _line_role_mixed(self._track.lines[row])
        ):
            display = role_name if role_name else (
                t("标题默认") if self._title_mode else t(_DEFAULT_ROLE_TEXT)
            )
            confirmed = fluent_question(
                self,
                t("整行覆盖角色"),
                t("该行包含逐字符角色分配，确定整行覆盖为“{display}”吗？", display=display),
                yes_text=t("覆盖"),
                no_text=t("取消"),
                default_cancel=True,
            )
            if not confirmed:
                # 还原显示为混合态（数据未写回，行内标签保持原样）
                self._refresh_presentation(rows=[display_row])
                return
        self.roleChanged.emit(row, role_name)

    def _style_for_state(self, state: str, p) -> tuple[str, int, str, str, int]:
        # 载入后表格铺满面板：去边框、去圆角；空态 / 拖拽态沿用基类
        if state == "populated":
            return "transparent", 0, "solid", p.card_bg, 0
        return super()._style_for_state(state, p)


def _dominant_role(line) -> str:
    """返回本行出现次数最多的角色标签；无角色时返回空字符串。"""
    roles = []
    if line.guide_symbol is not None:
        roles.extend(
            label for label in guide_symbol_role_labels(line.guide_symbol) if label
        )
    roles.extend(ch.role_label for ch in line_visible_chars(line) if ch.role_label)
    if not roles:
        return ""
    return Counter(roles).most_common(1)[0][0]
