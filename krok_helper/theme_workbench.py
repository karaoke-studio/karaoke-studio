"""工作台主题 adapter —— SUG ``theme`` 单例的工作台门面。

本模块是 *仅工作台* 的 helper，负责：

* 把 SUG 的 ``theme`` 单例 + ``ThemeMode`` re-export 给工作台代码（统一从这里
  import，省去深路径，也便于将来若 SUG 迁仓库时只改这一处）。
* 在 SUG ``ThemeColors`` 之上扩展 *工作台专属* 语义化 color tokens
  （``shell_bg`` / ``card_bg`` / ``accent_*`` / …）—— 故意不放进 SUG 源码，
  避免污染 SUG 文件、破坏 SUG 独立分发契约（见
  ``lyrics_timing/docs/EMBEDDING.md``）。
* 提供 :func:`build_app_qss` 生成原 ``gui_qt.KrokHelperQtApp._apply_styles``
  那一大块的 QSS（light/dark 双版本，由 ``theme.is_dark`` 决定）。
* 提供 :func:`drop_card_palette` 解决 ``AlignmentDropCard`` 的功能配色
  (blue/red) × 主题 (light/dark) 二维表展开。
* 提供 :func:`apply_settings_theme` 启动期一次性推送主题（在
  ``MainWindow`` 构造之前调，避免浅色闪烁）。

**重要时序约束**：本模块必须在 ``QApplication`` 创建之后才能被 import ——
SUG ``theme.Theme.__init__`` 在 module-import 期就实例化单例，构造里会调
``QApplication.instance()`` 装平台监听器。host ``cli.run_gui`` 已按
"QApplication() → import theme_workbench → apply_settings_theme()"顺序排好。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import cached_property, lru_cache
from typing import Callable

from PyQt6.QtCore import QEvent, QObject, QTimer, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QPalette
from PyQt6.QtWidgets import QWidget

from krok_helper import ensure_sug_src_path

# SUG src 路径需先挂上 sys.path 才能 import ``strange_uta_game``。
ensure_sug_src_path()

# SUG 的 theme 单例 + ThemeMode 透传给宿主代码。
# 不抽到 shared 位置：那样会破坏 SUG ``EMBEDDING.md`` 里的"独立分发"红线。
from strange_uta_game.frontend.theme import (  # noqa: F401  (re-export)
    Theme as _SugTheme,
    ThemeMode,
    theme,
)

from krok_helper.settings import (
    AppSettings,
    DEFAULT_UI_ACCENT,
    normalize_ui_accent,
    UI_THEME_AUTO,
    UI_THEME_DARK,
    UI_THEME_LIGHT,
)
from krok_helper.ui_kit import apply_workbench_ui_font_hinting

# Installing the first global style sheet resets Qt's per-class font table.
# SUG installs it once when first imported.
apply_workbench_ui_font_hinting()

__all__ = [
    "ThemeMode",
    "theme",
    "apply_settings_theme",
    "apply_appearance",
    "scheme_for_accent",
    "build_app_qss",
    "build_shell_qss",
    "install_shell_palette",
    "sync_shell_titlebar",
    "style_lyrics_page",
    "style_inset_edit",
    "style_primary_button",
    "style_settings_button",
    "detach_fluent_qss",
    "drop_card_palette",
    "DropCardPalette",
    "WorkbenchPalette",
    "AccentColors",
    "ColorScheme",
    "DEFAULT_SCHEME",
    "set_color_scheme",
    "color_scheme",
    "palette",
    "schedule_theme_refresh",
    "refresh_page_when_visible",
    "themed",
    "themed_container",
]


# Allow the combo popup to close before changing styles. There is no second
# global polish pass to wait for.
THEME_REFRESH_DELAY_MS = 32


# ════════════════════════════════════════════════════════════════════════
# 启动期推送
# ════════════════════════════════════════════════════════════════════════

_UI_THEME_TO_MODE = {
    UI_THEME_AUTO: ThemeMode.AUTO,
    UI_THEME_LIGHT: ThemeMode.LIGHT,
    UI_THEME_DARK: ThemeMode.DARK,
}


def _sync_fluent_theme(is_dark: bool) -> None:
    """把解析后的明暗状态无条件推送给 qfluentwidgets。"""
    from qfluentwidgets import Theme as QFluentTheme, setTheme

    setTheme(
        QFluentTheme.DARK if is_dark else QFluentTheme.LIGHT,
        lazy=True,
    )


def apply_settings_theme(settings: AppSettings) -> None:
    """根据 ``settings.ui_theme`` 推送主题。

    在 ``MainWindow`` 构造之前调，让 SUG ``theme`` 单例先把 QApplication
    palette / qfluentwidgets Theme 全部 settle 到目标模式 —— 这样窗口
    首次绘制就是正确颜色，避免"浅色闪一帧"。

    ``Theme.mode`` 对相同值赋值时会直接返回。特别是工作台与 SUG 都使用
    ``auto``、而系统当前为深色时，仅写 ``theme.mode = AUTO`` 不会触发
    qfluentwidgets 的首次同步，最终会形成"SUG 自绘控件为深色、Fluent
    控件仍为浅色"的半亮半暗界面。因此这里始终根据 ``theme.is_dark``
    显式推送一次 Fluent Theme。
    """
    apply_appearance(settings)
    _sync_fluent_theme(theme.is_dark)


# ════════════════════════════════════════════════════════════════════════
# 工作台专属 color tokens
# ════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class AccentColors:
    """界面强调色。工程、轨道和警告色不随配色方案变化。"""

    primary: str
    search: str
    hover: str
    pressed: str
    disabled_bg: str
    focus: str
    selection_bg: str
    subtle_bg: str
    step_bg: str
    step_title: str
    step_desc: str
    hover_border: str
    result_text: str
    badge_text: str
    on_accent: str = "#FFFFFF"


@dataclass(frozen=True)
class ColorScheme:
    """A pair of accents independent of the user's auto/light/dark preference."""

    light: AccentColors
    dark: AccentColors

    @cached_property
    def light_palette(self) -> WorkbenchPalette:
        return WorkbenchPalette(False, self.light)

    @cached_property
    def dark_palette(self) -> WorkbenchPalette:
        return WorkbenchPalette(True, self.dark)


DEFAULT_SCHEME = ColorScheme(
    light=AccentColors(
        primary="#CF3357", search="#CF3357", hover="#C32C4F", pressed="#A92344",
        disabled_bg="#E8B5BD", focus="#D87886", selection_bg="#FAD7DE", subtle_bg="#FFF1F2",
        step_bg="#FCE8ED", step_title="#AB2547", step_desc="#885062", hover_border="#EDB5C2",
        result_text="#B52F50", badge_text="#C52F51",
    ),
    dark=AccentColors(
        primary="#FF8296", search="#FF8296", hover="#FF95A6", pressed="#EC6984",
        disabled_bg="#563944", focus="#FF8FA0", selection_bg="#603647", subtle_bg="#392831",
        step_bg="#402A36", step_title="#FFB3C1", step_desc="#D8A0AC", hover_border="#995368",
        result_text="#FF9AAA", badge_text="#FF8A9A", on_accent="#21151C",
    ),
)
_scheme = DEFAULT_SCHEME

# Base hues. The default red is tuned separately in both modes.
_ACCENT_SEEDS = {"blue": "#2463D4", "violet": "#834AD6", "mint": "#008462", "amber": "#B96008"}


def _derive_accent(seed: QColor, dark: bool) -> AccentColors:
    """Keep the chosen hue and limit brightness so buttons remain legible."""
    hue, saturation, lightness, _ = seed.getHslF()
    saturation = min(0.90, saturation)

    def shade(level: float, strength: float = 1.0) -> str:
        return QColor.fromHslF(hue, saturation * strength, level).name()

    # Bound even saturated yellows and blues against the actual button text.
    # Do this once per cached scheme, never while painting.
    def linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    low, high = 0.0, 1.0
    for _ in range(10):
        level = (low + high) / 2
        r, g, b, _ = QColor(shade(level)).getRgbF()
        brightness = 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)
        if brightness < (0.23 if dark else 0.18):
            low = level
        else:
            high = level
    if dark:
        level = max(high + 0.08, min(0.78, max(0.70, lightness)))
        primary = shade(level)
        return AccentColors(
            primary=primary, search=primary, hover=shade(level - 0.04), pressed=shade(level - 0.08),
            disabled_bg=shade(0.27, 0.45), focus=shade(0.77), selection_bg=shade(0.28, 0.60),
            subtle_bg=shade(0.20, 0.40), step_bg=shade(0.20, 0.40), step_title=shade(0.85),
            step_desc=shade(0.73, 0.60), hover_border=primary, result_text=shade(0.81),
            badge_text=shade(0.80), on_accent="#111827",
        )
    level = max(low - 0.06, min(low, lightness))
    primary = shade(level)
    return AccentColors(
        primary=primary, search=primary, hover=shade(level * 0.88), pressed=shade(level * 0.76),
        disabled_bg=shade(0.84, 0.55), focus=shade(0.61), selection_bg=shade(0.91),
        subtle_bg=shade(0.96), step_bg=shade(0.97), step_title=shade(level * 0.84),
        step_desc=shade(level * 0.91, 0.56), hover_border=shade(0.77), result_text=shade(level * 0.82),
        badge_text=primary,
    )


@lru_cache(maxsize=16)
def scheme_for_accent(key: str) -> ColorScheme:
    key = normalize_ui_accent(key)
    if key == DEFAULT_UI_ACCENT:
        return DEFAULT_SCHEME
    seed = QColor(_ACCENT_SEEDS.get(key, key))
    return ColorScheme(_derive_accent(seed, False), _derive_accent(seed, True))


def apply_appearance(settings: AppSettings) -> None:
    """Coalesce a mode and accent change into a single visual update."""
    set_color_scheme(
        scheme_for_accent(settings.ui_accent),
        mode=_UI_THEME_TO_MODE.get(settings.ui_theme, ThemeMode.AUTO),
    )


class WorkbenchPalette:
    """工作台专属语义化色板（light/dark 二选一）。

    明暗各一份；每次绘制按主题实时选择，不在控件上缓存上一次的颜色。

    与 SUG ``ThemeColors`` 关系：SUG 那套覆盖卡拉 OK 预览 / 波形 / 编辑器
    专属色；这里只覆盖 *工作台外壳层* 的 token（卡片、面板、按钮、表格、
    滚动条、输入框、日志框、品牌色）。两个 palette 共享同一份
    ``theme.is_dark``。
    """

    __slots__ = ("_d", "_accent")

    def __init__(self, is_dark: bool, accent: AccentColors | None = None):
        self._d = is_dark
        self._accent = accent or (_scheme.dark if is_dark else _scheme.light)

    @property
    def on_accent(self) -> str:
        return self._accent.on_accent

    @property
    def accent_subtle_bg(self) -> str:
        return self._accent.subtle_bg

    @property
    def result_accent_text(self) -> str:
        return self._accent.result_text

    @property
    def accent_badge_text(self) -> str:
        return self._accent.badge_text

    @property
    def is_dark(self) -> bool:
        return self._d

    # ── 外壳层 ──
    @property
    def shell_bg(self) -> str:
        return "#131418" if self._d else "#EEF0F4"

    @property
    def text_primary(self) -> str:
        return "#EAEBF0" if self._d else "#21242C"

    @property
    def text_secondary(self) -> str:
        return "#B0B3BE" if self._d else "#5D6473"

    @property
    def text_hint(self) -> str:
        return "#969BA9" if self._d else "#676E7D"

    @property
    def text_disabled(self) -> str:
        return "#747985" if self._d else "#9197A3"

    # ── 卡片 / 面板 ──
    @property
    def card_bg(self) -> str:
        return "#1E2025" if self._d else "#FCFDFE"

    @property
    def card_border(self) -> str:
        return "#33363D" if self._d else "#DFE3EA"

    @property
    def raised_edge_qss(self) -> str:
        """上下沿模拟受光和接触阴影，保留面板的纯色填充和 1px 边宽。"""
        top = "#41444E" if self._d else "#FFFFFF"
        bottom = "#292B33" if self._d else "#CDD2DD"
        return f"border-top-color: {top}; border-bottom-color: {bottom};"

    @property
    def workflow_bar_brush(self) -> str:
        top = "#2B2D35" if self._d else "#FFFFFF"
        return f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {top}, stop:1 {self.workflow_bar_bg})"

    @property
    def workflow_bar_bg(self) -> str:
        return "#22242B" if self._d else "#F7F8FB"

    @property
    def workflow_bar_border(self) -> str:
        return self.card_border

    @property
    def panel_bg(self) -> str:
        return self.card_bg

    @property
    def panel_border(self) -> str:
        return self.card_border

    @property
    def structural_panel_bg(self) -> str:
        """Low-emphasis surfaces that group controls without floating above the canvas."""
        return "#1B1D22" if self._d else "#F5F6F9"

    @property
    def structural_panel_border(self) -> str:
        return "#2F323A" if self._d else "#E0E4EA"

    @property
    def structural_edge_qss(self) -> str:
        top = "#383B44" if self._d else "#FFFFFF"
        bottom = "#26282F" if self._d else "#D7DCE4"
        return f"border-top-color: {top}; border-bottom-color: {bottom};"

    @property
    def work_panel_edge_qss(self) -> str:
        """A quieter light model for raised work surfaces and the workflow bar."""
        top = "#3B3E47" if self._d else "#FFFFFF"
        bottom = "#292B32" if self._d else "#D5DAE3"
        return f"border-top-color: {top}; border-bottom-color: {bottom};"

    @property
    def step_active_bg(self) -> str:
        return self._accent.step_bg

    @property
    def step_active_title(self) -> str:
        return self._accent.step_title

    @property
    def step_active_desc(self) -> str:
        return self._accent.step_desc

    @property
    def step_hover_bg(self) -> str:
        return "#30333B" if self._d else "#ECEFF5"

    @property
    def step_number_border(self) -> str:
        return "#434750" if self._d else "#D2D7E0"

    @property
    def step_number_text(self) -> str:
        return self.text_secondary if self._d else self.text_hint

    # ── 输入框 ──
    @property
    def input_bg(self) -> str:
        return "#17181D" if self._d else "#F2F4F7"

    @property
    def input_border(self) -> str:
        return "#383B45" if self._d else "#D8DCE4"

    @property
    def inset_edge_qss(self) -> str:
        top = "#101116" if self._d else "#C9CFDA"
        bottom = "#40434D" if self._d else "#E5E8EF"
        return f"border-top-color: {top}; border-bottom-color: {bottom};"

    @property
    def input_border_hover(self) -> str:
        return "#575D6A" if self._d else "#ADB5C4"

    @property
    def input_border_focus(self) -> str:
        return self._accent.focus

    @property
    def input_hover_bg(self) -> str:
        return "#1A1C22" if self._d else "#F7F8FA"

    # ── 品牌主色 ──
    @property
    def accent_primary(self) -> str:
        return self._accent.primary

    @property
    def accent_search(self) -> str:
        return self._accent.search

    @property
    def accent_hover(self) -> str:
        return self._accent.hover

    @property
    def accent_pressed(self) -> str:
        return self._accent.pressed

    @property
    def accent_disabled_bg(self) -> str:
        return self._accent.disabled_bg

    @property
    def accent_disabled_text(self) -> str:
        return "#999999" if self._d else "#FFFFFF"

    # ── 副按钮（CopyButton / GlobalSettingsButton） ──
    @property
    def secondary_button_bg(self) -> str:
        return "#2B2E36" if self._d else "#FFFFFF"

    @property
    def secondary_button_border(self) -> str:
        return "#40444E" if self._d else "#D8DCE5"

    @property
    def secondary_button_text(self) -> str:
        return self.text_primary

    @property
    def secondary_button_hover_bg(self) -> str:
        return "#353842" if self._d else "#F4F6FA"

    @property
    def secondary_button_hover_border(self) -> str:
        return "#535865" if self._d else "#C3C9D6"

    @property
    def secondary_button_pressed_bg(self) -> str:
        return "#202229" if self._d else "#E7EAF0"

    # ── GlobalSettingsButton hover ──
    @property
    def global_settings_hover_bg(self) -> str:
        return self._accent.step_bg

    @property
    def global_settings_hover_border(self) -> str:
        return self._accent.hover_border

    # ── 标题文字（与 text_primary 区分用） ──
    @property
    def title_text(self) -> str:
        return "#F4F5F8" if self._d else "#181C25"

    @property
    def subtitle_text(self) -> str:
        return self.text_secondary

    @property
    def panel_title(self) -> str:
        return self.title_text

    @property
    def description_text(self) -> str:
        return self.text_secondary

    # ── 表格（LyricsResultsTable） ──
    @property
    def table_bg(self) -> str:
        return self.panel_bg

    @property
    def table_border(self) -> str:
        return self.card_border

    @property
    def table_row_border(self) -> str:
        return "rgba(255, 255, 255, 0.08)" if self._d else "rgba(226, 232, 240, 0.9)"

    @property
    def table_header_bg(self) -> str:
        return "#25272E" if self._d else "#F5F6FA"

    @property
    def table_header_text(self) -> str:
        return "#C8CBD4" if self._d else "#5D6473"

    @property
    def table_row_hover(self) -> str:
        return "#2B2E36" if self._d else "#EFF2F7"

    # ── 通用 QHeaderView ──
    @property
    def header_bg(self) -> str:
        return self.table_header_bg

    @property
    def header_text(self) -> str:
        return self.text_primary

    @property
    def header_separator(self) -> str:
        return self.card_border

    # ── LyricsPreviewText ──
    @property
    def preview_bg(self) -> str:
        return self.input_bg

    @property
    def preview_border(self) -> str:
        return self.input_border

    @property
    def preview_focus_bg(self) -> str:
        return "#1B1D23" if self._d else "#FFFFFF"

    @property
    def preview_text(self) -> str:
        return self.text_primary

    @property
    def preview_selection_bg(self) -> str:
        return self._accent.selection_bg

    @property
    def preview_selection_text(self) -> str:
        return "#FFFFFF" if self._d else "#111827"

    @property
    def preview_title(self) -> str:
        return self.title_text

    @property
    def preview_meta(self) -> str:
        return self.text_secondary

    # ── 关键字输入（LyricsKeywordEdit / LyricsSourceCombo） ──
    @property
    def lyrics_keyword_bg(self) -> str:
        return self.input_bg

    @property
    def lyrics_keyword_border(self) -> str:
        return self.input_border

    @property
    def lyrics_keyword_hover_border(self) -> str:
        return self.input_border_hover

    @property
    def lyrics_keyword_hover_bg(self) -> str:
        return self.input_hover_bg

    @property
    def lyrics_keyword_text(self) -> str:
        return self.text_primary

    # ── 日志框 ──
    @property
    def log_bg(self) -> str:
        return self.input_bg

    @property
    def log_text(self) -> str:
        return self.text_primary

    # ── 任务状态（独立于用户选取的强调色）──
    @property
    def processing_text(self) -> str:
        return "#A6C8FF" if self._d else "#2154A5"

    @property
    def processing_bg(self) -> str:
        return "#23354F" if self._d else "#E6F0FF"

    @property
    def success_text(self) -> str:
        return "#78DDB1" if self._d else "#146B49"

    @property
    def success_bg(self) -> str:
        return "#203830" if self._d else "#E3F5EB"

    @property
    def warning_text(self) -> str:
        return "#FFD18D" if self._d else "#83500A"

    @property
    def warning_bg(self) -> str:
        return "#413324" if self._d else "#FFF1D8"

    @property
    def error_text(self) -> str:
        return "#FFA0A4" if self._d else "#B32637"

    @property
    def error_bg(self) -> str:
        return "#42272F" if self._d else "#FDEBEE"

    # ── 进度条 ──
    @property
    def progress_bg(self) -> str:
        return "#31343E" if self._d else "#E5E8EE"

    @property
    def progress_chunk(self) -> str:
        return self.accent_primary

    # ── 滚动条 ──
    @property
    def scrollbar_handle(self) -> str:
        return "#484C58" if self._d else "#C1C7D2"

    @property
    def scrollbar_handle_hover(self) -> str:
        return "#606574" if self._d else "#A4ABBA"

    # ── LyricsStripIntroCheck ──
    @property
    def check_label(self) -> str:
        return "#CCCCCC" if self._d else "#475569"


def color_scheme() -> ColorScheme:
    return _scheme


def set_color_scheme(scheme: ColorScheme, *, mode: ThemeMode | None = None) -> None:
    """Apply both preferences together. A mode switch already refreshes the accent."""
    global _scheme
    if scheme == _scheme:
        if mode is not None:
            theme.mode = mode
        return
    was_dark = theme.is_dark
    _scheme = scheme
    install_shell_palette()
    if mode is not None:
        theme.mode = mode
    if theme.is_dark == was_dark:
        theme.refresh_accent()


def palette() -> WorkbenchPalette:
    return _scheme.dark_palette if theme.is_dark else _scheme.light_palette


def _set_shell_roles(qt: QPalette, dark: bool) -> None:
    from qfluentwidgets import qconfig

    p = _scheme.dark_palette if dark else _scheme.light_palette
    # SUG and the workbench share Fluent's UI accent. Timeline and warning
    # colors still belong to SUG's editor and are intentionally independent.
    qconfig.set(qconfig.themeColor, QColor(p.accent_primary), save=False)
    role = QPalette.ColorRole
    qt.setColor(role.Window, QColor(p.shell_bg))
    qt.setColor(role.WindowText, QColor(p.text_primary))
    qt.setColor(role.Base, QColor(p.input_bg))
    qt.setColor(role.Text, QColor(p.text_primary))
    qt.setColor(role.Accent, QColor(p.accent_primary))
    for disabled in (role.WindowText, role.Text, role.ButtonText):
        qt.setColor(QPalette.ColorGroup.Disabled, disabled, QColor(p.text_disabled))


def install_shell_palette() -> None:
    theme.set_palette_customizer(_set_shell_roles)


def sync_shell_titlebar(window: QWidget) -> None:
    """用工作台底色衔接 Windows 原生标题栏，保留系统窗口按钮与拖拽区域。"""
    if QGuiApplication.platformName() != "windows" or not window.isWindow():
        return
    # 主题可能在首次 show 之前切换，不能为配色提前创建原生窗口。
    handle = window.windowHandle()
    if handle is None:
        return

    import ctypes

    p = palette()
    contrast = QGuiApplication.styleHints().accessibility().contrastPreference()
    high_contrast = contrast == Qt.ContrastPreference.HighContrast

    def colorref(value: str) -> int:
        if high_contrast:
            return 0xFFFFFFFF  # DWMWA_COLOR_DEFAULT，交还系统高对比度配色
        color = QColor(value)
        return color.red() | (color.green() << 8) | (color.blue() << 16)

    try:
        hwnd = ctypes.c_void_p(int(handle.winId()))
        set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute

        def apply(attribute: int, value: int) -> int:
            data = ctypes.c_uint32(value)
            return set_attribute(hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data))

        # Win10 只支持明暗模式，旧版本的属性编号为 19。Win11 还能精确指定颜色。
        dark = int(p.is_dark and not high_contrast)
        if apply(20, dark) != 0:  # DWMWA_USE_IMMERSIVE_DARK_MODE
            apply(19, dark)
        apply(35, colorref(p.shell_bg))  # DWMWA_CAPTION_COLOR
        apply(36, colorref(p.text_primary))  # DWMWA_TEXT_COLOR
    except (AttributeError, OSError):
        logging.getLogger(__name__).debug("无法设置系统标题栏颜色", exc_info=True)


# ════════════════════════════════════════════════════════════════════════
# themed(widget, factory)：把内联 setStyleSheet 转成主题感知版本
# ════════════════════════════════════════════════════════════════════════


class _ThemeRefresh(QTimer):
    """合并连续请求。隐藏控件只等一次 Show，非控件接收者照常运行。"""

    def __init__(self, receiver: QObject, delay: int):
        super().__init__(receiver)
        self._pending_show = False
        self._running = False
        self._pending = False
        self.setSingleShot(True)
        self.setInterval(delay)
        self.timeout.connect(self._refresh)

    def schedule(self, callback: Callable[[], None]) -> None:
        self._callback = callback
        if self._running:
            self._pending = True
        elif not self._wait_for_show():
            self.start()

    def _wait_for_show(self) -> bool:
        widget = self.parent()
        if not isinstance(widget, QWidget) or widget.isVisible():
            return False
        if not self._pending_show:
            self._pending_show = True
            widget.installEventFilter(self)
        self.stop()
        return True

    def eventFilter(self, widget, event) -> bool:
        if event.type() == QEvent.Type.Show:
            widget.removeEventFilter(self)
            self._pending_show = False
            self._run()
        return False

    def _refresh(self) -> None:
        if not self._wait_for_show():
            self._run()

    def _run(self) -> None:
        self._running = True
        try:
            self._callback()
        finally:
            self._running = False
        if self._pending:
            self._pending = False
            self.schedule(self._callback)


class _ContainerTheme(_ThemeRefresh):
    """Only keep the current scheme's two modes. Hidden containers wait for Show."""

    def __init__(self, widget: QWidget, rules: Callable[[str, WorkbenchPalette], str]):
        super().__init__(widget, 0)
        self._rules = rules
        self._scheme = None
        self.parent().setProperty("containerDark", theme.is_dark)
        self._install()
        theme.changing.connect(self.sync)

    def _install(self) -> None:
        if self._scheme is _scheme:
            return
        self._scheme = _scheme
        qss = self._rules("", _scheme.light_palette) + self._rules(
            '[containerDark="true"]', _scheme.dark_palette
        )
        if self.parent().styleSheet() != qss:
            self.parent().setStyleSheet(qss)

    def sync(self) -> None:
        self.parent().setProperty("containerDark", theme.is_dark)
        if self._scheme is not _scheme:
            self._callback = self._install
            self._refresh()


def themed_container(widget, rules: Callable[[str, WorkbenchPalette], str]) -> None:
    _ContainerTheme(widget, rules)


class _SettingsButtonTheme(QObject):
    def __init__(self, button):
        super().__init__(button)
        self._scheme = None
        self.sync()
        theme.changing.connect(self.sync)

    def sync(self) -> None:
        if self._scheme is _scheme:
            return
        from qfluentwidgets import setCustomStyleSheet

        def hover(p: WorkbenchPalette) -> str:
            return (f"ToolButton#GlobalSettingsButton:hover {{ background: {p.global_settings_hover_bg}; "
                    f"border-color: {p.global_settings_hover_border}; }}")

        self._scheme = _scheme
        setCustomStyleSheet(self.parent(), hover(_scheme.light_palette), hover(_scheme.dark_palette))


def style_settings_button(button) -> None:
    _SettingsButtonTheme(button)


def style_workbench_tooltip(tip) -> None:
    """Use the same surface and text for single-line and multiline hints."""
    from qfluentwidgets import setCustomStyleSheet

    def rules(p: WorkbenchPalette) -> str:
        return f"""
            ToolTip > QFrame#container {{
                background: {p.workflow_bar_brush};
                border: 1px solid {p.card_border};
                border-radius: 8px;
            }}
            QLabel#contentLabel {{ color: {p.text_primary}; }}
        """

    # Reserve space for Fluent's existing shadow before it positions the popup.
    tip.layout().setContentsMargins(5, 3, 5, 7)
    tip.containerLayout.setContentsMargins(12, 8, 12, 8)
    tip.shadowEffect.setBlurRadius(9)
    tip.shadowEffect.setOffset(0, 2)
    tip.shadowEffect.setColor(QColor(15, 23, 42, 40))
    setCustomStyleSheet(tip, rules(_scheme.light_palette), rules(_scheme.dark_palette))
    tip.adjustSize()


def style_inset_edit(edit: QWidget) -> None:
    """Fluent 的控件级 QSS 优先于面板规则。只调整常态，保留焦点指示和禁用态。"""
    from qfluentwidgets import setCustomStyleSheet

    def rules(p: WorkbenchPalette) -> str:
        return f"""
            LineEdit:enabled:!focus, PlainTextEdit:enabled:!focus {{
                background: {p.input_bg};
                border: 1px solid {p.input_border};
                {p.inset_edge_qss}
            }}
            LineEdit:enabled:hover:!focus, PlainTextEdit:enabled:hover:!focus {{
                background: {p.input_hover_bg};
                border-color: {p.input_border_hover};
            }}
            LineEdit, PlainTextEdit {{ border-radius: 8px; }}
        """

    setCustomStyleSheet(edit, rules(_scheme.light_palette), rules(_scheme.dark_palette))


def style_description(label) -> None:
    """Fluent 辅助文字随主题切换，保留标签自身的字体和布局。"""
    label.setTextColor(_scheme.light_palette.text_secondary, _scheme.dark_palette.text_secondary)


def style_combo_box(combo: QWidget) -> None:
    """下拉框沿用按钮表面，保留 Fluent 的箭头、占位文字和禁用态。"""
    from qfluentwidgets import setCustomStyleSheet

    def rules(p: WorkbenchPalette) -> str:
        return f"""
            ComboBox {{ border-radius: 7px; }}
            ComboBox:enabled {{
                background: {p.secondary_button_bg};
                border: 1px solid {p.secondary_button_border};
                border-bottom-color: {p.input_border_hover};
            }}
            ComboBox:enabled:hover {{
                background: {p.secondary_button_hover_bg};
                border-color: {p.secondary_button_hover_border};
            }}
            ComboBox:enabled:pressed {{
                background: {p.secondary_button_pressed_bg};
                border-color: {p.secondary_button_border};
            }}
        """

    setCustomStyleSheet(combo, rules(_scheme.light_palette), rules(_scheme.dark_palette))


def style_primary_button(button: QWidget) -> None:
    """仅在静止时加一层高光。强调色占位符随 Fluent 本身的明暗及选色刷新。"""
    from qfluentwidgets import setCustomStyleSheet

    qss = """
        PrimaryPushButton { border-radius: 7px; }
        PrimaryPushButton:enabled:!hover:!pressed {
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                stop:0 --ThemeColorLight1, stop:0.30 --ThemeColorPrimary);
        }
    """

    def rules(p: WorkbenchPalette) -> str:
        return qss + f"""
            PrimaryPushButton:disabled {{
                background: {p.progress_bg};
                border-color: {p.card_border};
                color: {p.text_hint};
            }}
        """

    setCustomStyleSheet(button, rules(_scheme.light_palette), rules(_scheme.dark_palette))


class _ThemedStyle(_ThemeRefresh):
    def __init__(self, widget, factory: Callable[[], str]):
        super().__init__(widget, 0)
        self._factory = factory
        self._apply()
        theme.changed.connect(self._schedule)

    def _schedule(self) -> None:
        self.schedule(self._apply)

    def _apply(self) -> None:
        widget = self.parent()
        qss = self._factory()
        if widget.styleSheet() != qss:
            widget.setStyleSheet(qss)
        else:
            # 自绘控件可能只依赖 palette()，QSS 本身没有变化。
            widget.update()


def themed(widget, qss_factory: Callable[[], str]) -> None:
    """立即应用样式。后续换肤在下个事件循环或隐藏控件首次显示时更新。"""
    _ThemedStyle(widget, qss_factory)


def detach_fluent_qss(*widgets) -> None:
    """让这些控件脱离 qfluentwidgets 的样式表托管。

    qfluentwidgets 把每个 Fluent 控件（``ToolButton`` / ``BodyLabel`` …）
    登记进 ``styleSheetManager``，主题刷新时用 ``widget.setStyleSheet()``
    **整块重写** —— 我们自绘写进去的 QSS 会被原样抹掉。两条抹除路径：

    * ``setTheme(lazy=False)``：当场重写所有登记控件。
    * ``setTheme/setThemeColor(lazy=True)``：**隐藏**控件只打上
      ``dirty-qss`` 标记，等控件第一次 paint 时由 ``DirtyStyleSheetWatcher``
      重写。于是隐藏页第一次切出来才被打回 Fluent 默认样式，鼠标划一下
      （重跑自绘样式）又恢复正常 —— 波形对齐两张素材卡片的表现即此。

    对于样式完全由我们自绘、不依赖 Fluent 主题 QSS 的控件，注销登记即可
    根治：``updateStyleSheet`` 会跳过它们，watcher 也因 ``obj not in
    styleSheetManager.widgets`` 而空转。代价是主题切换时 Fluent 不再帮忙
    刷新，需由调用方在 ``theme.changed`` 回调里重跑自绘样式（本仓库的用法
    本来就是这样，见 ``AlignmentDropCard._apply_theme_refresh``）。
    """
    try:
        from qfluentwidgets.common.style_sheet import styleSheetManager
    except ImportError:  # qfluentwidgets 内部结构变动时不要拖垮 UI 构建
        return
    for widget in widgets:
        try:
            styleSheetManager.deregister(widget)
            # 注销前可能已被标记为 dirty；不清掉的话首次 paint 仍会重写。
            widget.setProperty("dirty-qss", False)
        except (RuntimeError, TypeError):
            continue


def schedule_theme_refresh(receiver, callback: Callable[[], None], *, timer_attr: str = "_theme_refresh_timer") -> None:
    """Debounce a refresh, waiting for hidden widgets to be shown."""
    timer = getattr(receiver, timer_attr, None)
    if timer is None:
        timer = _ThemeRefresh(receiver, THEME_REFRESH_DELAY_MS)
        setattr(receiver, timer_attr, timer)
    timer.schedule(callback)


def refresh_page_when_visible(page) -> None:
    """外壳已做过防抖，可见页面立即刷新，隐藏页面等下次显示。"""
    def refresh() -> None:
        try:
            page.rerender_after_theme_change()
        except Exception:
            logging.getLogger(__name__).warning("页面重绘失败：%s", type(page).__name__, exc_info=True)

    if isinstance(page, QWidget) and not page.isVisible():
        schedule_theme_refresh(page, refresh, timer_attr="_page_theme_timer")
    else:
        refresh()


# ════════════════════════════════════════════════════════════════════════
# 主 QSS 生成
# ════════════════════════════════════════════════════════════════════════


def _scope_qss(qss: str, root: str) -> str:
    """下方模板只使用扁平规则；逗号分隔的选择器需逐一限定作用域。"""
    def scoped(match: re.Match) -> str:
        selectors = [s.strip() for s in match[1].split(",")]
        rules = [f"{root} {s}" for s in selectors]
        return ", ".join(rules) + " {"

    return re.sub(r"(?m)^ +([^{}\n]+)\{", scoped, qss)


def build_shell_qss() -> str:
    """静态规则只装一次。明暗切换只改外壳属性，由 SUG 按可见性刷新。"""
    dark = _scope_qss(_app_qss(_scheme.dark_palette, shell=True), 'QMainWindow[workbenchDark="true"]')
    return _STATIC_QSS + _app_qss(_scheme.light_palette, shell=True) + dark


def build_app_qss() -> str:
    """当前配色的独立样式表，供单独使用的窗口使用。"""
    p = palette()
    # Independent windows may run without the workbench's application palette.
    colors = f"""
        QMainWindow, QWidget#AppRoot, QWidget#LyricsPage {{
            background: {p.shell_bg};
            color: {p.text_primary};
        }}
        QRadioButton:disabled, QCheckBox:disabled, QLabel:disabled {{
            color: {p.text_disabled};
        }}
        QLineEdit, QComboBox, QDoubleSpinBox {{
            background: {p.input_bg};
            color: {p.text_primary};
        }}
    """
    return _STATIC_QSS + colors + _app_qss(p) + _lyrics_qss(p)


def style_message_dialog(dialog) -> None:
    from qfluentwidgets import setCustomStyleSheet

    def rules(p: WorkbenchPalette) -> str:
        return f"""
            QDialog {{ background: {p.card_bg}; }}
            QLabel#titleLabel {{ color: {p.title_text}; font-weight: 600; }}
            #buttonGroup {{
                background: {p.input_bg};
                border-top: 1px solid {p.card_border};
            }}
        """

    setCustomStyleSheet(dialog, rules(_scheme.light_palette), rules(_scheme.dark_palette))
    style_description(dialog.contentLabel)
    style_primary_button(dialog.yesButton)


def style_lyrics_results(table: QWidget) -> None:
    """Fluent installs a widget-local sheet, so style the header at that level."""
    from qfluentwidgets import setCustomStyleSheet

    def rules(p: WorkbenchPalette) -> str:
        return f"""
            QTableView#LyricsResultsTable QHeaderView::section:horizontal {{
                background: {p.table_header_bg};
                color: {p.table_header_text};
                padding: 0 8px;
                height: 38px;
                border: none;
                border-bottom: 1px solid {p.table_border};
                font-weight: 600;
            }}
            QTableView#LyricsResultsTable QHeaderView::section:horizontal:first {{
                padding-left: 14px;
                border-top-left-radius: 7px;
            }}
            QTableView#LyricsResultsTable QHeaderView::section:horizontal:last {{
                padding-right: 18px;
                border-top-right-radius: 7px;
            }}
        """

    setCustomStyleSheet(table, rules(_scheme.light_palette), rules(_scheme.dark_palette))


def style_lyrics_page(page: QWidget) -> None:
    """歌词检索规则只参与本页子控件的样式匹配。"""
    def rules(selector: str, p: WorkbenchPalette) -> str:
        qss = _lyrics_qss(p)
        return _scope_qss(qss, f"QWidget#LyricsPage{selector}") if selector else qss

    themed_container(page, rules)


_STATIC_QSS = """
        QMainWindow, QWidget#AppRoot {
            font-size: 10.5pt;
        }
        QLineEdit, QComboBox, QDoubleSpinBox {
            padding: 8px 10px;
            border-radius: 12px;
        }
        SubtitleLabel#GlobalSettingsTitle {
            font-weight: 400;
        }
        StrongBodyLabel {
            background: transparent;
            font-weight: 700;
        }
        Pivot {
            background: transparent;
            border: 0;
        }
        QFrame#TrimRow {
            background: transparent;
            border: 0;
        }
        ToolButton#AlignMaterialSettingsButton {
            background: transparent;
            border: 1px solid transparent;
            border-radius: 8px;
            padding: 2px;
        }
        QPushButton[compact="true"] {
            padding: 3px 8px;
            font-size: 10pt;
        }
        QCheckBox {
            background: transparent;
        }
        QScrollBar:vertical {
            background: transparent;
            border: 0;
            width: 12px;
            margin: 4px 0 4px 0;
        }
        QScrollBar:horizontal {
            background: transparent;
            border: 0;
            height: 12px;
            margin: 0 4px 0 4px;
        }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
            height: 0;
            background: transparent;
            border: 0;
        }
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
            width: 0;
            background: transparent;
            border: 0;
        }
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
            background: transparent;
        }
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
            background: transparent;
        }
        """


def _app_qss(p: WorkbenchPalette, *, shell: bool = False) -> str:
    chunk = "palette(accent)" if shell else p.progress_chunk
    return f"""
        QFrame[cardWidget="true"] {{
            background: {p.card_bg};
            border: 1px solid {p.card_border};
            {p.raised_edge_qss}
            border-radius: 10px;
        }}
        QFrame#SeparationEntry:hover {{
            background: {p.secondary_button_hover_bg};
            border-color: {p.secondary_button_hover_border};
        }}
        QFrame#WorkflowBar {{
            background: {p.workflow_bar_brush};
            border: 1px solid {p.workflow_bar_border};
            {p.work_panel_edge_qss}
            border-radius: 12px;
        }}
        ToolButton#AlignMaterialSettingsButton:hover {{
            background: {p.secondary_button_hover_bg};
            border-color: {p.secondary_button_hover_border};
        }}
        QLabel#PageTitle {{
            color: {p.title_text};
            font-size: 20pt;
            font-weight: 700;
        }}
        QLabel#PanelTitle {{
            background: transparent;
            color: {p.panel_title};
            font-size: 12.5pt;
            font-weight: 700;
        }}
        QPlainTextEdit#LogText {{
            background: {p.log_bg};
            border: 0;
            color: {p.log_text};
            font-size: 10pt;
        }}
        QHeaderView::section {{
            background: {p.header_bg};
            color: {p.header_text};
            border: 0;
            border-right: 1px solid {p.header_separator};
            border-bottom: 1px solid {p.header_separator};
            padding: 6px 8px;
            font-weight: 700;
        }}
        /* Match exact bar classes: ProgressRing also inherits QProgressBar. */
        .QProgressBar, .ProgressBar, .TaskProgressBar {{
            border: 0;
            background: {p.progress_bg};
            min-height: 10px;
            max-height: 10px;
            border-radius: 5px;
        }}
        .QProgressBar::chunk, .ProgressBar::chunk, .TaskProgressBar::chunk {{
            background: {chunk};
            border-radius: 5px;
        }}
        QLineEdit, QComboBox, QDoubleSpinBox {{
            border: 1px solid {p.input_border};
        }}
        QScrollBar::handle:vertical {{
            background: {p.scrollbar_handle};
            border-radius: 6px;
            min-height: 48px;
            margin: 2px;
        }}
        QScrollBar::handle:horizontal {{
            background: {p.scrollbar_handle};
            border-radius: 6px;
            min-width: 48px;
            margin: 2px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {p.scrollbar_handle_hover};
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {p.scrollbar_handle_hover};
        }}
        """


def _lyrics_qss(p: WorkbenchPalette) -> str:
    return f"""
        QFrame#LyricsSearchPanel, QFrame#LyricsResultPanel, QFrame#LyricsPreviewPanel {{
            background: {p.panel_bg};
            border: 1px solid {p.panel_border};
            {p.raised_edge_qss}
            border-radius: 12px;
        }}
        QLabel#LyricsPageDescription {{
            color: {p.description_text};
            font-size: 10pt;
        }}
        QLabel#LyricsSecondaryText, QLabel#LyricsStatusText, QLabel#LyricsResultsSummary, QLabel#LyricsPreviewHint, QLabel#LyricsMatchSummary {{
            color: {p.text_hint};
            font-size: 9pt;
        }}
        QLabel#LyricsPreviewMeta {{
            color: {p.preview_meta};
            font-size: 9.5pt;
        }}
        QLabel#LyricsPreviewTitle {{
            color: {p.preview_title};
            font-size: 14pt;
            font-weight: 700;
        }}
        QPlainTextEdit#LyricsPreviewText {{
            background: {p.preview_bg};
            border: 1px solid {p.preview_border};
            border-radius: 8px;
            color: {p.preview_text};
            font-size: 11pt;
            padding: 12px 14px;
            selection-background-color: {p.preview_selection_bg};
            selection-color: {p.preview_selection_text};
        }}
        QPlainTextEdit#LyricsPreviewText:focus {{
            border: 1px solid {p.input_border_focus};
            background: {p.preview_focus_bg};
        }}
        QPushButton#LyricsSearchButton {{
            background: {p.accent_search};
            border: 1px solid {p.accent_search};
            border-radius: 8px;
            color: {p.on_accent};
            font-weight: 700;
            padding: 8px 18px;
        }}
        QPushButton#LyricsSearchButton:hover {{
            background: {p.accent_hover};
            border-color: {p.accent_hover};
        }}
        QPushButton#LyricsSearchButton:pressed {{
            background: {p.accent_pressed};
            border-color: {p.accent_pressed};
        }}
        QPushButton#LyricsSearchButton:disabled {{
            background: {p.accent_disabled_bg};
            border-color: {p.accent_disabled_bg};
            color: {p.accent_disabled_text};
        }}
        QPushButton#LyricsCopyButton {{
            background: {p.secondary_button_bg};
            border: 1px solid {p.secondary_button_border};
            border-radius: 8px;
            color: {p.secondary_button_text};
            padding: 7px 14px;
            font-weight: 600;
        }}
        QPushButton#LyricsCopyButton:hover {{
            background: {p.secondary_button_hover_bg};
            border-color: {p.secondary_button_hover_border};
        }}
        QPushButton#LyricsCopyButton:pressed {{
            background: {p.secondary_button_pressed_bg};
        }}
        QPushButton#LyricsCopyButton:disabled {{
            color: {p.text_hint};
        }}
        QCheckBox#LyricsStripIntroCheck {{
            color: {p.check_label};
            spacing: 7px;
        }}
        QLineEdit#LyricsKeywordEdit, QLineEdit#LyricsArtistEdit, QComboBox#LyricsSourceCombo, QComboBox#LyricsPreviewModeCombo {{
            background: {p.lyrics_keyword_bg};
            border: 1px solid {p.lyrics_keyword_border};
            border-radius: 8px;
            padding: 8px 12px;
            min-height: 24px;
            color: {p.lyrics_keyword_text};
        }}
        QLineEdit#LyricsKeywordEdit:hover, QLineEdit#LyricsArtistEdit:hover, QComboBox#LyricsSourceCombo:hover, QComboBox#LyricsPreviewModeCombo:hover {{
            border-color: {p.lyrics_keyword_hover_border};
            background: {p.lyrics_keyword_hover_bg};
        }}
        QLineEdit#LyricsKeywordEdit:focus, QLineEdit#LyricsArtistEdit:focus, QComboBox#LyricsSourceCombo:focus, QComboBox#LyricsPreviewModeCombo:focus {{
            border: 1px solid {p.input_border_focus};
            background: {p.lyrics_keyword_bg};
        }}
        """


# ════════════════════════════════════════════════════════════════════════
# AlignmentDropCard 配色：variant (blue/red) × 主题 (light/dark) 正交化
# ════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class DropCardPalette:
    """``AlignmentDropCard`` 一套配色。原代码用 ``dict[str, str]``，改成
    冻结 dataclass 让 typo 在 import 期就报错。

    属性名与原代码的 dict key 对齐（``accent`` / ``accent_border`` / …），
    迁移时只需把 ``palette["accent"]`` 改成 ``palette.accent``。
    """

    accent: str
    accent_border: str
    icon_background: str
    action_background: str
    hover_background: str
    selected_background: str
    selected_icon_background: str
    selected_action_background: str


# (variant, is_dark) → DropCardPalette
_DROP_CARD_VARIANTS: dict[str, dict[bool, DropCardPalette]] = {
    "blue": {
        False: DropCardPalette(
            accent="#225DC0",
            accent_border="#CFE0FF",
            icon_background="#EEF5FF",
            action_background="#F5F9FF",
            hover_background="#FAFCFF",
            selected_background="#EEF5FF",
            selected_icon_background="#CFE3FF",
            selected_action_background="#E4EEFF",
        ),
        True: DropCardPalette(
            accent="#80B4FF",
            accent_border="#2E4A7A",
            icon_background="#1F2C40",
            action_background="#1B2638",
            hover_background="#202C40",
            selected_background="#243349",
            selected_icon_background="#2E4A7A",
            selected_action_background="#2A3C57",
        ),
    },
    "red": {
        False: DropCardPalette(
            accent="#BD294B",
            accent_border="#FFD7DE",
            icon_background="#FFF0F3",
            action_background="#FFF7F8",
            hover_background="#FFFBFB",
            selected_background="#FFF1F4",
            selected_icon_background="#FFD6DE",
            selected_action_background="#FFE8ED",
        ),
        True: DropCardPalette(
            accent="#FF7A8C",
            accent_border="#5A3A40",
            icon_background="#3A2A2C",
            action_background="#2D2225",
            hover_background="#332629",
            selected_background="#3A2A2C",
            selected_icon_background="#5A3A40",
            selected_action_background="#4A3035",
        ),
    },
}


def drop_card_palette(variant: str) -> DropCardPalette:
    """获取 ``AlignmentDropCard`` 配色。

    Parameters
    ----------
    variant : str
        ``"blue"``（视频/对齐目标）或 ``"red"``（音频/源素材）。
        非法值 raise ``KeyError`` —— 调用方写错应该立刻发现。

    Returns
    -------
    DropCardPalette
        当前 ``theme.is_dark`` 对应的 palette。
    """
    return _DROP_CARD_VARIANTS[variant][theme.is_dark]
