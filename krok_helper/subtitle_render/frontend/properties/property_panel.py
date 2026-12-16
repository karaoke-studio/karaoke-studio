"""右侧字幕属性面板。

窄侧栏里不要使用横向表单布局：标签和输入框会互相挤压，尤其是
字体选择框。这里采用工具软件常见的分组卡片 + 垂直字段，保证
280-320px 宽度下没有横向溢出。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
import logging
import math
from pathlib import Path
from typing import Any, Callable, Generator, Optional, Sequence

from ..render_text import render_text
from krok_helper.localization import bind_text, refresh_bound_text
from .text import PropertyDialog, add_choice, bind, caption, icon_tip, t

from PyQt6.QtCore import (
    QEvent,
    QPoint,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontDatabase,
    QIcon,
    QImage,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWIDGETSIZE_MAX,
)
from qfluentwidgets import (
    FlowLayout,
    Action,
    BodyLabel as FluentBodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox as FluentComboBox,
    FluentIcon as FIF,
    IndeterminateProgressBar,
    InfoBar,
    LineEdit as FluentLineEdit,
    ListWidget as FluentListWidget,
    PrimaryPushButton,
    PushButton as FluentPushButton,
    RadioButton,
    RoundMenu,
    ScrollArea as FluentScrollArea,
    SpinBox as FluentSpinBox,
    ToolButton as FluentToolButton,
    TransparentToolButton as FluentTransparentToolButton,
)
from krok_helper.qfluent_compat import dialog_actions, dialog_layout, install_fluent_tooltip
from krok_helper.subtitle_render.frontend.properties.controls.order_menu import OrderableComboBox
from krok_helper.subtitle_render.frontend.properties.controls.role_target import (
    RoleTargetComboBox, RoleTargetStrip,
)
from krok_helper.subtitle_render.frontend.widgets.role_colors import (
    role_swatch_icon, role_swatch_state, scheme_swatch_color,
)
from krok_helper.subtitle_render.frontend.properties.controls.effects_card_locator import EffectsCardTabs
from krok_helper.subtitle_render.frontend.properties.controls.page_navigation import (
    PropertyPageNavigation,
    PropertyNavigationScrollArea,
    PropertyNavigationScrollButton,
)

from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.band_presets import (
    band_preset,
    preset_id_for_image,
    resolve_band_render_image,
)
from krok_helper.subtitle_render.engine.render.band_assets import (
    band_artwork,
    band_spec,
)
from krok_helper.subtitle_render.engine.fx.scanline_image_asset import (
    scanline_image_available,
)
from krok_helper.subtitle_render.domain.paint import (
    MATERIAL_KINDS,
    STATIC_MATERIAL_KINDS,
    ColorLayerKey,
    ColorStateKey,
    KaraokeColors,
    PaintFill,
    effective_gradient_angle_deg,
)
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (
    dont_ask_active,
    fluent_button_row,
    fluent_choice,
    fluent_confirm_dont_ask,
    fluent_get_editable_choice,
    fluent_get_multiple,
    fluent_get_text,
    fluent_info,
    fluent_question,
    fluent_role_delete_dialog,
    fluent_warning,
)
from krok_helper.subtitle_render.frontend.properties.pages.registry import (
    PROPERTY_PAGE_SPECS,
    build_property_pages,
    finish_construction,
    iter_property_pages,
    property_page_index,
)
from krok_helper.subtitle_render.frontend.properties.pages.rolls import (
    RollsPropertyPageBuilder,
)
from krok_helper.subtitle_render.domain.roll import (
    ROLL_MAIN_TRANSITION_NONE,
    ROLL_SELF_TRANSITION_NONE,
    RollSegmentConfig,
    format_roll_source_duration,
    roll_config_with_defaults,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    _ALIGN_SEGMENT_OPTIONS,
    _POSITION_SEGMENT_OPTIONS,
    _GlyphSegment,
    _LayoutSchematic,
    _SchematicBoard,
    ResponsiveFieldGrid as _ResponsiveFieldGrid,
    ResponsivePropertyPair as _ResponsivePropertyPair,
    ResponsiveRoleHeader as _ResponsiveRoleHeader,
    compact_property_control as _compact_control,
    inline_property_section as _inline_section,
    plain_property_card as _plain_card,
    property_field as _field,
    property_section as _section,
    property_section_pair as _section_pair,
)
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    DynamicStackedWidget as _DynamicStackedWidget,
    GrowingPlainTextEdit as _GrowingPlainTextEdit,
    NoWheelSpinBox as _NoWheelSpinBox,
    TimecodeEdit,
    WheelFocusedDoubleSpinBox,
    WheelFocusedComboBox as _WheelFocusedComboBox,
    WheelFocusedFontComboBox,
    WheelFocusedSpinBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.font_preview import (
    _FontPreviewWidget,
    _FontSampleCanvas,
)
from krok_helper.subtitle_render.frontend.properties.pages.background import (
    BACKGROUND_KIND_PAGES,
    BackgroundPropertyPageBuilder,
)
from krok_helper.subtitle_render.frontend.properties.pages.effects import (
    EffectsPropertyPageBuilder,
    FX_PARTICLE_COLOR_MODE_OPTIONS,
    PARTICLE_TARGET_FIELDS,
    SCANLINE_PARTICLE_COLOR_MODE_OPTIONS,
)
from krok_helper.subtitle_render.frontend.properties.pages.layout import (
    LayoutPropertyPageBuilder,
)
from krok_helper.subtitle_render.frontend.properties.roles.page import (
    RolePropertyPageBuilder,
)
from krok_helper.subtitle_render.frontend.properties.roles.font import (
    RoleFontSettingsPageBuilder,
)
from krok_helper.subtitle_render.frontend.properties.roles.color import (
    RoleColorPropertyPageBuilder,
)
from krok_helper.subtitle_render.frontend.properties.roles.fills import (
    GradientStopsEditor,
    RoleFillPagesBuilder,
    _GradientStopsPasteDialog,
    _gradient_stops,
    _gradient_stops_from_json,
    _gradient_stops_to_json,
    _normalize_gradient_stops,
    _normalized_stop_position,
    _split_stops,
)
from krok_helper.subtitle_render.frontend.properties.controls.widgets import (
    ClickableRow as _ClickableRow,
    CollapsibleSection,
    FolderTabPanel as _FolderTabPanel,
    LineBandCapPreview,
    PillSelector as _PillSelector,
    SubGroup as _SubGroup,
    ToggleSwitch,
    subgroup_label as _subgroup_label,
)
from krok_helper.subtitle_render.frontend.properties.pages.title import (
    TitleCard,
    TitlePropertyPageBuilder,
)
from krok_helper.subtitle_render.frontend.properties.pages.timing import (
    TimingPropertyPageBuilder,
)
from krok_helper.subtitle_render.frontend import SUBTITLE_RENDER_ASSET_DIR
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed, themed_container
from krok_helper.subtitle_render.n3.font_catalog import (
    canonicalize_n3_font_family,
    n3_font_families,
)
from krok_helper.subtitle_render.domain.models import (
    N3_FONT_INHERITANCE_FIELDS,
    PRESET_REFERENCE_HEIGHT,
    clamp_particle_speed_pct,
    ensure_page_layout_defaults,
    RUBY_DECORATION_OVERRIDE_FIELDS,
    StylePreset,
    SubtitleStyleScheme,
    Style,
    StyleTimingConfig,
    SCANLINE_GLOBAL_ROLE_KEY,
    scanline_base_px_from_output,
    scanline_px_for_output,
    signal_offset_base_px_from_output,
    signal_offset_px_for_output,
    TITLE_SCHEME_NAME,
    TitleOverlay,
    TitleTimeWindow,
    TRACK_TIMING_FIELDS,
    ZOOM_PULSE_PEAK_PCT_DEFAULT,
    clamp_zoom_pulse_peak_pct,
    effective_karaoke_animation,
    layout_capacity,
    layout_display_name,
    LYRICS_LAYOUT_CHAR_FIELDS,
    effective_ruby_font_size_px,
    effective_ruby_latin_font_size_px,
    materialize_ruby_decoration_changes,
    normalize_ruby_font_size_pct,
    resolve_lit_appearance,
    resolve_lit_bpm_timing,
    resolve_volume_appearance,
)
from krok_helper.subtitle_render.settings.effect_presets import (
    EffectPreset,
    InMemoryEffectPresetLibrary,
    apply_effect_blocks,
    capture_effect_blocks,
    localize_effect_images,
    missing_preset_images,
    missing_preset_roles,
    new_effect_preset_id,
    remove_effect_preset_assets,
    upsert_effect_preset_rows,
)
from krok_helper.subtitle_render.settings.layout_presets import (
    layout_order_keys, merge_layout_order, ordered_layout_indices,
)
from krok_helper.subtitle_render.settings.property_controllers import (
    _BUILTIN_LAYOUT_PRESET_IDS,
    LayoutCatalogController,
    PropertyStyleController,
    RoleSchemeController,
    SCHEME_FIELDS as _SCHEME_FIELDS,
    SCHEME_ONLY_FIELDS as _SCHEME_ONLY_FIELDS,
    TitleOverlaysController,
    normalize_decoration_kind as _normalize_decoration_kind,
    normalize_entry_animation as _normalize_entry_animation,
    normalize_exit_animation as _normalize_exit_animation,
    normalize_horizontal_align as _normalize_horizontal_align,
    normalize_horizontal_layout as _normalize_horizontal_layout,
    normalize_karaoke_animation as _normalize_karaoke_animation,
    normalize_line_position as _normalize_line_position,
    normalize_lit_style as _normalize_lit_style,
    normalize_lit_transition_mode as _normalize_lit_transition_mode,
    normalize_viewport_align as _normalize_viewport_align,
)
from krok_helper.subtitle_render.settings.screen import (
    PAR_OPTIONS,
    SCREEN_FPS_OPTIONS,
    SCREEN_PRESETS,
    ScreenPreset,
    ScreenSettings,
    match_screen_preset_key,
    screen_settings_from_dict,
    screen_settings_to_dict,
)
from krok_helper.subtitle_render.engine.timing.timecode import format_timecode_ms, parse_timecode_ms
from krok_helper.subtitle_render.engine.style.style_semantics import (
    auto_appearance_basis,
    style_for_role,
)
from krok_helper.subtitle_render.engine.style.title_semantics import resolve_title_timing
from krok_helper.subtitle_render.engine.text.font_weight import (
    canonical_family,
    physical_weight_styles,
    resolve_weight_plan,
)
from krok_helper.subtitle_render.engine.text.font_capabilities import (
    capabilities_generation,
)

_GLOBAL_SCHEME_KEY = "global"
_CUSTOM_SCHEME_PREFIX = "custom:"

#: 删除角色确认框的「本次运行内不再提醒」开关。
#: 只活在进程内：重启应用后恢复逐次确认，不写入任何设置文件。
_ROLE_DELETE_CONFIRM_SUPPRESSED = False

#: 主文字装饰字段 → 注音覆盖槽。注音独立模式下装饰编辑写右侧槽位；
#: ``None`` 表示未设定（渲染时按主文字值 × 注音字号比例回退）。
_RUBY_DECORATION_SLOTS = {
    "decoration_kind": "ruby_decoration_kind",
    "decoration_kind_before": "ruby_decoration_kind_before",
    "glow_radius_px": "ruby_glow_radius_px",
    "glow_before_radius_px": "ruby_glow_before_radius_px",
    "glow_after_radius_px": "ruby_glow_after_radius_px",
    "glow_concentration_level": "ruby_glow_concentration_level",
    "glow_before_concentration_level": "ruby_glow_before_concentration_level",
    "shadow_offset_x": "ruby_shadow_offset_x",
    "shadow_offset_y": "ruby_shadow_offset_y",
    "shadow_before_offset_x": "ruby_shadow_before_offset_x",
    "shadow_before_offset_y": "ruby_shadow_before_offset_y",
    "shadow_blur_px": "ruby_shadow_blur_px",
    "shadow_spread_px": "ruby_shadow_spread_px",
}
#: 主文字装饰字段 → 对应的走字前槽位（用于「同步」路由）。
_DECORATION_BEFORE_SLOTS = {
    "decoration_kind": "decoration_kind_before",
    "glow_concentration_level": "glow_before_concentration_level",
    "shadow_offset_x": "shadow_before_offset_x",
    "shadow_offset_y": "shadow_before_offset_y",
}
EDIT_COMMIT_DEBOUNCE_MS = 200
"""数值框 / 标题文字「还在连打」的判定窗口。

停手这么久才把编辑提交给宿主（重建预览、写撤销栈、标脏）。

这个值曾经被抬到 400ms，理由是「每次提交都很贵，少触发几次」。那个前提已经
不成立——提交路径本身快了一个数量级——而它的代价是：用户改完一个值，要先干
等这么久预览才开始动。等待期间界面本来就不好用，再往前加一段纯粹的空等只会
更难受。降回 200ms：仍然覆盖得住正常打字的字符间隔，又不显眼。
"""
_FONT_SIZE_MAX_PX = 4096
_LAYOUT_SIZE_MAX_PX = 16_384
_FILL_MODE_ICON_DIR = SUBTITLE_RENDER_ASSET_DIR / "fill_modes"
_COLOR_STATE_SWAP_ICON = SUBTITLE_RENDER_ASSET_DIR / "swap-colors.svg"
_AUTO_ROLE_COLORS = (
    "#FF5A6F",
    "#00A6FF",
    "#FFCC00",
    "#22C55E",
    "#A855F7",
    "#F97316",
    "#14B8A6",
    "#EC4899",
)
_DEFAULT_FONT_WEIGHTS = (400, 500, 600, 700, 800, 900)
_SCHEME_HELP = (
    "选择要编辑哪一套样式。\n"
    "「全局默认」：所有字幕的基础样式，角色方案里没单独设置的属性都沿用它。\n"
    "「标题」：标题文字专用的样式（在「标题」页开启标题后生效），"
    "不参与歌词分色。\n"
    "其余条目：角色方案。通过歌词列表「角色」列、逐字符分配或"
    "「自动识别和声」把角色分给文字后，这些文字就按对应方案渲染。\n"
    "在下拉菜单中拖动角色即可调整顺序。"
)
_FONT_WEIGHT_LABELS = {
    100: "极细",
    200: "特细",
    300: "细体",
    400: "常规",
    500: "中等",
    600: "半粗",
    700: "粗体",
    800: "特粗",
    900: "黑体",
}
_FONT_CARD_FIELDS: tuple[str, ...] = (
    # 主文字·日文
    "font_family",
    "font_size_px",
    "font_weight",
    "italic",
    "stroke_width_px",
    "stroke2_enabled",
    "stroke2_width_px",
    # 主文字·英数
    "font_family_latin",
    "latin_font_size_px",
    "latin_font_weight",
    "latin_font_stretch_pct",
    "latin_italic",
    "latin_stroke_width_px",
    "latin_stroke2_enabled",
    "latin_stroke2_width_px",
    # 注音·日文
    "ruby_font_family",
    "ruby_font_size_px",
    "ruby_font_size_pct",
    "ruby_font_weight",
    "ruby_italic",
    "ruby_stroke_width_px",
    "ruby_stroke2_enabled",
    "ruby_stroke2_width_px",
    # 注音·英数
    "ruby_font_family_latin",
    "ruby_latin_font_size_px",
    "ruby_latin_font_size_pct",
    "ruby_latin_font_weight",
    "ruby_latin_font_stretch_pct",
    "ruby_latin_italic",
    "ruby_latin_stroke_width_px",
    "ruby_latin_stroke2_enabled",
    "ruby_latin_stroke2_width_px",
)
"""字体卡四个槽页面（主文字/注音 × 日文/英数）内的全部属性字段。

「应用到其他角色」只搬这些；斜体已按槽纳入各页面一起搬，参与注音高度
计算与配色等卡外项不动。
"""

# ── 方案控件分组同步的字段分类（批次1 局部减负）────────────────────────
# _sync_subtitle_scheme_controls 按这三组拆分；_update_style 只同步实际
# 受影响的组，改字号不再连带刷配色/填充，改颜色不再连带刷字体下拉。
_FONT_SYNC_FIELDS = frozenset({
    "font_family", "font_family_latin",
    "font_size_px", "latin_font_size_px",
    "latin_font_stretch_pct",
    "font_weight", "latin_font_weight",
    "ruby_font_family", "ruby_font_family_latin",
    "ruby_font_size_px", "ruby_font_size_pct", "ruby_latin_font_size_px",
    "ruby_latin_font_size_pct",
    "ruby_latin_font_stretch_pct",
    "ruby_font_weight", "ruby_latin_font_weight",
    "italic", "latin_italic", "ruby_italic", "ruby_latin_italic",
    "affects_ruby_anchor",
    "ruby_font_follow_main",
})
_STROKE_SYNC_FIELDS = frozenset({
    field for field in _FONT_CARD_FIELDS
    if "stroke" in field
})
# 排版参数与注音间距：不在字体/描边/配色任何一组的同步范围内，也没有
# 归入配色组的依据——按保守规则全量同步，不做无依据的分组。
_LAYOUT_ONLY_SYNC_FIELDS = frozenset({
    "letter_spacing_px",
    "space_width_percent",
    "allow_biting",
    "ruby_gap_px",
})


def _available_font_weights(family: str) -> tuple[int, ...]:
    """Return the distinct weights Qt can actually resolve for a font family.

    经 font_weight 的规范名换算（选择器存储的是本地化显示名，直查
    styles() 会落空），物理字重列不全会让下拉缺真实档。
    """
    faces = physical_weight_styles(canonical_family(str(family)))
    normalized = tuple(weight for weight, _name in faces)
    # Missing project fonts and headless Qt platforms expose no style metadata.
    # Keep the legacy choices in that case instead of forcing an arbitrary value.
    return normalized or _DEFAULT_FONT_WEIGHTS


def _font_weight_label(weight: int) -> str:
    label = _FONT_WEIGHT_LABELS.get(int(weight), "字重")
    return t("{weight} {value}", weight=t(label), value=int(weight))


# 标准字重预设：与真实字重（含可变字体命名实例）合并成完整选项表。
_FONT_WEIGHT_PRESETS = (100, 200, 300, 400, 500, 600, 700, 800, 900)
# 这些 style 名与中文字重标签同义，追加到选项里只会重复。
_GENERIC_FONT_STYLE_NAMES = frozenset({
    "regular", "bold", "italic", "oblique", "light", "medium", "semibold",
    "semilight", "black", "thin", "extralight", "extrabold", "heavy", "normal",
})


_FONT_WEIGHT_ITEMS_CACHE: dict[tuple[int, str], tuple[tuple[int, str], ...]] = {}


def _font_weight_combo_items(family: str) -> tuple[tuple[int, str], ...]:
    """字重下拉选项：标准预设 ∪ 该字体的真实字重，非原生档标注。

    标注口径与渲染端统一解析器（``engine.text.font_weight``）一致：
    可变字体轴内=真实插值（不标）、轴下限之下=「越界」（钳制到端
    点）、凡比基 face 重的缺档=「模拟」（统一公式的轮廓膨胀放大）。
    真实字重额外带命名实例名（如 425 · R）。

    结果按 (字体库代际, 字体族) 缓存：字体装卸 / 同名字体替换会推进
    capabilities_generation()，缓存自动失效；同代际内四个槽位与高频
    样式编辑直接复用，跳过逐字重解析。
    """
    key = (capabilities_generation(), str(family))
    cached = _FONT_WEIGHT_ITEMS_CACHE.get(key)
    if cached is not None:
        return cached
    physical = _available_font_weights(family)
    style_names = dict(physical_weight_styles(family))
    weights = sorted(set(_FONT_WEIGHT_PRESETS) | set(physical))
    items: list[tuple[int, str]] = []
    for weight in weights:
        label = _font_weight_label(weight)
        style = style_names.get(weight)
        if style is not None and style.casefold() not in _GENERIC_FONT_STYLE_NAMES:
            label = t("{label} · {style}", label=label, style=style)
        mark = resolve_weight_plan(str(family), weight).mark
        if mark:
            label = t("{label}（{mark}）", label=label, mark=t(mark))
        items.append((weight, label))
    result = tuple(items)
    if len(_FONT_WEIGHT_ITEMS_CACHE) > 64:
        # 有界缓存：只在字体库代际推进或字体族名很多时增长，正常会话远小于此。
        _FONT_WEIGHT_ITEMS_CACHE.clear()
    _FONT_WEIGHT_ITEMS_CACHE[key] = result
    return result


_LIT_FIELDS = {
    "lit_enabled",
    "volume_enabled",
    "lit_style",
    "lit_image_path",
    "lit_number",
    "lit_size",
    "lit_appearance_mode",
    "lit_role_name",
    "lit_auto_size_ratio_pct",
    "lit_offset_x",
    "lit_offset_y",
    "lit_tracking",
    "lit_fill_color",
    "lit_stroke_color",
    "lit_stroke_width",
    "lit_stroke_soften",
    "lit_opacity_pct",
    "lit_edge_brightness_pct",
    "lit_shadow",
    "lit_time_offset_ms",
    "lit_waiting_time_ms",
    "lit_transition_mode",
    "lit_transition_ratio_pct",
    "lit_transition_angle_deg",
    "lit_transition_distance",
    "signals_duration_ms",
    "lit_bpm_enabled",
    "lit_bpm",
    "volume_duration_ms",
    "volume_waiting_time_ms",
    "volume_time_offset_ms",
    "volume_appearance_mode",
    "volume_role_name",
    "volume_auto_size_ratio_pct",
    "volume_auto_column_ratio_pct",
    "volume_stroke_width",
    "volume_opacity_pct",
    "volume_size",
    "volume_offset_x",
    "volume_offset_y",
    "volume_column_width",
    "volume_column_count",
    "volume_column_spacing",
    "volume_align",
    "volume_ratio",
    "volume_fill_color",
    "volume_stroke_color",
    "volume_overlay_fill_color",
    "volume_overlay_stroke_color",
    "volume_flash_times",
    "volume_flash_duration_ratio",
    "volume_transition_ratio_pct",
}


def line_band_preview_pixmap(
    style: Style,
    output_height: int = 1080,
    max_width: int = 420,
) -> QPixmap:
    """切割检查预览：**整张原图** + 两条分割线，正好分成左/中/右。

    用户口径（2026-10-24）：卡片上半区就是原图本身，分割线按端点位置切出
    左/中/右三块；真实效果由下方「真实预览」实时显示。
    """
    _ = output_height
    width = max(int(max_width), 120)
    image = QPixmap(width, 72)
    image.fill(QColor("#242A33"))
    painter = QPainter(image)
    try:
        cell = 10
        height = image.height()
        painter.fillRect(0, 0, width, height, QColor("#3A414C"))
        for row in range(0, height, cell):
            for col in range(0, width, cell):
                if (row // cell + col // cell) % 2 == 0:
                    painter.fillRect(col, row, cell, cell, QColor("#2B313A"))
        spec = band_spec(style)
        artwork = band_artwork(spec) if spec is not None else None
        if spec is None or artwork is None:
            painter.setPen(QColor("#8A8F98"))
            painter.drawText(
                image.rect(), Qt.AlignmentFlag.AlignCenter, t("未选择图片")
            )
            return image
        art_w = max(float(artwork.width()), 1.0)
        art_h = max(float(artwork.height()), 1.0)
        # 原图整体等比缩到卡片宽度（宽高比很大时就是一条细带，但端点比例
        # 才是要检查的东西）。
        # 原图宽高比极大（4446x240），等比缩到卡片宽只有 20 多 px 高；纵向
        # 铺满卡片、横向仍压满，保证分隔线位置准确且图案看得见。
        draw_w = float(width)
        draw_h = float(height)
        painter.drawImage(
            QRectF(0.0, 0.0, draw_w, draw_h), artwork
        )
        scale = draw_w / art_w
        cap_left = min(float(spec.cap_left) * scale, draw_w)
        cap_right = min(float(spec.cap_right) * scale, draw_w)
        pen = QPen(QColor(255, 196, 64, 240))
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        for x in (cap_left, draw_w - cap_right):
            painter.drawLine(int(x), 0, int(x), height)
        label_font = painter.font()
        label_font.setPixelSize(10)
        painter.setFont(label_font)
        painter.setPen(QColor(255, 196, 64, 240))
        segments = (
            (0, int(cap_left), t("左 {size}", size=int(spec.cap_left))),
            (
                int(cap_left),
                int(draw_w - cap_right),
                t("中 {size}", size=int(max(art_w - spec.cap_left - spec.cap_right, 0))),
            ),
            (int(draw_w - cap_right), int(draw_w), t("右 {size}", size=int(spec.cap_right))),
        )
        for left, right, text in segments:
            if right - left <= 2:
                continue
            painter.drawText(
                QRect(left + 2, 1, max(right - left - 4, 10), 12),
                Qt.AlignmentFlag.AlignLeft,
                text,
            )
    finally:
        painter.end()
    return image

# 行背景带控件回填的字段集合：选预设/上传图会一次改多个字段（并顺手开总
# 开关），这些改动必须立即回显到卡片，宿主回流 set_style 走等值快路径不会
# 补这次同步。
_LINE_BAND_FIELDS = {
    "line_band_enabled",
    "line_band_image",
    "line_band_dynamic_notes_enabled",
    "line_band_static_notes_enabled",
    "line_band_fill_mode",
    "line_band_cap_left_px",
    "line_band_cap_right_px",
    "line_band_mid_mode",
    "line_band_pad_top_px",
    "line_band_pad_bottom_px",
    "line_band_pad_left_px",
    "line_band_pad_right_px",
    "line_band_include_ruby",
    "line_band_offset_y_px",
    "line_band_opacity_pct",
    "line_band_tint",
    "line_band_tint_strength_pct",
    "line_band_line_color",
    "line_band_clef_color",
    "line_band_shadow_enabled",
    "line_band_shadow_color",
    "line_band_shadow_size_px",
    "line_band_shadow_spread_pct",
    "line_band_shadow_distance_px",
    "line_band_shadow_angle_deg",
    "line_band_stroke_enabled",
    "line_band_stroke_color",
    "line_band_stroke_size_px",
    "line_band_stroke_position",
    "line_band_glow_enabled",
    "line_band_glow_color",
    "line_band_glow_size_px",
    "line_band_glow_spread_pct",
    "line_band_glow_range_pct",
}


from krok_helper.subtitle_render.frontend.properties.color_controls import (
    COLOR_COMMIT_DEBOUNCE_MS,
    ColorButton,
    ScreenColorPicker,
    _ColorDialog,
    _normalize_hex,
    _parse_hex_color,
    _select_color,
    editing_color,
    selected_color_value,
    prewarm_color_dialog,
)
from krok_helper.subtitle_render.frontend.properties.preset_manager import (
    SaveRolesToPresetsDialog,
    StylePresetManagerDialog,
    resolve_preset_for_target,
    role_preset_save_summary,
    role_preset_scheme,
    _RolePresetGroupDialog,
    _StylePresetDetailsDialog,
    _confirm_preset_overwrite,
    _new_preset_id,
    _normalize_style_presets,
    _preset_ids_for_pair,
    _scheme_icon,
)
def _fill_mode_icons() -> dict[str, QIcon]:
    """Load packaged SVG icons for the five PaintFill buttons."""
    return {
        key: QIcon(str(_FILL_MODE_ICON_DIR / filename))
        for key, filename in (
            ("solid", "solid.svg"),
            ("gradient_linear", "gradient-linear.svg"),
            ("gradient_radial", "gradient-radial.svg"),
            ("split_vertical", "split-vertical.svg"),
            ("image", "image.svg"),
            ("material", "material.svg"),
        )
    }


class _AnchoredTabActionButton(QToolButton):
    """Overlay action whose bottom edge follows the top seam of two tabs."""

    _REPOSITION_EVENTS = {
        QEvent.Type.LayoutRequest,
        QEvent.Type.Move,
        QEvent.Type.Resize,
        QEvent.Type.Show,
    }

    def __init__(
        self,
        panel: _FolderTabPanel,
        first_tab: tuple[str, str],
        second_tab: tuple[str, str],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._panel = panel
        self._first_tab = panel._buttons[first_tab]
        self._second_tab = panel._buttons[second_tab]
        for watched in (parent, panel, self._first_tab, self._second_tab):
            watched.installEventFilter(self)
        QTimer.singleShot(0, self.reposition)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802, ARG002
        if event.type() in self._REPOSITION_EVENTS:
            QTimer.singleShot(0, self.reposition)
        return super().eventFilter(watched, event)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        first_origin = self._first_tab.mapTo(parent, QPoint(0, 0))
        second_origin = self._second_tab.mapTo(parent, QPoint(0, 0))
        seam_x = (
            first_origin.x()
            + self._first_tab.width()
            - 1
            + second_origin.x()
        ) / 2
        tab_top = min(first_origin.y(), second_origin.y())
        self.move(
            int(round(seam_x - (self.width() - 1) / 2)),
            tab_top - self.height(),
        )
        self.raise_()


_BACKGROUND_KIND_PAGES = BACKGROUND_KIND_PAGES


class _WheelFocusedSpinBox(WheelFocusedSpinBox):
    """Bind the shared integer input to this panel's commit debounce."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent, commit_delay_ms=EDIT_COMMIT_DEBOUNCE_MS)


class _CharacterSpacingSpinBox(_WheelFocusedSpinBox):
    """Give both spacing inputs equal room while allowing a narrow board to shrink."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        # Qt's minimumSizeHint for the signed px range can exceed the preferred width.
        self.setMaximumWidth(120)

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        hint.setWidth(self.maximumWidth())
        return hint


class _LineOffsetSpinBox(_WheelFocusedSpinBox):
    """Reserve room for a signed value and its unit in the compact row editor."""

    def _sync_text_minimum(self) -> None:
        super()._sync_text_minimum()
        self.setMinimumWidth(max(96, self.minimumWidth() + 20))


class _WheelFocusedDoubleSpinBox(WheelFocusedDoubleSpinBox):
    """Bind the shared decimal input to this panel's commit debounce."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent, commit_delay_ms=EDIT_COMMIT_DEBOUNCE_MS)


#: 标题「显示时段」几个时刻字段的上限，取 N3 的时间标签上限
#: ``Nkm3Constants.TIME_TAG_TIME_MAX``（``[99:59:99]``，约 100 分钟）。
#:
#: 原来写死 600000（10 分钟），那个数没有来源；N3 里 ``TitleShowTime`` 的
#: HeadOffset / HeadEnd / TailOffset 都直接落在这条时间轴上，没有更窄的限制。
TITLE_TIME_MAX_MS = 5_999_990

class _TimecodeEdit(TimecodeEdit):
    """Bind the shared timecode editor to this panel's commit debounce."""

    def __init__(
        self,
        minimum: int,
        maximum: int,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            minimum,
            maximum,
            parent,
            commit_delay_ms=EDIT_COMMIT_DEBOUNCE_MS,
        )


class _WheelFocusedFontComboBox(WheelFocusedFontComboBox):
    """Bind the shared font input to this module's patchable catalog providers."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            parent,
            font_families_provider=n3_font_families,
            canonicalize_family=canonicalize_n3_font_family,
        )


# 具名字段在标签对话框里的展示名（占位符仍用小写约定）。
_TITLE_TAG_DISPLAY_NAMES = {
    "title": "Title",
    "artist": "Artist",
    "album": "Album",
    "tagging_by": "TaggingBy",
}


class _TitleTagDialog(PropertyDialog):
    """列出当前字幕源的可用标签；点选插入 ``{占位符}``，可连续插入多个。"""

    tagChosen = Signal(str)

    def __init__(
        self,
        tags: list[tuple[str, str]],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        bind(self.setWindowTitle, "可用标签")
        self.setMinimumSize(420, 300)
        self._tag_rows = list(tags)

        layout = dialog_layout(self, heading=True)
        hint = QLabel(self)
        bind(hint.setText, "以下标签读自当前字幕源文件（已排除 @Emoji 图片标签）。"
            "双击或选中后点「插入」，把 {{{label}}} 加到标题文字光标处；"
            "插入后窗口不关闭，可调整光标继续插入。", label=t("占位符"))
        hint.setWordWrap(True)
        themed(hint, lambda: f"color: {palette().text_secondary}; font-size: 9pt;")
        layout.addWidget(hint)

        self._list = FluentListWidget(self)
        for name, value in tags:
            display_name = _TITLE_TAG_DISPLAY_NAMES.get(name.lower(), name)
            item_text = f"@{display_name} = {value}    →  {{{name}}}"
            self._list.addItem(item_text)
        if self._list.count():
            self._list.setCurrentRow(0)
        self._list.itemDoubleClicked.connect(lambda _item: self._emit_chosen())
        layout.addWidget(self._list, 1)

        insert_button = caption(PrimaryPushButton("插入", self))
        insert_button.setMinimumHeight(32)
        insert_button.setDefault(True)
        insert_button.clicked.connect(self._emit_chosen)
        close_button = caption(FluentPushButton("关闭", self))
        close_button.setMinimumHeight(32)
        close_button.clicked.connect(self.accept)
        layout.addLayout(dialog_actions(insert_button, close_button))

    def _emit_chosen(self) -> None:
        row = self._list.currentRow()
        if 0 <= row < len(self._tag_rows):
            self.tagChosen.emit(self._tag_rows[row][0])


def retranslate_properties(panel: QWidget) -> None:
    """Update registered captions without calling any editor's style or model setters."""
    refresh_bound_text(panel)
    # Summaries include the newly translated choices. Preserve open disclosures and style values.
    if getattr(panel, "_animation_card", None) is not None:
        panel._animation_card.refresh()
    for combo in panel.findChildren(WheelFocusedFontComboBox):
        combo.refresh_inheritance_caption()
    if hasattr(panel, "_singer_combo"):
        panel._sync_scheme_combo_width()
    for nav in panel.findChildren(PropertyPageNavigation):
        nav.refresh_caption_widths()


class PropertyPanel(QWidget):
    """字体 / 布局 / 特效 / 标题属性面板。"""

    _PAGE_SPECS = PROPERTY_PAGE_SPECS

    styleChanged = Signal(Style)
    pageChanged = Signal(int)
    rolesChanged = Signal(list)
    roleOrderChanged = Signal(list)  # 拖放完成后，宿主同步角色菜单并标记工程已修改。
    roleReferencesRemapped = Signal(str, object)
    """(旧角色名, 新角色名 或 None=删除)；在样式改动落地之前发出，让主窗口把内容里的引用一起改写并合成一步撤销。"""
    schemeSelectionChanged = Signal(str)
    presetSchemesChanged = Signal(dict)
    presetOrderChanged = Signal(list)
    presetLibraryClosed = Signal()
    presetLibraryOpening = Signal()
    """预设库即将打开：宿主借此从磁盘刷新，拿到其他实例新增的预设。"""
    defaultSchemeSaveRequested = Signal(str)
    defaultLayoutSaveRequested = Signal(int)
    layoutLibraryRequested = Signal()
    layoutOrderChanged = Signal(list)
    #: Ctrl+Z / Ctrl+Y pressed in a detached property window (the main window's
    #: shortcuts do not reach other top-level windows).
    undoRequested = Signal()
    redoRequested = Signal()
    """打开布局库管理对话框（宿主持有预设库与偏好读写）。"""
    layoutAssignAllRequested = Signal(int)
    """「应用到全部页」：参数为布局 index（0 = 默认布局）。"""
    layoutAutoAssignRequested = Signal()
    """「各页按行数自动布局」：不重新分页，只恢复同行数映射布局。"""
    layoutDeleted = Signal(int, str, str)
    """布局被删除：参数为被删布局 index（>= 1），宿主需修正歌词行引用。"""
    backgroundBrowseRequested = Signal(str)
    """点击某张背景卡请求选择素材；参数为 kind（video/image/image_sequence/solid）。"""
    backgroundClearRequested = Signal()
    """请求清除背景素材（回到纯色黑）。"""
    backgroundSolidColorChanged = Signal(str)
    """纯色背景色变化（色值输入 / 取色 / 选色对话框）；参数为 #RRGGBB。"""
    imageFitChanged = Signal(str)
    """图片缩放策略变化；参数为 cover（铺满）/ contain（黑边）。"""
    audioBrowseRequested = Signal()
    audioClearRequested = Signal()
    rollBrowseRequested = Signal(str, str)
    """前黑/后黑素材浏览：参数为段 key（pre/post）与素材 kind。"""
    rollAudioBrowseRequested = Signal(str)
    rollAudioClearRequested = Signal(str)
    rollSolidColorDialogRequested = Signal(str)
    """前黑/后黑纯色选色对话框请求（色值实时输入走 rollConfigChanged）。"""
    rollConfigChanged = Signal(str, dict)
    """前黑/后黑参数变化：参数为段 key（pre/post）与字段变更字典
    （键为 RollSegmentConfig 字段名或 source_kind/solid_color）。"""
    screenSizeChanged = Signal()
    """面板内宽 / 高 / 帧率被用户改动（宿主回写导出页与预览）。"""
    trackTimingChanged = Signal(int, dict)
    """时间卡片按轴编辑：参数为轴 scope index（0=主字幕，i=第 i-1 个副字幕源）
    与变更字典。字段编辑时键为 ``TRACK_TIMING_FIELDS`` 字段；跟随开关变更用
    ``{"__follow_main__": bool}`` 标记。主轴（scope 0）不走本信号，仍走
    ``styleChanged``。"""

    def __init__(
        self, parent: Optional[QWidget] = None, *,
        defer_pages: bool = False,
        appearance_only: bool = False, initial_style: Optional[Style] = None,
    ) -> None:
        super().__init__(parent)
        self._appearance_only = appearance_only
        self._defer_pages = defer_pages
        self._pending_pages: dict[str, Generator] = {}
        self._pending_layout_index = 0
        self._layout_order: tuple[str, ...] = ()
        self._pending_rolls = (None, None)
        self._pending_before_state = False
        self._role_sample_allowed = True
        self._layout_output_size = None
        self._lit_bpm_source_provider = None
        self._section_parent = None
        self._style = (
            resolve_lit_bpm_timing(replace(initial_style))
            if initial_style is not None else Style()
        )
        self._syncing = False
        # 粒子设置对象（药丸切换）：anim / sing / scanline。三类粒子的
        # 颜色/尺寸/数量独立保存，这里只是当前编辑目标，不写进样式。
        self._fx_target = "sing"
        # 字重下拉最近一次重建对应的（字体库代际, 字体族），按槽位。
        # 代际或字体族变化才整表 clear+重填；选项不变时只调整选中项。
        # 改字号/颜色等操作会高频走到这里，全部发生在 UI 线程。
        self._weight_combo_families: dict[tuple[str, str], tuple[int, str]] = {}
        # 「跟随字体」大小推导基准的主轨引用（auto/role 档回显与渲染同源，
        # 见 auto_appearance_basis）；None = 尚未收到轨道，回显用全局主样式
        # 旧口径。引用不拥有轨道——内容变更由宿主重推。
        self._auto_appearance_track = None
        # 时间卡片按轴上下文：names[0] 恒为主字幕槽位（分轴时显示「主字幕
        # （分组名）」）；follows/override_views 与副字幕源一一对应。宿主经
        # set_timing_context 推送；源增删/重排后 scope 重置为 0，杜绝把 A 轴
        # 的编辑写进 B 轴。
        self._timing_scope_names: list[str] = []
        self._timing_follows: list[bool] = [True]
        self._timing_override_views: list[Optional[dict]] = [None]
        self._timing_scope_index: int = 0
        # 待生效的局部重排 scope 集合（空 = 全量）：
        # _update_title 置 "titles"，_update_style / set_style 全量同步路径清空；
        # 主窗口防抖刷新时经 take_style_relayout_scope() 取走并透传给预览。
        # 集合并集语义：防抖窗口内先后出现多个 scope（如先字号 "layout" 再
        # 改色 "paint"）不能互相覆盖或降级，取走时只有单一 scope 才返回它，
        # 否则按全量重排（保守方向）。scope 只是性能提示——正确性由歌词
        # 布局样式签名把关。
        # 显式全量失效标记：外部灌入 / 撤销重做 / 恢复默认 / 整体缩放等
        # 必须全量重排的变更置位。不能用「清空 scope 集合」表示全量——
        # 否则同窗口随后一次 paint/titles mark 会把它掩盖成局部刷新。
        self._pending_style_relayout_full = False
        self._pending_style_relayout_scopes: set[str] = set()
        # 控件是否已按 _style 完整同步过一次；未同步前不能走 set_style 的等值快路径。
        self._style_synced = False
        self._canvas_slider_controls: list[tuple[Any, str]] = []
        self._title_text_pending: set[int] = set()
        self._title_text_change_timer = QTimer(self)
        self._title_text_change_timer.setSingleShot(True)
        self._title_text_change_timer.setInterval(EDIT_COMMIT_DEBOUNCE_MS)
        self._title_text_change_timer.timeout.connect(self._commit_title_text_edit)
        self._role_controller = RoleSchemeController()
        #: 当前面板编辑的工程代号（宿主每次切换工程 +1）。非模态确认框打开
        #: 期间用户可以换工程，回到删除流程前必须核对代号与删除目标。
        self._project_generation = 0
        self._layout_controller = LayoutCatalogController()
        self._title_controller = TitleOverlaysController()
        self._style_controller = PropertyStyleController()
        self._title_page_builder = TitlePropertyPageBuilder(
            self,
            timecode_factory=_TimecodeEdit,
        )
        self._title_timecode_factory = _TimecodeEdit
        self._title_cards: list[TitleCard] = []
        self._title_window_provider: Optional[Callable[[TitleOverlay], list]] = None
        self._title_window_fade_provider: Optional[Callable[[], tuple[int, int]]] = None
        self._title_entry_defaults_provider: Optional[Callable[[], TitleOverlay]] = None
        self._title_tag_provider: Optional[Callable[[], list]] = None
        self._title_duration_provider: Optional[Callable[[], int]] = None
        #: 「当前工程各布局在用量」查询（名 → (页面数, 歌词行数)），删除
        # 确认弹窗据此提示在用影响；缺省视为无在用。
        self._layout_usage_provider: Optional[
            Callable[[], dict[str, tuple[int, int]]]
        ] = None
        self._timing_page_builder = TimingPropertyPageBuilder(
            self,
            spin_factory=_spin,
            tooltip_installer=install_fluent_tooltip,
        )
        self._background_page_builder = BackgroundPropertyPageBuilder(
            self,
            fps_options=SCREEN_FPS_OPTIONS,
            size_spin_factory=_NoWheelSpinBox,
            fps_combo_factory=FluentComboBox,
            color_button_factory=ColorButton,
            kind_pages=_BACKGROUND_KIND_PAGES,
        )
        self._rolls_page_builder = RollsPropertyPageBuilder(
            self,
            section_factory=self._new_section,
            color_button_factory=ColorButton,
        )
        # 前黑/后黑控件容器（builder 填充；set_rolls_state 回填）。
        self._roll_enabled_switches: dict[str, object] = {}
        self._roll_kind_pills: dict[str, object] = {}
        self._roll_kind_stacks: dict[str, object] = {}
        self._roll_path_edits: dict[str, dict[str, object]] = {}
        self._roll_duration_hints: dict[str, dict[str, object]] = {
            "pre": {},
            "post": {},
        }
        self._roll_default_config: RollSegmentConfig = RollSegmentConfig()
        self._roll_solid_buttons: dict[str, object] = {}
        self._roll_audio_edits: dict[str, object] = {}
        self._roll_fill_combos: dict[str, object] = {}
        self._roll_duration_spins: dict[str, object] = {}
        self._roll_main_transition_spins: dict[str, object] = {}
        self._roll_main_transition_combos: dict[str, object] = {}
        self._roll_self_transition_spins: dict[str, object] = {}
        self._roll_self_transition_combos: dict[str, object] = {}
        self._effects_page_builder = EffectsPropertyPageBuilder(
            self,
            section_factory=self._new_section,
            spin_factory=_spin,
        )
        self._layout_page_builder = LayoutPropertyPageBuilder(
            self,
            spin_factory=_spin,
            plain_card_factory=lambda: _plain_card(self._section_parent),
            glyph_segment_factory=_GlyphSegment,
            layout_schematic_factory=_LayoutSchematic,
            schematic_board_factory=_SchematicBoard,
        )
        self._role_page_builder = RolePropertyPageBuilder(
            self,
            plain_card_factory=lambda: _plain_card(self._section_parent),
            role_header_factory=_ResponsiveRoleHeader,
            font_preview_factory=lambda parent: _FontPreviewWidget(
                parent, compact=True
            ),
            property_pair_factory=_ResponsivePropertyPair,
        )
        self._role_font_page_builder = RoleFontSettingsPageBuilder(
            self,
            spin_factory=_spin,
            combo_factory=_WheelFocusedComboBox,
            font_combo_factory=_WheelFocusedFontComboBox,
        )
        self._role_color_page_builder = RoleColorPropertyPageBuilder(
            self,
            anchored_action_factory=_AnchoredTabActionButton,
            color_state_swap_icon=_COLOR_STATE_SWAP_ICON,
            fill_mode_icons_provider=_fill_mode_icons,
            spin_factory=_spin,
            combo_factory=_WheelFocusedComboBox,
            double_spin_factory=_double_spin,
        )
        self._role_fill_pages_builder = RoleFillPagesBuilder(
            self,
            gradient_editor_factory=GradientStopsEditor,
            color_button_factory=ColorButton,
            double_spin_factory=_double_spin,
            spin_factory=_spin,
        )
        self._preset_schemes: dict[str, StylePreset] = {}
        # Host-provided default group for "save all roles" (project name).
        self._preset_group_suggestion: Callable[[], str] = lambda: ""
        # 特效预设库端口：宿主注入设置命名空间版；独立面板/测试用内存版。
        self._effect_preset_library: Any = InMemoryEffectPresetLibrary()
        self._effect_override_counter: Callable[[], dict[str, int]] = dict
        self._pages: list[QWidget] = []
        # 程序化 set_current_scheme_key（工程装载/恢复默认回填选中）期间
        # 压制「编辑目标已切换」提示，只有用户操作与标题页跳转才播报。
        self._scheme_announce_suppressed = False
        self._color_edit_style_snapshot: Optional[Style] = None
        self._screen_color_picker: Optional[ScreenColorPicker] = None
        # 面板创建时后台建好共享取色对话框，首次点击不再付构建成本。
        if not defer_pages:
            prewarm_color_dialog()
        self._n3_template_target_height = 1080
        self._n3_template_lyrics_dir: Optional[Path] = None

        self.setObjectName("PropertyPanel")
        self.setMinimumWidth(320)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        if self._appearance_only:
            self._lower_ruby_editor_mode = True
            self._singer_combo = FluentComboBox(self)
            add_choice(self._singer_combo, "全局默认", _GLOBAL_SCHEME_KEY)
            self._singer_combo.hide()
            self._font_color_section = self._make_font_color_section()
            root.addWidget(self._font_color_section)
            self.set_style(self._style, emit=False)
            return

        navigation_row = QWidget(self)
        navigation_row.setObjectName("PropertyNavigationRow")
        navigation_layout = QHBoxLayout(navigation_row)
        navigation_layout.setContentsMargins(8, 4, 8, 4)
        navigation_layout.setSpacing(4)
        self._navigation_row = navigation_row
        self._navigation_layout = navigation_layout
        self._navigation_action: Optional[QWidget] = None
        self._navigation_actions: list[QWidget] = []

        self._navigation = PropertyPageNavigation(navigation_row)
        self._navigation.setObjectName("PropertyNavigation")
        bind(self._navigation.setAccessibleName, "字幕属性分类")
        self._navigation.currentItemChanged.connect(self._on_navigation_changed)
        self._navigation_scroll = PropertyNavigationScrollArea(navigation_row)
        self._navigation_scroll.setWidget(self._navigation)
        self._navigation_previous = PropertyNavigationScrollButton(-1, navigation_row)
        self._navigation_next = PropertyNavigationScrollButton(1, navigation_row)
        for button in (self._navigation_previous, self._navigation_next):
            button.hide()
        navigation_layout.addWidget(self._navigation_previous)
        navigation_layout.addWidget(self._navigation_scroll, 1)
        navigation_layout.addWidget(self._navigation_next)
        scroll_bar = self._navigation_scroll.horizontalScrollBar()
        scroll_bar.rangeChanged.connect(self._update_navigation_overflow)
        scroll_bar.valueChanged.connect(self._update_navigation_overflow)
        self._navigation_previous.clicked.connect(lambda: self._navigation_scroll.scroll_by(-160))
        self._navigation_next.clicked.connect(lambda: self._navigation_scroll.scroll_by(160))
        root.addWidget(navigation_row, 0)

        self._stack = QStackedWidget(self)
        self._stack.setObjectName("PropertyPanelStack")
        self._stack.currentChanged.connect(self._on_page_changed)
        root.addWidget(self._stack, 1)
        themed_container(
            self,
            lambda selector, p: f"""
                #PropertyPanel{selector} {{ background: {p.panel_bg}; }}
                #PropertyPanel{selector} #PropertyPanelStack {{
                    border: 1px solid {p.input_border};
                    {p.inset_edge_qss}
                    border-radius: 8px;
                    background: {p.shell_bg};
                }}
            """,
        )

        if not defer_pages:
            self._install_pages(build_property_pages(
                self, scroll_page_factory=self._new_scroll_page,
                section_pair_factory=_section_pair,
            ))

    def _new_scroll_page(self):
        # Each builder finishes one page before starting the next. Give its
        # cards their final parent before adding hundreds of styled children.
        scroll, layout = _scroll_page(self._stack)
        self._section_parent = scroll.widget()
        return scroll, layout

    def _new_section(self, title, *, switch=False):
        return _section(title, switch=switch, parent=self._section_parent)

    def prepare_pages(self, *, defer_editors=False):
        """Keep the page order and the controls needed for project import ready."""
        if not defer_editors:
            prewarm_color_dialog()
            yield
        pages = yield from iter_property_pages(
            self, scroll_page_factory=self._new_scroll_page,
            section_pair_factory=_section_pair,
            deferred=self._pending_pages if defer_editors else None,
        )
        if self._pending_pages:
            for route in self._pending_pages:
                pages[property_page_index(route)].widget().hide()
            self._page_timer = QTimer(self)
            self._page_timer.timeout.connect(self._advance_visible_page)
            self._page_loading = QWidget(self._stack)
            loading = QVBoxLayout(self._page_loading)
            loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
            message = QLabel(self._page_loading)
            bind_text(message.setText, "Startup", "正在加载...")
            loading.addWidget(message, 0, Qt.AlignmentFlag.AlignHCenter)
            self._page_progress = IndeterminateProgressBar(self._page_loading, start=False)
            self._page_progress.setFixedWidth(160)
            loading.addWidget(self._page_progress)
            self._page_loading.hide()
            self._stack.installEventFilter(self)
        self._install_pages(pages)

    def prepare_optional_controls(self):
        """An early tab visit and idle prewarming share each page's iterator."""
        while self._pending_pages:
            if not self._page_timer.isActive():
                self._advance_page(next(iter(self._pending_pages)))
            yield
        prewarm_color_dialog()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Show:
            self._update_page_loading(self.currentIndex())
        elif event.type() == QEvent.Type.Hide:
            self._update_page_loading(-1)
        elif event.type() == QEvent.Type.Resize:
            self._page_loading.setGeometry(watched.rect())
        return super().eventFilter(watched, event)

    def _update_page_loading(self, index: int) -> None:
        if index >= 0 and self._PAGE_SPECS[index][0] in self._pending_pages:
            self._page_loading.show()
            self._page_loading.raise_()
            self._page_progress.start()
            self._page_timer.start(1)
        else:
            self._page_timer.stop()
            self._page_progress.stop()
            self._page_loading.hide()

    def _advance_visible_page(self) -> None:
        # Project I/O uses a nested event loop. Service its completion before
        # constructing more widgets, even if the visible editor just changed.
        if self.thread().loopLevel() > 1:
            return
        route = self._PAGE_SPECS[self.currentIndex()][0]
        if route in self._pending_pages:
            self._advance_page(route)

    def _advance_page(self, route: str) -> None:
        scroll = self.widget(property_page_index(route))
        # No construction flags may leak across turns. Other tabs can be
        # edited, or a different project loaded, between two sections.
        self._section_parent = scroll.widget()
        self._defer_pages = True
        self._syncing = True
        try:
            try:
                next(self._pending_pages[route])
                return
            except StopIteration:
                del self._pending_pages[route]
            self._update_page_loading(-1)
            if not self._pending_pages:
                self._stack.removeEventFilter(self)
            refresh_bound_text(scroll)
            self._populate_page(route, scroll)
            scroll.widget().show()
        finally:
            self._section_parent = None
            self._defer_pages = False
            self._syncing = False

    def _populate_page(self, route: str, scroll: QWidget) -> None:
        """Read current model values once, without resetting other editors."""
        if route == "font":
            self._sync_subtitle_scheme_controls()
            if self._pending_before_state:
                self._select_before_state()
            self._font_preview_widget.setVisible(self.currentIndex() == 0)
            self.set_role_sample_context_allowed(self._role_sample_allowed)
            self._sync_font_preview()
            for combo in scroll.findChildren(WheelFocusedFontComboBox):
                combo.refresh_inheritance_caption()
        elif route == "layout":
            self._sync_layout_controls(self._pending_layout_index)
            if self._layout_output_size:
                self._sync_schematic_size(*self._layout_output_size)
        elif route == "timing":
            self._sync_timing_controls()
            if self._timing_scope_names:
                self._sync_timing_context()
        elif route == "title":
            self._sync_title_controls()
        elif route == "rolls":
            self.set_rolls_state(*self._pending_rolls)
            self._pending_rolls = (None, None)
        elif route == "effects":
            self._card_tabs = EffectsCardTabs(scroll)
            self._refresh_canvas_slider_ranges()
            self._sync_scanline_size_controls()
            self._refresh_scanline_role_combo()
            self._sync_effects_controls()
            if self._lit_bpm_source_provider is not None:
                self._lit_bpm_controls.set_source_provider(self._lit_bpm_source_provider)
                self.refresh_lit_bpm_source()
            self._card_tabs.show()

    def _install_pages(self, pages) -> None:
        self._defer_pages = False
        self._section_parent = None
        for page, (route_key, label) in zip(pages, self._PAGE_SPECS):
            self._add_navigation_page(page, route_key, label)
        # 导航随特效页显示，直接借用卡片标题行的空白区域。
        if "effects" not in self._pending_pages:
            self._card_tabs = EffectsCardTabs(self.widget(property_page_index("effects")))
        self._refresh_canvas_slider_ranges()
        self.setCurrentIndex(0)
        self.set_roles([])
        self.set_style(self._style, emit=False)

    def set_navigation_action(self, widget: Optional[QWidget]) -> None:
        """Place one host action at the far right of the property tab row."""
        self.set_navigation_actions([] if widget is None else [widget])

    def set_navigation_actions(self, widgets: list[QWidget]) -> None:
        """Place host actions at the far right of the property tab row.

        Actions are laid out from left to right in the supplied order.  The
        singular ``set_navigation_action`` API remains available for existing
        embedders.
        """
        if self._navigation_actions == widgets:
            return
        for previous in self._navigation_actions:
            self._navigation_layout.removeWidget(previous)
            if previous not in widgets:
                previous.setParent(None)
        self._navigation_actions = list(widgets)
        self._navigation_action = widgets[-1] if widgets else None
        first_route = self._PAGE_SPECS[0][0]
        first_tab = self._navigation.widget(first_route)
        height = max(first_tab.sizeHint().height(), 1) if first_tab is not None else 1
        for widget in widgets:
            # 让布局接管父对象；面板已显示时，新挂入的预览按钮也能正常显示。
            widget.setFixedHeight(height)
            self._navigation_layout.addWidget(
                widget,
                0,
                Qt.AlignmentFlag.AlignVCenter,
            )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "_role_navigation_layout"):
            self._fit_role_navigation()

    def _add_navigation_page(
        self,
        page: QWidget,
        route_key: str,
        label: str,
    ) -> None:
        self._pages.append(page)
        self._stack.addWidget(page)
        self._navigation.addItem(
            route_key,
            label,
            icon={
                "font": FIF.PEOPLE, "layout": FIF.LAYOUT, "timing": FIF.STOP_WATCH,
                "effects": FIF.BRUSH, "title": FIF.FONT, "background": FIF.PHOTO,
                "rolls": FIF.CONSTRACT,
            }[route_key],
        )
        item = self._navigation.widget(route_key)
        bind(item.setAccessibleName, label)
        bind(page.setAccessibleName, label)

    def _on_navigation_changed(self, route_key: str) -> None:
        index = property_page_index(route_key)
        if index is not None:
            self._stack.setCurrentIndex(index)
            self._navigation_scroll.ensureWidgetVisible(self._navigation.widget(route_key), 8, 0)

    def _update_navigation_overflow(self, *_args) -> None:
        bar = self._navigation_scroll.horizontalScrollBar()
        for button in (self._navigation_previous, self._navigation_next):
            button.setVisible(bar.maximum() > 0)
        self._navigation_previous.setEnabled(bar.value() > bar.minimum())
        self._navigation_next.setEnabled(bar.value() < bar.maximum())

    def _on_page_changed(self, index: int) -> None:
        if self._pending_pages and self._stack.isVisible():
            self._update_page_loading(index)
        if "font" not in self._pending_pages and hasattr(self, "_font_preview_widget"):
            self._font_preview_widget.setVisible(
                index == 0 and self._font_preview_requested
            )
            if index == 0 and self._font_preview_requested:
                self._sync_font_preview()
        if index == property_page_index("effects") and "effects" not in self._pending_pages:
            # 特效页颜色条依赖 set_style 全量同步；任何只刷新子集的路径
            # 漏掉它们时，用户首次切到特效页会看到默认白色，点一下才显示
            # 项目颜色。切页时从当前样式重灌一遍，等值时 set_color 内部
            # 判等跳过，无额外开销。
            self._refresh_effects_page_color_buttons()
        self.pageChanged.emit(index)

    def _refresh_effects_page_color_buttons(self) -> None:
        """特效页全部颜色条的切页兜底：扫字线/粒子双色槽 + 指示灯/音量柱。

        指示灯与音量柱在 auto/复用配色档下的颜色由推导样式给出，与
        ``_sync_lit_controls`` 同源解析；这里只重灌颜色条，不动尺寸/时序
        等输入控件，避免切页瞬间改写用户正在编辑的数值。
        """
        self._scanline_color_btn.set_color(self._style.scanline_color)
        self._stroke_flash_color_btn.set_color(self._style.stroke_flash_color)
        fields = PARTICLE_TARGET_FIELDS.get(self._fx_target, {})
        self._fx_color_btn.set_color(
            getattr(self._style, fields.get("color", "fx_particle_color"), "#FFFFFF")
        )
        self._fx_color_btn2.set_color(
            getattr(self._style, fields.get("color2", "fx_particle_color2"), "#FFFFFF")
        )
        if not hasattr(self, "_lit_enabled_switch"):
            return
        auto_basis = auto_appearance_basis(self._style, self._auto_appearance_track)
        lit_display_style = resolve_lit_appearance(self._style, auto_basis=auto_basis)
        self._lit_fill_btn.set_color(lit_display_style.lit_fill_color)
        self._lit_stroke_btn.set_color(lit_display_style.lit_stroke_color)
        volume_display_style = resolve_volume_appearance(
            self._style, auto_basis=auto_basis
        )
        self._volume_fill_btn.set_color(volume_display_style.volume_fill_color)
        self._volume_stroke_btn.set_color(volume_display_style.volume_stroke_color)
        self._volume_overlay_fill_btn.set_color(
            volume_display_style.volume_overlay_fill_color
        )
        self._volume_overlay_stroke_btn.set_color(
            volume_display_style.volume_overlay_stroke_color
        )

    def count(self) -> int:
        return len(self._pages)

    def widget(self, index: int) -> Optional[QWidget]:
        return self._stack.widget(index)

    def currentIndex(self) -> int:  # noqa: N802
        return self._stack.currentIndex()

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if not 0 <= index < self.count():
            return
        self._stack.setCurrentIndex(index)
        self._navigation.setCurrentItem(self._PAGE_SPECS[index][0])

    @property
    def subtitle_style(self) -> Style:
        return self._style

    @property
    def preset_schemes(self) -> dict[str, StylePreset]:
        return _normalize_style_presets(self._preset_schemes)

    @property
    def role_names(self) -> list[str]:
        """当前角色导航中可分配给歌词的角色名（不含全局默认与标题）。"""
        return self._role_controller.names

    def apply_role_order(self, role_names: list[str]) -> None:
        """只重排已有角色；单纯移动条目不需要改写样式或歌词引用。"""
        previous = self.role_names
        if role_names == previous or sorted(role_names) != sorted(previous):
            return
        selected_key = self.current_scheme_key()
        self._role_controller.replace(role_names)
        # 按键恢复当前目标，屏蔽清空和重建下拉时的临时选择信号。
        with QSignalBlocker(self._singer_combo):
            self._refresh_scheme_combo(selected_key)
        self.roleOrderChanged.emit(self.role_names)

    def set_project_generation(self, generation: int) -> None:
        """记录当前编辑的工程代号（宿主切换工程时推进）。"""
        if self._project_generation != generation:
            self._singer_combo.close_stale_menu()
            if hasattr(self, "_layout_combo"):
                self._layout_combo.close_stale_menu()
        self._project_generation = int(generation)

    def apply_role_registry_delta(
        self,
        *,
        added: Sequence[str] = (),
        removed: Sequence[str] = (),
    ) -> None:
        """按方案表差异补删角色注册项（撤销/重做角色方案编辑时用）。

        角色方案表的键只在新建 / 改名 / 删除 / 导入时变化；撤销这类操作
        时方案表已经回到旧状态，但注册表还停在操作后的状态。按「新出现的
        方案 → 补注册、消失的方案 → 注销」对齐，就能让导航下拉与内容引用
        重新一致。调用方随后负责 `set_style` 重建控件。
        """
        previous = self._role_controller.names
        for name in removed:
            self._role_controller.remove(name)
        for name in added:
            self._role_controller.add(name)
        if self._role_controller.names != previous:
            self.rolesChanged.emit(self._role_controller.names)

    def set_preset_schemes(
        self, schemes: dict[str, StylePreset | SubtitleStyleScheme]
    ) -> None:
        self._preset_schemes = _normalize_style_presets(schemes)

    def choose_role_presets_for_import(
        self, role_names: list[str]
    ) -> dict[str, SubtitleStyleScheme]:
        """Ask for one preset group per imported role whose name is ambiguous."""

        candidates: dict[str, list[StylePreset]] = {}
        resolved_by_id: dict[str, StylePreset] = {}
        seen: set[str] = set()
        for raw_name in role_names:
            name = str(raw_name).strip()
            if (
                not name
                or name in seen
                or name in self._style.custom_style_schemes
            ):
                continue
            seen.add(name)
            by_group: dict[str, StylePreset] = {}
            for preset_id, preset in self._preset_schemes.items():
                if preset.name != name or preset.group in by_group:
                    continue
                resolved = resolve_preset_for_target(
                    preset,
                    target_height=self._n3_template_target_height,
                    lyrics_dir=self._n3_template_lyrics_dir,
                )
                resolved.preset_id = preset_id
                by_group[preset.group] = resolved
                resolved_by_id[preset_id] = resolved
            if len(by_group) > 1:
                candidates[name] = list(by_group.values())

        if not candidates:
            return {}
        dialog = _RolePresetGroupDialog(candidates, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return {}
        selected: dict[str, SubtitleStyleScheme] = {}
        for role_name, preset_id in dialog.selected_preset_ids().items():
            preset = resolved_by_id.get(preset_id)
            if preset is not None:
                selected[role_name] = deepcopy(preset.scheme)
        return selected

    def set_n3_template_target_height(self, height: int) -> None:
        """Set the output height used when preset schemes are resolved."""
        height = max(1, int(height))
        previous = getattr(self, "_n3_template_target_height", None)
        self._n3_template_target_height = height
        if previous == height:
            return
        # 扫字线像素字段与 N3 模板预设共用这个「当前输出高度」：编辑/显示
        # 值从 1080 基准重新映射，存储基准值不变。
        self._sync_scanline_size_controls()
        # 指示灯/音量柱偏移同口径：显示值从 1080 基准重映射，基准不动。
        self._sync_lit_controls()

    def _offset_display_px(self, base_value: int) -> int:
        """1080 基准的信号偏移 → 当前输出高度下的编辑/显示值。"""
        return signal_offset_px_for_output(
            base_value, self._n3_template_target_height
        )

    def _offset_base_px(self, display_value: int) -> int:
        """当前输出高度下的偏移编辑值 → 1080 基准存储值。"""
        return signal_offset_base_px_from_output(
            display_value, self._n3_template_target_height
        )

    def _scanline_display_px(self, base_value: int) -> int:
        """1080 基准存储值 → 当前输出高度下的编辑/显示值。"""
        return scanline_px_for_output(base_value, self._n3_template_target_height)

    def _scanline_base_px(self, display_value: int) -> int:
        """当前输出高度下的编辑值 → 1080 基准存储值。"""
        return scanline_base_px_from_output(
            display_value, self._n3_template_target_height
        )

    def _sync_scanline_size_controls(self) -> None:
        """按当前输出高度回显扫字线像素 spin 并缩放其编辑上限。"""
        if "effects" in self._pending_pages or not hasattr(self, "_scanline_width_spin"):
            return
        scale = self._n3_template_target_height / 1080
        width_max = max(400, int(round(400 * scale)))
        glow_max = max(200, int(round(200 * scale)))
        was_syncing = self._syncing
        self._syncing = True
        try:
            self._scanline_width_spin.setRange(1, width_max)
            self._scanline_width_spin.setValue(
                max(self._scanline_display_px(self._style.scanline_width_px), 1)
            )
            self._scanline_glow_spin.setRange(0, glow_max)
            self._scanline_glow_spin.setValue(
                max(self._scanline_display_px(self._style.scanline_glow_px), 0)
            )
            if hasattr(self, "_wipe_feather_control"):
                feather_max = max(120, int(round(120 * scale)))
                self._wipe_feather_control.set_slider_range(0, feather_max)
                self._wipe_feather_control.setValue(
                    max(
                        self._scanline_display_px(
                            int(getattr(self._style, "wipe_feather_px", 0) or 0)
                        ),
                        0,
                    )
                )
            if hasattr(self, "_scanline_image_offset_x_control"):
                offset_max = max(2000, int(round(2000 * scale)))
                for control, field in (
                    (
                        self._scanline_image_offset_x_control,
                        "scanline_image_offset_x_px",
                    ),
                    (
                        self._scanline_image_offset_y_control,
                        "scanline_image_offset_y_px",
                    ),
                ):
                    control.set_slider_range(-offset_max, offset_max)
                    control.setValue(
                        self._scanline_display_px(
                            int(getattr(self._style, field, 0) or 0)
                        )
                    )
        finally:
            self._syncing = was_syncing

    def set_output_size(self, width: int, height: int) -> None:
        """Update output-dependent preset resolution and layout schematic."""
        width = int(width)
        height = int(height)
        if width <= 0 or height <= 0:
            return
        self._output_height = height
        self.set_n3_template_target_height(height)
        if hasattr(self, '_line_band_enabled_switch'):
            self._sync_line_band_controls()
        self._layout_output_size = (width, height)
        if "layout" not in self._pending_pages:
            self._sync_schematic_size(width, height)

    def _sync_schematic_size(self, width: int, height: int) -> None:
        if hasattr(self, "_layout_schematic"):
            self._layout_schematic.set_output_size(width, height)
        if hasattr(self, "_schematic_board"):
            self._schematic_board._sync(force=True)
            self._schematic_board.updateGeometry()

    def set_n3_template_lyrics_directory(self, path: Optional[Path]) -> None:
        """Set the project lyrics directory used for delayed bitmap lookup."""
        self._n3_template_lyrics_dir = Path(path) if path is not None else None

    def set_style(self, style: Style, *, emit: bool = False) -> None:
        style = resolve_lit_bpm_timing(style)
        if self._appearance_only:
            self._style = replace(style)
            self._sync_subtitle_scheme_controls()
            self._style_synced = True
            if emit:
                self.styleChanged.emit(self._style)
            return
        # 与 style_from_dict 同口径补齐出厂布局（含「タイトル左上」）：直连
        # 构造、未走 from_dict 的样式进面板后，布局页也能看到并编辑它，
        # 悬空标题引用的下拉回退才能选中真实条目。幂等，放等值快路径之前
        # 保证两侧同口径比较。
        style = ensure_page_layout_defaults(style)
        self._title_text_change_timer.stop()
        self._title_text_pending.clear()
        if self._style_synced and not emit and style == self._style:
            # 宿主把面板自己发出的样式原样回流是常态（`styleChanged` →
            # `_apply_style` → `set_style`）。重新灌一遍全部控件要跑几百次
            # setValue/setCurrentIndex 和四个 _sync_* 分支，值没变时纯属白烧，
            # 还会把用户正在输入的那个框改写掉。
            self._style = replace(style)
            return
        # 全量同步（外部灌入 / 撤销重做 / 恢复默认等）**不**清待取 scope：
        # 防抖窗口内先前编辑标记的 scope（如字号 "layout"）若被这里清掉，
        # 紧接着的一次仅配色修改会被降级成 "paint" 局部刷新。scope 之间
        # 用并集合并，取走时多 scope 并存自动回落全量；正确性由布局签名
        # 闸门把关（scope 只是性能提示）。set_rescaled_style 这类显式全量
        # 几何重排仍自行清空。
        self._style = replace(style)
        current_key = self._current_scheme_key()
        self._syncing = True
        try:
            self._refresh_scheme_combo(current_key)
            if "layout" not in self._pending_pages:
                self._sync_layout_controls()
            if "timing" not in self._pending_pages:
                self._sync_timing_controls()
            if "effects" not in self._pending_pages:
                self._sync_effects_controls()
            self._sync_subtitle_scheme_controls()
            self._sync_title_controls()
        finally:
            self._syncing = False
        self._style_synced = True
        self._sync_font_preview()
        if emit:
            self.styleChanged.emit(self._style)

    def _sync_layout_controls(self, selected: int | None = None) -> None:
        self._viewport_align_combo.setCurrentIndex(
            max(0, self._viewport_align_combo.findData(self._style.viewport_align))
        )
        self._viewport_x_spin.setValue(self._style.viewport_offset_x)
        self._viewport_y_spin.setValue(self._style.viewport_offset_y)
        self._viewport_scale_spin.setValue(self._style.viewport_scale_pct)
        self._viewport_rotation_spin.setValue(self._style.viewport_rotation_deg)
        self._rtl_check.setChecked(self._style.right_to_left)
        self._vertical_check.setChecked(self._style.vertical)
        self._vertical_check.setVisible(self._style.vertical)
        self._refresh_layout_combo(selected)
        self._sync_layout_editor_controls()

    def _sync_timing_controls(self) -> None:
        timing = self._style.timing
        self._line_lead_spin.setValue(timing.line_lead_in_ms)
        self._line_tail_spin.setValue(timing.line_tail_ms)
        self._line_offset_spin.setValue(timing.timing_offset_ms)
        self._ruby_main_reading_units_check.setChecked(
            self._style.ruby_main_progress_mode == "reading_units"
        )
        self._section_gap_spin.setValue(timing.section_gap_ms)
        self._lane_gap_spin.setValue(timing.line_lane_gap_ms)
        self._line_protect_spin.setValue(timing.line_protect_ms)
        self._entry_anim_protect_spin.setValue(timing.entry_anim_protect_ms)
        self._exit_anim_protect_spin.setValue(timing.exit_anim_protect_ms)
        # 时间卡片显示值按当前轴 scope 刷新（跟随副轴显示主轴值，
        # 非跟随副轴显示叠加 overrides 后的值）。
        self._sync_timing_scope_values()
        self._section_ending_combo.setCurrentIndex(
            max(0, self._section_ending_combo.findData(timing.section_ending_mode))
        )
        self._sync_entry_check.setChecked(timing.sync_entry)
        self._sync_ending_check.setChecked(timing.sync_ending)
        self._allow_animation_overlap_check.setChecked(
            timing.allow_entry_exit_animation_overlap
        )
        self._sync_each_page_check.setChecked(timing.sync_each_page)
        self._auto_fill_section_time_check.setChecked(
            timing.auto_fill_section_time
        )
        self._sync_sync_each_page_enabled()
        self._apply_timing_scope_controls_state()

    def _sync_effects_controls(self) -> None:
        timing = self._style.timing
        self._entry_anim_combo.setCurrentIndex(
            max(0, self._entry_anim_combo.findData(timing.entry_anim))
        )
        self._entry_lead_spin.setValue(timing.entry_lead_ms)
        self._exit_anim_combo.setCurrentIndex(
            max(0, self._exit_anim_combo.findData(timing.exit_anim))
        )
        self._exit_fade_spin.setValue(timing.exit_fade_ms)
        self._karaoke_anim_combo.setCurrentIndex(
            max(
                0,
                self._karaoke_anim_combo.findData(
                    timing.karaoke_anim
                    if timing.karaoke_anim
                    in {
                        "none", "no_wipe", "utopia", "scanline", "utopia_scanline",
                        "zoom_pulse", "zoom_pulse_scanline"
                    }
                    else effective_karaoke_animation(self._style)
                ),
            )
        )
        _scanline_mode = self._style.scanline_mode
        self._scanline_mode_combo.setCurrentIndex(
            max(
                0,
                self._scanline_mode_combo.findData(
                    _scanline_mode
                    if _scanline_mode
                    in {
                        "default",
                        "color",
                        "brighten",
                        "follow_before",
                        "follow_after",
                        "role",
                    }
                    else "color"
                ),
            )
        )
        self._scanline_width_spin.setValue(
            max(self._scanline_display_px(self._style.scanline_width_px), 1)
        )
        self._scanline_glow_spin.setValue(
            max(self._scanline_display_px(self._style.scanline_glow_px), 0)
        )
        if hasattr(self, "_wipe_feather_control"):
            self._wipe_feather_control.setValue(
                max(
                    self._scanline_display_px(
                        int(getattr(self._style, "wipe_feather_px", 0) or 0)
                    ),
                    0,
                )
            )
        self._scanline_brightness_spin.setValue(
            min(max(int(self._style.scanline_brightness_pct), 0), 100)
        )
        self._scanline_color_btn.set_color(self._style.scanline_color)
        self._stroke_flash_check.setChecked(
            bool(getattr(self._style, "karaoke_stroke_flash", False))
        )
        self._stroke_flash_strength.setValue(self._style.stroke_flash_strength_pct)
        self._stroke_flash_color_btn.set_color(self._style.stroke_flash_color)
        self._stroke_flash_strength.setEnabled(self._style.karaoke_stroke_flash)
        self._fx_sing_combo.setCurrentIndex(
            max(
                0,
                self._fx_sing_combo.findData(
                    getattr(self._style, "sing_fx", "none")
                ),
            )
        )
        self._zoom_pulse_curve_combo.setCurrentIndex(
            max(
                0,
                self._zoom_pulse_curve_combo.findData(
                    min(
                        max(
                            int(
                                getattr(
                                    self._style, "zoom_pulse_curve_level", 1
                                )
                            ),
                            0,
                        ),
                        5,
                    )
                ),
            )
        )
        self._zoom_pulse_peak_control.setValue(
            clamp_zoom_pulse_peak_pct(
                getattr(
                    self._style,
                    "zoom_pulse_peak_pct",
                    ZOOM_PULSE_PEAK_PCT_DEFAULT,
                )
            )
        )
        self._sync_scanline_controls()
        self._sync_fx_particle_controls()
        self._sync_post_filter_controls()
        self._reverse_karaoke_anim_combo.setCurrentIndex(
            max(
                0,
                self._reverse_karaoke_anim_combo.findData(
                    timing.reverse_karaoke_anim
                ),
            )
        )
        self._section_edge_check.setChecked(timing.section_edge_anim_enabled)
        self._section_edge_both_check.setChecked(timing.section_edge_both_animations)
        self._section_head_anim_combo.setCurrentIndex(
            max(
                0,
                self._section_head_anim_combo.findData(timing.section_head_anim),
            )
        )
        self._section_tail_anim_combo.setCurrentIndex(
            max(
                0,
                self._section_tail_anim_combo.findData(timing.section_tail_anim),
            )
        )
        self._sync_section_edge_controls()
        for field, combo in self._animation_direction_combos.items():
            combo.setCurrentIndex(max(0, combo.findData(getattr(self._style, field))))
        self._sync_animation_directions()
        self._sync_lit_controls()
        self._sync_line_band_controls()
        # 工程回填结束后统一重算详情摘要，覆盖信号被屏蔽的控件。
        self._animation_card.refresh()

    def set_auto_appearance_track(self, track: object) -> None:
        """推送「跟随字体」大小推导基准的主轨（auto/role 档回显同源渲染）。

        轨道内容或角色标注变化后由宿主重推（轨道对象就地修改，不能做
        身份短路）；面板重刷指示灯/音量柱的 auto 档回显推导值——基准 =
        主轨信号宿主行（段首行）最高频首角色方案，与渲染入口同一口径。
        尺寸 spin 在 auto/role 档停用，纯回显，不会打断输入中的控件。
        """
        self._auto_appearance_track = track
        self._sync_radial_gradient_dialog()
        if self._style_synced:
            self._syncing = True
            try:
                self._sync_lit_controls()
            finally:
                self._syncing = False

    def set_rescaled_style(self, style: Style) -> None:
        """Apply an output-height rescale without rewriting unrelated controls.

        N3 height scaling changes only font visual sizes and layout pixel fields.
        Keep the model for every role, but refresh just the shared role editor,
        layout editor, and title controls that can display those values.
        """
        self._title_text_change_timer.stop()
        self._title_text_pending.clear()
        # 整体几何缩放是显式全量重排：sticky FULL，同窗口后续局部 mark
        # 不得掩盖。
        self.mark_style_relayout_full()
        self._style = replace(style)
        self._syncing = True
        try:
            self._sync_layout_editor_controls()
            self._sync_subtitle_scheme_controls()
            self._sync_title_controls()
            if "effects" not in self._pending_pages:
                self._sync_scanline_size_controls()
                self._refresh_effects_page_color_buttons()
                self._sync_lit_controls()
        finally:
            self._syncing = False
        self._style_synced = True
        self._sync_font_preview()

    def set_roles(self, role_names: list[str]) -> None:
        """Replace the current project's role registry and refresh navigation.

        传入的名字是「出现的角色」：缺方案的会被 ``_ensure_role_schemes`` 补建。
        随后注册表会按方案表对齐（``_reconcile_registry_with_schemes``），所以
        本方法只决定顺序，**不能把注册表缩到方案表以下**——方案还在的角色
        即使不在 ``role_names`` 里也会留在下拉；要清掉角色得走删除。
        """
        previous = self._role_controller.names
        self._role_controller.replace(role_names)
        self._sync_role_registry(previous)

    def _reconcile_registry_with_schemes(self) -> None:
        """把注册表对齐成方案表的镜像：加漏键、删悬空键，保现有顺序。

        方案表（``custom_style_schemes``，除「标题」）是角色全集的唯一事实源；
        注册表只负责显示顺序。任何经 ``set_roles`` / ``merge_roles`` 的变更
        之后都要对齐一次：外部写入的方案键（物化 / 预设导入）登记进下拉，
        方案已不存在的注册项不再显示。
        """
        scheme_keys = [
            name
            for name in self._style.custom_style_schemes
            if name != TITLE_SCHEME_NAME
        ]
        scheme_set = set(scheme_keys)
        reconciled = [
            name for name in self._role_controller.names if name in scheme_set
        ]
        seen = set(reconciled)
        reconciled.extend(name for name in scheme_keys if name not in seen)
        self._role_controller.replace(reconciled)

    def _sync_role_registry(self, previous: list[str]) -> None:
        """Refresh role-backed controls and publish one model change."""
        scheme_names_before = set(self._style.custom_style_schemes)
        self._ensure_role_schemes()
        self._reconcile_registry_with_schemes()
        current_key = self._current_scheme_key()
        schemes_changed = set(self._style.custom_style_schemes) != scheme_names_before
        self._syncing = True
        try:
            self._refresh_scheme_combo(current_key)
            if schemes_changed:
                # 自动物化（导入 / 逐字编辑器「＋新建角色」）不经过
                # _update_style：标题卡片的「基础配色方案」下拉要在这里
                # 一并重建，否则新角色只出现在角色导航里。
                self._sync_title_controls()
        finally:
            self._syncing = False
        self._sync_subtitle_scheme_controls()
        self._sync_font_preview()
        if self._role_controller.names != previous:
            self.rolesChanged.emit(self._role_controller.names)

    def merge_roles(self, role_names: list[str]) -> None:
        """Add newly discovered roles without dropping earlier project roles."""
        previous = self._role_controller.names
        # 先按方案表剪掉已失去方案的旧注册项，再并入本次出现的名字：传入的
        # 名字是「出现的角色」，要补建方案；旧项没了方案说明外部已删，不能
        # 借 _ensure_role_schemes 复活。
        self._reconcile_registry_with_schemes()
        self._role_controller.merge(role_names)
        self._sync_role_registry(previous)

    # ------------------------------------------------------------------ layout

    def _make_font_color_section(self) -> QFrame | Generator[None, None, QFrame]:
        return self._role_page_builder.make_font_color_section(incremental=self._defer_pages)

    def _make_font_section(
        self, parent: Optional[QWidget] = None, *, inline: bool = False
    ) -> QWidget | Generator[None, None, QWidget]:
        return self._role_page_builder.make_font_section(parent, inline=inline, incremental=self._defer_pages)

    def _on_font_script_changed(self, script: str) -> None:
        self._sync_font_settings_page()
        self._sync_font_preview()

    def current_font_script(self) -> str:
        """Return the script selected in the role page's font editor."""
        if not hasattr(self, "_font_tab_panel"):
            return "japanese"
        return self._font_tab_panel.current_left() or "japanese"

    def _sync_font_preview(self) -> None:
        if "font" in self._pending_pages or not hasattr(self, "_font_preview_widget"):
            return
        inline_visible = self._font_preview_requested and self.currentIndex() == 0
        if not inline_visible and not self._font_preview_widget.sample_window_visible():
            return
        self._font_preview_widget.set_preview_state(
            self._style,
            self.current_scheme_key(),
            self.current_font_script(),
        )

    def set_role_sample_context_allowed(self, allowed: bool) -> None:
        """让独立样字窗跟随编辑工作区，恢复时补上隐藏期间的角色和样式修改。"""
        self._role_sample_allowed = allowed
        preview = getattr(self, "_font_preview_widget", None)
        if preview is None:
            return
        was_visible = preview.sample_window_visible()
        preview.set_sample_window_context_allowed(allowed)
        if not was_visible and preview.sample_window_visible():
            self._sync_font_preview()

    def _toggle_font_preview(self) -> None:
        self._font_preview_requested = not self._font_preview_requested
        self._font_preview_widget.setVisible(
            self.currentIndex() == 0 and self._font_preview_requested
        )
        if self._font_preview_requested:
            self._sync_font_preview()

    def _make_font_settings_page(
        self, subject: str, script: str, parent: QWidget
    ) -> QWidget:
        return self._role_font_page_builder.make_page(subject, script, parent)

    #: 英数字号跟随谁：勾选框字段 -> (写回的字段名, 被跟随的字段名)。
    _FONT_SIZE_FOLLOW_FIELDS = {
        ("main", "latin"): ("latin_font_size_px", "font_size_px"),
        ("ruby", "latin"): ("ruby_latin_font_size_px", "ruby_font_size_px"),
    }

    #: 英数字重跟随谁：与字号同一套路，跟随关系写 ``None`` 进对应槽。
    _FONT_WEIGHT_FOLLOW_FIELDS = {
        ("main", "latin"): ("latin_font_weight", "font_weight"),
        ("ruby", "latin"): ("ruby_latin_font_weight", "ruby_font_weight"),
    }

    def _on_font_size_follow_toggled(self, slot: tuple[str, str], checked: bool) -> None:
        if self._syncing:
            return
        field, source_field = self._FONT_SIZE_FOLLOW_FIELDS[slot]
        # 取消跟随时把当前**实际生效**的字号写死，外观不跳变 —— 和注音配色那个
        # 跟随勾选框同一个套路。
        source = (
            self._effective_ruby_font_size()
            if source_field == "ruby_font_size_px"
            else int(self._scheme_value(source_field))
        )
        value = None if checked else source
        changes: dict[str, object] = {field: value}
        if checked:
            changes.update(self._scheme_local_inheritance_changes(field))
        if slot[0] == "ruby":
            self._update_ruby_font_override(**changes)
        else:
            self._update_style(**changes)

    def _on_font_weight_follow_toggled(
        self, slot: tuple[str, str], checked: bool
    ) -> None:
        """英数字重跟随勾选框：与字号跟随同一套语义（``None`` = 跟随）。"""
        if self._syncing:
            return
        field, source_field = self._FONT_WEIGHT_FOLLOW_FIELDS[slot]
        # 取消跟随时把当前**实际生效**的字重写死，外观不跳变。
        value = None if checked else int(self._scheme_value(source_field))
        changes: dict[str, object] = {field: value}
        if checked:
            changes.update(self._scheme_local_inheritance_changes(field))
        if slot[0] == "ruby":
            self._update_ruby_font_override(**changes)
        else:
            self._update_style(**changes)

    def _on_font_italic_state_changed(self, field_name: str, state: int) -> None:
        """三态斜体勾选框：半选 = 跟随上一级字体槽（写 ``None``）。"""
        if self._syncing:
            return
        check_state = Qt.CheckState(state)
        if check_state == Qt.CheckState.PartiallyChecked:
            value: Optional[bool] = None
        else:
            value = check_state == Qt.CheckState.Checked
        changes: dict[str, object] = {field_name: value}
        if value is None:
            changes.update(self._scheme_local_inheritance_changes(field_name))
        self._update_style(**changes)

    def _on_font_weight_changed(
        self, field_name: str, weight: int, *, is_ruby: bool = False
    ) -> None:
        if self._syncing:
            return
        value: Optional[int] = None if weight == 0 else int(weight)
        changes: dict[str, object] = {field_name: value}
        if value is None:
            changes.update(self._scheme_local_inheritance_changes(field_name))
        if is_ruby:
            self._update_ruby_font_override(**changes)
        else:
            self._update_style(**changes)

    def _on_font_stroke_width_changed(
        self, field_name: str, value: int, *, inherit_zero: bool = False
    ) -> None:
        if self._syncing:
            return
        resolved: Optional[int] = None if inherit_zero and value == 0 else int(value)
        changes: dict[str, object] = {field_name: resolved}
        if resolved is None:
            changes.update(self._scheme_local_inheritance_changes(field_name))
        self._update_style(**changes)

    def _scheme_local_inheritance_changes(self, *follow_fields: str) -> dict[str, object]:
        """让角色方案里的空槽在**方案内**解析，而不是回头去继承全局。

        角色方案的 ``None`` 默认是"这一槽没设定，用全局的"，只有
        ``n3_font_inheritance`` 打开后才变成"在本方案里往上找"。用户把角色
        的注音或英数槽设为「跟随主文字」时要的正是后者：全局要是写死过对应
        槽位（例如出厂全局自带 ``ruby_stroke2_enabled=True``，或用户给全局
        设过独立注音字体），不打开这个标志的话，设成跟随也还是按全局渲染。

        标志是整套子槽共用的，直接打开会连带把其他还空着的槽一起改成方案内
        解析，外观会跟着跳。所以打开之前先把那些槽当前**实际生效**的值固化进
        方案，只让本次设为跟随的槽位空着。
        """
        role_name = self._current_custom_scheme_name()
        if role_name is None:
            return {}  # 全局默认自己的 None 本来就是「跟随」，不需要标志
        scheme = self._style.custom_style_schemes.get(role_name)
        if scheme is not None and scheme.n3_font_inheritance:
            return {}
        target_fields = set(follow_fields) & set(N3_FONT_INHERITANCE_FIELDS)
        if not target_fields:
            return {}
        changes: dict[str, object] = {"n3_font_inheritance": True}
        for name in N3_FONT_INHERITANCE_FIELDS:
            if name in target_fields or self._scheme_own_value(name) is not None:
                continue
            changes[name] = self._scheme_value(name)
        return changes

    def _font_size_follows(self, field: str) -> bool:
        """这一槽现在是不是**真的**跟随上一级（渲染也照这个走）。

        不能只看方案自己是不是 ``None``：角色方案的空槽默认继承全局，全局要是
        写死过英数字号，这个空槽渲染出来就是全局那个数、并没有跟着本角色的日
        文字号走 —— 勾选框这时候就不该显示成已勾选。只有 ``n3_font_inheritance``
        打开（空槽在方案内解析），或者全局自己也空着，才算真跟随。
        """
        if self._scheme_own_value(field) is not None:
            return False
        role_name = self._current_custom_scheme_name()
        if role_name is None:
            return True  # 全局默认自己的 None 就是「跟随」
        scheme = self._style.custom_style_schemes.get(role_name)
        if scheme is not None and scheme.n3_font_inheritance:
            return True
        return getattr(self._style, field, None) is None

    def _sync_font_size_follow_controls(self) -> None:
        """勾选框与字号输入框跟着方案走：``None`` = 跟随，输入框置灰。"""
        for slot, check in self._font_size_follow_checks.items():
            field, source_field = self._FONT_SIZE_FOLLOW_FIELDS[slot]
            follows = self._font_size_follows(field)
            check.blockSignals(True)
            try:
                check.setChecked(follows)
            finally:
                check.blockSignals(False)
            spin = (
                self._font_latin_size_spin
                if slot == ("main", "latin")
                else self._ruby_font_latin_size_spin
            )
            # 跟随时输入框置灰、留在 0：整个面板里 0 都表示"跟随上一级"
            # （字体下拉写着"（0）"、字重与描边宽度同理），这里不另立一套。
            spin.setEnabled(not follows)
        # 注音英数按比例时覆盖上面的跟随显示。
        self._sync_ruby_font_size_ratio_controls(("ruby", "latin"))

    def _sync_font_weight_follow_controls(self) -> None:
        """英数字重跟随勾选框：``None`` = 跟随，字重下拉置灰停在"（0）"档。"""
        for slot, check in self._font_weight_follow_checks.items():
            field, _source_field = self._FONT_WEIGHT_FOLLOW_FIELDS[slot]
            follows = self._font_size_follows(field)
            check.blockSignals(True)
            try:
                check.setChecked(follows)
            finally:
                check.blockSignals(False)
            # 跟随时下拉置灰、停在"（0）"档（与字号输入框同一口径）。
            self._font_controls[slot][1].setEnabled(not follows)

    def _sync_font_settings_page(self) -> None:
        subject_index = 0 if self._font_tab_panel.current_right() == "main" else 1
        script_index = 0 if self._font_tab_panel.current_left() == "japanese" else 1
        self._font_tab_stack.setCurrentIndex(subject_index * 2 + script_index)

    def _on_font_stroke2_toggled(
        self, field_name: str, width_spin: FluentSpinBox, checked: bool
    ) -> None:
        width_spin.setEnabled(checked)
        self._update_style(**{field_name: checked})

    def _on_font_stroke2_state_changed(
        self, field_name: str, width_spin: FluentSpinBox, state: int
    ) -> None:
        check_state = Qt.CheckState(state)
        inherited = check_state == Qt.CheckState.PartiallyChecked
        checked = check_state == Qt.CheckState.Checked
        width_spin.setEnabled(inherited or checked)
        changes: dict[str, object] = {field_name: None if inherited else checked}
        if inherited:
            changes.update(self._scheme_local_inheritance_changes(field_name))
        self._update_style(**changes)

    def _on_section_edge_toggled(self, checked: bool) -> None:
        # 先落样式再同步：同步读的是 self._style 的新值（set_style 回显期间
        # _update_style 被 _syncing 挡掉，self._style 已是新值，同样成立）。
        self._update_style(section_edge_anim_enabled=checked)
        self._sync_section_edge_controls()

    def _on_section_edge_both_toggled(self, checked: bool) -> None:
        self._update_style(section_edge_both_animations=checked)

    def _sync_section_edge_controls(self) -> None:
        """段首尾子选项只在主开关打开时可用；关闭期间仍保留所选值。"""
        enabled = self._style.section_edge_anim_enabled
        self._section_head_anim_combo.setEnabled(enabled)
        self._section_tail_anim_combo.setEnabled(enabled)
        self._section_edge_both_check.setEnabled(enabled)

    def _sync_scanline_controls(self) -> None:
        """扫字线参数永久可编辑；模式决定第三列（颜色/亮度/来源）的显示切换。

        默认颜色：隐藏第三列的自定义色/亮度/来源，稳定回到出厂火色/水蓝；
        单独颜色：显示颜色；底色发光与跟随字体两档：显示亮度提升（共用
        参数）；复用配色方案：显示来源下拉。三者共用同一列位，行宽不变。
        """
        mode = self._style.scanline_mode
        enabled = bool(
            self._style.scanline_enabled
            or self._style.timing.karaoke_anim
            in {"scanline", "utopia_scanline", "zoom_pulse_scanline"}
        )
        self._scanline_enabled_switch.blockSignals(True)
        self._scanline_enabled_switch.setChecked(enabled)
        self._scanline_enabled_switch.blockSignals(False)
        forward = bool(getattr(self._style, "scanline_forward_enabled", True))
        reverse = bool(getattr(self._style, "scanline_reverse_enabled", False))
        scope = "both" if forward and reverse else ("reverse" if reverse else "forward")
        self._scanline_scope_pill.blockSignals(True)
        self._scanline_scope_pill.setCurrentItem(scope)
        self._scanline_scope_pill.blockSignals(False)
        if hasattr(self, "_scanline_blend_pill"):
            blend = str(getattr(self._style, "scanline_blend_mode", "normal") or "normal")
            if blend not in {"normal", "screen", "add"}:
                blend = "normal"
            self._scanline_blend_pill.blockSignals(True)
            self._scanline_blend_pill.setCurrentItem(blend)
            self._scanline_blend_pill.blockSignals(False)
            self._scanline_blend_pill.setEnabled(enabled)
        default_color = mode == "default"
        brighten = mode in {"brighten", "follow_before", "follow_after"}
        role = mode == "role"
        for control in (
            self._scanline_mode_combo,
            self._scanline_width_spin,
            self._scanline_color_btn,
            self._scanline_brightness_spin,
            self._scanline_role_combo,
            self._scanline_glow_spin,
            self._scanline_shape_combo,
            self._scanline_effect_combo,
        ):
            control.setEnabled(enabled)
        self._scanline_color_btn.setVisible(
            not brighten and not role and not default_color
        )
        self._scanline_brightness_spin.setVisible(brighten)
        self._scanline_role_combo.setVisible(role)
        if role:
            self._refresh_scanline_role_combo()
        # 扫字线形态与粒子特效：形态常驻（普通高亮/烈焰棒/水泡/自定义
        # 图片）；粒子档位为「无」时两个数值控件灰显。档位/数值都按样式
        # 回显，外部灌入样式同样走这里。
        shape = str(
            getattr(self._style, "scanline_shape", "band") or "band"
        )
        self._scanline_shape_combo.setCurrentIndex(
            max(0, self._scanline_shape_combo.findData(shape))
        )
        effect = str(
            getattr(self._style, "scanline_effect", "none") or "none"
        )
        self._scanline_effect_combo.setCurrentIndex(
            max(0, self._scanline_effect_combo.findData(effect))
        )
        self._sync_scanline_image_controls(enabled)

    def _sync_scanline_image_controls(self, enabled: bool) -> None:
        """自定义图片形态专属组：仅该形态显示，并回显素材/偏移/层级。

        素材缺失只改提示行（红字 + 工程目录回退说明），不动其它 UI——
        渲染端自动回退普通高亮带（2026-10 用户口径：仅回退不改 UI）。
        """

        if not hasattr(self, "_scanline_image_group"):
            return
        shape = str(
            getattr(self._style, "scanline_shape", "band") or "band"
        )
        image_mode = shape == "image"
        self._scanline_image_group.setVisible(image_mode)
        if not image_mode:
            return
        was_syncing = self._syncing
        self._syncing = True
        try:
            path = str(
                getattr(self._style, "scanline_image_path", "") or ""
            ).strip()
            self._scanline_image_path_edit.setText(path)
            missing = bool(path) and not scanline_image_available(path)
            self._scanline_image_missing_label.setVisible(missing)
            bind(self._scanline_image_missing_label.setText,
                "未找到图片文件：已回退普通高亮扫字线。请把素材放回原路径，"
                "或放到当前工程（.yurika）所在目录后重试。"
                if missing
                else ""
            )
            self._scanline_image_band_check.blockSignals(True)
            self._scanline_image_band_check.setChecked(
                bool(
                    getattr(
                        self._style, "scanline_image_band_enabled", True
                    )
                )
            )
            self._scanline_image_band_check.blockSignals(False)
            tokens = {
                token.strip()
                for token in str(
                    getattr(
                        self._style, "scanline_image_color_layers", ""
                    )
                    or ""
                ).split(",")
                if token.strip()
            }
            for token, check in self._scanline_image_layer_checks.items():
                check.blockSignals(True)
                check.setChecked(token in tokens)
                check.blockSignals(False)
            self._scanline_image_offset_x_control.setValue(
                self._scanline_display_px(
                    int(
                        getattr(
                            self._style, "scanline_image_offset_x_px", 0
                        )
                        or 0
                    )
                )
            )
            self._scanline_image_offset_y_control.setValue(
                self._scanline_display_px(
                    int(
                        getattr(
                            self._style, "scanline_image_offset_y_px", 0
                        )
                        or 0
                    )
                )
            )
            self._scanline_image_scale_control.setValue(
                int(
                    getattr(self._style, "scanline_image_scale_pct", 100)
                    or 100
                )
            )
            self._scanline_image_tint_strength_control.setValue(
                int(
                    getattr(
                        self._style,
                        "scanline_image_tint_strength_pct",
                        50,
                    )
                    or 0
                )
            )
        finally:
            self._syncing = was_syncing
        for control in (
            self._scanline_image_path_edit,
            self._scanline_image_pick_btn,
            self._scanline_image_clear_btn,
            self._scanline_image_band_check,
            self._scanline_image_offset_x_control,
            self._scanline_image_offset_y_control,
            self._scanline_image_scale_control,
            self._scanline_image_tint_strength_control,
            *self._scanline_image_layer_checks.values(),
        ):
            control.setEnabled(enabled)

    def _sync_fx_particle_controls(self) -> None:
        """按药丸当前目标回显粒子颜色/尺寸/数量。

        三类目标字段彻底解耦：入退场 ``anim_fx_*``、唱字装饰
        ``fx_particle_*``、扫字线粒子 ``scanline_effect_*``。颜色模式决定
        第三列显示双色槽还是来源下拉；取色层级只对来源配色四档启用；
        入退场粒子数量固定，目标为入退场时数量控件隐藏。
        """

        target = self._fx_target if self._fx_target in PARTICLE_TARGET_FIELDS else "sing"
        fields = PARTICLE_TARGET_FIELDS[target]
        scanline_target = target == "scanline"
        default_mode = "theme" if scanline_target else "color"
        mode = str(getattr(self._style, fields["mode"], default_mode) or default_mode)
        valid_modes = (
            {"theme", "color", "sakura", "follow_mix", "follow_before",
             "follow_after", "role"}
            if scanline_target
            else {"color", "sakura", "follow_mix", "follow_before",
                  "follow_after", "role"}
        )
        if mode not in valid_modes:
            mode = default_mode
        options = (
            SCANLINE_PARTICLE_COLOR_MODE_OPTIONS
            if scanline_target
            else FX_PARTICLE_COLOR_MODE_OPTIONS
        )
        was_syncing = self._syncing
        self._syncing = True
        try:
            combo = self._fx_particle_mode_combo
            combo.blockSignals(True)
            try:
                if [
                    combo.itemData(index) for index in range(combo.count())
                ] != [value for _label, value in options]:
                    combo.clear()
                    for label, value in options:
                        add_choice(combo, label, value)
                combo.setCurrentIndex(max(0, combo.findData(mode)))
            finally:
                combo.blockSignals(False)

            layers = str(
                getattr(self._style, fields["layers"], "solid") or "solid"
            )
            layers_combo = self._fx_particle_layers_combo
            layers_combo.blockSignals(True)
            try:
                layers_combo.setCurrentIndex(
                    max(0, layers_combo.findData(layers))
                )
            finally:
                layers_combo.blockSignals(False)

            size_field = fields["size"]
            if scanline_target:
                self._fx_size_spin.setRange(5, 200)
                size_value = int(
                    getattr(self._style, size_field, 30)
                )
            else:
                self._fx_size_spin.setRange(5, 200)
                size_value = int(
                    round(
                        float(getattr(self._style, size_field, 0.40)) * 100.0
                    )
                )
            self._fx_size_spin.blockSignals(True)
            self._fx_size_spin.setValue(min(max(size_value, 5), 200))
            self._fx_size_spin.blockSignals(False)

            count_field = fields["count"]
            self._fx_count_spin.blockSignals(True)
            try:
                if count_field is None:
                    # 入退场数量固定 14：控件保持可见但停用（用户口径：
                    # 不可调不等于隐藏）。
                    self._fx_count_spin.setVisible(True)
                    self._fx_count_spin.setEnabled(False)
                    self._fx_count_spin.setRange(1, 64)
                    self._fx_count_spin.setValue(14)
                else:
                    self._fx_count_spin.setVisible(True)
                    self._fx_count_spin.setEnabled(True)
                    if scanline_target:
                        self._fx_count_spin.setRange(1, 32)
                        count_value = int(
                            getattr(self._style, count_field, 4)
                        )
                    else:
                        self._fx_count_spin.setRange(2, 64)
                        count_value = int(
                            getattr(self._style, count_field, 14)
                        )
                    self._fx_count_spin.setValue(count_value)
            finally:
                self._fx_count_spin.blockSignals(False)

            # 速度调整：三类目标各自独立（-1000~1000，0 = 原速），滑条与
            # 输入框共用同一个值，回显期间屏蔽信号防止写回样式。
            speed_field = fields.get("speed")
            if speed_field and hasattr(self, "_fx_speed_control"):
                speed_control = self._fx_speed_control
                speed_control.blockSignals(True)
                try:
                    speed_control.setValue(
                        clamp_particle_speed_pct(
                            getattr(self._style, str(speed_field), 0)
                        )
                    )
                finally:
                    speed_control.blockSignals(False)

            life_mode_field = fields.get("life_mode")
            life_mode = str(getattr(self._style, life_mode_field, "auto")) if life_mode_field else "auto"
            life_combo = self._fx_life_mode_combo
            life_combo.blockSignals(True)
            try:
                life_combo.setCurrentIndex(max(0, life_combo.findData(life_mode)))
            finally:
                life_combo.blockSignals(False)
            for slot, spin in (("life_min", self._fx_life_min_spin), ("life_max", self._fx_life_max_spin)):
                field = fields.get(slot)
                spin.blockSignals(True)
                try:
                    spin.setValue(int(getattr(self._style, field, 600 if slot == "life_min" else 1200)) if field else 600)
                finally:
                    spin.blockSignals(False)
            show_life = target != "anim"
            self._fx_life_mode_field.setVisible(show_life)
            self._fx_life_min_field.setVisible(show_life and life_mode != "auto")
            self._fx_life_max_field.setVisible(show_life and life_mode == "range")
            self._fx_grid.refresh_layout()

            color1 = str(
                getattr(self._style, fields["color"], "#FFFFFF") or "#FFFFFF"
            )
            color2 = str(
                getattr(self._style, fields["color2"], "#FFFFFF") or "#FFFFFF"
            )
            self._fx_color_btn.set_color(color1)
            self._fx_color_btn2.set_color(color2)

            follow = mode in {
                "sakura", "follow_mix", "follow_before", "follow_after",
            }
            role = mode == "role"
            theme = mode == "theme"
            self._fx_color_slot.setVisible(mode == "color")
            self._fx_particle_role_combo.setVisible(role)
            if hasattr(self, "_fx_color_field"):
                self._fx_color_field.setVisible(mode == "color" or role)
            self._fx_particle_layers_combo.setEnabled(
                mode in {"follow_before", "follow_after", "follow_mix", "role"}
            )
            if role:
                self._refresh_fx_particle_role_combo()
            else:
                self._fx_particle_role_combo.blockSignals(True)
                try:
                    self._fx_particle_role_combo.hide()
                finally:
                    self._fx_particle_role_combo.blockSignals(False)
            self._fx_particle_mode_combo.setEnabled(True)
            self._fx_size_spin.setEnabled(True)
            self._fx_color_slot.setEnabled(True)
            self._fx_particle_layers_combo.setEnabled(
                mode in {"follow_before", "follow_after", "follow_mix", "role"}
            )
        finally:
            self._syncing = was_syncing

    def _on_fx_target_changed(self, target: str) -> None:
        """药丸切换当前编辑的粒子对象（不写样式）。"""

        if target not in PARTICLE_TARGET_FIELDS or target == self._fx_target:
            return
        self._fx_target = target
        self._sync_fx_particle_controls()

    def _fx_field(self, slot: str) -> str:
        fields = PARTICLE_TARGET_FIELDS.get(self._fx_target, {})
        field = fields.get(slot)
        if not field:
            raise KeyError(f"未知粒子目标字段: {self._fx_target}/{slot}")
        return str(field)

    def _on_fx_color_mode_changed(self, mode: object) -> None:
        if self._syncing or mode is None:
            return
        self._update_style(**{self._fx_field("mode"): str(mode)})

    def _on_fx_role_name_changed(self, name: object) -> None:
        if self._syncing:
            return
        self._update_style(**{self._fx_field("role"): name})

    def _on_fx_layers_changed(self, layers: object) -> None:
        if self._syncing or layers is None:
            return
        self._update_style(**{self._fx_field("layers"): str(layers)})

    def _on_fx_size_changed(self, value: int) -> None:
        if self._syncing:
            return
        field = self._fx_field("size")
        if self._fx_target == "scanline":
            self._update_style(**{field: int(value)})
        else:
            self._update_style(**{field: float(value) / 100.0})

    def _on_fx_count_changed(self, value: int) -> None:
        if self._syncing:
            return
        field = PARTICLE_TARGET_FIELDS.get(self._fx_target, {}).get("count")
        if field is None:
            return
        self._update_style(**{str(field): int(value)})

    def _on_fx_speed_changed(self, value: int) -> None:
        if self._syncing:
            return
        field = PARTICLE_TARGET_FIELDS.get(self._fx_target, {}).get("speed")
        if not field:
            return
        self._update_style(
            **{str(field): clamp_particle_speed_pct(value)}
        )

    def _on_fx_life_mode_changed(self, mode: object) -> None:
        if self._syncing or mode not in {"auto", "fixed", "range"} or self._fx_target == "anim":
            return
        self._update_style(**{self._fx_field("life_mode"): str(mode)})

    def _on_fx_life_value_changed(self, slot: str, value: int) -> None:
        if self._syncing or self._fx_target == "anim":
            return
        value = max(50, min(10000, int(value)))
        changes = {self._fx_field(f"life_{slot}"): value}
        other_slot = "max" if slot == "min" else "min"
        other_field = self._fx_field(f"life_{other_slot}")
        other = int(getattr(self._style, other_field))
        if (slot == "min" and value > other) or (slot == "max" and value < other):
            changes[other_field] = value
        self._update_style(**changes)

    def _refresh_fx_particle_role_combo(self) -> None:
        """粒子颜色「复用配色方案」的来源下拉（当前目标独立引用）。"""
        if hasattr(self, "_fx_particle_role_combo"):
            name_field = PARTICLE_TARGET_FIELDS.get(
                self._fx_target, {}
            ).get("role", "fx_particle_role_name")
            self._refresh_role_source_combo(
                self._fx_particle_role_combo,
                str(getattr(self._style, str(name_field), None) or ""),
            )

    def _refresh_scanline_role_combo(self) -> None:
        """按当前方案表重建扫字线/指示灯/音量柱/粒子颜色的「配色来源」下拉。

        四个下拉同一套来源表与回显规则：见 :meth:`_refresh_role_source_combo`。
        """
        if "effects" in self._pending_pages:
            return
        for attribute, field in (
            ("_scanline_role_combo", "scanline_role_name"),
            ("_lit_role_combo", "lit_role_name"),
            ("_volume_role_combo", "volume_role_name"),
        ):
            if hasattr(self, attribute):
                self._refresh_role_source_combo(
                    getattr(self, attribute),
                    str(getattr(self._style, field, None) or ""),
                )
        self._refresh_fx_particle_role_combo()

    def _refresh_role_source_combo(
        self, combo: _WheelFocusedComboBox, selected: str
    ) -> None:
        """按当前方案表重建一个「配色来源」下拉并回显所选条目。

        「全局默认」（主样式自身配色，保留键）与「标题」方案恒在列表前
        列：没建过任何角色的项目也能立刻选用，下拉永不为空。引用悬空
        （历史项目/手工 JSON）时保留幽灵条目展示原名，不静默改写样式
        数据；渲染端按悬空回退处理（扫字线回单独颜色，指示灯/音量柱回
        「自动配合字体」口径）。
        """
        combo.blockSignals(True)
        try:
            combo.clear()
            entries = [
                ("全局默认", SCANLINE_GLOBAL_ROLE_KEY),
                ("标题", TITLE_SCHEME_NAME),
            ]
            names = {SCANLINE_GLOBAL_ROLE_KEY, TITLE_SCHEME_NAME}
            for name in self._role_controller.names:
                if name not in names:
                    names.add(name)
                    entries.append((name, name))
            if selected and selected not in names:
                entries.append((selected, selected))
            for label, value in entries:
                if value in (SCANLINE_GLOBAL_ROLE_KEY, TITLE_SCHEME_NAME):
                    add_choice(combo, label, value)
                else:
                    combo.addItem(label, value)
            combo.setCurrentIndex(max(0, combo.findData(selected)))
            combo.setEnabled(bool(combo.count()))
        finally:
            combo.blockSignals(False)

    def _update_ruby_font_override(self, **changes) -> None:
        changes["ruby_font_follow_main"] = False
        self._update_style(**changes)

    def _merged_scheme_style(self) -> Style:
        """当前方案合并全局后的生效样式（含角色对全局比例的覆盖规则）。"""
        return style_for_role(self._style, self._current_custom_scheme_name())

    def _effective_ruby_font_size(self) -> int:
        return effective_ruby_font_size_px(self._merged_scheme_style())

    #: 注音字号「按主文字比例」：槽位 → (百分比字段, 固定字号字段)。
    _RUBY_SIZE_RATIO_FIELDS = {
        ("ruby", "japanese"): ("ruby_font_size_pct", "ruby_font_size_px"),
        ("ruby", "latin"): ("ruby_latin_font_size_pct", "ruby_latin_font_size_px"),
    }

    @staticmethod
    def _ruby_slot_font_size(merged: Style, slot: tuple[str, str]) -> int:
        """注音某槽当前实际生效的字号（英数槽跟随时取注音日文）。"""
        size = effective_ruby_font_size_px(merged)
        if slot == ("ruby", "latin"):
            return effective_ruby_latin_font_size_px(merged) or size
        return size

    @staticmethod
    def _ruby_size_pct_for(merged: Style, size: int) -> int:
        return normalize_ruby_font_size_pct(
            round(size * 100 / max(int(merged.font_size_px), 1))
        ) or 1

    def _sync_ruby_font_size_ratio_controls(
        self, slot: tuple[str, str] = ("ruby", "japanese")
    ) -> None:
        """比例开关、百分比与字号输入框互斥显示，不触发写回。

        英数槽开比例时「字号跟随注音日文」不再生效，一并取消勾选并置灰。
        """
        controls = getattr(self, "_ruby_font_size_ratio_controls", {}).get(slot)
        if controls is None:
            return
        check, pct_spin = controls
        merged = self._merged_scheme_style()
        pct_field, _px_field = self._RUBY_SIZE_RATIO_FIELDS[slot]
        pct = int(getattr(merged, pct_field) or 0)
        ratio = pct > 0
        size = self._ruby_slot_font_size(merged, slot)
        if not ratio:
            pct = self._ruby_size_pct_for(merged, size)
        latin = slot == ("ruby", "latin")
        size_spin = self._ruby_font_latin_size_spin if latin else self._ruby_font_size_spin
        follow_check = self._font_size_follow_checks.get(slot) if latin else None
        widgets = [check, pct_spin, size_spin]
        if follow_check is not None:
            widgets.append(follow_check)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            check.setChecked(ratio)
            pct_spin.setValue(pct)
            pct_spin.setEnabled(ratio)
            if ratio or not latin:
                size_spin.setValue(size)
                size_spin.setEnabled(not ratio)
            if follow_check is not None:
                if ratio:
                    follow_check.setChecked(False)
                follow_check.setEnabled(not ratio)
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def _on_ruby_font_size_ratio_toggled(
        self, slot: tuple[str, str], checked: bool
    ) -> None:
        """切换注音某槽的比例模式；换算当前生效字号，画面不跳。"""
        if self._syncing:
            return
        merged = self._merged_scheme_style()
        size = self._ruby_slot_font_size(merged, slot)
        pct_field, px_field = self._RUBY_SIZE_RATIO_FIELDS[slot]
        if checked:
            self._update_style(**{pct_field: self._ruby_size_pct_for(merged, size)})
        else:
            self._update_style(**{pct_field: 0, px_field: size})

    def _on_ruby_font_size_pct_changed(self, slot: tuple[str, str], value: int) -> None:
        check, _pct_spin = self._ruby_font_size_ratio_controls[slot]
        if self._syncing or not check.isChecked():
            return
        pct_field, _px_field = self._RUBY_SIZE_RATIO_FIELDS[slot]
        self._update_style(**{pct_field: normalize_ruby_font_size_pct(value) or 1})

    def _effective_font_family(self, slot: tuple[str, str]) -> str:
        font_combo, _weight_combo, _inheritance_label = self._font_controls[slot]
        if not font_combo.is_inherited():
            return font_combo.currentFont().family()
        parent_slot = {
            ("main", "latin"): ("main", "japanese"),
            ("ruby", "japanese"): ("main", "japanese"),
            ("ruby", "latin"): ("ruby", "japanese"),
        }.get(slot)
        if parent_slot is None:
            return font_combo.currentFont().family()
        return self._effective_font_family(parent_slot)

    def _refresh_font_weight_combo(
        self,
        slot: tuple[str, str],
        *,
        preferred_weight: Optional[int] = None,
    ) -> int:
        _font_combo, weight_combo, inheritance_label = self._font_controls[slot]
        if preferred_weight is None:
            current_data = weight_combo.currentData()
            preferred_weight = int(current_data) if current_data is not None else 400
        family = self._effective_font_family(slot)
        # 缓存键包含字体库代际：字体装卸 / 同名字体替换推进代际后，
        # 可用字重与「模拟/越界」标注必须重新解析，不能沿用旧选项。
        cache_key = (capabilities_generation(), family)
        if (
            self._weight_combo_families.get(slot) == cache_key
            and weight_combo.count() > 0
        ):
            # 选项表已对应该字体族与代际：分开处理「重建选项」与「选择
            # 字重」——只有目标字重变化时不 clear()/addItem()，仅调整
            # 选中项（下拉重建是 UI 线程的隐性开销大户）。
            if weight_combo.currentData() == preferred_weight:
                return preferred_weight
            weights = tuple(
                weight_combo.itemData(index)
                for index in range(weight_combo.count())
                if weight_combo.itemData(index) is not None
            )
            if preferred_weight == 0 and inheritance_label is not None:
                selected_weight = 0
            else:
                selected_weight = min(
                    weights,
                    key=lambda candidate: (
                        abs(int(candidate) - int(preferred_weight)),
                        int(candidate),
                    ),
                )
            was_blocked = weight_combo.blockSignals(True)
            try:
                weight_combo.setCurrentIndex(
                    max(0, weight_combo.findData(selected_weight))
                )
            finally:
                weight_combo.blockSignals(was_blocked)
            return selected_weight
        items = _font_weight_combo_items(family)
        weights = tuple(weight for weight, _label in items)
        if preferred_weight == 0 and inheritance_label is not None:
            selected_weight = 0
        else:
            selected_weight = min(
                weights,
                key=lambda candidate: (abs(candidate - int(preferred_weight)), candidate),
            )

        was_blocked = weight_combo.blockSignals(True)
        try:
            weight_combo.clear()
            if inheritance_label is not None:
                add_choice(weight_combo, inheritance_label, 0)
            for weight, label in items:
                add_choice(weight_combo, label, weight)
            weight_combo.setCurrentIndex(
                max(0, weight_combo.findData(selected_weight))
            )
        finally:
            weight_combo.blockSignals(was_blocked)
        self._weight_combo_families[slot] = cache_key
        return selected_weight

    def _refresh_font_weight_combos(
        self,
        preferred_weights: Optional[dict[tuple[str, str], int]] = None,
    ) -> dict[tuple[str, str], int]:
        preferred_weights = preferred_weights or {}
        resolved: dict[tuple[str, str], int] = {}
        for slot in (
            ("main", "japanese"),
            ("main", "latin"),
            ("ruby", "japanese"),
            ("ruby", "latin"),
        ):
            resolved[slot] = self._refresh_font_weight_combo(
                slot,
                preferred_weight=preferred_weights.get(slot),
            )
        return resolved

    @staticmethod
    def _font_weight_change(slot: tuple[str, str], weight: int) -> tuple[str, object]:
        field_name = {
            ("main", "japanese"): "font_weight",
            ("main", "latin"): "latin_font_weight",
            ("ruby", "japanese"): "ruby_font_weight",
            ("ruby", "latin"): "ruby_latin_font_weight",
        }[slot]
        value: object = int(weight)
        if slot != ("main", "japanese") and weight == 0:
            value = None
        return field_name, value

    def _on_font_family_changed(
        self, slot: tuple[str, str], font: QFont
    ) -> None:
        # 程序回填（_sync_subtitle_scheme_controls 等）期间直接忽略：
        # 字重下拉由同步流程自己按方案值刷新，这里再刷一遍是纯重复工作。
        if self._syncing:
            return
        previous_weights = {
            current_slot: int(controls[1].currentData())
            for current_slot, controls in self._font_controls.items()
            if controls[1].currentData() is not None
        }
        resolved_weights = self._refresh_font_weight_combos(previous_weights)

        font_combo, _weight_combo, _inheritance_label = self._font_controls[slot]
        family_field = {
            ("main", "japanese"): "font_family",
            ("main", "latin"): "font_family_latin",
            ("ruby", "japanese"): "ruby_font_family",
            ("ruby", "latin"): "ruby_font_family_latin",
        }[slot]
        changes: dict[str, object] = {
            family_field: None if font_combo.is_inherited() else font.family()
        }
        for current_slot, resolved_weight in resolved_weights.items():
            if (
                current_slot == slot
                or resolved_weight != previous_weights.get(current_slot)
            ):
                field_name, value = self._font_weight_change(
                    current_slot, resolved_weight
                )
                changes[field_name] = value
        if slot[0] == "ruby":
            changes["ruby_font_follow_main"] = False
        follow_fields = [
            name for name, val in changes.items()
            if val is None and name in N3_FONT_INHERITANCE_FIELDS
        ]
        if follow_fields:
            changes = {
                **self._scheme_local_inheritance_changes(*follow_fields),
                **changes,
            }
        self._update_style(**changes)

    def _make_character_layout_group(self, parent: QWidget) -> QWidget:
        """左侧紧凑字符排版组，与智能水平共享幕布侧边区域。"""
        group = QWidget(parent)
        self._character_layout_section = group
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        layout.addWidget(_subgroup_label("字符排版"))

        fields = QWidget(group)
        fields_layout = QHBoxLayout(fields)
        fields_layout.setContentsMargins(0, 0, 0, 0)
        fields_layout.setSpacing(8)

        self._letter_spacing_spin = _spin(
            -_LAYOUT_SIZE_MAX_PX, _LAYOUT_SIZE_MAX_PX, suffix=" px", cls=_CharacterSpacingSpinBox
        )
        self._letter_spacing_spin.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        bind(self._letter_spacing_spin.setToolTip,
            "同一行内相邻字形之间的额外间距（N3 字間），可为负让文字收紧；"
            "默认 7px 来自 N3。"
        )
        self._letter_spacing_spin.valueChanged.connect(
            lambda value: self._update_layout_field(letter_spacing_px=value)
        )
        fields_layout.addWidget(_field("字间距", self._letter_spacing_spin))

        self._space_width_spin = _spin(10, 100, suffix=" %", cls=_CharacterSpacingSpinBox)
        self._space_width_spin.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        bind(self._space_width_spin.setToolTip,
            "半角空格的渲染宽度相对原字体的百分比；日文歌词里的英文词间距用它微调。"
        )
        self._space_width_spin.valueChanged.connect(
            lambda value: self._update_layout_field(space_width_percent=value)
        )
        fields_layout.addWidget(_field("空格宽度", self._space_width_spin))

        layout.addWidget(fields)
        return group

    def _make_ruby_section(
        self, parent: Optional[QWidget] = None, *, inline: bool = False
    ) -> QWidget:
        return self._layout_page_builder.make_ruby_section(parent, inline=inline)

    def _apply_main_colors_to_ruby(self) -> None:
        if self._syncing:
            return
        # 只复制颜色和填充矩阵；装饰参数保持当前生效值（跟随中则先物化
        # 快照），字体卡片里的描边尺寸不属于这个按钮的职责。
        changes = self._ruby_independence_changes()
        changes["ruby_karaoke_colors"] = deepcopy(self._current_karaoke_colors())
        self._update_style(**changes)

    def _on_ruby_colors_follow_main_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        if checked:
            # 打开跟随：清空全部独立覆盖（配色矩阵 + 装饰参数），文字、
            # 描边、装饰及填充全部实时同步主文字。
            self._update_style(
                ruby_colors_follow_main=True,
                ruby_karaoke_colors=None,
                **{
                    field_name: None
                    for field_name in RUBY_DECORATION_OVERRIDE_FIELDS
                },
            )
            return
        # 关闭跟随：整卡快照当前生效值，颜色矩阵与装饰参数全部转为独立，
        # 保证外观不跳变。
        self._update_style(**self._ruby_independence_changes())

    def _sync_ruby_color_follow_controls(self) -> None:
        if not hasattr(self, "_ruby_colors_follow_main_check"):
            return
        follows_main = bool(self._scheme_value("ruby_colors_follow_main"))
        self._ruby_colors_follow_main_check.blockSignals(True)
        try:
            self._ruby_colors_follow_main_check.setChecked(follows_main)
        finally:
            self._ruby_colors_follow_main_check.blockSignals(False)
        # 跟随时已经是实时同步；一次性复制按钮只在独立配色时有意义。
        self._ruby_apply_main_btn.setEnabled(not follows_main)

    def _set_ruby_color_controls_visible(self, visible: bool) -> None:
        if not hasattr(self, "_ruby_color_actions_row"):
            return
        if getattr(self, "_lower_ruby_editor_mode", False):
            visible = False
        self._ruby_color_actions_row.setVisible(visible)
        self._ruby_colors_follow_main_check.setVisible(visible)
        self._ruby_apply_main_btn.setVisible(visible)

    def _make_color_section(
        self, parent: Optional[QWidget] = None, *, inline: bool = False
    ) -> QWidget | Generator[None, None, QWidget]:
        return self._role_color_page_builder.make_section(parent, inline=inline, incremental=self._defer_pages)

    def _decoration_sync_enabled(self) -> bool:
        value = self._scheme_value("decoration_before_sync")
        return True if value is None else bool(value)

    def _route_decoration_changes(self, changes: dict) -> dict:
        """按当前走字前后把装饰编辑路由到对应槽位。

        「同步」开启时前后共用一组值：任一侧编辑都同时写入走字前与走字后
        槽（以走字前为源再复制到走字后）。关闭时只写当前状态槽。发光宽度
        本来就是前后独立槽，不做同步。
        """
        state_before = self._current_color_state_key() == "before"
        synced = self._decoration_sync_enabled()
        routed: dict[str, object] = {}
        for field, value in changes.items():
            before_field = _DECORATION_BEFORE_SLOTS.get(field)
            if before_field is None:
                routed[field] = value
            elif synced:
                routed[before_field] = value
                routed[field] = value
            elif state_before:
                routed[before_field] = value
            else:
                routed[field] = value
        return routed

    def _seed_visible_decoration(
        self, routed: dict, source: dict
    ) -> dict:
        """切到发光/阴影时补上能画出东西的最小参数。

        N3 导入 / 手工改到 0 的方案里常常是「装饰类型 = 阴影，位移 0/0」或
        「发光宽 = 0」——等于没有装饰。用户在装饰类型里 无 → 阴影 → 发光
        来回切，画面一动不动，看起来像控件坏了。这里只在收到装饰类型变更、
        且该侧参数**全为 0**（本来就画不出任何东西）时补出厂默认值；任何
        非 0 的既有值一律不动，用户手动把参数调回 0 也不受影响。
        """
        seed: dict[str, object] = {}
        ruby_subject = self._current_color_subject_key() == "ruby"

        def current(field: str, *, after: bool) -> int:
            """该编辑主体当前的生效值（注音独立槽位与主文字分开读）。"""
            if ruby_subject:
                ruby_field = _RUBY_DECORATION_SLOTS.get(field, field)
                return int(self._effective_ruby_decoration_values(after=after).get(ruby_field) or 0)
            value = self._scheme_value(field)
            if value is None and field.startswith("shadow_before_offset_"):
                value = self._scheme_value(field.replace("shadow_before_", "shadow_"))
            return int(value or 0)

        for kind_field, state in (
            ("decoration_kind", "after"),
            ("decoration_kind_before", "before"),
        ):
            if routed.get(kind_field) not in {"glow", "shadow", "both"}:
                continue
            if routed[kind_field] in {"glow", "both"}:
                radius_field = (
                    "glow_before_radius_px"
                    if state == "before"
                    else "glow_after_radius_px"
                )
                if (radius_field not in routed and radius_field not in source
                    and max(current(radius_field, after=state == "after"), 0) <= 0):
                    seed[radius_field] = 2
            if routed[kind_field] in {"shadow", "both"}:
                x_field, y_field = (
                    ("shadow_before_offset_x", "shadow_before_offset_y")
                    if state == "before"
                    else ("shadow_offset_x", "shadow_offset_y")
                )
                if (x_field not in routed and y_field not in routed
                    and not (abs(current(x_field, after=state == "after"))
                             or abs(current(y_field, after=state == "after"))
                             or current("shadow_blur_px", after=state == "after")
                             or current("shadow_spread_px", after=state == "after"))):
                    seed.setdefault(x_field, 5)
                    seed.setdefault(y_field, 5)
        if not seed:
            return routed
        merged = dict(routed)
        merged.update(seed)
        return merged

    def _implied_decoration_kind(self, routed: dict) -> dict:
        """调大某一侧的发光/阴影参数时，把该侧的装饰类型一并切过去。

        「装饰类型」和「走字前/走字后发光」「阴影 X/Y」并排在同一张卡里：
        用户把发光从 0 调大、或把阴影位移拨开，就是在要这个装饰。可类型还
        停在「无」或另一档时，这些参数一个像素都不会画——预览「保持原来的
        样子」，看起来像控件坏了（存量方案里「类型=阴影、位移 0/0」很常见）。

        只在参数被改成非 0 时补类型：调回 0 是关闭，不做任何切换。
        已经显式改类型的调用不会被覆盖。
        """
        implied = dict(routed)
        def add_layer(kind_field: str, layer: str) -> None:
            if self._current_color_subject_key() == "ruby":
                ruby_field = _RUBY_DECORATION_SLOTS[kind_field]
                current = self._effective_ruby_decoration_values(
                    after=kind_field == "decoration_kind"
                )[ruby_field]
            else:
                current = self._scheme_value(kind_field) or self._scheme_value("decoration_kind")
            current = str(implied.get(kind_field) or current or "none")
            layers = ({"shadow", "glow"} if current == "both" else {current}) & {"shadow", "glow"}
            layers.add(layer)
            implied[kind_field] = "both" if len(layers) == 2 else layer
        for radius_field, kind_field in (
            ("glow_before_radius_px", "decoration_kind_before"),
            ("glow_after_radius_px", "decoration_kind"),
        ):
            if kind_field in routed:
                continue
            if int(routed.get(radius_field) or 0) > 0:
                add_layer(kind_field, "glow")
        for offset_fields, kind_field in (
            (
                ("shadow_before_offset_x", "shadow_before_offset_y"),
                "decoration_kind_before",
            ),
            (("shadow_offset_x", "shadow_offset_y"), "decoration_kind"),
        ):
            if kind_field in routed:
                continue
            if any(
                abs(int(routed.get(field) or 0)) > 0 for field in offset_fields
            ):
                add_layer(kind_field, "shadow")
        return implied

    def _toggle_decoration_layer(self, layer: str, enabled: bool) -> None:
        if self._syncing:
            return
        after = self._current_color_state_key() == "after"
        if self._current_color_subject_key() == "ruby":
            values = self._effective_ruby_decoration_values(after=after)
            field = "ruby_decoration_kind" if after else "ruby_decoration_kind_before"
            kind = str(values[field])
        else:
            field = "decoration_kind" if after else "decoration_kind_before"
            kind = str(self._scheme_value(field) or self._scheme_value("decoration_kind"))
        layers = ({"shadow", "glow"} if kind == "both" else {kind}) & {"shadow", "glow"}
        if enabled:
            layers.add(layer)
        else:
            layers.discard(layer)
        new_kind = "both" if len(layers) == 2 else next(iter(layers), "none")
        self._update_shared_decoration(decoration_kind=new_kind)

    def _update_shared_decoration(self, **changes) -> None:
        """装饰编辑按配色主体路由：主文字槽位是权威存储；注音在独立模式
        下写自己的覆盖槽，跟随中编辑则先整卡快照退出跟随（与编辑注音填充
        颜色的行为一致）。"""
        routed = self._route_decoration_changes(changes)
        routed = self._implied_decoration_kind(routed)
        routed = self._seed_visible_decoration(routed, changes)
        if self._current_color_subject_key() == "ruby":
            self._update_ruby_decoration(**routed)
            return
        shared = dict(routed)
        if bool(self._scheme_value("ruby_colors_follow_main")):
            # 跟随中：注音装饰实时读主文字，清掉遗留独立覆盖保持同步。
            shared.update(
                {
                    ruby_field: None
                    for field, ruby_field in _RUBY_DECORATION_SLOTS.items()
                    if field in routed
                }
            )
        self._update_style(**shared)

    def _update_glow_strength(self, value: float) -> None:
        """发光强度是主文字槽位，走字前后与注音共用，不经注音路由。"""
        if self._syncing:
            return
        self._update_style(glow_strength=round(float(value), 2))

    def _update_ruby_decoration(self, **changes) -> None:
        snapshot: dict[str, object] = {}
        if bool(self._scheme_value("ruby_colors_follow_main")):
            snapshot.update(self._ruby_independence_changes())
        snapshot.update(
            {
                _RUBY_DECORATION_SLOTS[field]: value
                for field, value in changes.items()
                if field in _RUBY_DECORATION_SLOTS
            }
        )
        self._update_style(**snapshot)

    def _on_decoration_sync_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        if checked:
            # 开启同步：以走字前当前生效值为源，物化并复制到走字后；之后
            # 任一侧编辑都会同时写两侧。发光宽度保持前后独立。
            kind = self._scheme_value("decoration_kind_before")
            kind = (
                str(kind)
                if kind is not None
                else str(self._scheme_value("decoration_kind"))
            )
            concentration = self._scheme_value("glow_before_concentration_level")
            concentration = (
                int(concentration)
                if concentration is not None
                else int(self._scheme_value("glow_concentration_level"))
            )
            shadow_x = self._scheme_value("shadow_before_offset_x")
            shadow_x = (
                int(shadow_x)
                if shadow_x is not None
                else int(self._scheme_value("shadow_offset_x"))
            )
            shadow_y = self._scheme_value("shadow_before_offset_y")
            shadow_y = (
                int(shadow_y)
                if shadow_y is not None
                else int(self._scheme_value("shadow_offset_y"))
            )
            changes: dict[str, object] = {
                "decoration_before_sync": True,
                "decoration_kind_before": kind,
                "decoration_kind": kind,
                "glow_before_concentration_level": concentration,
                "glow_concentration_level": concentration,
                "shadow_before_offset_x": shadow_x,
                "shadow_offset_x": shadow_x,
                "shadow_before_offset_y": shadow_y,
                "shadow_offset_y": shadow_y,
            }
            if not bool(self._scheme_value("ruby_colors_follow_main")):
                # 注音独立模式同样以注音走字前值为源复制到走字后；发光
                # 宽度不参与同步，保持各自槽位。
                before_values = self._effective_ruby_decoration_values(
                    after=False
                )
                after_field_by_before = {
                    "ruby_decoration_kind_before": "ruby_decoration_kind",
                    "ruby_glow_before_concentration_level": (
                        "ruby_glow_concentration_level"
                    ),
                    "ruby_shadow_before_offset_x": "ruby_shadow_offset_x",
                    "ruby_shadow_before_offset_y": "ruby_shadow_offset_y",
                }
                for before_field, after_field in after_field_by_before.items():
                    changes[before_field] = before_values[before_field]
                    changes[after_field] = before_values[before_field]
            self._update_style(**changes)
            return
        # 关闭同步：把当前生效的走字前值物化到独立槽，外观不跳变。
        kind = self._scheme_value("decoration_kind_before")
        kind = (
            str(kind)
            if kind is not None
            else str(self._scheme_value("decoration_kind"))
        )
        concentration = self._scheme_value("glow_before_concentration_level")
        concentration = (
            int(concentration)
            if concentration is not None
            else int(self._scheme_value("glow_concentration_level"))
        )
        shadow_x = self._scheme_value("shadow_before_offset_x")
        shadow_x = (
            int(shadow_x)
            if shadow_x is not None
            else int(self._scheme_value("shadow_offset_x"))
        )
        shadow_y = self._scheme_value("shadow_before_offset_y")
        shadow_y = (
            int(shadow_y)
            if shadow_y is not None
            else int(self._scheme_value("shadow_offset_y"))
        )
        changes: dict[str, object] = {
            "decoration_before_sync": False,
            "decoration_kind_before": kind,
            "glow_before_concentration_level": concentration,
            "shadow_before_offset_x": shadow_x,
            "shadow_before_offset_y": shadow_y,
        }
        if not bool(self._scheme_value("ruby_colors_follow_main")):
            # 注音独立模式：同步物化注音自己的走字前值；跟随模式继续镜像
            # 主文字，不写入独立槽。
            before_values = self._effective_ruby_decoration_values(after=False)
            for field in (
                "ruby_decoration_kind_before",
                "ruby_glow_before_concentration_level",
                "ruby_shadow_before_offset_x",
                "ruby_shadow_before_offset_y",
            ):
                changes[field] = before_values[field]
        self._update_style(**changes)

    def _make_solid_fill_page(self) -> QWidget:
        return self._role_fill_pages_builder.make_solid_page()

    def _make_gradient_fill_page(self) -> QWidget:
        return self._role_fill_pages_builder.make_gradient_page()

    def _show_gradient_copy_success(self) -> None:
        InfoBar.success(
            title=t("复制成功"),
            content=t("渐变信息已复制到剪贴板。"),
            parent=self,
            duration=2500,
        )

    def _show_split_copy_success(self) -> None:
        InfoBar.success(
            title=t("复制成功"),
            content=t("拼色信息已复制到剪贴板。"),
            parent=self,
            duration=2500,
        )

    def _show_color_info_paste_success(self, kind: str) -> None:
        InfoBar.success(
            title=t("粘贴成功"),
            content=t("{kind}信息已应用到当前图层。", kind=t(kind)),
            parent=self,
            duration=2500,
        )

    def _show_color_info_paste_invalid(self, kind: str, reason: str) -> None:
        InfoBar.warning(
            title=t("无法直接粘贴{kind}信息", kind=t(kind)),
            content=t("{reason} 请在弹出的窗口中检查或修改。", reason=reason),
            parent=self,
            duration=3500,
        )

    def _make_split_fill_page(self) -> QWidget:
        return self._role_fill_pages_builder.make_split_page()
    @staticmethod
    def _arrange_stop_editor(
        layout: QGridLayout,
        bar_field: QWidget,
        color_field: QWidget,
        position_field: QWidget,
        *,
        vertical: bool,
        footer: QWidget | None = None,
        actions: QWidget | None = None,
    ) -> None:
        """Place vertical bars left with two stacked editors on the right."""
        while layout.count():
            layout.takeAt(0)
        if vertical:
            bar_field.setSizePolicy(
                QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred
            )
            layout.addWidget(bar_field, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
            # Keep label → control spacing identical to ordinary fields such as
            # “描边宽度”. Without AlignTop, the tall color bar stretches both grid
            # rows and Qt expands the field label into the surplus height.
            layout.addWidget(color_field, 0, 1, Qt.AlignmentFlag.AlignTop)
            layout.addWidget(position_field, 1, 1, Qt.AlignmentFlag.AlignTop)
            if actions is not None:
                layout.addWidget(actions, 2, 0)
            layout.setColumnStretch(0, 0)
            layout.setColumnStretch(1, 1)
        else:
            bar_field.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
            layout.addWidget(bar_field, 0, 0, 1, 2)
            if actions is not None:
                layout.addWidget(actions, 1, 0, 1, 2)
            control_row = 2 if actions is not None else 1
            layout.addWidget(color_field, control_row, 0)
            layout.addWidget(position_field, control_row, 1)
            layout.setColumnStretch(0, 1)
            layout.setColumnStretch(1, 1)
        if footer is not None:
            layout.addWidget(footer, 3 if actions is not None else 2, 0, 1, 2)

    def _make_image_fill_page(self) -> QWidget:
        return self._role_fill_pages_builder.make_image_page()

    def _make_material_fill_page(self) -> QWidget:
        return self._role_fill_pages_builder.make_material_page()

    def _paint_color_button(self, field_name: str, color: str, *, role_fill=False) -> ColorButton:
        button = ColorButton(color, role_fill=role_fill)
        self._wire_color_edit_session(button)
        button.clicked.connect(
            lambda _checked=False, field=field_name: self._choose_paint_color(field)
        )
        button.colorEntered.connect(
            lambda color, field=field_name: self._update_current_fill(
                **{field: color}
            )
        )
        button.screenPickRequested.connect(
            lambda field=field_name: self._choose_paint_color(
                field, screen_pick=True, preview_button=button
            )
        )
        return button

    def _make_scheme_navigation(self, parent: QWidget) -> QFrame:
        """颜色/字体卡片的角色导航条。

        角色决定下方正在编辑的样式方案，因此它是卡片导航，而不是一张
        独立属性卡。导航条用轻微凸起的内层背景和边框与编辑区区分。
        """
        nav = QFrame(parent)
        self._role_navigation = nav
        nav.setObjectName("SubtitleRoleNavigation")
        nav.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        row_layout = FlowLayout(nav)
        self._role_navigation_layout = row_layout
        self._role_navigation_action: Optional[QWidget] = None
        row_layout.setContentsMargins(6, 6, 6, 6)
        row_layout.setHorizontalSpacing(4)
        row_layout.setVerticalSpacing(4)

        self._role_targets = RoleTargetStrip(nav)
        self._role_targets.roleRequested.connect(
            lambda key: self.set_current_scheme_key(key, announce=True)
        )
        self._singer_combo = self._role_targets.combo
        self._singer_combo.menuAboutToShow.connect(self._sync_role_menu_icons)
        self._singer_combo.roleOrderRequested.connect(self.apply_role_order)
        _compact_control(self._singer_combo)
        self._singer_combo.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._singer_combo.currentIndexChanged.connect(self._on_scheme_combo_changed)
        row_layout.addWidget(self._role_targets)

        self._add_scheme_button = FluentTransparentToolButton(FIF.ADD, nav)
        icon_tip(self._add_scheme_button, "新建角色")
        self._add_scheme_button.clicked.connect(lambda _checked=False: self._add_custom_scheme())
        self._rename_role_button = FluentTransparentToolButton(FIF.EDIT, nav)
        icon_tip(self._rename_role_button, "重命名当前角色")
        self._rename_role_button.clicked.connect(lambda _checked=False: self._rename_current_role())
        self._delete_role_button = FluentTransparentToolButton(FIF.DELETE, nav)
        icon_tip(self._delete_role_button, "删除当前角色")
        self._delete_role_button.clicked.connect(lambda _checked=False: self._delete_current_role())
        self._manage_presets_button = FluentTransparentToolButton(FIF.PALETTE, nav)
        icon_tip(self._manage_presets_button, "管理样式预设库")
        self._manage_presets_button.clicked.connect(lambda _checked=False: self._open_preset_manager())
        self._save_scheme_button = FluentTransparentToolButton(FIF.SAVE, nav)
        icon_tip(self._save_scheme_button, "保存当前方案")
        self._save_scheme_button.clicked.connect(
            lambda _checked=False: self._save_current_scheme()
        )
        # 保存键右侧的窄下拉：点保存键本身仍只保存当前方案。
        self._save_scheme_menu_button = FluentTransparentToolButton(
            FIF.CHEVRON_DOWN_MED, nav
        )
        icon_tip(self._save_scheme_menu_button, "更多保存选项")
        self._save_scheme_menu_button.setIconSize(QSize(10, 10))
        self._save_scheme_menu_button.setFixedSize(16, 30)
        self._save_scheme_menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._save_scheme_menu_button.clicked.connect(
            lambda _checked=False: self._show_save_scheme_menu()
        )
        for btn in (
            self._add_scheme_button,
            self._rename_role_button,
            self._delete_role_button,
            self._manage_presets_button,
            self._save_scheme_button,
        ):
            btn.setFixedSize(30, 30)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if btn is not self._save_scheme_button:
                row_layout.addWidget(btn)
        save_group = QWidget(nav)
        save_group_layout = QHBoxLayout(save_group)
        save_group_layout.setContentsMargins(0, 0, 0, 0)
        save_group_layout.setSpacing(0)
        save_group_layout.addWidget(self._save_scheme_button)
        save_group_layout.addWidget(self._save_scheme_menu_button)
        row_layout.addWidget(save_group)

        self._font_preview_button = caption(FluentPushButton("显示/隐藏预览", nav))
        self._font_preview_button.setFixedSize(
            self._font_preview_button.sizeHint().width(), 30
        )
        bind(self._font_preview_button.setToolTip, "显示或隐藏样式预览")
        self._font_preview_button.clicked.connect(self._toggle_font_preview)
        row_layout.addWidget(self._font_preview_button)

        themed(
            nav,
            lambda: (
                "QFrame#SubtitleRoleNavigation { "
                f"background: {palette().secondary_button_bg}; "
                f"border: 1px solid {palette().card_border}; "
                "border-radius: 7px; "
                "}"
            ),
        )

        return nav

    # ----------------------------------------------------------------- 标题（B7）

    # ------------------------------------------------------------------ background / audio page

    def _make_background_source_section(self) -> QFrame:
        return self._background_page_builder.make_source_section()

    # ------------------------------------------------------------------ rolls page

    def _make_rolls_section(self) -> QFrame | Generator[None, None, QFrame]:
        return self._rolls_page_builder.make_rolls_section(incremental=self._defer_pages)

    def _on_roll_segment_pill_changed(self, segment: str) -> None:
        seg_stack = getattr(self, "_roll_segment_stack", None)
        if seg_stack is None:
            return
        # 页面按 _SEGMENT_KEYS（pre, post）顺序加入。
        index = ("pre", "post").index(segment) if segment in ("pre", "post") else 0
        seg_stack.setCurrentIndex(index)

    def _on_roll_kind_pill_changed(self, segment: str, kind: str) -> None:
        stack = self._roll_kind_stacks.get(segment)
        if stack is not None:
            # 详情页按 _ROLL_KIND_PAGES 顺序加入。
            order = ("video", "image_sequence", "image", "solid")
            if kind in order:
                stack.setCurrentIndex(order.index(kind))
        if not self._syncing:
            self.rollConfigChanged.emit(segment, {"source_kind": kind})

    def set_roll_defaults(self, defaults: dict) -> None:
        """应用 app 级「新建前黑/后黑默认值」（不影响已配置的当前工程段）。"""

        self._roll_default_config = roll_config_with_defaults(defaults)

    def set_rolls_state(
        self,
        pre: RollSegmentConfig | None,
        post: RollSegmentConfig | None,
    ) -> None:
        """回填前黑/后黑两段配置（程序侧同步，不发信号）。"""
        if "rolls" in self._pending_pages:
            self._pending_rolls = (pre, post)
            return
        self._syncing = True
        try:
            for segment, config in (("pre", pre), ("post", post)):
                normalized = (
                    config.normalized()
                    if config is not None
                    else self._roll_default_config
                )
                switch = self._roll_enabled_switches.get(segment)
                if switch is not None:
                    switch.setChecked(normalized.enabled)
                pill = self._roll_kind_pills.get(segment)
                if pill is not None and hasattr(pill, "set_current"):
                    pill.set_current(normalized.source.kind)
                stack = self._roll_kind_stacks.get(segment)
                if stack is not None:
                    order = ("video", "image_sequence", "image", "solid")
                    if normalized.source.kind in order:
                        stack.setCurrentIndex(order.index(normalized.source.kind))
                path_edit = self._roll_path_edits.get(segment, {}).get(
                    normalized.source.kind
                )
                if path_edit is not None:
                    path_edit.setText(normalized.source.path or "")
                for kind, hint in self._roll_duration_hints.get(segment, {}).items():
                    timed = (
                        kind == normalized.source.kind
                        and bool(normalized.source.path)
                        and normalized.source_duration_ms > 0
                    )
                    bind(
                        hint.setText,
                        format_roll_source_duration(normalized.source_duration_ms, format_message=render_text)
                        if timed
                        else ""
                    )
                    hint.setVisible(bool(timed))
                audio_edit = self._roll_audio_edits.get(segment)
                if audio_edit is not None:
                    audio_edit.setText(normalized.audio_path or "")
                solid = self._roll_solid_buttons.get(segment)
                if solid is not None and hasattr(solid, "set_color"):
                    solid.set_color(normalized.source.color)
                self._set_combo_data(self._roll_fill_combos.get(segment), normalized.fill)
                duration = self._roll_duration_spins.get(segment)
                if duration is not None:
                    duration.setValue(normalized.duration_ms / 1000.0)
                main_ms = self._roll_main_transition_spins.get(segment)
                if main_ms is not None:
                    main_ms.setValue(normalized.main_transition_ms)
                self_ms = self._roll_self_transition_spins.get(segment)
                if self_ms is not None:
                    self_ms.setValue(normalized.self_transition_ms)
                self._set_combo_data(
                    self._roll_main_transition_combos.get(segment),
                    normalized.main_transition_style,
                )
                self._set_combo_data(
                    self._roll_self_transition_combos.get(segment),
                    normalized.self_transition_style,
                )
                main_combo = self._roll_main_transition_combos.get(segment)
                if main_ms is not None and main_combo is not None:
                    main_ms.setEnabled(
                        main_combo.currentData() != ROLL_MAIN_TRANSITION_NONE
                    )
                self_combo = self._roll_self_transition_combos.get(segment)
                if self_ms is not None and self_combo is not None:
                    self_ms.setEnabled(
                        self_combo.currentData() != ROLL_SELF_TRANSITION_NONE
                    )
                if segment == "pre":
                    auto = getattr(self, "_roll_auto_offset_switch", None)
                    if auto is not None:
                        auto.setChecked(normalized.auto_offset_subtitles)
        finally:
            self._syncing = False

    def _set_combo_data(self, combo: object, data: object) -> None:
        if combo is None:
            return
        index = combo.findData(data) if hasattr(combo, "findData") else -1
        if index >= 0:
            combo.setCurrentIndex(index)

    def _make_background_detail_page(
        self, kind: str, label: str, placeholder: str, section: QWidget
    ) -> QWidget:
        return self._background_page_builder.make_detail_page(
            kind,
            label,
            placeholder,
            section,
        )

    def _choose_solid_color_dialog(self) -> None:
        color = _select_color(
            QColor(self._solid_color_btn.color), self, t("选择纯色背景")
        )
        if color.isValid():
            self._apply_solid_color(color)

    def _apply_solid_color(self, color: object) -> None:
        text = color if isinstance(color, str) else None
        if text is None:
            qcolor = color if isinstance(color, QColor) else QColor()
            if not qcolor.isValid():
                return
            text = qcolor.name()
        self.backgroundSolidColorChanged.emit(text)

    def _on_background_kind_pill_changed(self, kind: str) -> None:
        """胶囊只切换查看的类型页，不改动当前背景数据。"""
        index = {
            item[0]: position for position, item in enumerate(_BACKGROUND_KIND_PAGES)
        }.get(kind, 0)
        self._background_detail_stack.setCurrentIndex(index)
        self._image_fit_group.setVisible(kind in {"image", "image_sequence"})

    def _register_canvas_slider(self, control: Any, range_kind: str) -> None:
        self._canvas_slider_controls.append((control, str(range_kind)))

    def _refresh_canvas_slider_ranges(self) -> None:
        if not self._canvas_slider_controls or not hasattr(self, "_screen_size_width_spin"):
            return
        width, height, _fps = self.screen_size()
        short_side = max(min(width, height), 1)
        for control, range_kind in self._canvas_slider_controls:
            hard_minimum, hard_maximum = control.input_range()
            if range_kind == "x":
                # 偏移类只给画布宽高的 ±10% 拖拽范围：日常微调足够灵敏，
                # 更远的位置由数值输入完成（输入仍保留原硬范围）。
                extent = max(width // 10, 1)
                minimum, maximum = -extent, extent
            elif range_kind == "y":
                extent = max(height // 10, 1)
                minimum, maximum = -extent, extent
            elif range_kind == "offset_x":
                # 指示灯/音量柱偏移：画布宽 ±20% 拖拽范围（比通用偏移类的
                # ±10% 更宽），输入硬范围刻意放宽，更远位置由数值输入完成。
                extent = max(width // 5, 1)
                minimum, maximum = -extent, extent
            elif range_kind == "offset_y":
                extent = max(height // 5, 1)
                minimum, maximum = -extent, extent
            elif range_kind == "short_quarter":
                minimum, maximum = hard_minimum, max(hard_minimum, short_side // 4)
            elif range_kind == "short_twelfth":
                minimum, maximum = hard_minimum, max(hard_minimum, short_side // 12)
            else:
                minimum, maximum = hard_minimum, short_side
            control.set_slider_range(
                max(minimum, hard_minimum),
                min(maximum, hard_maximum),
            )

    def _make_screen_size_section(self) -> QFrame:
        return self._background_page_builder.make_screen_size_section()

    def _on_panel_screen_size_changed(self, *_args) -> None:
        self._refresh_canvas_slider_ranges()
        if self._syncing or self._screen_size_preset_controller.applying_preset:
            return
        self.screenSizeChanged.emit()

    def screen_size(self) -> tuple[int, int, int | float]:
        data = self._screen_size_fps_combo.currentData()
        fps = data if isinstance(data, (int, float)) and data > 0 else self._screen_size_fps_spin.value()
        exact = getattr(self, "_screen_size_exact_fps", fps)
        if not isinstance(data, (int, float)) and fps == round(exact, 2):
            fps = exact
        return (
            self._screen_size_width_spin.value(),
            self._screen_size_height_spin.value(),
            fps,
        )

    def screen_modes(self) -> tuple[str, str]:
        data = self._screen_size_fps_combo.currentData()
        return str(self._screen_size_preset_combo.currentData()), (data if isinstance(data, str) else "fixed")

    def flush_screen_edits(self) -> None:
        """保存或导出前提交尚未失焦的画布输入。"""
        for spin in (self._screen_size_width_spin, self._screen_size_height_spin, self._screen_size_fps_spin):
            spin.interpretText()

    def set_screen_size(
        self, width: int, height: int, fps: int | float, *,
        resolution_mode: str | None = None, fps_mode: str | None = None,
        size_available: bool = False, fps_available: bool = False,
    ) -> None:
        self._syncing = True
        try:
            self._screen_size_width_spin.setValue(max(int(width), 1))
            self._screen_size_height_spin.setValue(max(int(height), 1))
            self._screen_size_exact_fps = fps
            self._screen_size_fps_spin.setMaximum(max(1000, fps))
            self._screen_size_fps_spin.setValue(fps)
            if resolution_mode is not None:
                self._screen_size_preset_controller.set_mode(resolution_mode)
            key = fps if fps_mode in (None, "fixed") else fps_mode
            index = self._screen_size_fps_combo.findData(key)
            self._screen_size_fps_combo.setCurrentIndex(
                index if index >= 0 else self._screen_size_fps_combo.findData("custom")
            )
            for combo, available in ((self._screen_size_preset_combo, size_available), (self._screen_size_fps_combo, fps_available)):
                for mode in ("source", "source_2x"):
                    combo.setItemEnabled(combo.findData(mode), available)
            custom_size = self._screen_size_preset_combo.currentData() == "custom"
            self._screen_size_width_spin.setEnabled(custom_size)
            self._screen_size_height_spin.setEnabled(custom_size)
            self._screen_size_fps_spin.setEnabled(self._screen_size_fps_combo.currentData() == "custom")
        finally:
            self._syncing = False
        self._refresh_canvas_slider_ranges()

    def set_background_state(self, source: BackgroundSource) -> None:
        """宿主在背景源变化后回填：类型胶囊、详情页、图片策略与音频可用态。"""
        self._background_state_kind = source.kind
        self._background_kind_pill.set_current(source.kind)
        index = {
            item[0]: position for position, item in enumerate(_BACKGROUND_KIND_PAGES)
        }.get(source.kind, 0)
        self._background_detail_stack.setCurrentIndex(index)
        self._image_fit_group.setVisible(
            source.kind in {"image", "image_sequence"}
        )
        if source.path:
            path_edit = self._background_path_edits.get(source.kind)
            if path_edit is not None:
                path_edit.setText(source.path)
        else:
            for path_edit in self._background_path_edits.values():
                path_edit.clear()
        if source.kind == "solid":
            color = QColor(source.color)
            if color.isValid():
                current = QColor(self._solid_color_btn.color)
                if current.name() != color.name():
                    self._solid_color_btn.set_color(color.name())

        image_like = source.kind in {"image", "image_sequence"}
        self._image_fit_cover_radio.setEnabled(image_like)
        self._image_fit_contain_radio.setEnabled(image_like)
        self._syncing = True
        try:
            if source.image_fit == "contain":
                self._image_fit_contain_radio.setChecked(True)
            else:
                self._image_fit_cover_radio.setChecked(True)
        finally:
            self._syncing = False

    def set_audio_state(self, path: Optional[Path]) -> None:
        text = str(path) if path is not None else ""
        for audio_edit in self._audio_path_edits:
            audio_edit.setText(text)

    def set_lit_bpm_source_provider(self, provider) -> None:
        self._lit_bpm_source_provider = provider
        if "effects" not in self._pending_pages:
            self._lit_bpm_controls.set_source_provider(provider)

    def refresh_lit_bpm_source(self) -> None:
        if "effects" not in self._pending_pages:
            self._lit_bpm_controls.source_changed()

    def cancel_lit_bpm_detection(self) -> None:
        if "effects" not in self._pending_pages:
            self._lit_bpm_controls.cancel()

    # ---------------------------------------------------- 标题（多条目卡片列表）

    def _make_title_page(self) -> QWidget | Generator[None, None, QWidget]:
        page = self._title_page_builder.make_page(self._section_parent)

        def steps():
            while True:
                overlays = self._style.title_overlays
                yield from self._title_card_steps()
                if overlays == self._style.title_overlays:
                    return page

        return steps() if self._defer_pages else finish_construction(steps())

    def _title_card(self, index: int) -> Optional[TitleCard]:
        if 0 <= index < len(self._title_cards):
            return self._title_cards[index]
        return None

    def set_title_window_provider(
        self, provider: Optional[Callable[[TitleOverlay], list]]
    ) -> None:
        """注入「当前四档推导窗口」计算器（首次切入自定义模式时预填）。"""
        self._title_window_provider = provider

    def set_title_window_fade_provider(
        self, provider: Optional[Callable[[], tuple[int, int]]]
    ) -> None:
        """注入「新建时间段默认淡入淡出」来源（应用偏好记忆的标题淡入淡出）。"""
        self._title_window_fade_provider = provider

    def set_title_entry_defaults_provider(
        self, provider: Optional[Callable[[], TitleOverlay]]
    ) -> None:
        """注入新标题条目的默认值来源（应用偏好：启用/布局/淡入淡出）。"""
        self._title_entry_defaults_provider = provider

    def set_title_tag_provider(
        self, provider: Optional[Callable[[], list]]
    ) -> None:
        """注入「当前字幕源可用标签」查询（返回 ``(名称, 值)`` 列表）。"""
        self._title_tag_provider = provider

    def set_title_duration_provider(
        self, provider: Optional[Callable[[], int]]
    ) -> None:
        """注入「当前工程时长」查询（毫秒），用于自定义窗口的默认结束时间。"""
        self._title_duration_provider = provider

    def set_layout_usage_provider(
        self, provider: Optional[Callable[[], dict[str, tuple[int, int]]]]
    ) -> None:
        """注入「当前工程各布局在用量」查询（名 → (页面数, 歌词行数)）。"""
        self._layout_usage_provider = provider

    def _layout_usage_text(self, name: str) -> str:
        """删除确认里的在用影响文案；无在用或无 provider 时为空。"""
        if self._layout_usage_provider is None:
            return ""
        usage = (self._layout_usage_provider() or {}).get(name)
        if not usage:
            return ""
        parts = []
        pages, lines = usage
        if pages:
            parts.append(t("{pages} 个页面", pages=pages))
        if lines:
            parts.append(t("{lines} 行歌词", lines=lines))
        if not parts:
            return ""
        return t("当前工程正在使用该布局（{usage}）。", usage='、'.join(parts))

    def _title_total_duration_ms(self) -> Optional[int]:
        if self._title_duration_provider is None:
            return None
        try:
            value = int(self._title_duration_provider())
        except Exception:  # noqa: BLE001 - 时长查询是尽力而为
            return None
        return value if value > 0 else None

    def _on_title_tags_requested(self, index: int) -> None:
        """弹出当前字幕源的可用标签；插入不关窗，可连续插入多个占位符。"""
        card = self._title_card(index)
        if card is None:
            return
        tags: list[tuple[str, str]] = []
        if self._title_tag_provider is not None:
            try:
                tags = [
                    (str(name), str(value))
                    for name, value in (self._title_tag_provider() or [])
                ]
            except Exception:  # noqa: BLE001 - 标签查询是尽力而为
                tags = []
        if not tags:
            fluent_info(
                self,
                t("暂无可用标签"),
                t("当前字幕源没有读到可用的标签；先在前面步骤加载字幕文件。"),
            )
            return
        from krok_helper.qfluent_compat import show_modeless_dialog

        dialog = _TitleTagDialog(tags, self)
        dialog.tagChosen.connect(card.insert_tag_placeholder)
        show_modeless_dialog(dialog)

    def _on_title_enabled_toggled(self, index: int, checked: bool) -> None:
        self._update_title(index, enabled=checked)

    def _on_title_card_text_changed(self, index: int) -> None:
        if self._syncing:
            return
        card = self._title_card(index)
        if card is None:
            return
        self._style = self._title_controller.update(
            self._style,
            index,
            {"text_template": card.text_edit.toPlainText()},
        )
        # 打字期间只更新模型；预览/撤销等昂贵联动 debounce 后统一提交。
        self._title_text_pending.add(index)
        self._title_text_change_timer.start()

    def _commit_title_text_edit(self) -> None:
        if self._syncing or not self._title_text_pending:
            return
        self._title_text_change_timer.stop()
        self._title_text_pending.clear()
        self.styleChanged.emit(self._style)

    def _update_title(self, index: int, **changes) -> None:
        if self._syncing:
            return
        self._title_text_change_timer.stop()
        self._title_text_pending.clear()
        current = self._title_controller.current(self._style, index)
        if changes.get("show_mode") == "custom" and not current.custom_windows:
            windows = self._derive_title_custom_windows(current)
            if windows:
                changes["custom_windows"] = windows
        self._style = self._title_controller.update(self._style, index, changes)
        self._syncing = True
        try:
            self._sync_title_controls()
        finally:
            self._syncing = False
        # 仅标题条目变化：预览重排可走局部路径（歌词计划按签名复用）。
        self._pending_style_relayout_scopes.add("titles")
        self.styleChanged.emit(self._style)

    def take_style_relayout_scope(self) -> Optional[str]:
        """取走防抖窗口内累积的局部重排 scope（取后复位为全量）。

        返回 ``"titles"`` 表示只有标题条目变化，``"paint"`` 表示只有
        不影响布局的颜色变化，``"layout"`` 表示布局输入变化（行级摆放
        原位差分）；``None`` 表示走全量重排。主窗口在防抖刷新预览前调用。

        防抖期间累积了多个不同 scope 时返回 ``None``：局部分类彼此不兼容
        （字号后紧接改色不能降级成纯配色刷新），保守走全量。显式
        ``mark_style_relayout_full`` 优先级最高，同窗口任何后续局部 mark
        都不能把它掩盖。
        """
        full = self._pending_style_relayout_full
        scopes = self._pending_style_relayout_scopes
        self._pending_style_relayout_full = False
        self._pending_style_relayout_scopes = set()
        if full or len(scopes) != 1:
            return None
        return next(iter(scopes))

    def mark_style_relayout_full(self) -> None:
        """Mark the next preview refresh as a full relayout (sticky)."""
        self._pending_style_relayout_full = True

    def mark_style_relayout_scope(self, scope: str) -> None:
        """Mark one host-classified safe partial relayout for the next preview."""
        if self._pending_style_relayout_full:
            return
        if scope in {"titles", "paint", "layout"}:
            self._pending_style_relayout_scopes.add(scope)

    def _derive_title_custom_windows(
        self, title: TitleOverlay
    ) -> list[TitleTimeWindow]:
        """首次切入「自定义」时的预填窗口（不反向修改四档字段）。"""
        windows: list = []
        if self._title_window_provider is not None:
            try:
                windows = list(self._title_window_provider(title) or [])
            except Exception:  # noqa: BLE001 - 预填是尽力而为
                windows = []
        if not windows:
            # 兜底：按工程时长给一段全程窗口；完全拿不到时长才退回开头窗口
            # （旧 duration_ms=10s 的静态默认会让标题在 10 秒处凭空消失）。
            begin = max(int(title.head_offset_ms), 0)
            total = self._title_total_duration_ms()
            end = (
                max(int(total), begin + 1)
                if total is not None
                else begin + max(int(title.duration_ms), 0)
            )
            windows = [
                TitleTimeWindow(
                    begin_ms=begin,
                    end_ms=end,
                    fade_in_ms=max(int(title.fade_in_ms), 0),
                    fade_out_ms=max(int(title.fade_out_ms), 0),
                )
            ]
        return [
            window
            for window in (item.normalized() for item in windows)
            if window.end_ms > window.begin_ms
        ]

    def _on_title_card_layout_changed(self, index: int) -> None:
        if self._syncing:
            return
        card = self._title_card(index)
        if card is None:
            return
        data = card.layout_combo.currentData()
        self._update_title(index, layout_index=int(data) if data is not None else 0)

    def _on_title_card_scheme_changed(self, index: int) -> None:
        if self._syncing:
            return
        card = self._title_card(index)
        if card is None:
            return
        self._update_title(index, scheme_name=card.scheme_combo.currentData())

    def _open_title_scheme(self, index: int) -> None:
        """跳到字体页并选中该标题引用的配色方案。

        标题永远按配色方案的「走字前」渲染（永不走进度），所以从标题卡片
        进来时直接把颜色页停在走字前——否则用户在走字后页调配色/装饰，
        预览里的标题一动不动，看起来像坏掉了。
        """
        card = self._title_card(index)
        scheme = TITLE_SCHEME_NAME
        if card is not None:
            data = card.scheme_combo.currentData()
            if data:
                scheme = str(data)
        self.setCurrentIndex(0)
        self.set_current_scheme_key(
            f"{_CUSTOM_SCHEME_PREFIX}{scheme}",
            announce=True,
            prefer_before_state=True,
        )

    def _on_title_card_renamed(self, index: int, name: str) -> None:
        if self._syncing:
            return
        card = self._title_card(index)
        current = self._title_controller.current(self._style, index)
        cleaned = str(name).strip()
        if card is None:
            return
        if not cleaned or cleaned == current.name:
            card.name_edit.setText(current.name)
            return
        self._update_title(index, name=cleaned)

    def _on_title_card_delete_requested(self, index: int) -> None:
        if self._syncing:
            return
        changes = self._title_controller.delete_changes(self._style, index)
        self._title_text_change_timer.stop()
        self._title_text_pending.clear()
        self._style = replace(self._style, **changes)
        self._syncing = True
        try:
            self._sync_title_controls()
        finally:
            self._syncing = False
        self.styleChanged.emit(self._style)

    def _on_title_add_requested(self) -> None:
        if self._syncing:
            return
        defaults: Optional[TitleOverlay] = None
        if self._title_entry_defaults_provider is not None:
            try:
                defaults = self._title_entry_defaults_provider()
            except Exception:  # noqa: BLE001 - 默认值是尽力而为
                defaults = None
        # 新条目默认文字用条目名（立即可见可辨）；布局沿用应用偏好记忆的
        # 默认标题布局（与第一条一致，用户可在卡片里再改）。
        name = TitleOverlaysController.next_entry_name(
            list(self._style.title_overlays)
        )
        entry = replace(
            defaults if defaults is not None else TitleOverlay(),
            name=name,
            text_template=name,
        )
        if entry.show_mode == "custom":
            # 自定义模式的默认窗口按工程时长铺满全程（静态 0-10s 会让标题
            # 在 10 秒处凭空消失）；拿不到时长时保持模型默认值。
            windows = self._derive_title_custom_windows(
                replace(entry, show_mode="whole")
            )
            if windows:
                entry = replace(entry, custom_windows=windows)
        changes, _new_index = self._title_controller.add_changes(
            self._style, entry
        )
        self._title_text_change_timer.stop()
        self._title_text_pending.clear()
        self._style = replace(self._style, **changes)
        self._syncing = True
        try:
            self._sync_title_controls()
        finally:
            self._syncing = False
        self.styleChanged.emit(self._style)

    def _on_title_card_windows_changed(self, index: int) -> None:
        if self._syncing:
            return
        card = self._title_card(index)
        if card is None:
            return
        self._update_title(index, custom_windows=card.window_rows_windows())

    def _title_window_fades(self, title: TitleOverlay) -> tuple[int, int]:
        """新建自定义时间段的默认淡入淡出：习惯记忆优先，回落条目四档值。

        时间（开始/结束）逐曲自适应，淡入淡出是用户习惯——「＋ 添加时间段」
        不该退回窗口出厂的 500/500。
        """
        if self._title_window_fade_provider is not None:
            try:
                fade_in, fade_out = self._title_window_fade_provider()
                return max(int(fade_in), 0), max(int(fade_out), 0)
            except Exception:  # noqa: BLE001 - 记忆查询是尽力而为
                pass
        return max(int(title.fade_in_ms), 0), max(int(title.fade_out_ms), 0)

    def _on_title_card_window_added(self, index: int) -> None:
        if self._syncing:
            return
        card = self._title_card(index)
        if card is None:
            return
        current = self._title_controller.current(self._style, index)
        windows = card.window_rows_windows()
        begin = max(int(current.head_offset_ms), 0)
        # 新时间段默认铺满「开始 → 工程结束」；拿不到时长才退回 duration_ms
        # （静态 10s 会让标题在中途凭空消失）。
        total = self._title_total_duration_ms()
        if total is not None and total > begin:
            end = int(total)
        else:
            end = begin + max(int(current.duration_ms), 0)
        fade_in, fade_out = self._title_window_fades(current)
        windows.append(
            TitleTimeWindow(
                begin_ms=begin,
                end_ms=end,
                fade_in_ms=fade_in,
                fade_out_ms=fade_out,
            )
        )
        self._update_title(index, custom_windows=windows)

    def _on_title_card_window_removed(self, index: int, row: Any) -> None:
        if self._syncing:
            return
        card = self._title_card(index)
        if card is None:
            return
        self._update_title(index, custom_windows=card.remove_window_row(row))

    def _sync_title_controls(self) -> None:
        builder = self._title_page_builder
        if "title" in self._pending_pages or builder.cards_layout is None:
            return
        overlays = list(self._style.title_overlays)
        names = [
            overlay.name or f"标题 {i + 1}" for i, overlay in enumerate(overlays)
        ]
        current_names = [card.name_edit.text() for card in self._title_cards]
        if len(self._title_cards) != len(overlays) or current_names != names:
            self._rebuild_title_cards()
            return
        for card, overlay in zip(self._title_cards, overlays):
            card.sync(resolve_title_timing(self._style, overlay))
            card.sync_layout_combo(overlay, self._style)
            card.sync_scheme_combo(overlay, self._style)
            self._sync_title_time_source(card)

    def _rebuild_title_cards(self) -> None:
        finish_construction(self._title_card_steps())

    def _title_card_steps(self):
        builder = self._title_page_builder
        if builder.cards_layout is None:
            return
        # 重建会把卡片重置为默认展开：先按条目名记住各卡片折叠状态，重建后
        # 回填，已折叠的卡片保持折叠（新增/删除/改名触发的重建都不再弹开
        # 全部卡片）；没有记录的新条目保持展开。「添加标题」时旧条目名称
        # 不变即可命中，重名最坏也只是状态串到同名卡片。
        expanded_by_name = {
            card.name_edit.text(): card.section.header.isChecked()
            for card in self._title_cards
        }
        for card in self._title_cards:
            card.section.setParent(None)
            card.section.deleteLater()
        self._title_cards = []
        # A project may be replaced between two construction steps. Build
        # against one list and resolve references only after it is complete.
        style = self._style
        for index, overlay in enumerate(style.title_overlays):
            timing = resolve_title_timing(style, overlay)
            card = TitleCard(
                self,
                index,
                timing,
                timecode_factory=builder.timecode_factory,
                parent=builder.cards_layout.parentWidget(),
                incremental=True,
            )
            yield
            yield from card.prepare_controls(timing)
            name = overlay.name or f"标题 {index + 1}"
            if name in expanded_by_name and not expanded_by_name[name]:
                card.section.set_expanded(False)
            if "title" not in self._pending_pages:
                card.sync_layout_combo(overlay, self._style)
                card.sync_scheme_combo(overlay, self._style)
                self._sync_title_time_source(card)
            self._title_cards.append(card)
            builder.cards_layout.addWidget(card.section)
            yield
            if style.title_overlays != self._style.title_overlays:
                return
        if builder.empty_label is not None:
            builder.empty_label.setVisible(not self._style.title_overlays)

    def _sync_title_time_source(self, card: TitleCard) -> None:
        overlays = self._style.title_overlays
        options = [
            (overlays[i].name or f"标题 {i + 1}", i)
            for i in self._title_controller.time_source_candidates(
                self._style, card.index
            )
        ]
        card.sync_time_source(
            options,
            self._title_controller.time_source_index(self._style, card.index),
        )

    def _on_title_time_source_changed(
        self, index: int, source_index: Optional[int]
    ) -> None:
        if self._syncing:
            return
        self._title_text_change_timer.stop()
        self._title_text_pending.clear()
        self._style = self._title_controller.set_time_source(
            self._style, index, source_index
        )
        self._syncing = True
        try:
            self._sync_title_controls()
        finally:
            self._syncing = False
        self._pending_style_relayout_scopes.add("titles")
        self.styleChanged.emit(self._style)

    def _refresh_title_layout_combo(self) -> None:
        """布局目录变化（改名/增删）后刷新所有标题卡片的布局下拉。"""
        if "title" in self._pending_pages:
            return
        for card in self._title_cards:
            overlay = self._title_controller.current(self._style, card.index)
            card.sync_layout_combo(overlay, self._style)

    def _layout_display_name(self, style: Style, key: str) -> str:
        if key == "default":
            return t("{count} 行布局（默认）", count=layout_capacity(style, key))
        return layout_display_name(style, key)

    def _make_lit_section(self) -> QFrame | Generator[None, None, QFrame]:
        return self._effects_page_builder.make_lit_section(incremental=True)

    def _make_line_band_section(self) -> QFrame | Generator[None, None, QFrame]:
        return self._effects_page_builder.make_line_band_section(incremental=True)

    def _make_volume_section(self) -> QFrame | Generator[None, None, QFrame]:
        return self._effects_page_builder.make_volume_section(incremental=True)

    def _make_animation_section(self) -> QFrame | Generator[None, None, QFrame]:
        return self._effects_page_builder.make_animation_section(incremental=True)

    def _make_scanline_section(self) -> QFrame:
        return self._effects_page_builder.make_scanline_section()

    def _make_particle_section(self) -> QFrame:
        return self._effects_page_builder.make_particle_section()

    def _make_post_filter_section(self) -> QFrame:
        return self._effects_page_builder.make_post_filter_section()

    def _sync_post_filter_controls(self) -> None:
        if not hasattr(self, "_post_filter_enabled_switch"):
            return
        from krok_helper.subtitle_render.frontend.properties.pages.effects import (
            post_filter_param_label,
        )

        enabled = bool(getattr(self._style, "post_filter_enabled", False))
        kind = str(getattr(self._style, "post_filter_kind", "chromatic") or "chromatic")
        if self._post_filter_kind_combo.findData(kind) < 0:
            kind = "chromatic"
        trigger = str(getattr(self._style, "post_filter_trigger", "always") or "always")
        if trigger not in {"always", "singing", "transition"}:
            trigger = "always"
        strength = max(0, min(int(getattr(self._style, "post_filter_strength_pct", 50)), 100))
        param = max(0, min(int(getattr(self._style, "post_filter_param_pct", 50)), 100))

        self._post_filter_enabled_switch.blockSignals(True)
        self._post_filter_enabled_switch.setChecked(enabled)
        self._post_filter_enabled_switch.blockSignals(False)

        self._post_filter_kind_combo.blockSignals(True)
        self._post_filter_kind_combo.setCurrentIndex(
            max(0, self._post_filter_kind_combo.findData(kind))
        )
        self._post_filter_kind_combo.blockSignals(False)

        # 读档或切换行样式时回填独立预设，避免触发一次额外的工程编辑。
        for combo, field, choice, filter_kind in (
            (self._post_filter_turbulence_preset_combo, self._post_filter_turbulence_preset_field,
             self._style.post_filter_turbulence_preset, "turbulence"),
            (self._post_filter_starburst_mode_combo, self._post_filter_starburst_mode_field,
             self._style.post_filter_starburst_mode, "starburst"),
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData(choice)))
            combo.blockSignals(False)
            field.setVisible(kind == filter_kind)

        self._post_filter_trigger_pill.blockSignals(True)
        self._post_filter_trigger_pill.setCurrentItem(trigger)
        self._post_filter_trigger_pill.blockSignals(False)

        self._post_filter_strength_control.blockSignals(True)
        self._post_filter_strength_control.setValue(strength)
        self._post_filter_strength_control.blockSignals(False)

        self._post_filter_param_control.blockSignals(True)
        self._post_filter_param_control.setValue(param)
        self._post_filter_param_control.blockSignals(False)

        if hasattr(self, "_post_filter_param_label") and self._post_filter_param_label is not None:
            bind(self._post_filter_param_label.setText, post_filter_param_label(kind, param))

        for control in (
            self._post_filter_kind_combo,
            self._post_filter_turbulence_preset_combo,
            self._post_filter_starburst_mode_combo,
            self._post_filter_trigger_pill,
            self._post_filter_strength_control,
            self._post_filter_param_control,
        ):
            control.setEnabled(enabled)

    def _make_viewport_section(self) -> QFrame:
        return self._layout_page_builder.make_viewport_section()

    def _make_layout_navigation(self, parent: QWidget) -> QFrame:
        """行结构卡片顶部的布局方案导航条。"""
        nav = QFrame(parent)
        self._layout_navigation = nav
        nav.setObjectName("SubtitleLayoutNavigation")
        layout = QVBoxLayout(nav)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        self._layout_combo = OrderableComboBox(nav)
        self._layout_combo.orderRequested.connect(self._apply_layout_order)
        _compact_control(self._layout_combo)
        bind(self._layout_combo.setToolTip,
            "在下拉菜单中拖动布局即可调整所有工程的显示顺序，默认布局固定在首位。"
            "下方编辑当前布局，在歌词列表中右键可为歌词应用布局。"
        )
        self._layout_combo.currentIndexChanged.connect(
            lambda _index: self._on_layout_combo_changed()
        )

        # 与角色卡片同款：下拉吸收剩余宽度，管理操作收成单行紧凑图标按钮；
        # 不加「当前布局」字段标签——卡片标题「布局方案」已经说明语义。
        combo_row = QWidget(nav)
        combo_row_layout = QHBoxLayout(combo_row)
        combo_row_layout.setContentsMargins(0, 0, 0, 0)
        combo_row_layout.setSpacing(3)
        combo_row_layout.addWidget(self._layout_combo, 1)

        self._add_layout_btn = FluentTransparentToolButton(FIF.ADD, nav)
        icon_tip(self._add_layout_btn,
            "新建布局（以当前布局的值复制），只加入当前工程的布局目录。"
        )
        self._add_layout_btn.clicked.connect(lambda _checked=False: self._add_layout_now())
        self._rename_layout_btn = FluentTransparentToolButton(FIF.EDIT, nav)
        icon_tip(self._rename_layout_btn, "重命名当前布局")
        self._rename_layout_btn.clicked.connect(
            lambda _checked=False: self._on_rename_layout()
        )
        self._delete_layout_btn = FluentTransparentToolButton(FIF.DELETE, nav)
        icon_tip(self._delete_layout_btn, "删除当前布局")
        self._delete_layout_btn.clicked.connect(
            lambda _checked=False: self._on_delete_layout()
        )
        # 与角色导航条同构：新建 → 重命名 → 删除 → 库入口 → 保存。
        # 库入口紧邻删除键、位于保存键之前（角色条的「管理样式预设库」同位置）。
        self._layout_library_btn = FluentTransparentToolButton(FIF.PALETTE, nav)
        icon_tip(self._layout_library_btn,
            "管理布局库：浏览 / 勾选默认加载 / 重命名 / 删除 / 恢复出厂"
            "预设，或把库中布局载入当前工程。"
        )
        self._layout_library_btn.clicked.connect(
            lambda _checked=False: self.layoutLibraryRequested.emit()
        )
        self._save_layout_btn = FluentTransparentToolButton(FIF.SAVE, nav)
        icon_tip(self._save_layout_btn,
            "将当前布局保存到布局库并设为默认加载；以后新建的工程中，"
            "相同行数的页面将默认使用该布局；不会应用到当前页面。"
        )
        self._save_layout_btn.clicked.connect(
            lambda _checked=False: self._save_current_layout_default()
        )
        for btn in (
            self._add_layout_btn,
            self._rename_layout_btn,
            self._delete_layout_btn,
            self._layout_library_btn,
            self._save_layout_btn,
        ):
            btn.setFixedSize(24, 24)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            combo_row_layout.addWidget(btn, 0)
        layout.addWidget(combo_row)

        themed(
            nav,
            lambda: (
                "QFrame#SubtitleLayoutNavigation { "
                f"background: {palette().secondary_button_bg}; "
                f"border: 1px solid {palette().card_border}; "
                "border-radius: 7px; "
                "}"
            ),
        )
        return nav

    def _make_smart_horizontal_field(self, parent: QWidget) -> QWidget:
        """布局方案导航下方的智能水平配置。"""
        self._smart_horizontal_combo = _WheelFocusedComboBox(parent)
        _compact_control(self._smart_horizontal_combo)
        self._smart_horizontal_combo.setFixedWidth(180)
        for label, value in [
            ("左右余白对齐", "equal_margins"),
            ("中心位置对齐", "center_position"),
            ("不调整", "none"),
        ]:
            add_choice(self._smart_horizontal_combo, label, value)
        bind(self._smart_horizontal_combo.setToolTip,
            "智能水平配置：短行自动向画面中央收拢。左右余白对齐 = "
            "按页整体判断（N3 默认）；中心位置对齐 = 逐行判断；"
            "不调整 = 行永远贴左右边距，同时关闭单行页居中。"
        )
        self._smart_horizontal_combo.currentIndexChanged.connect(
            lambda _index: self._update_layout_field(
                smart_horizontal=self._smart_horizontal_combo.currentData()
            )
        )
        return _field("智能水平", self._smart_horizontal_combo)

    def _make_layout_assignment_actions(self, parent: QWidget) -> QWidget:
        """行结构工作区右上角的批量布局操作。"""
        assign_btn_row = QWidget(parent)
        self._layout_assignment_actions = assign_btn_row
        assign_btn_layout = QHBoxLayout(assign_btn_row)
        assign_btn_layout.setContentsMargins(0, 0, 0, 0)
        assign_btn_layout.setSpacing(6)
        self._assign_all_btn = caption(FluentPushButton("应用到全部页", assign_btn_row))
        bind(self._assign_all_btn.setToolTip,
            "让当前字幕源的所有页面统一使用当前布局；若该布局无法容纳某一页，"
            "则不会修改。"
        )
        self._assign_all_btn.clicked.connect(
            lambda _checked=False: self.layoutAssignAllRequested.emit(
                self._current_layout_index()
            )
        )
        self._auto_assign_btn = caption(FluentPushButton(
            "各页按行数自动布局", assign_btn_row
        ))
        bind(self._auto_assign_btn.setToolTip,
            "不改变段落和分页；每一页按实际行数使用项目中对应的 1～8 行布局映射。"
        )
        self._auto_assign_btn.clicked.connect(
            lambda _checked=False: self.layoutAutoAssignRequested.emit()
        )
        for btn in (self._assign_all_btn, self._auto_assign_btn):
            btn.setMinimumHeight(30)
            assign_btn_layout.addWidget(btn, 1)
        return assign_btn_row

    def _make_row_structure_section(self) -> QFrame:
        return self._layout_page_builder.make_row_structure_section()

    def _make_vertical_layout_section(self) -> QFrame:
        return self._layout_page_builder.make_vertical_section()

    def _make_overlap_section(self) -> QFrame:
        return self._timing_page_builder.make_overlap_section()

    def _on_line_position_changed(self, _value: str = "") -> None:
        self._update_layout_field(
            line_y_position=self._line_position_seg.value()
        )
        self._sync_vertical_margin_enabled()

    def _sync_vertical_margin_enabled(self) -> None:
        """余白标签跟随锚定方向；居中时不参与排版并隐藏。"""
        if not hasattr(self, "_line_margin_spin"):
            return
        position = self._current_layout_values().get("line_y_position")
        if hasattr(self, "_vertical_margin_label"):
            bind(self._vertical_margin_label.setText, "上余白" if position == "top" else "下余白")
        if hasattr(self, "_vertical_margin_field"):
            self._vertical_margin_field.setVisible(position != "center")

    def _on_horizontal_margin_changed(self, value: int) -> None:
        if self._current_layout_index() > 0:
            self._update_layout_field(horizontal_margin_px=value)
            return
        # 旧字段跟随镜像：native 后端（C++）仍读取上/下行边距两个键。
        self._update_style(
            horizontal_margin_px=value,
            upper_line_left_margin_px=value,
            lower_line_right_margin_px=value,
        )

    # ------------------------------------------------------------- 布局方案

    def _current_layout_index(self) -> int:
        if "layout" in self._pending_pages:
            return self._pending_layout_index if self._pending_layout_index <= len(self._style.layouts) else 0
        if not hasattr(self, "_layout_combo"):
            return 0
        try:
            index = int(self._layout_combo.currentData())
        except (TypeError, ValueError):
            return 0
        return index if 0 <= index <= len(self._style.layouts) else 0

    def _current_layout_source(self):
        return self._layout_controller.source(
            self._style,
            self._current_layout_index(),
        )

    def _current_layout_values(self) -> dict:
        return self._layout_controller.resolved_values(
            self._style,
            self._current_layout_index(),
        )

    def _update_layout_field(self, **changes) -> None:
        if self._syncing:
            return
        index = self._current_layout_index()
        if index <= 0:
            self._update_style(_force_global=True, **changes)
            return
        self._update_style(
            **self._layout_controller.field_changes(self._style, index, changes)
        )

    def select_layout_index(self, index: int) -> None:
        """选中某个布局条目（布局库「载入到当前工程」后的落位提示）。"""
        resolved = int(index)
        if not 0 <= resolved <= len(self._style.layouts):
            return
        if "layout" in self._pending_pages:
            self._pending_layout_index = resolved
            return
        self._refresh_layout_combo(selected=resolved)
        self._sync_layout_editor_controls()

    def current_layout_index(self) -> int:
        """当前选中的布局条目（0 = 默认布局；布局库「保存当前」用）。"""
        return self._current_layout_index()

    def set_layout_order(self, order: tuple[str, ...]) -> None:
        if order == self._layout_order:
            return
        self._layout_order = order
        if "layout" in self._pending_pages:
            self._refresh_title_layout_combo()
        else:
            self._refresh_layout_combo()

    def _apply_layout_order(self, indices: list[int]) -> None:
        keys = layout_order_keys(self._style)
        if sorted(indices) != list(range(1, len(keys) + 1)):
            return
        visible = [keys[i - 1] for i in indices]
        self.set_layout_order(merge_layout_order(self._layout_order, visible))
        self.layoutOrderChanged.emit(list(self._layout_order))

    def _populate_layout_choices(self, combo, style: Style) -> None:
        combo.clear()
        add_choice(combo, self._layout_display_name(style, "default"), 0)
        for index in ordered_layout_indices(style, self._layout_order):
            combo.addItem(style.layouts[index - 1].name, index)

    def _refresh_layout_combo(self, selected: Optional[int] = None) -> None:
        if selected is None:
            selected = self._current_layout_index()
        selected = min(max(selected, 0), len(self._style.layouts))
        combo = self._layout_combo
        combo.close_stale_menu()
        blocked = combo.blockSignals(True)
        try:
            self._populate_layout_choices(combo, self._style)
            combo.setCurrentIndex(max(0, combo.findData(selected)))
        finally:
            combo.blockSignals(blocked)
        editable = self._current_layout_index() > 0
        self._rename_layout_btn.setEnabled(editable)
        self._delete_layout_btn.setEnabled(editable)
        self._sync_layout_combo_width()
        # 标题页的布局引用下拉与本列表同源，布局增删改名后一起刷新。
        self._refresh_title_layout_combo()

    def _sync_layout_combo_width(self) -> None:
        """布局方案下拉框按最长方案名自然展开，不铺满行结构卡片。

        Five management buttons share this row; the empirical budget inside
        the supported 320px panel width caps the combo at 120px（超出按省略
        号截断，完整名悬浮提示可见）。
        """
        metrics = self._layout_combo.fontMetrics()
        text_width = max(
            (
                metrics.horizontalAdvance(str(self._layout_combo.itemText(index)))
                for index in range(self._layout_combo.count())
            ),
            default=0,
        )
        self._layout_combo.setFixedWidth(max(80, min(120, text_width + 32)))

    def _sync_character_layout_controls(self) -> None:
        """Refresh the「字符排版」controls from the active layout.

        这组控件描述的是**布局**（字间距 / 空格宽度 / 咬合 / 注音间距），值
        由当前选中的布局解析、空槽继承全局。任何改动这些来源模型的编辑都要
        把控件刷回来：否则面板继续显示旧值、渲染却已按新值走，用户看到的就
        是「布局里的字符排版失效」。
        """
        if "layout" in self._pending_pages or not hasattr(self, "_letter_spacing_spin"):
            return
        values = self._current_layout_values()
        was_syncing = self._syncing
        self._syncing = True
        try:
            self._letter_spacing_spin.setValue(int(values["letter_spacing_px"]))
            self._space_width_spin.setValue(int(values["space_width_percent"]))
            self._allow_biting_check.setChecked(bool(values["allow_biting"]))
            self._ruby_interval_spin.setValue(int(values["ruby_interval_px"]))
            self._ruby_alignment_combo.setCurrentIndex(
                max(
                    0,
                    self._ruby_alignment_combo.findData(values["ruby_alignment"]),
                )
            )
            self._ruby_gap_spin.setValue(int(values["ruby_gap_px"]))
        finally:
            self._syncing = was_syncing

    def _sync_layout_editor_controls(self) -> None:
        if "layout" in self._pending_pages:
            return
        self._sync_project_ruby_controls()
        values = self._current_layout_values()
        was_syncing = self._syncing
        self._syncing = True
        try:
            self._line_position_seg.setValue(values["line_y_position"])
            self._line_margin_spin.setValue(int(values["line_y_margin_px"]))
            self._line_gap_spin.setValue(int(values["line_gap_px"]))
            self._smart_horizontal_combo.setCurrentIndex(
                max(
                    0,
                    self._smart_horizontal_combo.findData(values["smart_horizontal"]),
                )
            )
            self._horizontal_margin_spin.setValue(int(values["horizontal_margin_px"]))
            self._sync_character_layout_controls()
            self._force_top_bottom_check.setChecked(bool(values["force_top_bottom_n3"]))
            self._rebuild_line_alignment_rows()
            self._sync_vertical_margin_enabled()
        finally:
            self._syncing = was_syncing
        self._refresh_layout_schematic()

    def _on_layout_combo_changed(self) -> None:
        if self._syncing:
            return
        self._refresh_layout_combo()
        self._sync_layout_editor_controls()

    def _add_layout_now(self) -> None:
        """新建布局（复制当前）：只进当前工程目录，不自动入布局库。"""
        changes, selected = self._layout_controller.add_changes(
            self._style,
            self._current_layout_index(),
        )
        self._update_style(**changes)
        self._refresh_layout_combo(selected=selected)
        self._sync_layout_editor_controls()

    def _on_rename_layout(self) -> None:
        index = self._current_layout_index()
        if index <= 0:
            return
        old = self._style.layouts[index - 1].name
        new, ok = fluent_get_text(self, t("重命名布局"), t("布局名称"), text=old)
        if not ok:
            return
        new = new.strip()
        if not new or new == old:
            return
        self._update_style(
            **self._layout_controller.rename_changes(self._style, index, new)
        )
        self._refresh_layout_combo(selected=index)

    def _on_delete_layout(self) -> None:
        index = self._current_layout_index()
        if index <= 0:
            return
        name = self._style.layouts[index - 1].name
        fallback_name = layout_display_name(self._style, "default")
        layout_id = str(self._style.layouts[index - 1].layout_id or "")
        preset_hint = t(
            "\n这是软件预设布局：仅从当前工程移除，布局库中保留"
            "（可在布局库中重新载入）。"
            if layout_id in _BUILTIN_LAYOUT_PRESET_IDS
            else "\n这是自定义布局：仅从当前工程移除，布局库中保留"
            "（可在布局库管理中删除库条目）。"
        )
        usage_hint = self._layout_usage_text(name)
        # 二次确认（与布局库删除同口径）：第一步列影响，第二步最终确认并
        # 提供「本次运行不再提示」。
        if not dont_ask_active("layout_project_delete") and not fluent_question(
            self,
            t("删除布局（1/2）"),
            t("确定要删除布局“{name}”吗？\n{usage_hint}使用它的页面（和标题）会回到“{fallback_name}”。{preset_hint}", name=name, usage_hint=usage_hint, fallback_name=fallback_name, preset_hint=preset_hint),
            yes_text=t("下一步"),
            no_text=t("取消"),
            default_cancel=True,
        ):
            return
        if not fluent_confirm_dont_ask(
            self,
            t("删除布局（2/2）"),
            t("再次确认：从当前工程移除布局“{name}”？\n工程内的页面会改用默认布局；布局库中的同名条目不受影响。", name=name),
            key="layout_project_delete",
            yes_text=t("删除"),
            no_text=t("取消"),
        ):
            return
        self._update_style(
            **self._layout_controller.delete_changes(self._style, index)
        )
        self.layoutDeleted.emit(index, name, layout_id)
        self._refresh_layout_combo(selected=0)
        self._sync_layout_editor_controls()

    def _save_current_layout_default(self) -> None:
        """确认后把选中布局写入应用默认（index 0）或布局库（index>0）。"""

        index = self._current_layout_index()
        if index == 0:
            # index 0 是「全局默认布局」（Style 自身），不是库条目：这里保存
            # 的是新建工程的默认布局标量，不会在布局库里多出一条。
            name = layout_display_name(self._style, "default")
            if not fluent_question(
                self,
                t("保存为软件默认布局"),
                t("是否把布局“{name}”的当前参数保存为新建工程的默认布局？\n以后新建项目中相同行数的页面将默认使用该布局；不会应用到当前页面，也不会在布局库中新增条目。", name=name),
                yes_text=t("保存"),
                no_text=t("取消"),
                default_cancel=True,
            ):
                return
            self.defaultLayoutSaveRequested.emit(index)
            return
        name = self._style.layouts[index - 1].name
        if not fluent_question(
            self,
            t("保存到布局库"),
            t("是否将布局“{name}”保存到布局库并设为默认加载？\n以后新建的项目中，相同行数的页面将默认使用该布局；不会应用到当前页面。默认加载可随时在布局库中调整。", name=name),
            yes_text=t("保存"),
            no_text=t("取消"),
            default_cancel=True,
        ):
            return
        self.defaultLayoutSaveRequested.emit(index)

    def _make_line_alignments_box(self, parent: QWidget) -> QWidget:
        """行布局编辑器（示意图右侧列）：每行一个对齐按钮组，自上而下即
        第 1、2、…行——顺序即语义，不再需要「第N行」标签（N3 同款）。"""
        box = self._line_alignments_box = QWidget(parent)
        root = QVBoxLayout(box)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.addWidget(_subgroup_label("行布局"))

        self._line_alignment_rows_host = QWidget(box)
        self._line_alignment_rows = QVBoxLayout(self._line_alignment_rows_host)
        self._line_alignment_rows.setContentsMargins(0, 0, 0, 0)
        self._line_alignment_rows.setSpacing(6)
        root.addWidget(self._line_alignment_rows_host)

        self._add_line_alignment_btn = caption(FluentPushButton("添加一行", box))
        self._add_line_alignment_btn.setMinimumHeight(30)
        bind(self._add_line_alignment_btn.setToolTip,
            "底部锚定时在上方插入一行（复制第一行对齐），顶部/居中锚定时在下方"
            "追加一行（复制最后一行对齐）——与 N3 一致。"
        )
        self._add_line_alignment_btn.clicked.connect(
            lambda _checked=False: self._on_add_line_alignment()
        )
        root.addWidget(self._add_line_alignment_btn)
        root.addStretch(1)
        self._rebuild_line_alignment_rows()
        return box

    def _current_layout_alignments(self) -> list:
        source = self._current_layout_source()
        alignments = list(source.line_alignments) or ["left"]
        # 旧项目可能仍带「单行 / 居中 / 逐行独立」字段。新界面不再
        # 暴露这两个模式开关，因此把它们投影成右侧「行布局」的直接行列表。
        if not self._style.dual_line_layout:
            if self._style.line_horizontal_layout == "center":
                return ["center"]
            if self._style.line_horizontal_layout == "per_row":
                return [self._style.row1_align]
            return alignments[:1]
        if self._style.line_horizontal_layout == "center":
            return ["center"] * len(alignments)
        if self._style.line_horizontal_layout == "per_row":
            return [self._style.row1_align, self._style.row2_align]
        return alignments

    def _current_layout_offsets(self) -> list[int]:
        count = len(self._current_layout_alignments())
        offsets = list(self._current_layout_source().line_offsets_x)
        return (offsets + [0] * count)[:count]

    def _on_line_offset_changed(self, index: int, value: int) -> None:
        if self._syncing:
            return
        offsets = self._current_layout_offsets()
        if not 0 <= index < len(offsets) or offsets[index] == value:
            return
        offsets[index] = value
        self._update_layout_field(line_offsets_x=offsets)

    def _update_direct_line_alignments(
        self, alignments: list[str], offsets: list[int] | None = None,
    ) -> None:
        """行列表是新 UI 的唯一水平布局来源，写入时将旧模式归一化。"""
        normalized = [_normalize_horizontal_align(value) for value in alignments]
        if offsets is None:
            offsets = self._current_layout_offsets()
        offsets = (list(offsets) + [0] * len(normalized))[:len(normalized)]
        index = self._current_layout_index()
        if index <= 0:
            self._update_style(
                line_alignments=normalized,
                line_offsets_x=offsets,
                dual_line_layout=True,
                line_horizontal_layout="asymmetric",
            )
            return
        layouts = list(self._style.layouts)
        layouts[index - 1] = replace(
            layouts[index - 1], line_alignments=normalized, line_offsets_x=offsets
        )
        self._update_style(
            layouts=layouts,
            dual_line_layout=True,
            line_horizontal_layout="asymmetric",
        )

    def _rebuild_line_alignment_rows(self) -> None:
        while self._line_alignment_rows.count():
            item = self._line_alignment_rows.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        alignments = self._current_layout_alignments()
        offsets = self._current_layout_offsets()
        removable = len(alignments) > 1
        for index, align in enumerate(alignments):
            row = QWidget(self._line_alignment_rows_host)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(6)
            seg = _GlyphSegment(_ALIGN_SEGMENT_OPTIONS, row)
            bind(seg.setToolTip, "第 {row} 行对齐", row=index + 1)
            seg.setValue(align)  # 先设值再连信号，避免建行时误触更新
            seg.valueChanged.connect(
                lambda value, idx=index: self._on_line_alignment_changed(idx, value)
            )
            remove_btn = FluentTransparentToolButton(FIF.CLOSE, row)
            bind(remove_btn.setToolTip, "删除此行")
            remove_btn.setEnabled(removable)
            remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            remove_btn.clicked.connect(
                lambda _checked=False, idx=index: self._on_remove_line_alignment(idx)
            )
            offset_spin = _spin(-16_384, 16_384, suffix=" px", cls=_LineOffsetSpinBox)
            offset_spin.setObjectName(f"line_offset_x_{index}")
            bind(offset_spin.setToolTip, "第 {row} 行额外水平偏移：正值向右，负值向左", row=index + 1)
            offset_spin.setValue(offsets[index])
            offset_spin.valueChanged.connect(
                lambda value, idx=index: self._on_line_offset_changed(idx, value)
            )
            row_layout.addWidget(seg, 0)
            row_layout.addWidget(offset_spin, 0)
            row_layout.addStretch(1)
            row_layout.addWidget(remove_btn, 0)
            self._line_alignment_rows.addWidget(row)
        self._add_line_alignment_btn.setEnabled(len(alignments) < 8)

    def _on_line_alignment_changed(self, index: int, value: str) -> None:
        if self._syncing:
            return
        alignments = self._current_layout_alignments()
        if not (0 <= index < len(alignments)) or alignments[index] == value:
            return
        alignments[index] = value
        self._update_direct_line_alignments(alignments)

    def _on_add_line_alignment(self) -> None:
        alignments = self._current_layout_alignments()
        if len(alignments) >= 8:
            return
        offsets = self._current_layout_offsets()
        if self._current_layout_source().line_y_position == "bottom":
            offsets.insert(0, 0)
            alignments.insert(0, alignments[0])
        else:
            alignments.append(alignments[-1])
            offsets.append(0)
        self._update_direct_line_alignments(alignments, offsets)
        self._rebuild_line_alignment_rows()

    def _on_remove_line_alignment(self, index: int) -> None:
        alignments = self._current_layout_alignments()
        if len(alignments) <= 1 or not (0 <= index < len(alignments)):
            return
        offsets = self._current_layout_offsets()
        del offsets[index]
        del alignments[index]
        self._update_direct_line_alignments(alignments, offsets)
        self._rebuild_line_alignment_rows()

    def _refresh_layout_schematic(self) -> None:
        if "layout" in self._pending_pages or not hasattr(self, "_layout_schematic"):
            return
        values = self._current_layout_values()
        style = self._style
        self._layout_schematic.set_state(
            mode="asymmetric",
            dual_line=True,
            alignments=self._current_layout_alignments(),
            offsets_x=self._current_layout_offsets(),
            y_position=values["line_y_position"],
            y_margin=int(values["line_y_margin_px"]),
            gap=int(values["line_gap_px"]),
            h_margin=int(values["horizontal_margin_px"]),
            font_px=int(style.font_size_px or 70),
            vertical=bool(style.vertical),
        )

    def _make_timing_section(self) -> QFrame:
        return self._timing_page_builder.make_section()

    def _sync_sync_each_page_enabled(self) -> None:
        """Enable the child option only while either synchronization mode is active."""

        if not hasattr(self, "_sync_each_page_check"):
            return
        self._sync_each_page_check.setEnabled(
            self._sync_entry_check.isChecked()
            or self._sync_ending_check.isChecked()
        )

    # -- 时间卡片按轴（scope）------------------------------------------------

    def set_timing_context(
        self,
        names: list[str],
        follows: list[bool],
        override_views: list[Optional[dict]],
    ) -> None:
        """宿主推送时间卡片的轴上下文（源列表 / 跟随开关 / 各轴覆盖值）。

        ``names[0]`` 恒为主字幕槽位（分轴时形如「主字幕（分组名）」）；
        ``follows`` / ``override_views`` 与之名目对齐（主轴恒 True / None）。
        源增删或重排后 scope 越界自动重置为 0。
        """

        safe_names = [str(name) for name in names] or ["主字幕"]
        self._timing_scope_names = safe_names
        safe_follows = [bool(item) for item in follows] or [True]
        while len(safe_follows) < len(safe_names):
            safe_follows.append(True)
        self._timing_follows = safe_follows[: len(safe_names)]
        views: list[Optional[dict]] = []
        for index in range(len(safe_names)):
            raw = (
                override_views[index]
                if index < len(override_views or [])
                else None
            )
            views.append(dict(raw) if raw else None)
        self._timing_override_views = views
        if self._timing_scope_index >= len(safe_names):
            self._timing_scope_index = 0
        if "timing" not in self._pending_pages:
            self._sync_timing_context()

    def _sync_timing_context(self) -> None:
        combo = getattr(self, "_timing_scope_combo", None)
        if combo is not None:
            combo.blockSignals(True)
            try:
                combo.clear()
                combo.addItems(self._timing_scope_names)
                combo.setCurrentIndex(self._timing_scope_index)
            finally:
                combo.blockSignals(False)
        self._syncing = True
        try:
            self._sync_timing_scope_values()
        finally:
            self._syncing = False
        self._apply_timing_scope_controls_state()

    def _on_timing_scope_selected(self, index: int) -> None:
        index = max(0, int(index))
        if index == self._timing_scope_index:
            return
        self._timing_scope_index = index
        self._syncing = True
        try:
            self._sync_timing_scope_values()
        finally:
            self._syncing = False
        self._apply_timing_scope_controls_state()

    def _update_track_timing_follow(self, follow: bool) -> None:
        if self._syncing:
            return
        index = self._timing_scope_index
        if index <= 0 or index >= len(self._timing_follows):
            return
        follow = bool(follow)
        if self._timing_follows[index] == follow:
            return
        self._timing_follows[index] = follow
        if follow:
            self._timing_override_views[index] = None
        self.trackTimingChanged.emit(index, {"__follow_main__": follow})
        self._apply_timing_scope_controls_state()
        self._syncing = True
        try:
            self._sync_timing_scope_values()
        finally:
            self._syncing = False

    def _timing_scope_timing_view(self) -> StyleTimingConfig:
        """当前 scope 的显示值：主轴 / 跟随 → 全局 timing，否则叠加 overrides。"""

        index = self._timing_scope_index
        if (
            index <= 0
            or index >= len(self._timing_override_views)
            or self._timing_follows[index]
            or not self._timing_override_views[index]
        ):
            return self._style.timing
        return self._style.with_timing(
            **self._timing_override_views[index]
        ).timing

    def _sync_timing_scope_values(self) -> None:
        """按当前 scope 刷新时间卡片控件显示值（调用方负责 _syncing 门）。"""

        combo = getattr(self, "_timing_scope_combo", None)
        if combo is None:
            return
        timing = self._timing_scope_timing_view()
        self._line_lead_spin.setValue(timing.line_lead_in_ms)
        self._line_tail_spin.setValue(timing.line_tail_ms)
        self._line_offset_spin.setValue(timing.timing_offset_ms)
        self._section_ending_combo.setCurrentIndex(
            max(
                0,
                self._section_ending_combo.findData(timing.section_ending_mode),
            )
        )
        self._lane_gap_spin.setValue(timing.line_lane_gap_ms)
        self._line_protect_spin.setValue(timing.line_protect_ms)
        self._entry_anim_protect_spin.setValue(timing.entry_anim_protect_ms)
        self._exit_anim_protect_spin.setValue(timing.exit_anim_protect_ms)
        # 重叠设置随轴回显：胶囊先于开关设值，再统一按开关恢复可用性。
        self._overlap_fallback_switch.setCurrentItem(timing.overlap_fallback_mode)
        self._allow_inter_page_line_overlap_check.setChecked(
            timing.allow_inter_page_line_overlap
        )
        self._overlap_fallback_switch.setEnabled(
            not timing.allow_inter_page_line_overlap
        )
        self._sync_entry_check.setChecked(timing.sync_entry)
        self._sync_ending_check.setChecked(timing.sync_ending)
        self._sync_each_page_check.setChecked(timing.sync_each_page)
        self._ruby_main_reading_units_check.setChecked(
            timing.ruby_main_progress_mode == "reading_units"
        )
        self._allow_animation_overlap_check.setChecked(
            timing.allow_entry_exit_animation_overlap
        )
        self._auto_fill_section_time_check.setChecked(
            timing.auto_fill_section_time
        )
        self._sync_sync_each_page_enabled()

    def _apply_timing_scope_controls_state(self) -> None:
        """跟随主字幕的副轴：卡片整体只读；跟随开关仅副轴可见。"""

        index = self._timing_scope_index
        follow = (
            bool(self._timing_follows[index])
            if 0 <= index < len(self._timing_follows)
            else True
        )
        read_only = index > 0 and follow
        for control in getattr(self, "_timing_scope_managed_controls", ()) or ():
            control.setEnabled(not read_only)
        # 「启用行间重叠」勾选时收尾策略无效：通用恢复循环会重新启用胶囊，
        # 这里在可编辑态下按开关重新压掉（只读态两者都保持禁用）。
        fallback_switch = getattr(self, "_overlap_fallback_switch", None)
        overlap_check = getattr(self, "_allow_inter_page_line_overlap_check", None)
        if (
            fallback_switch is not None
            and overlap_check is not None
            and not read_only
            and overlap_check.isChecked()
        ):
            fallback_switch.setEnabled(False)
        follow_check = getattr(self, "_timing_follow_check", None)
        if follow_check is not None:
            follow_check.blockSignals(True)
            try:
                follow_check.setVisible(index > 0)
                follow_check.setChecked(follow)
            finally:
                follow_check.blockSignals(False)
        # 只读恢复时，每句同步子开关的可用性要重新按同步开关计算。
        if not read_only:
            self._sync_sync_each_page_enabled()

    def _route_timing_scope_changes(self, changes: dict) -> bool:
        """scope>0 时拦截时间字段编辑：非跟随改道发信号，跟随直接忽略。

        跟随中的副轴卡片只读（正常情况下控件已禁用）；这里把任何漏网
        编辑整个吞掉而不是回落全局流，杜绝把副轴操作泄漏进主轴样式。
        """

        index = self._timing_scope_index
        if index <= 0 or index >= len(self._timing_override_views):
            return False
        if not changes or not set(changes).issubset(TRACK_TIMING_FIELDS):
            return False
        if self._timing_follows[index]:
            return True
        view = self._timing_override_views[index]
        if view is None:
            view = {}
            self._timing_override_views[index] = view
        view.update(changes)
        self.trackTimingChanged.emit(index, dict(changes))
        return True

    def _color_button(self, field_name: str, color: str) -> ColorButton:
        button = ColorButton(color)
        self._wire_color_edit_session(button)
        button.clicked.connect(lambda _checked=False, field=field_name: self._choose_color(field))
        button.colorEntered.connect(
            lambda color, field=field_name: self._set_color(field, color)
        )
        button.screenPickRequested.connect(
            lambda field=field_name: self._choose_color(
                field, screen_pick=True, preview_button=button
            )
        )
        return button

    def _fx_color_button(self, slot: str, color: str) -> ColorButton:
        """粒子目标颜色按钮（槽位在当前药丸目标里解析真实字段）。"""

        button = ColorButton(color)
        self._wire_color_edit_session(button)
        button.clicked.connect(
            lambda _checked=False, key=slot: self._choose_fx_color(key)
        )
        button.colorEntered.connect(
            lambda value, key=slot: self._set_fx_color(key, value)
        )
        button.screenPickRequested.connect(
            lambda key=slot, target=button: self._choose_fx_color(
                key, screen_pick=True, preview_button=target
            )
        )
        return button

    def _fx_color_value(self, slot: str) -> str:
        field = PARTICLE_TARGET_FIELDS.get(self._fx_target, {}).get(slot)
        if not field:
            return "#FFFFFF"
        return str(getattr(self._style, str(field), "#FFFFFF") or "#FFFFFF")

    def _set_fx_color(self, slot: str, color: str) -> None:
        field = PARTICLE_TARGET_FIELDS.get(self._fx_target, {}).get(slot)
        if not field:
            return
        normalized = _normalize_hex(color, self._fx_color_value(slot))
        self._update_style(**{str(field): normalized})

    def _choose_fx_color(
        self,
        slot: str,
        *,
        screen_pick: bool = False,
        preview_button: Optional[ColorButton] = None,
    ) -> None:
        if screen_pick:
            if preview_button is None:
                return
            self._begin_screen_color_pick(
                preview_button,
                lambda color: self._set_fx_color(
                    slot, selected_color_value(color)
                ),
            )
            return
        current = editing_color(self._fx_color_value(slot))
        color = _select_color(current, self, t("选择颜色"))
        if color.isValid():
            self._set_fx_color(slot, selected_color_value(color))

    def _wire_color_edit_session(self, button: ColorButton) -> None:
        button.editStarted.connect(self._begin_color_edit_session)
        button.editFinished.connect(self._finish_color_edit_session)
        button.editCancelled.connect(self._cancel_color_edit_session)

    def _begin_color_edit_session(self) -> None:
        self._color_edit_style_snapshot = deepcopy(self._style)

    def _finish_color_edit_session(self) -> None:
        self._color_edit_style_snapshot = None

    def _cancel_color_edit_session(self) -> None:
        snapshot = self._color_edit_style_snapshot
        self._color_edit_style_snapshot = None
        if snapshot is not None and snapshot != self._style:
            self.set_style(snapshot, emit=True)

    # ------------------------------------------------------------------ update

    def _begin_screen_color_pick(
        self, preview_button: ColorButton, apply_color
    ) -> None:
        if self._screen_color_picker is not None:
            self._screen_color_picker.cancel()

        original_color = preview_button.color
        accepted = False
        picker = ScreenColorPicker()
        self._screen_color_picker = picker

        def preview_color(color: QColor) -> None:
            preview_button.set_color(selected_color_value(color))

        def accept_color(color: QColor) -> None:
            nonlocal accepted
            accepted = True
            preview_color(color)
            apply_color(color)

        def clear_picker() -> None:
            if not accepted:
                preview_button.set_color(original_color)
            if self._screen_color_picker is picker:
                self._screen_color_picker = None

        picker.colorHovered.connect(preview_color)
        picker.colorPicked.connect(accept_color)
        picker.finished.connect(clear_picker)
        picker.start()

    def _choose_color(
        self,
        field_name: str,
        *,
        screen_pick: bool = False,
        preview_button: Optional[ColorButton] = None,
    ) -> None:
        if screen_pick:
            if preview_button is None:
                return
            self._begin_screen_color_pick(
                preview_button,
                lambda color: self._set_color(
                    field_name, selected_color_value(color)
                )
            )
            return
        # 颜色槽值缺失时回白色作对话框初始值（防御旧工程/未初始化字段）。
        current = editing_color(self._scheme_value(field_name) or "#FFFFFF")
        color = _select_color(current, self, t("选择颜色"))
        if color.isValid():
            self._set_color(field_name, selected_color_value(color))

    def _set_color(self, field_name: str, color: str) -> None:
        normalized = _normalize_hex(color, str(self._scheme_value(field_name)))
        changes = {field_name: normalized}
        if field_name == "ruby_color":
            # 选了单色就退出"跟随主文字"模式，让单色重新生效。
            changes["ruby_colors_follow_main"] = False
            changes["ruby_karaoke_colors"] = None
        else:
            colors = _apply_legacy_color_to_matrix(
                self._current_karaoke_colors(), field_name, normalized
            )
            if colors is not None:
                changes["karaoke_colors"] = colors
                if bool(self._scheme_value("ruby_colors_follow_main")):
                    changes["ruby_karaoke_colors"] = None
        self._update_style(**changes)

    def _set_global_color(self, field_name: str, color: str) -> None:
        """全局样式专属的颜色字段（行背景带等）：不落进当前配色方案。"""
        normalized = _normalize_hex(
            color, str(getattr(self._style, field_name, "#FFFFFF") or "#FFFFFF")
        )
        self._update_style(_force_global=True, **{field_name: normalized})

    def _choose_global_color(self, field_name: str) -> None:
        # 字段为空时用按钮**当前显示**的颜色打开对话框：否则对话框（含左侧
        # 调色板）会退回白色/黑色，和按钮上的色板对不上。
        raw = str(getattr(self._style, field_name, "") or "")
        if not raw:
            button = getattr(self, "_global_color_buttons", {}).get(field_name)
            if button is not None:
                raw = button.color()
        current = editing_color(raw or "#FFFFFF")
        color = _select_color(current, self, t("选择颜色"))
        if color.isValid():
            self._set_global_color(
                field_name, selected_color_value(color)
            )

    def _band_effective_color(self, field_name: str) -> str:
        """行背景带颜色字段的**有效**颜色（空字段回落到预设默认色）。

        按钮上的色板必须显示真实颜色，对话框/调色板才会与它一致；否则
        空字段会退化成假的 000000 或白色。
        """
        from krok_helper.subtitle_render.domain.band_presets import (
            default_clef_color_for,
            default_line_color_for,
            default_tint_for,
        )

        raw = str(getattr(self._style, field_name, "") or "")
        if raw:
            return raw
        image = str(getattr(self._style, "line_band_image", "") or "")
        if field_name == "line_band_line_color":
            return default_line_color_for(image) or "#FFFFFF"
        if field_name == "line_band_clef_color":
            return default_clef_color_for(image) or "#5FD8E6"
        if field_name == "line_band_tint":
            return default_tint_for(image) or "#FFFFFF"
        return "#FFFFFF"
    def _global_color_button(self, field_name: str, color: str) -> ColorButton:
        """全局颜色按钮：取色/屏幕取色都直接写进全局样式。"""
        if not str(color or ""):
            # 空字段（谱线/谱号/色调等未显式选过的）用预设默认色，保证按钮
            # 上的色板就是真实颜色，而不是假的 000000。
            color = self._band_effective_color(field_name)
        button = ColorButton(color)
        registry = getattr(self, "_global_color_buttons", None)
        if registry is None:
            registry = {}
            self._global_color_buttons = registry
        registry[field_name] = button
        self._wire_color_edit_session(button)
        button.clicked.connect(
            lambda _checked=False, field=field_name: self._choose_global_color(
                field
            )
        )
        button.colorEntered.connect(
            lambda color, field=field_name: self._set_global_color(field, color)
        )
        button.screenPickRequested.connect(
            lambda field=field_name, preview=button: self._begin_screen_color_pick(
                preview,
                lambda color, field=field: self._set_global_color(
                    field, selected_color_value(color)
                ),
            )
        )
        return button

    def _choose_paint_color(
        self,
        field_name: str,
        *,
        screen_pick: bool = False,
        preview_button: Optional[ColorButton] = None,
    ) -> None:
        if screen_pick:
            if preview_button is None:
                return
            self._begin_screen_color_pick(
                preview_button,
                lambda color: self._update_current_fill(
                    **{
                        field_name: _normalize_hex(
                            selected_color_value(color)
                        )
                    }
                )
            )
            return
        fill = self._current_paint_fill()
        current_value = getattr(fill, field_name)
        if field_name == "material_spot_color" and current_value is None:
            current_value = self._paint_material_spot_color_btn.color
        current = editing_color(current_value)
        color = _select_color(current, self, t("选择颜色"))
        if color.isValid():
            normalized = _normalize_hex(selected_color_value(color))
            self._update_current_fill(**{field_name: normalized})

    def _choose_paint_image(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            t("选择填充图像"),
            self._paint_image_path_edit.text(),
            t("图像文件 (*.bmp *.gif *.ico *.jpeg *.jpg *.png *.tif *.tiff *.webp);;"
            "所有文件 (*.*)"),
        )
        if path:
            self._paint_image_path_edit.setText(path)
            self._update_current_fill(image_path=path)

    def _choose_lit_image(self) -> None:
        current = self._lit_image_path_edit.text().strip()
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            t("选择指示灯图片"),
            current or "",
            t("图像文件 (*.bmp *.gif *.ico *.jpeg *.jpg *.png *.tif *.tiff *.webp);;"
            "所有文件 (*.*)"),
        )
        if path:
            self._lit_image_path_edit.setText(path)
            self._update_style(lit_image_path=path)

    def _clear_lit_image(self) -> None:
        self._lit_image_path_edit.clear()
        self._update_style(lit_image_path="")

    # ---------------------------------------------------- 行背景带（图源/几何）
    def _on_line_band_preset_changed(self, index: int) -> None:
        """选内置预设：写入图源 + 端点 + 四边建议边距 + 默认色与开关默认值。"""
        combo = getattr(self, "_line_band_preset_combo", None)
        if combo is None or index < 0:
            return
        spec = combo.itemData(index) or ""
        if not spec:
            # 「自定义图片…」：不动图源，等用户自己挑文件。
            return
        preset = band_preset(preset_id_for_image(spec) or "")
        if preset is None:
            return
        self._update_style(
            # 选预设即视为要用带子：顺手打开总开关，否则预览里什么都看不到。
            line_band_enabled=True,
            line_band_image=spec,
            line_band_fill_mode=preset.default_fill_mode,
            line_band_cap_left_px=preset.cap_left_px,
            line_band_cap_right_px=preset.cap_right_px,
            line_band_pad_top_px=preset.pad_top_px,
            line_band_pad_bottom_px=preset.pad_bottom_px,
            line_band_pad_left_px=preset.pad_left_px,
            line_band_pad_right_px=preset.pad_right_px,
            line_band_tint=preset.default_tint,
            line_band_tint_strength_pct=preset.default_tint_strength_pct,
            line_band_opacity_pct=preset.default_opacity_pct,
            line_band_line_color=preset.default_line_color or "",
            line_band_clef_color=preset.default_clef_color or "",
            line_band_include_ruby=True,
            # 中段动态音符开关不随选预设重置（2026-10 用户口径）：沿用当前
            # 值，关掉的用户重选五线谱不必每次再关一遍。
        )

    def _choose_line_band_image(self) -> None:
        current = (self._style.line_band_image or "").strip()
        start = "" if current.startswith("preset:") else current
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            t("选择行背景图"),
            start,
            t("图像文件 (*.png *.gif *.apng *.webp *.jpg *.jpeg *.bmp *.tif *.tiff);;"
            "所有文件 (*.*)"),
        )
        if path:
            # 上传的图多半不是三段式素材：端点归零，退化为整条重复。
            self._update_style(
                line_band_enabled=True,
                line_band_image=path,
                line_band_line_color="",
                line_band_cap_left_px=0,
                line_band_cap_right_px=0,
            )

    def _clear_line_band_image(self) -> None:
        self._update_style(line_band_image="")

    # ------------------------------------------------ 扫字线·自定义图片形态
    def _choose_scanline_image(self) -> None:
        current = str(
            getattr(self._style, "scanline_image_path", "") or ""
        ).strip()
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            t("选择扫字线图片"),
            current,
            t("图像文件 (*.png *.gif *.apng *.webp *.jpg *.jpeg *.bmp *.tif *.tiff);;"
            "所有文件 (*.*)"),
        )
        if path:
            # 绝对路径原样入工程；形态由「扫字线形态」下拉控制（本组只在
            # 自定义图片形态下可见，无需在这里再切形态）。
            self._update_style(scanline_image_path=path)

    def _clear_scanline_image(self) -> None:
        self._update_style(scanline_image_path="")

    def _on_scanline_image_layers_changed(self) -> None:
        checks = getattr(self, "_scanline_image_layer_checks", None)
        if not checks:
            return
        tokens = [
            token for token in ("solid", "stroke", "decor")
            if checks[token].isChecked()
        ]
        self._update_style(scanline_image_color_layers=",".join(tokens))

    def _scanline_image_missing(self) -> bool:
        """素材是否处于「两级查找都失败」状态（仅提示用）。"""

        path = str(getattr(self._style, "scanline_image_path", "") or "").strip()
        if not path:
            return False
        return not scanline_image_available(path)

    def _reset_line_band_tint(self) -> None:
        preset = band_preset(
            preset_id_for_image(self._style.line_band_image or "") or ""
        )
        self._update_style(
            line_band_tint=preset.default_tint if preset else "",
            line_band_tint_strength_pct=(
                preset.default_tint_strength_pct if preset else 100
            ),
        )

    def _on_color_subject_tab_changed(self, subject: str) -> None:
        # 不阻塞信号：combo 变化要驱动 _on_color_subject_changed 的完整同步
        # （注音按钮显隐 + 宽度/装饰/填充重灌）
        self._color_subject_combo.setCurrentIndex(
            max(0, self._color_subject_combo.findData(subject))
        )

    def _on_color_state_tab_changed(self, state: str) -> None:
        self._color_state_combo.blockSignals(True)
        try:
            self._color_state_combo.setCurrentIndex(
                max(0, self._color_state_combo.findData(state))
            )
        finally:
            self._color_state_combo.blockSignals(False)
        self._sync_color_subject_style_controls()
        self._sync_color_fill_controls()

    def _on_color_layer_pill_changed(self, layer: str) -> None:
        self._color_layer_combo.blockSignals(True)
        try:
            self._color_layer_combo.setCurrentIndex(
                max(0, self._color_layer_combo.findData(layer))
            )
        finally:
            self._color_layer_combo.blockSignals(False)
        self._sync_color_subject_style_controls()
        self._sync_color_fill_controls()

    def _on_color_subject_changed(self) -> None:
        if hasattr(self, "_color_tab_panel"):
            self._color_tab_panel.set_right(self._current_color_subject_key())
        self._set_ruby_color_controls_visible(
            self._current_color_subject_key() == "ruby"
        )
        self._sync_ruby_color_follow_controls()
        self._sync_color_subject_style_controls()
        self._sync_color_fill_controls()

    def _on_color_target_combo_changed(self) -> None:
        if hasattr(self, "_color_tab_panel"):
            self._color_tab_panel.set_left(self._current_color_state_key())
        if hasattr(self, "_color_layer_pill"):
            self._color_layer_pill.set_current(self._current_color_layer_key())
        self._sync_color_subject_style_controls()
        self._sync_color_fill_controls()

    def _current_color_state_key(self) -> ColorStateKey:
        data = self._color_state_combo.currentData()
        return data if data in {"before", "after"} else "after"  # type: ignore[return-value]

    def _current_color_layer_key(self) -> ColorLayerKey:
        data = self._color_layer_combo.currentData()
        if data in {"text", "stroke", "stroke2", "shadow", "glow"}:
            return data  # type: ignore[return-value]
        return "text"

    def _current_color_subject_key(self) -> str:
        if not hasattr(self, "_color_subject_combo"):
            return "main"
        data = self._color_subject_combo.currentData()
        return "ruby" if data == "ruby" else "main"

    def _scheme_glow_radius(self, *, after: bool) -> int:
        value = int(
            self._scheme_value("glow_after_radius_px" if after else "glow_before_radius_px")
        )
        return max(value, 0)

    def _current_karaoke_colors(self) -> KaraokeColors:
        return self._style_controller.current_karaoke_colors(
            self._style,
            self._current_custom_scheme_name(),
        )

    def _current_scheme_snapshot(self) -> SubtitleStyleScheme:
        return self._style_controller.snapshot(
            self._style,
            self._current_custom_scheme_name(),
        )

    def _current_ruby_karaoke_colors(self) -> KaraokeColors:
        if bool(self._scheme_value("ruby_colors_follow_main")):
            return self._current_karaoke_colors()
        value = self._scheme_value("ruby_karaoke_colors")
        if isinstance(value, KaraokeColors):
            return deepcopy(value)
        return self._current_karaoke_colors()

    def _current_editing_karaoke_colors(self) -> KaraokeColors:
        if self._current_color_subject_key() == "ruby":
            return self._current_ruby_karaoke_colors()
        return self._current_karaoke_colors()

    def _effective_ruby_matrix(self) -> KaraokeColors:
        """注音当前实际渲染的配色矩阵：跟随时读主文字矩阵，否则独立矩阵优先。"""
        if bool(self._scheme_value("ruby_colors_follow_main")):
            return self._current_karaoke_colors()
        value = self._scheme_value("ruby_karaoke_colors")
        if isinstance(value, KaraokeColors):
            return deepcopy(value)
        return self._current_karaoke_colors()

    def _ruby_independence_changes(self) -> dict[str, object]:
        """退出「跟随主文字」的整卡快照：矩阵取当前生效矩阵，装饰参数按
        渲染同款回退物化（只填 None 槽），外观不跳变。"""
        merged = style_for_role(self._style, self._current_custom_scheme_name())
        changes: dict[str, object] = {
            "ruby_colors_follow_main": False,
            "ruby_karaoke_colors": deepcopy(self._effective_ruby_matrix()),
        }
        changes.update(materialize_ruby_decoration_changes(merged))
        return changes

    def _effective_ruby_decoration_values(self, *, after: bool) -> dict[str, object]:
        """注音装饰的生效值：覆盖槽有值取槽值，否则按渲染回退物化。"""
        merged = style_for_role(self._style, self._current_custom_scheme_name())
        defaults: dict[str, object] = dict(
            materialize_ruby_decoration_changes(merged)
        )
        fields = (
            (
                "ruby_decoration_kind",
                "ruby_glow_before_radius_px",
                "ruby_glow_after_radius_px",
                "ruby_glow_concentration_level",
                "ruby_shadow_offset_x",
                "ruby_shadow_offset_y",
                "ruby_shadow_blur_px",
                "ruby_shadow_spread_px",
            )
            if after
            else (
                "ruby_decoration_kind_before",
                "ruby_glow_before_radius_px",
                "ruby_glow_after_radius_px",
                "ruby_glow_before_concentration_level",
                "ruby_shadow_before_offset_x",
                "ruby_shadow_before_offset_y",
                "ruby_shadow_blur_px",
                "ruby_shadow_spread_px",
            )
        )
        values: dict[str, object] = {}
        for field_name in fields:
            value = getattr(merged, field_name)
            if value is None:
                value = defaults.get(field_name)
            values[field_name] = value
        return values

    def _effective_ruby_decoration(self) -> dict[str, object]:
        """兼容旧调用：返回走字后注音装饰的生效值。"""
        values = self._effective_ruby_decoration_values(after=True)
        before_values = self._effective_ruby_decoration_values(after=False)
        values.update(
            {
                "ruby_decoration_kind_before": before_values[
                    "ruby_decoration_kind_before"
                ],
                "ruby_glow_before_radius_px": before_values[
                    "ruby_glow_before_radius_px"
                ],
                "ruby_glow_before_concentration_level": before_values[
                    "ruby_glow_before_concentration_level"
                ],
                "ruby_shadow_before_offset_x": before_values[
                    "ruby_shadow_before_offset_x"
                ],
                "ruby_shadow_before_offset_y": before_values[
                    "ruby_shadow_before_offset_y"
                ],
            }
        )
        return values

    def _current_paint_fill(self) -> PaintFill:
        colors = self._current_editing_karaoke_colors()
        state = getattr(colors, self._current_color_state_key())
        layer = self._current_color_layer_key()
        return deepcopy(getattr(state, layer) or state.shadow)

    def _sync_color_fill_controls(self) -> None:
        """把当前填充回灌到颜色编辑区的控件。

        每改一次配色字段都会走到这里，而改一个纯色只需要动一个按钮：填充模式没
        变就不必重排栅格布局、不必重设渐变方向和可见性，渐变/分段色标没变也不必
        重建。这些结构性动作在真实工程上要几十毫秒，而且全在 GUI 线程上，是一次
        编辑里最大的一块阻塞。按各自的输入分别判重。
        """
        if not hasattr(self, "_fill_mode_combo"):
            return
        self._sync_radial_gradient_dialog()
        fill = self._current_paint_fill()
        # 判重必须带上「当前编辑的是哪一格颜色」（方案 / before-after / 图层）：
        # 换格子时新旧填充可能恰好相等，但可见性等仍要按新格子重算。
        slot = (
            self._current_scheme_key(),
            self._current_color_state_key(),
            self._current_color_layer_key(),
        )
        last = getattr(self, "_last_synced_fill", None)
        previous = last[1] if last is not None and last[0] == slot else None
        if previous is not None and previous == fill:
            return
        mode_changed = previous is None or previous.mode != fill.mode
        gradient_stops = _gradient_stops(fill)
        split_stops = _split_stops(fill)
        was_syncing = self._syncing
        self._syncing = True
        try:
            is_radial = fill.mode == "gradient_radial"
            is_linear = fill.mode in {"gradient_horizontal", "gradient_vertical"}
            if mode_changed:
                mode_index = max(0, self._fill_mode_combo.findData(fill.mode))
                self._fill_mode_combo.setCurrentIndex(mode_index)
                self._fill_editor_stack.setCurrentIndex(_fill_stack_index(fill.mode))
                self._fill_editor_stack.updateGeometry()
                self._gradient_editor.set_orientation(fill.mode)
                self._arrange_stop_editor(
                    self._gradient_editor_layout,
                    self._gradient_bar_field,
                    self._gradient_color_field,
                    self._gradient_position_field,
                    vertical=fill.mode == "gradient_vertical",
                    footer=self._gradient_footer,
                    actions=self._gradient_actions_row,
                )
                self._gradient_linear_options_row.setVisible(is_linear)
                self._gradient_radial_options_grid.setVisible(is_radial)
            self._ruby_horizontal_gradient_with_main_check.setVisible(
                fill.mode == "gradient_horizontal"
                and fill.gradient_angle_deg is None
                and fill.gradient_space == "line"
            )
            self._paint_solid_btn.set_color(fill.color)
            self._paint_gradient_start_btn.set_color(fill.start_color)
            self._paint_gradient_end_btn.set_color(fill.end_color)
            self._ruby_horizontal_gradient_with_main_check.setChecked(
                bool(self._scheme_value("ruby_horizontal_gradient_with_main"))
            )
            if is_linear:
                angle_val = effective_gradient_angle_deg(fill)
                if abs(self._gradient_angle_spin.value() - angle_val) > 1e-4:
                    self._gradient_angle_spin.setValue(angle_val)
                space_idx = max(0, self._gradient_space_combo.findData(fill.gradient_space))
                if self._gradient_space_combo.currentIndex() != space_idx:
                    self._gradient_space_combo.setCurrentIndex(space_idx)
            elif is_radial:
                self._radial_pad.set_stops(gradient_stops)
                self._radial_pad.set_rotation(fill.radial_rotation_deg)
                self._radial_pad.set_geometry_values(
                    fill.radial_center_x_pct,
                    fill.radial_center_y_pct,
                    fill.radial_radius_x_pct,
                    fill.radial_radius_y_pct,
                )
                if mode_changed:
                    uniform = (
                        abs(fill.radial_radius_x_pct - fill.radial_radius_y_pct) < 0.5
                    )
                    self._radial_lock_aspect_check.setChecked(uniform)
                    self._radial_pad.set_lock_aspect(uniform)
                space_idx = max(0, self._radial_space_combo.findData(fill.gradient_space))
                if self._radial_space_combo.currentIndex() != space_idx:
                    self._radial_space_combo.setCurrentIndex(space_idx)
            elif fill.mode == "split_vertical":
                split_angle = effective_gradient_angle_deg(fill)
                if abs(self._split_angle_spin.value() - split_angle) > 1e-4:
                    self._split_angle_spin.setValue(split_angle)
                space_idx = max(0, self._split_space_combo.findData(fill.gradient_space))
                if self._split_space_combo.currentIndex() != space_idx:
                    self._split_space_combo.setCurrentIndex(space_idx)
            if mode_changed or previous is None or _gradient_stops(previous) != gradient_stops:
                self._gradient_editor.set_stops(gradient_stops)
                self._sync_gradient_stop_controls()
            if mode_changed or previous is None or _split_stops(previous) != split_stops:
                self._split_editor.set_stops(split_stops)
                self._sync_split_stop_controls()
            if previous is None or previous.image_path != fill.image_path:
                self._paint_image_path_edit.setText(fill.image_path)
            if previous is None or previous.image_scale_pct != fill.image_scale_pct:
                self._paint_image_scale_spin.setValue(fill.image_scale_pct)
            if hasattr(self, "_paint_material_kind_combo"):
                mat_kind = str(getattr(fill, "material_kind", "chrome") or "chrome")
                if mat_kind not in MATERIAL_KINDS:
                    mat_kind = "chrome"
                self._paint_material_kind_combo.setCurrentIndex(
                    max(0, self._paint_material_kind_combo.findData(mat_kind))
                )
                self._paint_material_color_btn.set_color(fill.color)
                inverse_grunge = mat_kind == "inverse_grunge"
                self._paint_material_spot_field.setVisible(inverse_grunge)
                self._paint_material_grid.addWidget(
                    self._paint_material_color_field, 1, 0, 1, 1 if inverse_grunge else 2,
                    Qt.AlignmentFlag.AlignBottom,
                )
                self._paint_material_grid.setColumnStretch(0, 1 if inverse_grunge else 3)
                self._paint_material_grid.setColumnStretch(1, 1 if inverse_grunge else 2)
                spot_color = fill.material_spot_color
                self._paint_material_spot_auto.setChecked(spot_color is None)
                if spot_color is None:
                    base = editing_color(fill.color)
                    inverse = QColor(255 - base.red(), 255 - base.green(), 255 - base.blue(), base.alpha())
                    spot_color = inverse.name(QColor.NameFormat.HexArgb if base.alpha() < 255 else QColor.NameFormat.HexRgb)
                self._paint_material_spot_color_btn.set_color(spot_color)
                space_idx = max(0, self._paint_material_space_combo.findData(fill.gradient_space))
                if self._paint_material_space_combo.currentIndex() != space_idx:
                    self._paint_material_space_combo.setCurrentIndex(space_idx)
                self._paint_material_speed_control.setValue(
                    max(0, min(int(getattr(fill, "material_speed_pct", 40)), 200))
                )
                self._paint_material_speed_field.setVisible(mat_kind not in STATIC_MATERIAL_KINDS)
                self._paint_material_size_field.setVisible(inverse_grunge)
                self._paint_material_size_control.setValue(max(25, min(fill.material_size_pct, 300)))
                bind(self._paint_material_scale_control.setToolTip,
                    "只调整斑点与划痕的数量，已显示的斑点大小保持不变"
                    if inverse_grunge else "调整材质纹理疏密：褶皱、织纹、冰晶、熔岩裂纹、网点或星尘；数值越大越细密"
                )
                self._paint_material_scale_control.setValue(
                    max(25, min(int(getattr(fill, "material_scale_pct", 100)), 300))
                )
            if mode_changed:
                self._sync_decoration_visibility()
        finally:
            self._syncing = was_syncing
        self._last_synced_fill = (slot, fill)

    def _sync_decoration_visibility(self) -> None:
        if not hasattr(self, "_decoration_type_field"):
            return
        layer = self._current_color_layer_key()
        is_decoration = layer in {"shadow", "glow"}
        after = self._current_color_state_key() == "after"
        if self._current_color_subject_key() == "ruby":
            values = self._effective_ruby_decoration_values(after=after)
            decoration_kind = str(
                values[
                    "ruby_decoration_kind"
                    if after
                    else "ruby_decoration_kind_before"
                ]
            )
        else:
            kind = (
                self._scheme_value("decoration_kind")
                if after
                else self._scheme_value("decoration_kind_before")
            )
            if kind is None:
                kind = self._scheme_value("decoration_kind")
            decoration_kind = str(kind)
        is_shadow = decoration_kind in {"shadow", "both"}
        is_glow = decoration_kind in {"glow", "both"}
        self._decoration_type_field.setVisible(is_decoration)
        if hasattr(self, "_decoration_sync_check"):
            self._decoration_sync_check.setVisible(is_decoration and not after)
        self._shadow_x_field.setVisible(layer == "shadow" and is_shadow)
        self._shadow_y_field.setVisible(layer == "shadow" and is_shadow)
        self._shadow_blur_field.setVisible(layer == "shadow" and is_shadow)
        self._shadow_spread_field.setVisible(layer == "shadow" and is_shadow)
        self._glow_controls_row.setVisible(layer == "glow" and is_glow)
        self._glow_radius_field.setVisible(layer == "glow" and is_glow)
        self._glow_after_radius_field.setVisible(layer == "glow" and is_glow)
        self._glow_concentration_field.setVisible(layer == "glow" and is_glow)
        self._glow_strength_field.setVisible(
            layer == "glow" and is_glow
        )

    def _sync_color_subject_style_controls(self) -> None:
        if not hasattr(self, "_shadow_enabled_check"):
            return
        after = self._current_color_state_key() == "after"
        was_syncing = self._syncing
        self._syncing = True
        try:
            if self._current_color_subject_key() == "ruby":
                values = self._effective_ruby_decoration_values(after=after)
                if after:
                    kind = str(values["ruby_decoration_kind"])
                    shadow_x = int(values["ruby_shadow_offset_x"])
                    shadow_y = int(values["ruby_shadow_offset_y"])
                    glow_before = int(values["ruby_glow_before_radius_px"])
                    glow_after = int(values["ruby_glow_after_radius_px"])
                    concentration = int(
                        values["ruby_glow_concentration_level"]
                    )
                else:
                    kind = str(values["ruby_decoration_kind_before"])
                    shadow_x = int(values["ruby_shadow_before_offset_x"])
                    shadow_y = int(values["ruby_shadow_before_offset_y"])
                    glow_before = int(values["ruby_glow_before_radius_px"])
                    glow_after = int(values["ruby_glow_after_radius_px"])
                    concentration = int(
                        values["ruby_glow_before_concentration_level"]
                    )
                shadow_blur = int(values["ruby_shadow_blur_px"])
                shadow_spread = int(values["ruby_shadow_spread_px"])
            else:
                shadow_blur = int(self._scheme_value("shadow_blur_px") or 0)
                shadow_spread = int(self._scheme_value("shadow_spread_px") or 0)
                kind_after = str(self._scheme_value("decoration_kind"))
                if after:
                    kind = kind_after
                    shadow_x = int(self._scheme_value("shadow_offset_x"))
                    shadow_y = int(self._scheme_value("shadow_offset_y"))
                    concentration = int(
                        self._scheme_value("glow_concentration_level")
                    )
                else:
                    kind_before = self._scheme_value("decoration_kind_before")
                    kind = (
                        str(kind_before)
                        if kind_before is not None
                        else kind_after
                    )
                    before_x = self._scheme_value("shadow_before_offset_x")
                    shadow_x = int(
                        before_x
                        if before_x is not None
                        else self._scheme_value("shadow_offset_x")
                    )
                    before_y = self._scheme_value("shadow_before_offset_y")
                    shadow_y = int(
                        before_y
                        if before_y is not None
                        else self._scheme_value("shadow_offset_y")
                    )
                    before_concentration = self._scheme_value(
                        "glow_before_concentration_level"
                    )
                    concentration = int(
                        before_concentration
                        if before_concentration is not None
                        else self._scheme_value("glow_concentration_level")
                    )
                glow_before = int(self._scheme_value("glow_before_radius_px"))
                glow_after = int(self._scheme_value("glow_after_radius_px"))
            self._shadow_enabled_check.setChecked(kind in {"shadow", "both"})
            self._glow_enabled_check.setChecked(kind in {"glow", "both"})
            if kind != "both":
                self._decoration_type_combo.setCurrentIndex(
                    max(0, self._decoration_type_combo.findData(kind))
                )
            self._glow_radius_spin.setValue(glow_before)
            self._shadow_blur_spin.setValue(shadow_blur)
            self._shadow_spread_spin.setValue(shadow_spread)
            self._glow_after_radius_spin.setValue(glow_after)
            self._glow_concentration_combo.setCurrentIndex(
                max(
                    0,
                    self._glow_concentration_combo.findData(concentration),
                )
            )
            self._glow_strength_spin.setValue(
                float(self._scheme_value("glow_strength"))
            )
            self._shadow_x_spin.setValue(shadow_x)
            self._shadow_y_spin.setValue(shadow_y)
            if hasattr(self, "_decoration_sync_check"):
                self._decoration_sync_check.blockSignals(True)
                try:
                    self._decoration_sync_check.setChecked(
                        self._decoration_sync_enabled()
                    )
                finally:
                    self._decoration_sync_check.blockSignals(False)
            self._sync_decoration_visibility()
        finally:
            self._syncing = was_syncing

    def _update_current_fill(self, **changes) -> None:
        if self._syncing:
            return
        colors = self._current_editing_karaoke_colors()
        state_key = self._current_color_state_key()
        layer_key = self._current_color_layer_key()
        state = deepcopy(getattr(colors, state_key))
        previous_fill = getattr(state, layer_key) or state.shadow
        fill = _replace_fill(previous_fill, **changes)
        if (
            str(changes.get("mode") or "")
            in {"gradient_horizontal", "gradient_vertical", "gradient_radial"}
            and str(fill.start_color) == str(fill.end_color) == str(fill.color)
        ):
            # 从「塌缩的单色」（渐变关闭时 legacy 投影把起止折成同色）切入
            # 渐变：用方案里保存的渐变预置起稿——出厂为 #FF5A6F → #0055FF，
            # 恢复默认后点渐变能直接看到预置，而不是两端同色的假渐变。
            preset_start = str(
                self._scheme_value("fill_gradient_start_color") or fill.color
            )
            preset_end = str(
                self._scheme_value("fill_gradient_end_color") or fill.color
            )
            if preset_start != preset_end:
                fill = _replace_fill(
                    fill,
                    start_color=preset_start,
                    end_color=preset_end,
                    gradient_stops=[(0, preset_start), (100, preset_end)],
                    split_top_color=preset_start,
                    split_bottom_color=preset_end,
                )
        # Solid, gradient and split colors are independent settings. Editing the
        # solid color must retain the inactive modes for later switching back.
        state = replace(state, **{layer_key: fill})
        colors = replace(colors, **{state_key: state})
        if self._current_color_subject_key() == "ruby":
            self._update_style(
                ruby_colors_follow_main=False,
                ruby_karaoke_colors=colors,
            )
        else:
            style_changes: dict[str, object] = {"karaoke_colors": colors}
            if bool(self._scheme_value("ruby_colors_follow_main")):
                style_changes["ruby_karaoke_colors"] = None
            self._update_style(**style_changes)

    def _swap_karaoke_color_states(self) -> None:
        if self._syncing:
            return
        colors = self._current_editing_karaoke_colors()
        swapped = replace(
            colors,
            before=deepcopy(colors.after),
            after=deepcopy(colors.before),
        )
        if self._current_color_subject_key() == "ruby":
            self._update_style(
                ruby_colors_follow_main=False,
                ruby_karaoke_colors=swapped,
            )
        else:
            style_changes: dict[str, object] = {"karaoke_colors": swapped}
            if bool(self._scheme_value("ruby_colors_follow_main")):
                style_changes["ruby_karaoke_colors"] = None
            self._update_style(**style_changes)

    def _update_gradient_stops(self, stops: list[tuple[float, str]]) -> None:
        if self._syncing:
            return
        normalized = _normalize_gradient_stops(stops)
        self._update_current_fill(
            gradient_stops=normalized,
            start_color=normalized[0][1],
            end_color=normalized[-1][1],
        )

    def _set_gradient_angle(self, value: float) -> None:
        if self._syncing:
            return
        deg = float(value) % 360.0
        fill = self._current_paint_fill()
        if fill.mode == "gradient_horizontal" and abs(deg) < 1e-4:
            self._update_current_fill(gradient_angle_deg=None)
        elif fill.mode == "gradient_vertical" and abs(deg - 90.0) < 1e-4:
            self._update_current_fill(gradient_angle_deg=None)
        else:
            self._update_current_fill(gradient_angle_deg=round(deg, 3))

    def _set_split_angle(self, value: float) -> None:
        if self._syncing:
            return
        deg = float(value) % 360.0
        if abs(deg - 90.0) < 1e-4:
            self._update_current_fill(gradient_angle_deg=None)
        else:
            self._update_current_fill(gradient_angle_deg=round(deg, 3))

    def _edit_gradient_path(self) -> None:
        from krok_helper.qfluent_compat import show_modeless_dialog
        from krok_helper.subtitle_render.frontend.properties.gradient_path_dialog import GradientPathDialog

        fill = deepcopy(self._current_paint_fill())
        if fill.mode not in {"gradient_horizontal", "gradient_vertical", "gradient_radial"}:
            return
        def target():
            return (self._current_scheme_key(), self._current_color_subject_key(),
                    self._current_color_state_key(), self._current_color_layer_key())

        original_target = target()
        existing = getattr(self, "_gradient_path_dialog", None)
        if existing is not None:
            if getattr(self, "_gradient_path_target", None) == original_target:
                existing.raise_()
                existing.activateWindow()
                return
            existing.close()
        dialog = GradientPathDialog(fill, parent=self)
        self._gradient_path_dialog = dialog
        self._gradient_path_target = original_target
        expected_fill = fill

        def apply_fill(requested: PaintFill) -> None:
            nonlocal expected_fill
            # Keep the workbench usable without publishing to another layer or
            # overwriting external edits, including the main window's undo.
            if target() != original_target or self._current_paint_fill() != expected_fill:
                dialog.set_apply_error(t("当前配色或编辑对象已变化，请关闭后重新打开勾勒渐变。"))
                return
            if requested != expected_fill:
                self._update_current_fill(
                    gradient_stops=requested.gradient_stops,
                    start_color=requested.start_color,
                    end_color=requested.end_color,
                    gradient_path=requested.gradient_path,
                )
            expected_fill = deepcopy(self._current_paint_fill())
            dialog.confirm_applied(expected_fill)

        def finished(_result: int) -> None:
            if getattr(self, "_gradient_path_dialog", None) is dialog:
                self._gradient_path_dialog = None

        dialog.applyRequested.connect(apply_fill)
        dialog.finished.connect(finished)
        self.destroyed.connect(dialog.close)
        show_modeless_dialog(dialog)

    def _edit_radial_gradient(self) -> None:
        """Open (or raise) the expanded radial editor; it follows the current color slot."""
        from krok_helper.qfluent_compat import show_modeless_dialog
        from krok_helper.subtitle_render.frontend.properties.radial_gradient_dialog import (
            RadialGradientDialog,
        )

        existing = getattr(self, "_radial_gradient_dialog", None)
        if existing is not None:
            existing.raise_()
            existing.activateWindow()
            return
        dialog = RadialGradientDialog(self, screen_pick=self._begin_screen_color_pick)
        self._radial_gradient_dialog = dialog

        def apply_changes(changes: dict) -> None:
            # Edits land on whatever slot the panel shows now, exactly like the small pad.
            if self._current_paint_fill().mode == "gradient_radial":
                self._update_current_fill(**changes)

        def finished(_result: int) -> None:
            if getattr(self, "_radial_gradient_dialog", None) is dialog:
                self._radial_gradient_dialog = None

        dialog.fillEdited.connect(apply_changes)
        dialog.undoRequested.connect(self.undoRequested)
        dialog.redoRequested.connect(self.redoRequested)
        dialog.finished.connect(finished)
        self.destroyed.connect(dialog.close)
        self._sync_radial_gradient_dialog()
        show_modeless_dialog(dialog)

    def _sync_radial_gradient_dialog(self) -> None:
        dialog = getattr(self, "_radial_gradient_dialog", None)
        if dialog is None:
            return
        parts = [
            combo.currentText()
            for combo in (
                getattr(self, "_singer_combo", None),
                getattr(self, "_color_subject_combo", None),
                getattr(self, "_color_state_combo", None),
                getattr(self, "_color_layer_combo", None),
            )
            if combo is not None and combo.currentText()
        ]
        dialog.set_target_label(" · ".join(parts))
        dialog.set_sample(self._radial_preview_sample())
        colors = self._current_editing_karaoke_colors()
        dialog.set_target(
            getattr(colors, self._current_color_state_key()), self._current_color_layer_key()
        )

    def _radial_preview_sample(self):
        """The edited role's first glyph (or guide symbol) and line in the main track."""
        from krok_helper.subtitle_render.domain.timing import (
            guide_symbol_role_labels,
            line_visible_chars,
        )
        from krok_helper.subtitle_render.frontend.properties.radial_gradient_dialog import (
            RadialPreviewSample,
        )

        key = self._current_scheme_key() or _GLOBAL_SCHEME_KEY
        role = key.removeprefix(_CUSTOM_SCHEME_PREFIX) if key.startswith(_CUSTOM_SCHEME_PREFIX) else None
        glyph_text, line_text, guide, found = "", "", None, False
        vector_symbols = []
        for line in getattr(self._auto_appearance_track, "lines", None) or ():
            symbols = [line.guide_symbol] if line.guide_symbol is not None else []
            symbols.extend(line.inline_guide_symbols.values())
            symbols = [s for s in symbols if s.kind == "vector" and s.path_commands]
            vector_symbols.extend(s for s in symbols if all(s is not k for k in vector_symbols))
            if found:
                continue
            guide = next(
                (
                    symbol for symbol in symbols
                    if role in {label or None for label in guide_symbol_role_labels(symbol)}
                ),
                None,
            )
            chars = [
                ch.text for ch in line_visible_chars(line)
                if (ch.role_label or None) == role and ch.text.strip()
            ]
            if guide is not None or chars:
                glyph_text = chars[0] if chars else ""
                line_text = "".join(chars)
                found = True
        style = style_for_role(self._style, role)
        if self._current_color_subject_key() == "ruby":
            from krok_helper.subtitle_render.engine.ruby.style_semantics import (
                font_style_for_ruby_cell, ruby_stroke_width, ruby_stroke2_width,
            )

            stroke, stroke2 = ruby_stroke_width(style), ruby_stroke2_width(style)
            style, _ = font_style_for_ruby_cell(style, "")
        else:
            stroke = max(style.stroke_width_px, 0)
            stroke2 = max(style.stroke2_width_px, 0) if style.stroke2_enabled else 0
        font_size = max(style.font_size_px, 1)
        return RadialPreviewSample(
            glyph_text=glyph_text or "字",
            line_text=line_text or ("" if guide is not None else "字"),
            guide_symbol=guide,
            guide_symbols=tuple(vector_symbols),
            font_family=style.font_family,
            outline_pad_em=math.ceil((stroke + stroke2) / 2.0) / font_size,
            stroke_em=stroke / font_size,
            stroke2_em=stroke2 / font_size,
        )

    def _sync_gradient_stop_controls(self) -> None:
        if not hasattr(self, "_gradient_stop_color_btn"):
            return
        was_syncing = self._syncing
        self._syncing = True
        try:
            position, color = self._gradient_editor.selected_stop
            self._gradient_stop_color_btn.set_color(color)
            self._gradient_stop_position_spin.setValue(position)
            self._gradient_stop_delete_btn.setEnabled(
                len(_gradient_stops(self._current_paint_fill())) > 2
                and position not in {0, 100}
            )
        finally:
            self._syncing = was_syncing

    def _choose_gradient_stop_color(self, *, screen_pick: bool = False) -> None:
        if screen_pick:
            self._begin_screen_color_pick(
                self._gradient_stop_color_btn,
                lambda color: self._gradient_editor.set_selected_color(
                    _normalize_hex(selected_color_value(color))
                )
            )
            return
        current = editing_color(self._gradient_editor.selected_stop[1])
        color = _select_color(current, self, t("选择颜色"))
        if color.isValid():
            normalized = _normalize_hex(selected_color_value(color))
            self._gradient_editor.set_selected_color(normalized)

    def _set_gradient_stop_position(self, value: float) -> None:
        if self._syncing:
            return
        self._gradient_editor.set_selected_position(value)

    def _update_split_stops(self, stops: list[tuple[float, str]]) -> None:
        if self._syncing:
            return
        normalized = _normalize_gradient_stops(stops)
        interior = [position for position, _color in normalized if position not in {0, 100}]
        self._update_current_fill(
            split_stops=normalized,
            split_top_color=normalized[0][1],
            split_bottom_color=normalized[-2][1] if len(normalized) > 1 else normalized[-1][1],
            split_position_pct=interior[0] if interior else 50,
        )

    def _sync_split_stop_controls(self) -> None:
        if not hasattr(self, "_split_stop_color_btn"):
            return
        was_syncing = self._syncing
        self._syncing = True
        try:
            position, color = self._split_editor.selected_stop
            self._split_stop_color_btn.set_color(color)
            self._split_stop_position_spin.setValue(position)
            self._split_stop_delete_btn.setEnabled(
                len(_split_stops(self._current_paint_fill())) > 2
                and position not in {0, 100}
            )
        finally:
            self._syncing = was_syncing

    def _choose_split_stop_color(self, *, screen_pick: bool = False) -> None:
        if screen_pick:
            self._begin_screen_color_pick(
                self._split_stop_color_btn,
                lambda color: self._split_editor.set_selected_color(
                    _normalize_hex(selected_color_value(color))
                )
            )
            return
        current = editing_color(self._split_editor.selected_stop[1])
        color = _select_color(current, self, t("选择分段颜色"))
        if color.isValid():
            normalized = _normalize_hex(selected_color_value(color))
            self._split_editor.set_selected_color(normalized)

    def _set_split_stop_position(self, value: float) -> None:
        if self._syncing:
            return
        self._split_editor.set_selected_position(value)

    def _refresh_scheme_combo(self, selected_key: Optional[str] = None) -> None:
        self._singer_combo.close_stale_menu()
        self._singer_combo.clear()
        add_choice(self._singer_combo, "全局默认", _GLOBAL_SCHEME_KEY)
        # 「标题」是内置方案：恒在列表中（标题外观由它描述），不参与角色分配。
        add_choice(
            self._singer_combo, TITLE_SCHEME_NAME, f"{_CUSTOM_SCHEME_PREFIX}{TITLE_SCHEME_NAME}"
        )
        # 这里只显示当前字幕里出现过、或用户手动新建的角色目标。
        # 用户保存过的可复用预设由「样式预设库」维护，避免未分色文件自动套用历史方案。
        seen: set[str] = {TITLE_SCHEME_NAME}
        for name in self._role_controller.names:
            if name in seen:
                continue
            seen.add(name)
            self._singer_combo.addItem(name, f"{_CUSTOM_SCHEME_PREFIX}{name}")
        if selected_key is not None:
            index = self._singer_combo.findData(selected_key)
            if index >= 0:
                self._singer_combo.setCurrentIndex(index)
        bind(self._singer_combo.setAccessibleDescription, _SCHEME_HELP)
        self._sync_scheme_combo_width()
        self._sync_role_target_identity()
        # 扫字线「复用角色配色」按名字引用角色：角色注册表变化的每个
        # 入口（加载/合并/新建/改名/删除）都会走到这里，下拉跟着重建。
        self._refresh_scanline_role_combo()

    def _sync_scheme_combo_width(self) -> None:
        """按最长角色名设置下拉框宽度，不占用导航条的全部剩余空间。"""
        if not hasattr(self, "_singer_combo"):
            return
        metrics = self._singer_combo.fontMetrics()
        text_width = max(
            (
                metrics.horizontalAdvance(str(self._singer_combo.itemText(index)))
                for index in range(self._singer_combo.count())
            ),
            default=0,
        )
        # 为色点、文字左右留白和下拉箭头预留 60px；超长角色名交给
        # ComboBox 内部省略，不让导航条再次铺满整张卡片。
        self._singer_combo.setFixedWidth(max(120, min(280, text_width + 60)))
        self._fit_role_navigation()

    def _fit_role_navigation(self) -> None:
        if not hasattr(self, "_font_preview_button"):
            return
        layout = self._role_navigation_layout
        self._font_preview_button.setFixedWidth(self._font_preview_button.sizeHint().width())
        margins = layout.contentsMargins()
        buttons = [layout.itemAt(index).widget() for index in range(layout.count())]
        inset = margins.left() + margins.right()
        # The flow layout operates inside the two QFrame borders.
        border = 2 * self._role_navigation.frameWidth()
        available = self.width() - 64 - border  # scroll page and card insets
        reserved = inset + sum(button.width() for button in buttons[1:])
        reserved += layout.horizontalSpacing() * (len(buttons) - 1) + 1
        self._role_targets.fit(available - reserved, self._style)
        ideal = reserved + self._role_targets.width()
        widest = max(button.width() for button in buttons) + inset
        inner_width = min(ideal, max(available, widest))
        self._role_navigation.setFixedSize(
            inner_width + border, layout.heightForWidth(inner_width) + border,
        )

    def _sync_role_target_identity(self) -> None:
        if not isinstance(self._singer_combo, RoleTargetComboBox):
            return
        self._role_targets.sync(self._style)
        name = self._current_custom_scheme_name()
        self._singer_combo.set_identity(
            scheme_swatch_color(self._style, name) if name else None,
            global_target=name is None,
            state=role_swatch_state(self._style, name) if name else None,
        )
        target = t("正在编辑：{name}", name=self._current_target_label())
        bind(self._singer_combo.setAccessibleName, target)
        bind(self._singer_combo.setToolTip, "{target}\n\n{description}", target=target, description=t(_SCHEME_HELP))

    def _sync_role_menu_icons(self) -> None:
        # Refresh only when opening the menu: many-role projects must not
        # rebuild every icon on each live color-picker update.
        neutral = QColor(palette().text_hint)
        for index in range(self._singer_combo.count()):
            key = self._singer_combo.itemData(index)
            name = key.removeprefix(_CUSTOM_SCHEME_PREFIX) if isinstance(key, str) else ""
            state = role_swatch_state(self._style, name) if key != _GLOBAL_SCHEME_KEY else None
            self._singer_combo.setItemIcon(index, role_swatch_icon(state if state is not None else neutral))

    def _add_custom_scheme(self, name: Optional[str] = None) -> None:
        if name is None or isinstance(name, bool):
            name, ok = fluent_get_text(self, t("新建角色"), t("角色名称"))
            if not ok:
                return
        name = name.strip()
        if not name:
            return
        previous_roles = self._role_controller.names
        changes, name = self._role_controller.add_scheme_changes(
            self._style,
            name,
            self._current_scheme_snapshot(),
        )
        self._update_style(**changes)
        if self._role_controller.names != previous_roles:
            self.rolesChanged.emit(self._role_controller.names)
        self._syncing = True
        try:
            self._refresh_scheme_combo(f"{_CUSTOM_SCHEME_PREFIX}{name}")
        finally:
            self._syncing = False
        # 刷新下拉时屏蔽了 currentIndexChanged；补发选择变化，让宿主把
        # _selected_scheme_key 记成新角色（工程 / 应用偏好下次打开仍停在这里）。
        self.schemeSelectionChanged.emit(self.current_scheme_key())
        self._sync_subtitle_scheme_controls()

    def _open_preset_manager(self) -> None:
        # 预设库是应用级共享的，别的实例可能已经加过预设了。
        self.presetLibraryOpening.emit()
        dialog = StylePresetManagerDialog(
            presets=self._preset_schemes,
            current_scheme=self._current_scheme_snapshot(),
            target_label=self._current_target_label(),
            suggested_preset_name=self._current_custom_scheme_name() or "",
            role_schemes=self._role_preset_schemes(),
            default_role_group=self._suggested_preset_group(),
            existing_role_names=set(self._role_controller.names)
            | {TITLE_SCHEME_NAME},
            target_height=self._n3_template_target_height,
            lyrics_dir=self._n3_template_lyrics_dir,
            preview_style=self._style,
            parent=self,
        )
        dialog.presetLibraryChanged.connect(self._set_preset_schemes_from_dialog)
        dialog.presetOrderChanged.connect(self._set_preset_order_from_dialog)
        dialog.finished.connect(self.presetLibraryClosed)
        dialog.exec()
        imported = dialog.imported_schemes()
        applied = dialog.applied_scheme()
        # Library edits are already published by the signals above. Replaying
        # a full snapshot here is expensive and can undo a concurrent merge
        # adopted by the host when pending order changes were flushed on close.
        if applied is not None:
            self._apply_preset_to_current_target(applied)
        if imported:
            self._import_preset_schemes(
                imported, overwrite=dialog.overwritten_role_names()
            )

    def _save_current_scheme(self) -> None:
        """Persist the selected built-in default or copy a project role to the library."""
        key = self.current_scheme_key()
        role_name = self._current_custom_scheme_name()
        if key == _GLOBAL_SCHEME_KEY or role_name == TITLE_SCHEME_NAME:
            target = "全局默认" if key == _GLOBAL_SCHEME_KEY else "标题"
            if not fluent_question(
                self,
                t("保存{target}", target=t(target)),
                t("将当前“{target}”方案保存为软件默认值？\n新建项目时将自动使用该方案。", target=target),
            ):
                return
            self.defaultSchemeSaveRequested.emit(key)
            return

        if not role_name:
            return
        groups = sorted(
            {preset.group for preset in self._preset_schemes.values() if preset.group}
        )
        suggested_name = role_name
        suggested_group = ""
        while True:
            dialog = _StylePresetDetailsDialog(
                name=suggested_name,
                group=suggested_group,
                groups=groups,
                parent=self,
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            name, group = dialog.details()
            if not name:
                return
            presets = _normalize_style_presets(self._preset_schemes)
            matching_ids = _preset_ids_for_pair(presets, name, group)
            if not matching_ids:
                break
            decision = _confirm_preset_overwrite(
                self, presets[matching_ids[0]], role_name
            )
            if decision == "overwrite":
                break
            if decision != "rename":
                return
            suggested_name, suggested_group = name, group

        preset_id = matching_ids[0] if matching_ids else _new_preset_id(presets)
        for duplicate_id in matching_ids[1:]:
            presets.pop(duplicate_id, None)
        presets[preset_id] = StylePreset(
            name=name,
            group=group,
            # 与样式预设库一致：统一存基准高度下的值，应用时按项目输出高度还原。
            scheme=role_preset_scheme(
                self._current_scheme_snapshot(), self._n3_template_target_height
            ),
            preset_id=preset_id,
            reference_height=PRESET_REFERENCE_HEIGHT,
        )
        self._preset_schemes = presets
        self.presetSchemesChanged.emit(self.preset_schemes)
        InfoBar.success(
            title=t("已保存到预设库"),
            content=(
                t("已更新“{group} / {name}”。", group=group, name=name)
                if matching_ids and group
                else t("已更新“{name}”。", name=name)
                if matching_ids
                else t("已保存“{group} / {name}”。", group=group, name=name)
                if group
                else t("已保存“{name}”。", name=name)
            ),
            parent=self,
            duration=2500,
        )

    # -- effect presets ---------------------------------------------------

    def set_effect_preset_library(self, library: Any) -> None:
        """Inject the shared effect preset library port (see ``effect_presets``)."""
        self._effect_preset_library = library or InMemoryEffectPresetLibrary()

    def set_effect_override_counter(
        self, counter: Optional[Callable[[], dict[str, int]]]
    ) -> None:
        """Supply per-block counts of lyric lines that override global effects."""
        self._effect_override_counter = counter or dict

    def _effect_override_counts(self) -> dict[str, int]:
        try:
            return dict(self._effect_override_counter() or {})
        except Exception:  # noqa: BLE001 - only an informational note
            return {}

    def _make_effect_preset_bar(self) -> QFrame:
        """特效页顶部的预设条：与角色/布局导航同款的紧凑图标按钮。"""
        bar = QFrame(self)
        bar.setObjectName("SubtitleEffectPresetNavigation")
        row = QHBoxLayout(bar)
        row.setContentsMargins(10, 4, 6, 4)
        row.setSpacing(3)
        label = caption(FluentBodyLabel("特效预设", bar))
        row.addWidget(label)
        hint = caption(CaptionLabel("把整套特效存起来，在其他工程一键套用", bar))
        themed(hint, lambda: f"color: {palette().text_secondary};")
        row.addWidget(hint, 1)
        self._effect_preset_library_btn = FluentTransparentToolButton(FIF.PALETTE, bar)
        icon_tip(self._effect_preset_library_btn, "特效预设库：浏览、整理并应用已保存的特效预设")
        self._effect_preset_library_btn.clicked.connect(
            lambda _checked=False: self._open_effect_preset_library()
        )
        self._effect_preset_save_btn = FluentTransparentToolButton(FIF.SAVE, bar)
        icon_tip(self._effect_preset_save_btn, "把当前工程的特效保存为预设")
        self._effect_preset_save_btn.clicked.connect(
            lambda _checked=False: self._save_effect_preset()
        )
        for button in (self._effect_preset_library_btn, self._effect_preset_save_btn):
            button.setFixedSize(24, 24)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(button, 0)
        themed(
            bar,
            lambda: (
                "QFrame#SubtitleEffectPresetNavigation { "
                f"background: {palette().secondary_button_bg}; "
                f"border: 1px solid {palette().card_border}; "
                "border-radius: 7px; "
                "}"
            ),
        )
        return bar

    def _save_effect_preset(self, parent: Optional[QWidget] = None) -> Optional[str]:
        """Open the save dialog; returns the saved preset id."""
        from krok_helper.subtitle_render.frontend.properties.effect_preset_dialogs import (
            SaveEffectPresetDialog,
        )

        library = self._effect_preset_library
        owner = parent or self
        dialog = SaveEffectPresetDialog(self._style, library.load(), parent=owner)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            name, group, blocks = dialog.name(), dialog.group(), dialog.selected_blocks()
            target = dialog.overwrite_target()
        finally:
            dialog.deleteLater()
        preset_id = target.preset_id if target is not None else new_effect_preset_id()
        values = capture_effect_blocks(self._style, blocks)
        asset_root = getattr(library, "asset_root", None)
        if asset_root is not None:
            try:
                values = localize_effect_images(values, asset_root, preset_id)
            except OSError:
                logging.getLogger(__name__).warning("复制特效预设图片失败", exc_info=True)
                InfoBar.warning(
                    title=t("图片未能复制"),
                    content=t("预设已保存，但图片仍引用原位置；移动或删除原图后需要重新选择。"),
                    parent=owner,
                    duration=3500,
                )
        preset = EffectPreset(
            name=name,
            group=group,
            blocks=values,
            preset_id=preset_id,
            extra=dict(target.extra) if target is not None else {},
        )
        try:
            library.update(lambda rows: upsert_effect_preset_rows(rows, preset))
        except Exception:  # noqa: BLE001 - surface a failed settings write
            logging.getLogger(__name__).warning("保存特效预设失败", exc_info=True)
            InfoBar.error(
                title=t("保存失败"),
                content=t("写入设置文件失败，特效预设没有保存。"),
                parent=owner,
                duration=3500,
            )
            return None
        InfoBar.success(
            title=t("已保存特效预设"),
            content=t("“{name}”包含 {count} 个分块。", name=name, count=len(values)),
            parent=owner,
            duration=2500,
        )
        return preset_id

    def _apply_effect_preset(self, preset: EffectPreset, parent: Optional[QWidget] = None) -> bool:
        """Confirm blocks and apply them to the project as one style change."""
        from krok_helper.subtitle_render.frontend.properties.effect_preset_dialogs import (
            ApplyEffectPresetDialog,
        )

        owner = parent or self
        role_names = list(self._style.custom_style_schemes)
        dialog = ApplyEffectPresetDialog(
            preset,
            missing_roles=lambda blocks: missing_preset_roles(preset, blocks, role_names),
            missing_images=lambda blocks: missing_preset_images(preset, blocks),
            override_counts=self._effect_override_counts(),
            parent=owner,
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            blocks = dialog.selected_blocks()
        finally:
            dialog.deleteLater()
        changes = apply_effect_blocks(self._style, preset, blocks, role_names)
        if not changes:
            InfoBar.info(
                title=t("没有变化"),
                content=t("当前工程的特效已经与“{name}”一致。", name=preset.name),
                parent=owner,
                duration=2500,
            )
            return False
        # 一次 _update_style = 一次样式提交，宿主据此记成一个撤销步。
        self._update_style(_force_global=True, **changes)
        InfoBar.success(
            title=t("已应用特效预设"),
            content=t("已把“{name}”应用到当前工程。", name=preset.name),
            parent=owner,
            duration=2500,
        )
        return True

    def _open_effect_preset_library(self) -> None:
        from krok_helper.subtitle_render.frontend.properties.effect_preset_dialogs import (
            EffectPresetLibraryDialog,
        )

        library = self._effect_preset_library
        asset_root = getattr(library, "asset_root", None)
        dialog = EffectPresetLibraryDialog(
            library,
            apply_preset=lambda preset: self._apply_effect_preset(preset, dialog),
            save_current=lambda owner: self._save_effect_preset(owner),
            remove_assets=(
                (lambda ids: remove_effect_preset_assets(asset_root, ids))
                if asset_root is not None
                else (lambda _ids: None)
            ),
            parent=self,
        )
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def set_preset_group_suggestion_provider(
        self, provider: Optional[Callable[[], str]]
    ) -> None:
        """Supply the default group (usually the project name) for batch saves."""
        self._preset_group_suggestion = provider or (lambda: "")

    def _suggested_preset_group(self) -> str:
        try:
            return str(self._preset_group_suggestion() or "").strip()
        except Exception:  # noqa: BLE001 - a naming hint must never block saving
            return ""

    def _role_preset_schemes(self) -> dict[str, SubtitleStyleScheme]:
        """Every project role's scheme at the library reference height, in role order."""
        schemes = self._style.custom_style_schemes
        return {
            name: role_preset_scheme(
                self._style_controller.snapshot(self._style, name),
                self._n3_template_target_height,
            )
            for name in self._role_controller.names
            if name != TITLE_SCHEME_NAME and name in schemes
        }

    def _show_save_scheme_menu(self) -> None:
        menu = RoundMenu(parent=self)
        save_current = Action(FIF.SAVE, t("保存当前方案"), menu)
        save_current.triggered.connect(lambda: self._save_current_scheme())
        save_roles = Action(FIF.SAVE_COPY, t("保存全部角色到预设库…"), menu)
        save_roles.triggered.connect(lambda: self._save_all_roles_to_presets())
        save_roles.setEnabled(bool(self._role_preset_schemes()))
        menu.addAction(save_current)
        menu.addAction(save_roles)
        anchor = self._save_scheme_menu_button
        menu.exec(anchor.mapToGlobal(QPoint(anchor.width() - menu.sizeHint().width() + 12, anchor.height())))

    def _save_all_roles_to_presets(self) -> None:
        """Save every project role into one preset group in a single step."""
        # 预设库是应用级共享的：先拾取其他实例的改动，状态列才准确。
        self.presetLibraryOpening.emit()
        role_schemes = self._role_preset_schemes()
        if not role_schemes:
            InfoBar.warning(
                title=t("没有可保存的角色"),
                content=t("当前项目还没有角色。"),
                parent=self,
                duration=2500,
            )
            return
        dialog = SaveRolesToPresetsDialog(
            role_schemes,
            self._preset_schemes,
            default_group=self._suggested_preset_group(),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.save_result()
        if result is None or not result.saved_ids:
            return
        self._preset_schemes = _normalize_style_presets(result.presets)
        self.presetSchemesChanged.emit(self.preset_schemes)
        InfoBar.success(
            title=t("已保存到预设库"),
            content=role_preset_save_summary(result),
            parent=self,
            duration=3000,
        )

    def _set_preset_schemes_from_dialog(
        self, schemes: dict[str, StylePreset | SubtitleStyleScheme]
    ) -> None:
        self._preset_schemes = _normalize_style_presets(schemes)
        self.presetSchemesChanged.emit(self.preset_schemes)

    def _set_preset_order_from_dialog(self, order: list[str]) -> None:
        if len(order) != len(self._preset_schemes) or set(order) != set(self._preset_schemes):
            return
        if order == list(self._preset_schemes):
            return
        self._preset_schemes = {preset_id: self._preset_schemes[preset_id] for preset_id in order}
        self.presetOrderChanged.emit(order)

    def _import_preset_schemes(
        self,
        schemes: dict[str, StylePreset | SubtitleStyleScheme],
        *,
        overwrite: set[str] | frozenset[str] = frozenset(),
    ) -> None:
        if not schemes:
            return
        previous_roles = self._role_controller.names
        presets = list(_normalize_style_presets(schemes).values())
        changes = self._role_controller.import_preset_changes(
            self._style,
            presets,
            reserved_name=TITLE_SCHEME_NAME,
            overwrite=overwrite,
        )
        overwritten = {
            preset.name
            for preset in presets
            if preset.name in overwrite and preset.name in previous_roles
        }
        self._update_style(**changes)
        if self._role_controller.names != previous_roles:
            self.rolesChanged.emit(self._role_controller.names)
        self._syncing = True
        try:
            self._refresh_scheme_combo(self._current_scheme_key())
        finally:
            self._syncing = False
        self._sync_subtitle_scheme_controls()
        if overwritten:
            created = len(self._role_controller.names) - len(previous_roles)
            InfoBar.success(
                title=t("已导入角色"),
                content=(
                    t("新建 {created} 个角色，覆盖 {overwritten} 个。", created=created, overwritten=len(overwritten))
                    if created
                    else t("已覆盖 {overwritten} 个角色。", overwritten=len(overwritten))
                ),
                parent=self,
                duration=2500,
            )

    def _ensure_role_schemes(self) -> None:
        # 自动建方案以面板当前选中的方案为基底（选中角色 A 时新角色继承 A，
        # 符合"照着正在编辑的样式建新角色"的直觉）；唯一例外是「标题」——
        # 它描述标题外观而非歌词角色，且加载/交接流程常停在标题页（第 4→5
        # 步交接在恢复选中页签之前就会走到这里），被继承会让新发现的未知
        # 角色整份套上标题样式，此时退回全局默认。
        current_name = self._current_custom_scheme_name()
        base_scheme = self._style_controller.snapshot(
            self._style,
            None if current_name == TITLE_SCHEME_NAME else current_name,
        )
        self._style, changed = self._role_controller.ensure_style_schemes(
            self._style,
            self._preset_schemes,
            lambda index: _auto_role_scheme(base_scheme, index),
        )
        if changed:
            self._sync_font_preview()
            self.styleChanged.emit(self._style)

    def _current_target_label(self) -> str:
        role_name = self._current_custom_scheme_name()
        return t("全局默认") if role_name is None else t("标题") if role_name == TITLE_SCHEME_NAME else role_name

    def _apply_preset_to_current_target(self, scheme: SubtitleStyleScheme) -> None:
        role_name = self._current_custom_scheme_name()
        if role_name is not None:
            previous_roles = self._role_controller.names
            changes = self._role_controller.apply_scheme_changes(
                self._style,
                role_name,
                scheme,
            )
            self._update_style(**changes)
            if self._role_controller.names != previous_roles:
                self.rolesChanged.emit(self._role_controller.names)
            return
        changes = self._style_controller.changes_from_scheme(scheme)
        if changes:
            self._update_style(**changes)

    def _on_apply_font_to_roles_requested(self) -> None:
        """字体卡右下角「应用到其他角色」按钮的入口。"""
        self._ensure_role_schemes()
        source = self._current_custom_scheme_name()
        candidates = [name for name in self._role_controller.names if name != source]
        if not candidates:
            InfoBar.warning(
                title=t("没有可应用的角色"),
                content=t("当前项目中没有其他角色。"),
                parent=self,
                duration=2500,
            )
            return
        schemes = self._style.custom_style_schemes
        icons = [
            _scheme_icon(schemes[name]) if name in schemes else None
            for name in candidates
        ]
        selected, ok = fluent_get_multiple(
            self,
            t("应用到其他角色"),
            (
                t("将“{target}”的字体设置（主文字/注音 × 日文/英数）应用到所选角色：", target=self._current_target_label())
            ),
            candidates,
            icons=icons,
            hint=t("应用字体、字号、字重、斜体与描边；配色等设置保持不变。"),
        )
        if not ok or not selected:
            return
        self._apply_font_card_to_roles(source, selected)

    def _apply_font_card_to_roles(
        self, source: Optional[str], target_names: list[str]
    ) -> None:
        """Copy the four font-card slots from one scheme onto other roles."""
        schemes = dict(self._style.custom_style_schemes)
        # 弹窗期间工作台仍可交互（modeless），源方案可能已被删除。
        if source is not None and source not in schemes:
            InfoBar.warning(
                title=t("无法应用"),
                content=t("方案“{source}”已不存在。", source=source),
                parent=self,
                duration=2500,
            )
            return
        source_scheme = schemes.get(source) if source is not None else None
        # 复制方案**自己存储**的值而不是解析后的生效值：``None`` 表示该槽
        # 「跟随上一级」，原样带走后目标角色保留同样的跟随关系（卡片里显示
        # 的“（0）”状态也一致）。``n3_font_inheritance`` 决定空槽是在方案内
        # 还是回全局解析，必须连同字段一起复制，否则同样的空槽在目标角色
        # 上可能解析出不同的结果。
        font_changes = {
            field: deepcopy(
                self._style_controller.own_value(self._style, source, field)
            )
            for field in _FONT_CARD_FIELDS
        }
        inheritance = (
            source_scheme.n3_font_inheritance if source_scheme is not None else False
        )
        applied: list[str] = []
        for name in target_names:
            scheme = schemes.get(name)
            if scheme is None:
                continue
            schemes[name] = replace(
                scheme, n3_font_inheritance=inheritance, **font_changes
            )
            applied.append(name)
        if not applied:
            return
        self._update_style(custom_style_schemes=schemes)
        InfoBar.success(
            title=t("已应用字体设置"),
            content=t("已应用到 {count} 个角色。", count=len(applied)),
            parent=self,
            duration=2500,
        )

    def _current_scheme_key(self) -> Optional[str]:
        if not hasattr(self, "_singer_combo"):
            return None
        data = self._singer_combo.currentData()
        return str(data) if data is not None else _GLOBAL_SCHEME_KEY

    def current_scheme_key(self) -> str:
        return self._current_scheme_key() or _GLOBAL_SCHEME_KEY

    def set_current_scheme_key(
        self,
        key: str,
        *,
        announce: bool = False,
        prefer_before_state: bool = False,
    ) -> None:
        """回填角色导航的选中目标。

        默认是宿主推状态（工程装载、恢复默认等），不播报切换；标题页
        「编辑配色」跳转这类要替用户按下开关的场景用 ``announce=True``。

        ``prefer_before_state`` 只给「从标题卡片进来看这个方案的配色」这类
        明确入口用：标题永远按「走字前」渲染，落在走字后页会改了没反应。
        从角色导航下拉切方案不走这条（同一方案可能同时给歌词上色，强行切页
        会打乱歌词配色编辑）。
        """
        if not hasattr(self, "_singer_combo"):
            return
        index = self._singer_combo.findData(key)
        if index < 0:
            index = self._singer_combo.findData(_GLOBAL_SCHEME_KEY)
        if index < 0:
            return
        self._scheme_announce_suppressed = not announce
        try:
            self._singer_combo.setCurrentIndex(index)
        finally:
            self._scheme_announce_suppressed = False
        # 标题不走字，渲染固定取走字前配色与装饰；打开标题方案时切到
        # 「走字前」页，避免用户在走字后页改了半天却看不到标题变化。
        before = (prefer_before_state or key == f"{_CUSTOM_SCHEME_PREFIX}{TITLE_SCHEME_NAME}")
        self._pending_before_state = before and self._singer_combo.itemData(index) == key
        if self._pending_before_state and "font" not in self._pending_pages:
            self._select_before_state()

    def _select_before_state(self) -> None:
        before_index = self._color_state_combo.findData("before")
        if before_index >= 0:
            self._color_state_combo.setCurrentIndex(before_index)

    def _on_scheme_combo_changed(self, _index: int) -> None:
        name = self._current_custom_scheme_name()
        editable = name is not None and name != TITLE_SCHEME_NAME
        if hasattr(self, "_rename_role_button"):
            self._rename_role_button.setEnabled(editable)
            self._delete_role_button.setEnabled(editable)
        self._sync_subtitle_scheme_controls()
        self._sync_font_preview()
        if not self._syncing:
            if not self._scheme_announce_suppressed:
                self._announce_scheme_target_switch()
            self.schemeSelectionChanged.emit(self.current_scheme_key())

    def _announce_scheme_target_switch(self) -> None:
        """目标切换后播报当前正在编辑谁，避免改动落在意料外的方案上。

        角色下拉是个不起眼的紧凑控件，用户经常没注意选中目标就改字体/
        颜色，回到预览才发现「改了没反应」。加载/重建等程序化刷新走
        ``_syncing`` 或 ``_scheme_announce_suppressed`` 守卫，不会到这里。
        """
        InfoBar.success(
            title=t("编辑目标已切换"),
            content=t("正在编辑「{target}」的样式", target=self._current_target_label()),
            parent=self,
            duration=2500,
        )

    def _current_custom_scheme_name(self) -> Optional[str]:
        key = self._current_scheme_key()
        if key is None or not key.startswith(_CUSTOM_SCHEME_PREFIX):
            return None
        return key.removeprefix(_CUSTOM_SCHEME_PREFIX)

    def _scheme_value(self, field_name: str):
        return self._style_controller.value(
            self._style,
            self._current_custom_scheme_name(),
            field_name,
        )

    def _scheme_own_value(self, field_name: str):
        """方案**自己**存的值；``None`` 表示这一槽没设定（跟随上一级）。

        与 :meth:`_scheme_value` 的分工：那个给最终生效值（角色没设就回退全
        局），填输入框用；这个用来判断"这一槽是不是空着"。
        """
        return self._style_controller.own_value(
            self._style,
            self._current_custom_scheme_name(),
            field_name,
        )

    def _rename_current_role(self) -> None:
        old = self._current_custom_scheme_name()
        if old is None or old == TITLE_SCHEME_NAME:
            return  # 全局默认 / 内置「标题」方案不能重命名（标题按名字引用它）
        new, ok = fluent_get_text(self, t("重命名角色"), t("角色名称"), text=old)
        if not ok:
            return
        new = new.strip()
        if not new or new == old:
            return
        if (
            new in self._role_controller.names
            or new in self._style.custom_style_schemes
        ):
            InfoBar.warning(
                title=t("名称已存在"),
                content=t("项目中已经存在角色“{new}”。", new=new),
                parent=self,
                duration=2000,
            )
            return
        previous_roles = self._role_controller.names
        changes = self._role_controller.rename_changes(
            self._style,
            old,
            new,
            self._current_scheme_snapshot(),
        )
        # 角色是按名字被内容引用的，方案表换键之前必须先announce改名，
        # 否则那些句子会指向一个不存在的名字。
        self.roleReferencesRemapped.emit(old, new)
        self._update_style(**changes)
        if self._role_controller.names != previous_roles:
            self.rolesChanged.emit(self._role_controller.names)
        self._syncing = True
        try:
            self._refresh_scheme_combo(f"{_CUSTOM_SCHEME_PREFIX}{new}")
        finally:
            self._syncing = False
        # 与新建同一口径：把宿主的选中目标从 custom:旧名 改到 custom:新名。
        self.schemeSelectionChanged.emit(self.current_scheme_key())
        self._sync_subtitle_scheme_controls()

    def _delete_current_role(self) -> None:
        name = self._current_custom_scheme_name()
        if name is None or name == TITLE_SCHEME_NAME:
            return  # 全局默认 / 内置「标题」方案不能删
        decision = self._confirm_role_deletion(name)
        if decision is None:
            return
        # "" = 回归全局默认（引用改写为 None）；非空 = 迁移到该角色。
        target = decision or None
        previous_roles = self._role_controller.names
        changes = self._role_controller.delete_changes(self._style, name)
        # 删除角色后，引用它的句子迁移到目标角色或回到默认样式，而不是留下
        # 悬空名。迁移与改名共用宿主那条改写链（内容 / 标题 / 扫字线 / 粒子）。
        self.roleReferencesRemapped.emit(name, target)
        self._update_style(**changes)
        # 兜底：_update_style 可能被自身的 _syncing 门挡掉（例如删除按钮在
        # 别的同步流程里被间接触发）。那样方案表会留着旧名，内容引用也不会
        # 被改写——同名角色只能建成「名字 2」，下拉里还会出现查不到方案的
        # 幽灵条目。这里强制移除并补发一次样式，让宿主照常执行引用清理。
        schemes = self._style.custom_style_schemes
        if name in schemes:
            remaining = dict(schemes)
            remaining.pop(name, None)
            self._style = replace(self._style, custom_style_schemes=remaining)
            self.roleReferencesRemapped.emit(name, target)
            self.styleChanged.emit(self._style)
        if self._role_controller.names != previous_roles:
            self.rolesChanged.emit(self._role_controller.names)
        self._syncing = True
        try:
            self._refresh_scheme_combo(
                f"{_CUSTOM_SCHEME_PREFIX}{target}" if target else _GLOBAL_SCHEME_KEY
            )
        finally:
            self._syncing = False
        # 刷新下拉时屏蔽了 currentIndexChanged；这里补发一次选择变化，
        # 让宿主把 _selected_scheme_key 从已删除的 custom:旧名 收回 global
        # （或停在迁移目标），不然偏好 / 工程里会一直记着一个查不到方案的目标。
        self.schemeSelectionChanged.emit(self.current_scheme_key())
        self._sync_subtitle_scheme_controls()
        self._sync_title_controls()

    def _confirm_role_deletion(self, name: str) -> Optional[str]:
        """删除角色的二次确认，返回迁移目标；``None`` = 取消。

        返回 ``""`` 表示回归全局默认，非空字符串表示迁移到该角色。勾选
        「本次运行内不再提醒」后进程内跳过弹窗并按「回归全局默认」执行——
        不记忆迁移目标：切到别的工程后目标角色可能不存在，静默迁移会把
        引用改写成悬空名。

        确认框不是窗口模态：打开期间主窗口仍可切工程 / 换编辑目标。返回
        前必须核对工程代号与删除目标仍是发起确认时的那个，否则取消这次
        删除——特别是「切到另一个恰好有同名角色的工程」时，按名字删会把
        新工程里的角色误删。迁移目标同样要在确认后复核仍是可用角色。
        """
        global _ROLE_DELETE_CONFIRM_SUPPRESSED
        if _ROLE_DELETE_CONFIRM_SUPPRESSED:
            return ""
        generation = self._project_generation
        confirmed, target, dont_ask = fluent_role_delete_dialog(
            self,
            name,
            [role for role in self._role_controller.names if role != name],
        )
        if not confirmed:
            return None
        if self._project_generation != generation:
            InfoBar.warning(
                title=t("删除已取消"),
                content=t("确认期间切换了工程，未删除「{name}」。", name=name),
                parent=self,
                duration=4000,
            )
            return None
        if (
            self._current_custom_scheme_name() != name
            or name not in self._role_controller.names
            or name not in self._style.custom_style_schemes
        ):
            InfoBar.warning(
                title=t("删除已取消"),
                content=t("确认期间删除目标已变化，未删除「{name}」。", name=name),
                parent=self,
                duration=4000,
            )
            return None
        if target is not None and (
            target == name
            or target == TITLE_SCHEME_NAME
            or target not in self._role_controller.names
            or target not in self._style.custom_style_schemes
        ):
            InfoBar.warning(
                title=t("删除已取消"),
                content=t("迁移目标「{target}」已不可用，未删除「{name}」。", target=target, name=name),
                parent=self,
                duration=4000,
            )
            return None
        if dont_ask:
            _ROLE_DELETE_CONFIRM_SUPPRESSED = True
        return target if target is not None else ""

    def _sync_subtitle_scheme_controls(
        self, groups: Optional[set[str]] = None
    ) -> None:
        """同步方案（字体/描边/配色/填充）控件；可只同步指定组。

        ``groups`` 为 ``None`` 时全量同步（方案切换、导入、撤销等）；
        传入 ``{"font", "stroke", "color"}`_ 的子集时只跑对应组——
        ``_update_style`` 用它避免改字号连带刷配色、改颜色连带刷字体。
        """
        if not hasattr(self, "_singer_combo"):
            return
        self._sync_role_target_identity()
        if "font" in self._pending_pages:
            return
        if groups is None:
            groups = {"font", "stroke", "color"}
        was_syncing = self._syncing
        self._syncing = True
        try:
            if "font" in groups:
                self._sync_scheme_font_controls()
            if "stroke" in groups:
                self._sync_font_stroke_controls()
            if "color" in groups:
                self._sync_scheme_color_controls()
            elif groups & {"font", "stroke"}:
                self._sync_radial_gradient_dialog()
        finally:
            self._syncing = was_syncing

    def _sync_scheme_font_controls(self) -> None:
        self._font_combo.setCurrentFont(QFont(str(self._scheme_value("font_family"))))
        latin_family = self._scheme_value("font_family_latin")
        if latin_family is None:
            self._font_latin_combo.setInherited()
        else:
            self._font_latin_combo.setCurrentFont(QFont(str(latin_family)))
        self._font_size_spin.setValue(int(self._scheme_value("font_size_px")))
        latin_size = self._scheme_value("latin_font_size_px")
        self._font_latin_size_spin.setValue(
            0 if latin_size is None else int(latin_size)
        )
        self._latin_font_stretch_spin.setValue(
            int(self._scheme_value("latin_font_stretch_pct") or 100)
        )
        latin_weight = self._scheme_value("latin_font_weight")
        self._italic_check.setChecked(bool(self._scheme_value("italic")))
        for italic_slot, italic_check in self._font_italic_checks.items():
            italic_field = {
                ("main", "latin"): "latin_italic",
                ("ruby", "japanese"): "ruby_italic",
                ("ruby", "latin"): "ruby_latin_italic",
            }[italic_slot]
            italic_value = self._scheme_value(italic_field)
            italic_state = (
                Qt.CheckState.PartiallyChecked
                if italic_value is None
                else (
                    Qt.CheckState.Checked
                    if bool(italic_value)
                    else Qt.CheckState.Unchecked
                )
            )
            italic_check.blockSignals(True)
            try:
                italic_check.setCheckState(italic_state)
            finally:
                italic_check.blockSignals(False)
        self._ruby_anchor_check.setChecked(
            bool(self._scheme_value("affects_ruby_anchor"))
        )
        ruby_family = self._scheme_value("ruby_font_family")
        ruby_size = self._scheme_value("ruby_font_size_px")
        ruby_weight = self._scheme_value("ruby_font_weight")
        if ruby_family is None:
            self._ruby_font_combo.setInherited()
        else:
            self._ruby_font_combo.setCurrentFont(QFont(str(ruby_family)))
        self._ruby_font_size_spin.setValue(int(ruby_size))
        self._sync_ruby_font_size_ratio_controls()
        ruby_latin_family = self._scheme_value("ruby_font_family_latin")
        ruby_latin_size = self._scheme_value("ruby_latin_font_size_px")
        ruby_latin_weight = self._scheme_value("ruby_latin_font_weight")
        if ruby_latin_family is None:
            self._ruby_font_latin_combo.setInherited()
        else:
            self._ruby_font_latin_combo.setCurrentFont(QFont(str(ruby_latin_family)))
        self._ruby_font_latin_size_spin.setValue(
            0 if ruby_latin_size is None else int(ruby_latin_size)
        )
        self._ruby_latin_font_stretch_spin.setValue(
            int(self._scheme_value("ruby_latin_font_stretch_pct")
                or self._scheme_value("latin_font_stretch_pct") or 100)
        )
        self._sync_font_size_follow_controls()
        self._sync_font_weight_follow_controls()
        self._refresh_font_weight_combos(
            {
                ("main", "japanese"): int(self._scheme_value("font_weight")),
                ("main", "latin"): (
                    0 if latin_weight is None else int(latin_weight)
                ),
                ("ruby", "japanese"): (
                    0 if ruby_weight is None else int(ruby_weight)
                ),
                ("ruby", "latin"): (
                    0 if ruby_latin_weight is None else int(ruby_latin_weight)
                ),
            }
        )

    def _sync_scheme_color_controls(self) -> None:
        self._sync_color_subject_style_controls()
        self._set_ruby_color_controls_visible(
            self._current_color_subject_key() == "ruby"
        )
        self._sync_ruby_color_follow_controls()
        self._sync_color_fill_controls()

    def _sync_font_stroke_controls(self) -> None:
        if not hasattr(self, "_font_stroke_controls"):
            return
        main_width = int(self._scheme_value("stroke_width_px"))
        main_enabled = bool(self._scheme_value("stroke2_enabled"))
        main_width2 = int(self._scheme_value("stroke2_width_px"))

        latin_width_value = self._scheme_value("latin_stroke_width_px")
        latin_enabled_value = self._scheme_value("latin_stroke2_enabled")
        latin_width2_value = self._scheme_value("latin_stroke2_width_px")
        latin_width = 0 if latin_width_value is None else int(latin_width_value)
        latin_enabled = (
            False if latin_enabled_value is None else bool(latin_enabled_value)
        )
        latin_width2 = (
            0 if latin_width2_value is None else int(latin_width2_value)
        )

        ruby_width_value = self._scheme_value("ruby_stroke_width_px")
        ruby_enabled_value = self._scheme_value("ruby_stroke2_enabled")
        ruby_width2_value = self._scheme_value("ruby_stroke2_width_px")
        scale = self._effective_ruby_font_size() / max(
            int(self._scheme_value("font_size_px")), 1
        )
        ruby_width = (
            _scaled_panel_px(main_width, scale)
            if ruby_width_value is None
            else int(ruby_width_value)
        )
        ruby_enabled = (
            main_enabled if ruby_enabled_value is None else bool(ruby_enabled_value)
        )
        ruby_width2 = (
            _scaled_panel_px(main_width2, scale)
            if ruby_width2_value is None
            else int(ruby_width2_value)
        )

        ruby_latin_width_value = self._scheme_value("ruby_latin_stroke_width_px")
        ruby_latin_enabled_value = self._scheme_value("ruby_latin_stroke2_enabled")
        ruby_latin_width2_value = self._scheme_value("ruby_latin_stroke2_width_px")
        values = {
            ("main", "japanese"): (main_width, main_enabled, main_width2),
            ("main", "latin"): (latin_width, latin_enabled, latin_width2),
            ("ruby", "japanese"): (ruby_width, ruby_enabled, ruby_width2),
            ("ruby", "latin"): (
                0 if ruby_latin_width_value is None else int(ruby_latin_width_value),
                False
                if ruby_latin_enabled_value is None
                else bool(ruby_latin_enabled_value),
                0
                if ruby_latin_width2_value is None
                else int(ruby_latin_width2_value),
            ),
        }
        inherited_enabled = {
            ("main", "latin"): latin_enabled_value is None,
            ("ruby", "japanese"): ruby_enabled_value is None,
            ("ruby", "latin"): ruby_latin_enabled_value is None,
        }
        for key, (width, enabled, width2) in values.items():
            width_spin, enabled_check, width2_spin = self._font_stroke_controls[key]
            width_spin.setValue(width)
            inherited = inherited_enabled.get(key, False)
            if inherited:
                enabled_check.setCheckState(Qt.CheckState.PartiallyChecked)
            else:
                enabled_check.setChecked(enabled)
            width2_spin.setValue(width2)
            width2_spin.setEnabled(inherited or enabled)

    def _line_band_image_size(self) -> tuple[int, int]:
        """当前生效素材的源像素尺寸（按音符开关选变体；未知时返回 0,0）。"""
        image = (self._style.line_band_image or "").strip()
        # 与 band_spec 走同一套解析：关闭音符开关后端点滑条/裁剪预览必须
        # 按当前生效变体的源尺寸计算，不能固定读主素材。
        path = resolve_band_render_image(
            image,
            dynamic_notes_enabled=bool(
                getattr(self._style, "line_band_dynamic_notes_enabled", True)
            ),
            static_notes_enabled=bool(
                getattr(self._style, "line_band_static_notes_enabled", True)
            ),
        )
        cache = getattr(self, "_line_band_size_cache", None)
        if cache is None:
            cache = {}
            self._line_band_size_cache = cache
        key = str(path) if path is not None else ""
        if key in cache:
            return cache[key]
        size = (0, 0)
        try:
            if path is not None and path.is_file():
                from PyQt6.QtGui import QImage

                header = QImage(str(path))
                size = (int(header.width()), int(header.height()))
        except Exception:
            size = (0, 0)
        cache[key] = size
        return size

    def _line_band_cap_left_value(self, value: int) -> int:
        width = self._line_band_image_size()[0]
        limit = max(width - int(self._style.line_band_cap_right_px), 0) if width else 4096
        return max(0, min(int(value), limit))

    def _line_band_cap_right_value(self, value: int) -> int:
        # 滑条是负值：向右拖 = 边界向右移（手感跟手）。
        width = self._line_band_image_size()[0]
        limit = max(width - int(self._style.line_band_cap_left_px), 0) if width else 4096
        return max(0, min(-int(value), limit))

    def _show_line_band_color_rows(self, key: str, visible: bool) -> None:
        """「外观 · 颜色」里按预设可用性隐藏/显示一整行（不是置灰）。

        2026-10-24 用户口径：不可用的控件要隐藏掉。行是
        ``property_field`` 包出来的整块（标签 + 控件），所以按行显隐，
        再让响应式网格重排，避免留下空格。
        """
        rows = getattr(self, "_line_band_color_rows", {}).get(key, ())
        should_hide = not visible
        changed = False
        for widget in rows:
            if widget is None or widget.isHidden() == should_hide:
                continue
            widget.setVisible(visible)
            changed = True
        if changed:
            grid = getattr(self, "_line_band_color_grid", None)
            refresh = getattr(grid, "refresh_layout", None)
            if callable(refresh):
                refresh()

    def _sync_line_band_controls(self) -> None:
        """把行背景带的样式值回填到控件（调用方负责 _syncing 门）。"""
        if "effects" in self._pending_pages or not hasattr(self, "_line_band_enabled_switch"):
            return
        style = self._style
        self._line_band_enabled_switch.setChecked(bool(style.line_band_enabled))
        image = (style.line_band_image or "").strip()
        preset = band_preset(preset_id_for_image(image) or "")
        index = self._line_band_preset_combo.findData(image) if preset else -1
        self._line_band_preset_combo.setCurrentIndex(max(0, index))
        label = preset.label if preset is not None else ""
        if not label and image:
            label = Path(image).name
        self._line_band_image_label.setText(label)
        # 两个音符开关只对带音符变体的预设（五线谱）显示；其余预设整行隐藏。
        notes_rows_changed = False
        supports_note_variants = (
            preset is not None and preset.has_note_variants
        )
        for check_attr, row_attr, field_name in (
            (
                "_line_band_static_notes_check",
                "_line_band_static_notes_row",
                "line_band_static_notes_enabled",
            ),
            (
                "_line_band_dynamic_notes_check",
                "_line_band_dynamic_notes_row",
                "line_band_dynamic_notes_enabled",
            ),
        ):
            check = getattr(self, check_attr, None)
            if check is None:
                continue
            check.setChecked(bool(getattr(style, field_name, True)))
            row = getattr(self, row_attr, check)
            if row is not None and row.isHidden() == supports_note_variants:
                row.setVisible(supports_note_variants)
                notes_rows_changed = True
        if notes_rows_changed:
            grid = getattr(self, "_line_band_source_grid", None)
            refresh = getattr(grid, "refresh_layout", None)
            if callable(refresh):
                refresh()
        for combo, value in (
            (self._line_band_fill_combo, style.line_band_fill_mode),
            (self._line_band_mid_combo, style.line_band_mid_mode),
        ):
            combo.setCurrentIndex(max(0, combo.findData(value)))
        # 端点：右侧控件是负值（滑条向右 = 边界向右）。
        width, _height = self._line_band_image_size()
        cap_left = self._line_band_cap_left_value(style.line_band_cap_left_px)
        cap_right = self._line_band_cap_right_value(-style.line_band_cap_right_px)
        cap_left_spin = getattr(self, "_line_band_cap_left_spin", None)
        if cap_left_spin is not None:
            cap_left_spin.setValue(cap_left)
        cap_right_spin = getattr(self, "_line_band_cap_right_spin", None)
        if cap_right_spin is not None:
            cap_right_spin.setValue(-cap_right)
        for spin, value in (
            (self._line_band_pad_top_spin, style.line_band_pad_top_px),
            (self._line_band_pad_bottom_spin, style.line_band_pad_bottom_px),
            (self._line_band_pad_left_spin, style.line_band_pad_left_px),
            (self._line_band_pad_right_spin, style.line_band_pad_right_px),
            (self._line_band_offset_y_spin, style.line_band_offset_y_px),
            (self._line_band_opacity_spin, style.line_band_opacity_pct),
            (self._line_band_tint_strength_spin, style.line_band_tint_strength_pct),
        ):
            spin.setValue(int(value))
        self._line_band_include_ruby_check.setChecked(
            bool(style.line_band_include_ruby)
        )
        three_slice = style.line_band_fill_mode == "three_slice"
        # 中段下拉始终可用：只在三段式下生效，裁切模式下也可以先选好。
        self._line_band_mid_combo.setEnabled(True)
        for attribute in ("_line_band_cap_left_spin", "_line_band_cap_right_spin"):
            spin = getattr(self, attribute, None)
            if spin is not None:
                spin.setEnabled(three_slice)
        # 只有可调色预设吃用户颜色；其余预设保持素材原色。
        tintable = preset.tintable if preset is not None else True
        # 色值必须显示**真实生效值**：样式为空时回落到预设默认色，切换预设/
        # 切换卡片后都能看到实际颜色（用户口径 2026-10-24）。
        self._line_band_tint_btn.set_color(
            style.line_band_tint
            or (preset.default_tint if preset is not None else "")
            or "#FFFFFF"
        )
        self._line_band_line_color_btn.set_color(
            style.line_band_line_color
            or (
                preset.default_line_color
                if preset is not None and preset.lines_path is not None
                else ""
            )
            or "#FFFFFF"
        )
        # 不适用就整行隐藏（用户口径 2026-10-24）：灰掉的色板会被当成「能点，
        # 只是没生效」，比不显示更容易误解。色值仍然照常回填，预设换回来
        # 第一眼就是真实颜色。
        self._show_line_band_color_rows("tint", tintable)
        # 独立谱线层只随预设提供。
        has_lines = preset is not None and preset.lines_path is not None
        clef_btn = getattr(self, "_line_band_clef_color_btn", None)
        has_clef = preset is not None and preset.clef_path is not None
        if clef_btn is not None:
            clef_btn.set_color(
                style.line_band_clef_color
                or (preset.default_clef_color if has_clef else "")
                or "#FFFFFF"
            )
        self._show_line_band_color_rows("line", has_lines)
        self._show_line_band_color_rows("clef", has_clef and clef_btn is not None)
        # 图层效果：胶囊选中的效果 + 各自颜色/尺寸（0 = 关闭），阴影追加偏移。
        pill = getattr(self, '_line_band_fx_pill', None)
        pages = getattr(self, '_line_band_fx_pages', {})
        active = 'shadow'
        for key in ('shadow', 'stroke', 'glow'):
            enabled = bool(getattr(style, f'line_band_{key}_enabled', False))
            switch = getattr(self, f'_line_band_{key}_switch', None)
            if switch is not None:
                switch.setChecked(enabled)
            color_btn = getattr(self, f'_line_band_{key}_color_btn', None)
            if color_btn is not None:
                color_btn.set_color(
                    getattr(style, f'line_band_{key}_color', '#000000')
                )
            size_spin = getattr(self, f'_line_band_{key}_size_spin', None)
            if size_spin is not None:
                size_spin.setValue(int(getattr(style, f'line_band_{key}_size_px', 0)))
            if enabled and int(getattr(style, f'line_band_{key}_size_px', 0)) > 0:
                active = key
        if pill is not None:
            current = pill.currentRouteKey() or active
            if not current:
                pill.setCurrentItem(active)
                current = active
        else:
            current = active
        for name, page in pages.items():
            page.setVisible(name == current)
        # PS/AE 标准参数回填（阴影 扩展/距离/角度、描边 位置、发光 扩展/范围）
        for attribute, field in (
            ("_line_band_shadow_spread_spin", "line_band_shadow_spread_pct"),
            ("_line_band_shadow_distance_spin", "line_band_shadow_distance_px"),
            ("_line_band_shadow_angle_spin", "line_band_shadow_angle_deg"),
            ("_line_band_glow_spread_spin", "line_band_glow_spread_pct"),
            ("_line_band_glow_range_spin", "line_band_glow_range_pct"),
        ):
            spin = getattr(self, attribute, None)
            if spin is not None:
                spin.setValue(int(getattr(style, field, 0)))
        stroke_pos_combo = getattr(self, "_line_band_stroke_position_combo", None)
        if stroke_pos_combo is not None:
            index = stroke_pos_combo.findData(
                getattr(style, "line_band_stroke_position", "outside")
            )
            if index >= 0:
                stroke_pos_combo.setCurrentIndex(index)
        real_preview = getattr(self, "_line_band_real_preview_driver", None)
        if real_preview is not None:
            real_preview.set_style(style, int(getattr(self, "_output_height", 1080)))
        preview = getattr(self, "_line_band_preview", None)
        if preview is not None:
            panel_preview = getattr(preview, "set_style", None)
            if callable(panel_preview):
                # 可拖拽端点把手预览：直接吃样式，把手位置跟着端点走。
                panel_preview(style)
            else:
                preview.setPixmap(
                    line_band_preview_pixmap(
                        style, output_height=int(
                            getattr(self, "_output_height", 1080)
                        )
                    )
                )

    def _sync_lit_controls(self) -> None:
        if "effects" in self._pending_pages or not hasattr(self, "_lit_enabled_switch"):
            return
        self._lit_enabled_switch.setChecked(self._style.lit_enabled)
        self._volume_enabled_switch.setChecked(self._style.volume_enabled)
        # legacy "volume" 只可能来自 API 直构样式（工程加载时已迁移）；
        # 下拉没有该项，显式回退到「圆形」显示，开灯/换形状时会写入实际值。
        lit_style_index = self._lit_style_combo.findData(self._style.lit_style)
        if lit_style_index < 0:
            lit_style_index = self._lit_style_combo.findData("circle")
        self._lit_style_combo.setCurrentIndex(max(0, lit_style_index))
        # 图片模式：图片行可用，矢量专属装饰（描边/柔化/高光/阴影）停用；
        # 填充色保留（缺图回退圆形时仍用它）。
        image_mode = self._style.lit_style == "image"
        if self._lit_image_path_edit.text() != self._style.lit_image_path:
            self._lit_image_path_edit.setText(self._style.lit_image_path)
        for control in (
            self._lit_image_path_edit,
            self._lit_image_browse_btn,
            self._lit_image_clear_btn,
        ):
            control.setEnabled(image_mode)
        # auto/role 模式下大小/颜色由主文字推导：控件停用但回显推导值，让
        # 用户看到「自动配合字体」实际产出的数字与颜色。推导基准 = 主轨
        # 信号宿主行最高频首角色方案（与渲染入口同一口径，宿主经
        # set_auto_appearance_track 推送轨道；未推送时回退全局主样式）。
        lit_auto_basis = auto_appearance_basis(self._style, self._auto_appearance_track)
        lit_display_style = resolve_lit_appearance(
            self._style, auto_basis=lit_auto_basis
        )
        lit_manual = self._style.lit_appearance_mode == "custom"
        self._lit_appearance_mode_combo.setCurrentIndex(
            max(
                0,
                self._lit_appearance_mode_combo.findData(
                    self._style.lit_appearance_mode
                ),
            )
        )
        # 「复用配色方案」档才显示来源下拉（同扫字线的模式化显隐）。
        lit_role = self._style.lit_appearance_mode == "role"
        if hasattr(self, "_lit_role_combo"):
            self._lit_role_combo.setVisible(lit_role)
            if lit_role:
                self._refresh_role_source_combo(
                    self._lit_role_combo,
                    str(self._style.lit_role_name or ""),
                )
        self._lit_auto_size_ratio_spin.setValue(
            self._style.lit_auto_size_ratio_pct
        )
        self._lit_auto_size_ratio_spin.setEnabled(not lit_manual)
        for control in (
            self._lit_stroke_btn,
            self._lit_stroke_width_spin,
            self._lit_stroke_soften_spin,
            self._lit_shadow_check,
        ):
            control.setEnabled(not image_mode and lit_manual)
        # 高光两档共用（auto 画在装饰栈之上），仅图片模式下停用。
        self._lit_edge_brightness_spin.setEnabled(not image_mode)
        self._lit_size_spin.setEnabled(lit_manual)
        self._lit_fill_btn.setEnabled(lit_manual)
        self._lit_number_spin.setValue(self._style.lit_number)
        self._lit_size_spin.setValue(lit_display_style.lit_size)
        self._lit_x_spin.setValue(self._offset_display_px(self._style.lit_offset_x))
        self._lit_y_spin.setValue(self._offset_display_px(self._style.lit_offset_y))
        self._lit_tracking_spin.setValue(self._style.lit_tracking)
        self._lit_duration_spin.setMaximum(max(60_000, self._style.signals_duration_ms))
        self._lit_duration_spin.setValue(self._style.signals_duration_ms)
        self._lit_duration_spin.setEnabled(not self._style.lit_bpm_enabled)
        self._lit_bpm_controls.sync(self._style)
        self._lit_stroke_width_spin.setValue(lit_display_style.lit_stroke_width)
        self._lit_fill_btn.set_color(lit_display_style.lit_fill_color)
        self._lit_stroke_btn.set_color(lit_display_style.lit_stroke_color)
        self._lit_stroke_soften_spin.setValue(self._style.lit_stroke_soften)
        self._lit_opacity_spin.setValue(self._style.lit_opacity_pct)
        self._lit_edge_brightness_spin.setValue(self._style.lit_edge_brightness_pct)
        self._lit_shadow_check.setChecked(self._style.lit_shadow)
        self._lit_waiting_time_spin.setValue(self._style.lit_waiting_time_ms)
        self._lit_time_offset_spin.setValue(self._style.lit_time_offset_ms)
        self._lit_transition_mode_combo.setCurrentIndex(
            max(0, self._lit_transition_mode_combo.findData(self._style.lit_transition_mode))
        )
        self._lit_transition_ratio_spin.setValue(self._style.lit_transition_ratio_pct)
        self._lit_transition_angle_spin.setValue(self._style.lit_transition_angle_deg)
        self._lit_transition_distance_spin.setValue(self._style.lit_transition_distance)
        self._volume_appearance_mode_combo.setCurrentIndex(
            max(
                0,
                self._volume_appearance_mode_combo.findData(
                    self._style.volume_appearance_mode
                ),
            )
        )
        # auto/role 模式下大小/颜色由主文字推导：控件停用但回显推导值，让
        # 用户看到「自动配合字体」实际产出的数字与颜色（基准同上：主轨
        # 信号宿主行最高频首角色方案）。
        volume_display_style = resolve_volume_appearance(
            self._style, auto_basis=lit_auto_basis
        )
        volume_manual = self._style.volume_appearance_mode == "custom"
        volume_role = self._style.volume_appearance_mode == "role"
        if hasattr(self, "_volume_role_combo"):
            self._volume_role_combo.setVisible(volume_role)
            if volume_role:
                self._refresh_role_source_combo(
                    self._volume_role_combo,
                    str(self._style.volume_role_name or ""),
                )
        self._volume_auto_size_ratio_spin.setValue(
            self._style.volume_auto_size_ratio_pct
        )
        self._volume_auto_size_ratio_spin.setEnabled(not volume_manual)
        self._volume_auto_column_ratio_spin.setValue(
            self._style.volume_auto_column_ratio_pct
        )
        self._volume_auto_column_ratio_spin.setEnabled(not volume_manual)
        self._volume_size_spin.setValue(volume_display_style.volume_size)
        self._volume_duration_spin.setValue(self._style.volume_duration_ms)
        self._volume_waiting_time_spin.setValue(self._style.volume_waiting_time_ms)
        self._volume_time_offset_spin.setValue(self._style.volume_time_offset_ms)
        self._volume_stroke_width_spin.setValue(volume_display_style.volume_stroke_width)
        self._volume_opacity_spin.setValue(self._style.volume_opacity_pct)
        self._volume_x_spin.setValue(
            self._offset_display_px(self._style.volume_offset_x)
        )
        self._volume_y_spin.setValue(
            self._offset_display_px(self._style.volume_offset_y)
        )
        self._volume_column_width_spin.setValue(volume_display_style.volume_column_width)
        self._volume_column_count_spin.setValue(self._style.volume_column_count)
        self._volume_column_spacing_spin.setValue(self._style.volume_column_spacing)
        # 浮点比例仅作整数回显（半向上取整，避免 round 的银行家舍入把
        # 2.5 显示成 2）；不改写样式值，用户编辑时才写入整数。
        self._volume_ratio_spin.setValue(int(self._style.volume_ratio + 0.5))
        self._volume_align_combo.setCurrentIndex(
            max(0, self._volume_align_combo.findData(self._style.volume_align))
        )
        self._volume_flash_times_spin.setValue(self._style.volume_flash_times)
        self._volume_flash_duration_spin.setValue(
            int(round(self._style.volume_flash_duration_ratio * 100))
        )
        self._volume_transition_ratio_spin.setValue(self._style.volume_transition_ratio_pct)
        self._volume_fill_btn.set_color(volume_display_style.volume_fill_color)
        self._volume_stroke_btn.set_color(volume_display_style.volume_stroke_color)
        self._volume_overlay_fill_btn.set_color(
            volume_display_style.volume_overlay_fill_color
        )
        self._volume_overlay_stroke_btn.set_color(
            volume_display_style.volume_overlay_stroke_color
        )
        for control in (
            self._volume_size_spin,
            self._volume_column_width_spin,
            self._volume_stroke_width_spin,
            self._volume_fill_btn,
            self._volume_stroke_btn,
            self._volume_overlay_fill_btn,
            self._volume_overlay_stroke_btn,
        ):
            control.setEnabled(volume_manual)

    @staticmethod
    def _scheme_sync_groups_for_changes(
        changes: dict[str, object],
    ) -> Optional[set[str]]:
        """按修改字段挑选要同步的方案控件组；不可判定时返回 None（全量）。

        保守规则：方案表整体变化（singer_style_overrides /
        custom_style_schemes）、排版参数（字间距/空格宽/咬字/注音间距）
        或未分类字段全量同步；字号/字体族变化连带描边组（注音描边按
        主/注音字号比例换算显示）。
        """
        hit = set(changes)
        if hit & {"singer_style_overrides", "custom_style_schemes"}:
            return None
        scheme_hit = hit & set(_SCHEME_FIELDS)
        if not scheme_hit:
            return None
        if scheme_hit & _LAYOUT_ONLY_SYNC_FIELDS:
            return None
        groups: set[str] = set()
        if scheme_hit & _FONT_SYNC_FIELDS:
            groups.update({"font", "stroke"})
        if scheme_hit & {"font_size_px", "ruby_font_size_px", "ruby_font_size_pct"}:
            # 左侧面板的注音阴影/发光在跟随时按 注音÷主字号 换算显示。
            groups.add("color")
        if scheme_hit & _STROKE_SYNC_FIELDS:
            groups.add("stroke")
        remaining = scheme_hit - _FONT_SYNC_FIELDS - _STROKE_SYNC_FIELDS
        if remaining:
            groups.add("color")
        return groups or None

    def _sync_project_ruby_controls(self) -> None:
        if "layout" in self._pending_pages or not hasattr(self, "_lower_ruby_enabled_check"):
            return
        syncing = self._syncing
        self._syncing = True
        try:
            self._include_ruby_in_line_width_check.setChecked(self._style.include_ruby_in_line_width)
            self._include_ruby_in_line_width_check.setEnabled(not self._style.vertical)
            enabled = self._style.lower_ruby_enabled and not self._style.vertical
            follows = self._style.lower_ruby_follow_upper
            self._lower_ruby_enabled_check.setChecked(enabled)
            self._lower_ruby_enabled_check.setEnabled(not self._style.vertical)
            self._lower_ruby_follow_check.setChecked(follows)
            self._lower_ruby_gap_spin.setValue(self._style.lower_ruby_gap_px)
            interval = self._style.lower_ruby_interval_px
            self._lower_ruby_interval_spin.setValue(
                int(self._current_layout_values()["ruby_interval_px"]) if interval is None else interval
            )
            self._lower_ruby_follow_check.setEnabled(enabled)
            self._lower_ruby_gap_spin.setEnabled(enabled)
            self._lower_ruby_interval_spin.setEnabled(enabled)
            self._lower_ruby_style_button.setEnabled(enabled and not follows)
        finally:
            self._syncing = syncing

    def _edit_lower_ruby_style(self) -> None:
        from krok_helper.qfluent_compat import ModelessDialog
        from krok_helper.subtitle_render.engine.ruby.lower import lower_style, lower_style_snapshot
        from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict
        from PyQt6.QtWidgets import QVBoxLayout

        generation = self._project_generation
        dialog = ModelessDialog(self)
        bind(dialog.setWindowTitle, "下层注音样式")
        dialog.resize(940, 720)
        root = QVBoxLayout(dialog)
        independent = style_from_dict({**style_to_dict(self._style),
                                       **lower_style_snapshot(lower_style(self._style))})
        editor = PropertyPanel(dialog, appearance_only=True, initial_style=replace(
            independent, lower_ruby_enabled=False, custom_style_schemes={}, singer_style_overrides={},
        ))
        section = editor._font_color_section
        section.setParent(dialog)
        editor._ruby_anchor_check.hide()
        editor._apply_font_to_roles_button.hide()
        editor._font_tab_panel.set_right("ruby")
        editor._font_tab_panel.set_left("latin")
        editor._sync_font_settings_page()
        editor._color_subject_combo.setCurrentIndex(1)
        editor._color_tab_panel.set_right("ruby")
        editor._ruby_color_actions_row.hide()
        for panel in (editor._font_tab_panel, editor._color_tab_panel):
            panel._buttons[("right", "main")].hide()
            bind(panel._buttons[("right", "ruby")].setText, "下层注音")
        root.addWidget(section, 1)
        editor.hide()

        def update_lower_style(style: Style) -> None:
            if generation == self._project_generation:
                snapshot = lower_style_snapshot(style)
                if snapshot == self._style.lower_ruby_style:
                    return
                self._update_style(_force_global=True,
                    lower_ruby_style=snapshot)

        editor.styleChanged.connect(update_lower_style)
        try:
            dialog.exec()
        finally:
            dialog.close()
            dialog.deleteLater()

    def _touches_character_layout(self, changes) -> bool:
        """改动是否影响「字符排版」组的回显；布局目录变更也算（引用换了）。"""

        changed = set(changes)
        return bool(
            changed.intersection(LYRICS_LAYOUT_CHAR_FIELDS)
            or changed.intersection({"layouts", "hidden_builtin_layout_ids"})
        )

    def _sync_effects_changes(self, changes) -> None:
        if (
            self._style.karaoke_anim == "inherit"
            and {"entry_anim", "exit_anim"}.intersection(changes)
        ):
            self._karaoke_anim_combo.setCurrentIndex(
                max(
                    0,
                    self._karaoke_anim_combo.findData(
                        effective_karaoke_animation(self._style)
                    ),
                )
            )
        if {
            "karaoke_anim",
            "reverse_karaoke_anim",
            "scanline_enabled",
            "scanline_reverse_enabled",
            "scanline_forward_enabled",
            "scanline_mode",
            "scanline_blend_mode",
            "scanline_role_name",
            "scanline_effect",
            "scanline_effect_size_pct",
            "scanline_effect_count",
            "scanline_shape",
            "scanline_image_path",
            "scanline_image_band_enabled",
            "scanline_image_offset_x_px",
            "scanline_image_offset_y_px",
            "scanline_image_color_layers",
            "scanline_image_scale_pct",
            "scanline_image_tint_strength_pct",
        }.intersection(changes):
            self._sync_scanline_controls()
        if {
            "fx_particle_color_mode",
            "fx_particle_color",
            "fx_particle_color2",
            "fx_particle_color_layers",
            "fx_particle_role_name",
            "fx_particle_size_em",
            "fx_particle_count",
            "fx_particle_speed_pct",
            "fx_particle_life_mode",
            "fx_particle_life_min_ms",
            "fx_particle_life_max_ms",
            "anim_fx_color_mode",
            "anim_fx_color",
            "anim_fx_color2",
            "anim_fx_color_layers",
            "anim_fx_role_name",
            "anim_fx_size_em",
            "anim_fx_speed_pct",
            "scanline_effect_color_mode",
            "scanline_effect_color",
            "scanline_effect_color2",
            "scanline_effect_color_layers",
            "scanline_effect_role_name",
            "scanline_effect_size_pct",
            "scanline_effect_count",
            "scanline_effect_speed_pct",
            "scanline_effect_life_mode",
            "scanline_effect_life_min_ms",
            "scanline_effect_life_max_ms",
            "fx_apply_to_entry_exit",
        }.intersection(changes):
            self._sync_fx_particle_controls()
        if {
            "post_filter_enabled",
            "post_filter_kind",
            "post_filter_starburst_mode",
            "post_filter_turbulence_preset",
            "post_filter_trigger",
            "post_filter_strength_pct",
            "post_filter_param_pct",
        }.intersection(changes):
            self._sync_post_filter_controls()
        if "stroke_flash_color" in changes:
            self._stroke_flash_color_btn.set_color(self._style.stroke_flash_color)
        if "scanline_color" in changes:
            # 扫字线颜色不在方案/指示灯的再同步集合里：选色后按钮必须
            # 立即回显新值（宿主回流 set_style 会走等值快路径跳过）。
            self._scanline_color_btn.set_color(self._style.scanline_color)

    def _update_style(self, _force_global: bool = False, **changes) -> None:
        if self._syncing:
            return
        if self._appearance_only:
            result = self._style_controller.update(self._style, changes, force_global=True)
            self._style = result.style
            self._sync_subtitle_scheme_controls(self._scheme_sync_groups_for_changes(result.changed_fields))
            if self._touches_character_layout(result.changed_fields):
                self._sync_character_layout_controls()
            self.styleChanged.emit(self._style)
            return
        if changes.get("lower_ruby_follow_upper") is False and not self._style.lower_ruby_style:
            from krok_helper.subtitle_render.engine.ruby.lower import lower_style_snapshot
            changes["lower_ruby_style"] = lower_style_snapshot(self._style)
        if self._route_timing_scope_changes(changes):
            return
        # 切到「复用配色方案」时补一个默认来源：优先第一个角色（多数项目
        # 的直觉选择），没有角色的项目落到恒在的「全局默认」；避免模式已
        # 切而名字仍悬空（渲染回退白色）。
        if (
            changes.get("scanline_mode") == "role"
            and "scanline_role_name" not in changes
            and not getattr(self._style, "scanline_role_name", None)
        ):
            role_names = [
                name
                for name in self._role_controller.names
                if name not in {TITLE_SCHEME_NAME, SCANLINE_GLOBAL_ROLE_KEY}
            ]
            changes["scanline_role_name"] = (
                role_names[0] if role_names else SCANLINE_GLOBAL_ROLE_KEY
            )
        # 三类粒子颜色「复用配色方案」同理补默认来源（悬空时渲染端回退
        # 备用颜色，但 UI 不留空选择）。
        role_names = [
            name
            for name in self._role_controller.names
            if name not in {TITLE_SCHEME_NAME, SCANLINE_GLOBAL_ROLE_KEY}
        ]
        for target_fields in PARTICLE_TARGET_FIELDS.values():
            mode_field = target_fields.get("mode")
            name_field = target_fields.get("role")
            if not mode_field or not name_field:
                continue
            if (
                changes.get(mode_field) == "role"
                and name_field not in changes
                and not getattr(self._style, name_field, None)
            ):
                changes[name_field] = (
                    role_names[0] if role_names else SCANLINE_GLOBAL_ROLE_KEY
                )
        # 指示灯/音量柱切到「复用配色方案」同理补默认来源（悬空时渲染端
        # 回退 auto 口径，但 UI 不留空选择更直观）。
        for mode_field, name_field in (
            ("lit_appearance_mode", "lit_role_name"),
            ("volume_appearance_mode", "volume_role_name"),
        ):
            if (
                changes.get(mode_field) == "role"
                and name_field not in changes
                and not getattr(self._style, name_field, None)
            ):
                role_names = [
                    name
                    for name in self._role_controller.names
                    if name not in {TITLE_SCHEME_NAME, SCANLINE_GLOBAL_ROLE_KEY}
                ]
                changes[name_field] = (
                    role_names[0] if role_names else SCANLINE_GLOBAL_ROLE_KEY
                )
        # 常规样式编辑不清 scope（与 set_style 同理：防抖窗口内与先前编辑
        # 的 scope 并集合并，取走时多 scope 并存回落全量）。
        previous_scheme_names = set(self._style.custom_style_schemes)
        result = self._style_controller.update(
            self._style,
            changes,
            role_name=self._current_custom_scheme_name(),
            force_global=_force_global,
            scheme_factory=self._current_scheme_snapshot,
        )
        self._style = result.style
        changes = result.changed_fields
        if "vertical" in changes and "effects" not in self._pending_pages:
            # “沿书写方向”的入退场样片需要随横竖排即时切换。
            self._sync_animation_directions()
        if {"vertical", "include_ruby_in_line_width"} & changes or any(
            field.startswith("lower_ruby_") for field in changes
        ):
            self._sync_project_ruby_controls()
        scheme_names_changed = previous_scheme_names != set(
            self._style.custom_style_schemes
        )
        self._syncing = True
        try:
            if "effects" not in self._pending_pages:
                self._sync_effects_changes(changes)
            if set(changes).intersection(
                _SCHEME_FIELDS | {"singer_style_overrides", "custom_style_schemes"}
            ):
                self._sync_subtitle_scheme_controls(
                    self._scheme_sync_groups_for_changes(changes)
                )
            if "custom_style_schemes" in changes and scheme_names_changed:
                # 角色方案表换了键（新建 / 改名 / 删除）：标题卡片的「基础
                # 配色方案」下拉也要跟着重建，否则被删角色会一直留在列表里。
                self._sync_title_controls()
            if set(changes).intersection(
                {"ruby_colors_follow_main", "ruby_karaoke_colors"}
                | set(_RUBY_DECORATION_SLOTS.values())
            ):
                # 跟随开关可能在编辑中被翻转（注音装饰/填充编辑自动退出跟随、
                # 应用主文字配色），勾选框要立即跟上；宿主回流 set_style 走
                # 等值快路径不会补这次同步。
                self._sync_ruby_color_follow_controls()
            if set(changes).intersection(_LIT_FIELDS):
                self._sync_lit_controls()
            if set(changes).intersection(_LINE_BAND_FIELDS):
                self._sync_line_band_controls()
            if self._touches_character_layout(changes):
                # 字符排版回显以布局为源：布局目录/全局字符字段被外部改动
                # （预设应用、撤销重做、换布局）时控件必须同一次跟上，不能
                # 只等宿主 set_style 回流（等值快路径会跳过）。
                self._sync_character_layout_controls()
        finally:
            self._syncing = False
        # 布局示意图跟随所有影响排版的修改（set_state 内部有变更判重）
        self._refresh_layout_schematic()
        self._sync_font_preview()
        self.styleChanged.emit(self._style)


def _scaled_panel_px(value: int, scale: float) -> int:
    if value <= 0:
        return 0
    return max(1, int(round(value * scale)))


def _scaled_panel_signed_px(value: int, scale: float) -> int:
    if value == 0:
        return 0
    sign = 1 if value > 0 else -1
    return sign * max(1, int(round(abs(value) * scale)))


def _fill_stack_index(mode: str) -> int:
    if mode in {"gradient_horizontal", "gradient_vertical", "gradient_radial"}:
        return 1
    if mode == "split_vertical":
        return 2
    if mode == "image":
        return 3
    if mode == "material":
        return 4
    return 0


def _replace_fill(fill: PaintFill, **changes) -> PaintFill:
    if set(changes).intersection({"gradient_stops", "start_color", "end_color"}):
        # Manual gradient edits leave the baked result authoritative, never a stale route.
        changes.setdefault("gradient_path", None)
    if "start_color" in changes or "end_color" in changes:
        stops = _gradient_stops(fill)
        if "start_color" in changes:
            stops = [(0, changes["start_color"])] + [(p, c) for p, c in stops if p != 0]
        if "end_color" in changes:
            stops = [(p, c) for p, c in stops if p != 100] + [(100, changes["end_color"])]
        changes.setdefault("gradient_stops", _normalize_gradient_stops(stops))
    if "gradient_stops" in changes:
        stops = _normalize_gradient_stops(changes["gradient_stops"])
        changes["gradient_stops"] = stops
        changes.setdefault("start_color", stops[0][1])
        changes.setdefault("end_color", stops[-1][1])
    if "split_stops" in changes:
        stops = _normalize_gradient_stops(changes["split_stops"])
        changes["split_stops"] = stops
        changes.setdefault("split_top_color", stops[0][1])
        changes.setdefault(
            "split_bottom_color", stops[-2][1] if len(stops) > 1 else stops[-1][1]
        )
        interior = [position for position, _color in stops if position not in {0, 100}]
        changes.setdefault("split_position_pct", interior[0] if interior else 50)
    return replace(fill, **changes)


def _apply_legacy_color_to_matrix(
    colors: KaraokeColors, field_name: str, color: str
) -> Optional[KaraokeColors]:
    colors = deepcopy(colors)
    if field_name == "base_color":
        colors.before.text = _solid_fill(color)
        return colors
    if field_name == "fill_color":
        colors.after.text = _replace_fill(colors.after.text, color=color)
        return colors
    if field_name == "fill_gradient_start_color":
        colors.after.text = _replace_fill(
            colors.after.text,
            start_color=color,
            split_top_color=color,
        )
        return colors
    if field_name == "fill_gradient_end_color":
        colors.after.text = _replace_fill(
            colors.after.text,
            end_color=color,
            split_bottom_color=color,
        )
        return colors
    if field_name == "stroke_color":
        colors.before.stroke = _solid_fill(color)
        colors.after.stroke = _solid_fill(color)
        return colors
    if field_name == "shadow_color":
        colors.before.shadow = _solid_fill(color)
        colors.after.shadow = _solid_fill(color)
        return colors
    return None


def _solid_fill(color: str) -> PaintFill:
    return PaintFill(
        mode="solid",
        color=color,
        start_color=color,
        end_color=color,
        gradient_stops=[(0, color), (100, color)],
        split_top_color=color,
        split_bottom_color=color,
    )


def _auto_role_scheme(base: SubtitleStyleScheme, index: int) -> SubtitleStyleScheme:
    color = _AUTO_ROLE_COLORS[index % len(_AUTO_ROLE_COLORS)]
    colors = deepcopy(base.karaoke_colors) if base.karaoke_colors is not None else KaraokeColors()
    colors = _apply_legacy_color_to_matrix(colors, "fill_color", color) or colors
    ruby_updates: dict[str, object] = {}
    if base.ruby_colors_follow_main is not False:
        # 跟随模式下新建角色不能残留基底的 ruby_karaoke_colors / 装饰覆盖，
        # 否则新角色的注音会停留在基底（全局默认）的配色上。
        ruby_updates["ruby_color"] = color
        ruby_updates["ruby_karaoke_colors"] = None
        for field_name in RUBY_DECORATION_OVERRIDE_FIELDS:
            ruby_updates[field_name] = None
    return replace(
        deepcopy(base),
        fill_color=color,
        fill_gradient_enabled=False,
        fill_gradient_start_color=color,
        fill_gradient_end_color=color,
        karaoke_colors=colors,
        **ruby_updates,
    )


def _spin(
    minimum: int,
    maximum: int,
    *,
    suffix: str = "",
    cls: type[_WheelFocusedSpinBox] = _WheelFocusedSpinBox,
) -> Any:
    spin = cls()
    spin.setRange(minimum, maximum)
    spin.setSuffix(suffix)
    spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    _compact_control(spin)
    spin._sync_text_minimum()
    return spin


def _double_spin(
    minimum: float,
    maximum: float,
    *,
    decimals: int = 2,
    suffix: str = "",
) -> _WheelFocusedDoubleSpinBox:
    spin = _WheelFocusedDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setDecimals(decimals)
    spin.setSingleStep(0.1)
    spin.setSuffix(suffix)
    spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    _compact_control(spin)
    spin._sync_text_minimum()
    return spin


def _scroll_page(parent=None) -> tuple[FluentScrollArea, QVBoxLayout]:
    scroll = FluentScrollArea(parent)
    scroll.setObjectName("SubtitlePropertyScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(FluentScrollArea.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    page = QWidget(scroll.viewport())
    page.setObjectName("SubtitlePropertyPage")
    page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
    themed(page, lambda: "#SubtitlePropertyPage { background: transparent; }")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(10, 10, 10, 12)
    layout.setSpacing(10)
    scroll.setWidget(page)
    return scroll, layout


def _grid_adder(grid: QGridLayout):
    """Return an ``add(label, control)`` that fills a 2-column grid left→right."""
    pos = [0, 0]

    def add(label: Optional[str], control: QWidget) -> None:
        widget = _field(label, control) if label is not None else control
        grid.addWidget(widget, pos[0], pos[1])
        pos[1] += 1
        if pos[1] >= 2:
            pos[0] += 1
            pos[1] = 0

    return add


def _solid_paint_fill(color: str) -> PaintFill:
    normalized = _normalize_hex(color)
    return PaintFill(
        mode="solid",
        color=normalized,
        start_color=normalized,
        end_color=normalized,
        gradient_stops=[(0, normalized), (100, normalized)],
        split_top_color=normalized,
        split_bottom_color=normalized,
    )
