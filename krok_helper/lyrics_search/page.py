"""歌词检索页（工作流第 3 步）。

与 :mod:`krok_helper.alignment.page` 同样的形态：整页从 ``KrokHelperQtApp``
搬出来，以 mixin 混回同一个对象 —— 物理拆分，``self`` 语义不变、调用点不用改。

**这一页已经是独立对象**：搜索服务、两个后台任务、结果与选中态都挂在自己身上，
与外壳的往来只有构造时注入的 :class:`LyricsSearchHost`。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Callable, Protocol, runtime_checkable

from PyQt6.QtCore import QEvent, QRectF, QRegularExpression, QSize, QTimer, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QSyntaxHighlighter
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox as QCheckBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit as QLineEdit,
    PlainTextEdit as QPlainTextEdit,
    TableWidget as QTableWidget,
)
from qfluentwidgets.components.widgets.table_view import TableItemDelegate

from krok_helper.ui_motion import ActionButton as QPushButton, PrimaryActionButton as PrimaryPushButton, show_success
from krok_helper.background import BackgroundTask
from krok_helper.localization import tr
from krok_helper.lyrics import (
    DEFAULT_LYRICS_PROVIDER_IDS,
    DEFAULT_LYRICS_SEARCH_LIMIT,
    LYRICS_LANGUAGE_ORIGINAL,
    LYRICS_LANGUAGE_TRANSLATION,
    LYRICS_PREVIEW_LINE,
    LYRICS_PREVIEW_UNTIMED,
    LYRICS_PREVIEW_VERBATIM,
    LyricsPreview,
    LyricsSearchBatch,
    LyricsSearchCandidate,
    LyricsSearchService,
    UTATEN_RUBY_MARKER,
    build_lyrics_preview,
    extract_lyrics_query_from_file,
)
from krok_helper.media_formats import format_media_duration
from krok_helper.qfluent_compat import show_fluent_tooltip
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.settings import save_app_settings
from krok_helper.ui_kit import CardWidget, ElidedLabel, StyledComboBox, build_lyrics_ui_font

__all__ = [
    "LYRICS_LANGUAGE_MAP",
    "LYRICS_LANGUAGE_OPTIONS",
    "LYRICS_PREVIEW_MODE_MAP",
    "LYRICS_PREVIEW_MODE_OPTIONS",
    "LYRICS_SOURCE_MAP",
    "LYRICS_SOURCE_OPTIONS",
    "LyricsKeywordLineEdit",
    "LyricsResultsDelegate",
    "LyricsSearchHost",
    "LyricsSearchPage",
    "TimingLyrics",
]

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TimingLyrics:
    """The selected preview and, if available, the other language from the same result."""

    original: str | None
    translation: str | None = None
    preview_translation: bool = False

    def preview_only(self) -> TimingLyrics:
        if self.preview_translation:
            return TimingLyrics(None, self.translation, True)
        return TimingLyrics(self.original)


@runtime_checkable
class LyricsSearchHost(Protocol):
    """歌词检索页需要外壳提供的全部能力。"""

    #: 应用配置对象，页面读写自己那几项检索偏好。
    settings: object

    def track_background_task(self, task: BackgroundTask) -> BackgroundTask:
        """登记后台任务，让外壳在关窗/强退时统一收尾。"""
        ...

    def install_single_click_combo_behavior(self, combo: object) -> None:
        """下拉框单击即选 —— 全局统一的交互，外壳提供。"""
        ...

    def import_current_lyrics_to_timing(self) -> None:
        """把当前这条歌词交给第 4 步打轴（外壳负责切页与装载）。"""
        ...


LYRICS_SOURCE_OPTIONS = [
    ("聚合", DEFAULT_LYRICS_PROVIDER_IDS),
    ("QQ音乐", ("qm",)),
    ("酷狗音乐", ("kg",)),
    ("网易云音乐", ("ne",)),
    ("LRCLIB", ("lrclib",)),
    # UtaTen 走带注音的 LRC 专用通道，与上面几条通用歌词来源差别较大，故放最后单列。
    ("UtaTen", ("utaten",)),
]

LYRICS_SOURCE_MAP = {label: provider_ids for label, provider_ids in LYRICS_SOURCE_OPTIONS}

LYRICS_PREVIEW_MODE_OPTIONS = [
    ("按行 LRC", LYRICS_PREVIEW_LINE),
    ("按字 LRC", LYRICS_PREVIEW_VERBATIM),
    ("无时间戳", LYRICS_PREVIEW_UNTIMED),
]

LYRICS_PREVIEW_MODE_MAP = {label: mode for label, mode in LYRICS_PREVIEW_MODE_OPTIONS}

LYRICS_LANGUAGE_OPTIONS = [
    ("原文", LYRICS_LANGUAGE_ORIGINAL),
    ("中文译文", LYRICS_LANGUAGE_TRANSLATION),
]

LYRICS_LANGUAGE_MAP = {label: value for label, value in LYRICS_LANGUAGE_OPTIONS}


def _t(source: str) -> str:
    return tr("LyricsSearch", source)


class _TimestampHighlighter(QSyntaxHighlighter):
    """Format LRC tags without editing the text used by copy and import."""

    _tag = QRegularExpression(r"[\[<]\d{1,3}:\d{2}(?:[.:]\d{2,3})?[\]>]")

    def __init__(self, document) -> None:
        super().__init__(document)
        self.refresh_color()

    def refresh_color(self) -> None:
        from krok_helper.theme_workbench import palette

        color = QColor(palette().text_hint)
        if color != getattr(self, "_color", None):
            self._color = color
            self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        if "[" not in text and "<" not in text:
            return
        # Qt 的位置按 UTF-16 计算，歌词含表情或扩展汉字也能对准下一处时间码。
        matches = self._tag.globalMatch(text)
        while matches.hasNext():
            match = matches.next()
            self.setFormat(match.capturedStart(), match.capturedLength(), self._color)


class LyricsResultsDelegate(TableItemDelegate):
    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.margin = 2

    def initStyleOption(self, option: QStyleOptionViewItem, index) -> None:
        # Qt resolves the item's size/weight against the table font. Fluent's
        # override replaces the result with the original, unresolved item font.
        QStyledItemDelegate.initStyleOption(self, option, index)
        option.font = windows_ui_font(option.font, device=option.widget)
        option.fontMetrics = QFontMetrics(option.font, option.widget)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:  # noqa: D401
        from krok_helper.theme_workbench import palette

        p = palette()
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)

        column = index.column()
        loading = index.data(Qt.ItemDataRole.UserRole) is None
        selected = index.row() in self.selectedRows or bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = self.hoverRow == index.row() or bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = option.rect
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(Qt.PenStyle.NoPen)
        if not loading and (selected or hovered):
            # Each cell owns its clip. Only round the two outer ends of the row.
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
            bg = QRectF(rect).adjusted(0, self.margin, 0, -self.margin)
            painter.setBrush(QColor(p.preview_selection_bg if selected else p.table_row_hover))
            if column == 0:
                painter.drawRoundedRect(bg.adjusted(0, 0, 8, 0), 8, 8)
                if selected:
                    painter.setBrush(QColor(p.accent_primary))
                    marker = QRectF(bg.left() + 4, bg.top() + 9, 3, bg.height() - 18)
                    painter.drawRoundedRect(marker, 1.5, 1.5)
            elif column == 4:
                painter.drawRoundedRect(bg.adjusted(-8, 0, -10, 0), 8, 8)
            else:
                painter.drawRect(bg)

        text_rect = rect.adjusted(14 if column == 0 else 8, 0, -8, 0)
        color = p.text_primary if column == 0 and not loading else p.text_secondary
        if column == 4:
            text_rect.adjust(0, 0, -10, 0)
            color = p.result_accent_text
        painter.setPen(QColor(p.preview_selection_text if selected else color))
        text = opt.fontMetrics.elidedText(opt.text, opt.textElideMode, text_rect.width())
        painter.drawText(text_rect, opt.displayAlignment, text)
        painter.restore()


class LyricsKeywordLineEdit(QLineEdit):
    """QLineEdit that accepts a dropped lyrics file and fills in a search keyword.

    QLineEdit 默认会把拖入的 file:// URL 当文本插入；我们拦下来改成「从文件提取
    歌曲名 → 替换输入内容 → 选中文本，方便用户回车搜索或继续编辑」。
    """

    fileDropped = Signal(str)  # 文件内提取出的关键词

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    @staticmethod
    def _first_local_file(mime) -> Path | None:
        if not mime.hasUrls():
            return None
        for url in mime.urls():
            local = url.toLocalFile()
            if not local:
                continue
            p = Path(local)
            if p.is_file():
                return p
        return None

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._first_local_file(event.mimeData()) is not None:
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._first_local_file(event.mimeData()) is not None:
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        path = self._first_local_file(event.mimeData())
        if path is None:
            super().dropEvent(event)
            return
        try:
            query = extract_lyrics_query_from_file(path)
        except Exception:
            query = path.stem
        if query:
            self.setText(query)
            self.selectAll()
            self.setFocus()
            self.fileDropped.emit(query)
        event.acceptProposedAction()


class LyricsSearchPage(QWidget):
    """歌词检索页 —— 独立控件，不再是混进主窗口的 mixin。

    与外壳的全部往来都经过 :class:`LyricsSearchHost`。
    """

    def __init__(self, *, host: LyricsSearchHost, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self._search_service = LyricsSearchService(translate=_t)
        self._search_task: BackgroundTask | None = None
        self._fetch_task: BackgroundTask | None = None
        self.lyrics_search_results: list[LyricsSearchCandidate] = []
        self.lyrics_pending_results: list[LyricsSearchCandidate] = []
        self.lyrics_selected_candidate: LyricsSearchCandidate | None = None
        self.lyrics_search_keyword = ""
        self.lyrics_search_artist = ""
        self.lyrics_search_provider_ids: tuple[str, ...] = DEFAULT_LYRICS_PROVIDER_IDS
        self.lyrics_next_provider_pages: dict[str, int] = {}
        self.lyrics_has_more_results = False
        self._lyrics_loading_more = False
        self._lyrics_loading_key = ""
        self._status_source = "不确定歌曲版本时，可选「聚合」，对照不同来源的歌手、专辑和时长。"
        self._summary_source = "还没有搜索结果。"
        #: 正在把设置灌进控件 —— 期间控件变化不该回写，否则会把偏好覆盖成中间态。
        #: 同对齐页：建界面时控件变化会触发回写，而那时
        #: :meth:`restore_preferences` 还没跑过，页面上全是默认值。加载过一次
        #: 才允许回写。
        self._restoring_preferences = True
        self._build_ui()
        self.restore_preferences()
        self.retranslate_ui()

    # ── 外壳会调的公开入口 ────────────────────────────────────────

    def refresh_layout_direction(self) -> None:
        """窗口尺寸变化时由外壳调 —— 窄了就把左右两栏改成上下。"""
        self._refresh_lyrics_layout_direction()

    def retranslate_ui(self) -> None:
        """Refresh labels in place while search, selection and editable inputs stay live."""
        self.lyrics_page_title.setText(_t("歌词检索"))
        self.lyrics_results_title.setText(_t("匹配结果"))
        self.lyrics_preview_heading.setText(_t("歌词预览"))
        self.lyrics_search_button.setText(_t("搜索歌曲"))
        self.copy_lyrics_button.setText(_t("复制歌词"))
        self.lyrics_strip_intro_checkbox.setText(_t("省略歌曲介绍"))
        self.import_lyrics_to_timing_button.setText(_t("导入到打轴"))
        self.lyrics_artist_edit.setPlaceholderText(_t("歌手（可选，仅 UtaTen）"))
        self.lyrics_artist_edit.setToolTip(_t("仅 UtaTen：歌手名与歌名分开填写，歌名框仍输入完整标题（可含空格）。"))
        self.lyrics_preview_edit.setPlaceholderText(_t("歌词会显示在这里。"))
        self.lyrics_language_combo.setToolTip(_t("切换原文 / 中文译文（无译文时禁用）"))
        for combo, options in (
            (self.lyrics_source_combo, LYRICS_SOURCE_OPTIONS),
            (self.lyrics_language_combo, LYRICS_LANGUAGE_OPTIONS),
            (self.lyrics_preview_mode_combo, LYRICS_PREVIEW_MODE_OPTIONS),
        ):
            for index, (label, _value) in enumerate(options):
                combo.setItemText(index, _t(label))
        self._sync_lyrics_artist_visibility()
        self._refresh_lyrics_source_guide()
        self.lyrics_results_table.setHorizontalHeaderLabels([_t(s) for s in ("歌曲", "艺术家", "专辑", "时长", "来源")])
        for column in range(3):
            self.lyrics_results_table.horizontalHeaderItem(column).setTextAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
        self._resize_lyrics_results_columns()
        for row, candidate in enumerate(self.lyrics_search_results):
            item = self.lyrics_results_table.item(row, 4)
            if item is not None:
                item.setText(_t(candidate.provider_name))
        if self._lyrics_loading_more:
            loading = self.lyrics_results_table.item(len(self.lyrics_search_results), 0)
            if loading is not None:
                loading.setText(_t("加载中..."))
        self._refresh_search_feedback()
        self._refresh_lyrics_preview()

    def restore_preferences(self) -> None:
        self._restoring_preferences = True
        try:
            self._restore_lyrics_preferences()
        finally:
            self._restoring_preferences = False

    def persist_preferences(self) -> None:
        self._persist_lyrics_preferences()

    def collect_settings(self) -> None:
        """外壳写盘前统一收一遍。本页的偏好每次改动就已经写进 settings 了，
        这里再收一次只是保证落盘时取的是最终态。"""
        self._persist_lyrics_preferences()

    def rerender_after_theme_change(self) -> None:
        """随主题更新选源指引的链接颜色和自绘结果表。"""
        self._refresh_lyrics_source_guide()
        self.lyrics_results_table.viewport().update()
        self._timestamps.refresh_color()

    def tracks_for_timing(self) -> TimingLyrics | None:
        """Freeze both previews before the host starts a lazy page load or an async save."""
        selected = self.current_lyrics_for_timing()
        if not selected:
            return None
        candidate = self.lyrics_selected_candidate
        if not candidate.has_translation:
            return TimingLyrics(selected)
        translated = self._current_lyrics_language() == LYRICS_LANGUAGE_TRANSLATION
        other = build_lyrics_preview(
            candidate,
            self._current_lyrics_preview_mode(),
            strip_intro_lines=self.lyrics_strip_intro_checkbox.isChecked(),
            language=LYRICS_LANGUAGE_ORIGINAL if translated else LYRICS_LANGUAGE_TRANSLATION,
        ).text.strip() or None
        if translated:
            return TimingLyrics(other, selected, True)
        return TimingLyrics(selected, other)

    def current_lyrics_for_timing(self) -> str | None:
        """当前选中歌词的正文，供外壳交给第 4 步打轴。

        取不到就地弹提示并返回 ``None`` —— "有没有可导入的歌词"是本页的判断，
        "怎么交给打轴模块"才是外壳的事。
        """
        candidate = self.lyrics_selected_candidate
        if candidate is None or candidate.load_error or not candidate.lyrics_loaded:
            self._show_search_info_bar("info", _t("请先选择并加载一条歌词。"))
            return None
        preview = self._build_current_lyrics_preview(candidate)
        text = preview.text.strip()
        if not text:
            self._show_search_info_bar("info", _t("当前筛选结果没有可导入的歌词。"))
            self._refresh_lyrics_import_button(preview)
            return None
        return text

    def eventFilter(self, watched, event):  # noqa: N802
        """Keep the result columns proportional to the available width."""
        if watched is getattr(self, "lyrics_results_table", None) and event.type() in {
            QEvent.Type.Resize,
            QEvent.Type.FontChange,
            QEvent.Type.Show,
        }:
            QTimer.singleShot(0, self._resize_lyrics_results_columns)
        return super().eventFilter(watched, event)

    def running_tasks(self) -> list[BackgroundTask]:
        return [t for t in (self._search_task, self._fetch_task) if t is not None and t.isRunning()]

    def update_blocking_labels(self) -> list[str]:
        candidates = (
            (self._search_task, "歌词检索－搜索中"),
            (self._fetch_task, "歌词检索－歌词获取中"),
        )
        return [_t(label) for task, label in candidates if task is not None and task.isRunning()]

    def _register_task(self, slot: str, task: BackgroundTask) -> BackgroundTask:
        setattr(self, slot, task)
        task.finished.connect(lambda slot=slot: setattr(self, slot, None))
        return self._host.track_background_task(task)

    def _show_search_info_bar(self, level: str, content: str, *, title: str = "歌词检索") -> None:
        """搜索反馈统一走非阻塞 InfoBar，不再弹模态错误框。

        只要本次搜索拿到了结果，失败来源就不打扰用户；只有完全没结果（或
        意外异常且连旧结果都没有）时才弹提示，避免弹窗与列表/状态各说各话。
        """
        text = (content or "").strip()
        if not text:
            return
        try:
            method = getattr(InfoBar, level, InfoBar.warning)
            bar = method(
                title=_t(title),
                content=text,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=6000,
            )
            # 工作台里 InfoBar 的滑入动画偶尔不推进，直接摆到动画终点。
            ani = bar.property("slideAni")
            if ani is not None and ani.endValue() is not None:
                bar.move(ani.endValue())
        except Exception:  # noqa: BLE001
            log.debug("歌词检索 InfoBar 弹出失败", exc_info=True)

    def _refresh_lyrics_layout_direction(self) -> None:
        layout = getattr(self, "lyrics_content_layout", None)
        if layout is None:
            return
        # 阈值当初是照主窗口宽度调的；页面自身还要减去页栈边距，
        # 所以这里仍按所在窗口的宽度判断，独立运行时 window() 就是自己。
        narrow = self.window().width() < 1220
        target_direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        if layout.direction() != target_direction:
            layout.setDirection(target_direction)
        if narrow:
            layout.setStretch(0, 1)
            layout.setStretch(1, 1)
        else:
            layout.setStretch(0, 7)
            layout.setStretch(1, 6)

    def _build_ui(self) -> None:
        from krok_helper.theme_workbench import (
            style_inset_edit, style_lyrics_page, style_lyrics_results, style_primary_button,
        )

        self.setObjectName("LyricsPage")
        style_lyrics_page(self)
        shell = QVBoxLayout(self)
        shell.setContentsMargins(18, 18, 18, 18)
        shell.setSpacing(14)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.lyrics_page_title = QLabel()
        self.lyrics_page_title.setObjectName("PageTitle")
        self.lyrics_source_guide = QLabel()
        self.lyrics_source_guide.setObjectName("LyricsPageDescription")
        self.lyrics_source_guide.setWordWrap(True)
        self.lyrics_source_guide.setTextFormat(Qt.TextFormat.RichText)
        self.lyrics_source_guide.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        self.lyrics_source_guide.linkActivated.connect(self._select_recommended_lyrics_source)
        header.addWidget(self.lyrics_page_title)
        header.addWidget(self.lyrics_source_guide)
        shell.addLayout(header)

        search_panel = CardWidget(radius=10, padding=(18, 18, 18, 16), spacing=10)
        search_panel.setObjectName("LyricsSearchPanel")
        search_layout = search_panel.createGridLayout()
        search_layout.setHorizontalSpacing(10)
        search_layout.setVerticalSpacing(8)

        self.lyrics_source_combo = StyledComboBox()
        self.lyrics_source_combo.setObjectName("LyricsSourceCombo")
        for label, provider_ids in LYRICS_SOURCE_OPTIONS:
            self.lyrics_source_combo.addItem(_t(label), userData=provider_ids)
        self.lyrics_source_combo.setFont(build_lyrics_ui_font(point_size=10.5))
        self.lyrics_source_combo.setFixedWidth(156)
        self.lyrics_source_combo.setFixedHeight(42)
        self._host.install_single_click_combo_behavior(self.lyrics_source_combo)
        self.lyrics_source_combo.currentIndexChanged.connect(self._persist_lyrics_preferences)
        self.lyrics_source_combo.currentIndexChanged.connect(self._sync_lyrics_artist_visibility)

        self.lyrics_keyword_edit = LyricsKeywordLineEdit()
        style_inset_edit(self.lyrics_keyword_edit)
        self.lyrics_keyword_edit.setObjectName("LyricsKeywordEdit")
        # 与来源下拉/搜索按钮保持同一个 42px 高度；QLineEdit 自身可能带
        # 更小的 max-height，只设 minimum 会被它和布局拉扯成不同高度。
        self.lyrics_keyword_edit.setFixedHeight(42)
        self.lyrics_keyword_edit.returnPressed.connect(self._start_lyrics_search)
        # UtaTen 专属：歌名框保留整串标题（标题里允许空格），歌手单独输入。
        # 其它来源完全不显示这个控件，避免改变它们原有的检索体验。
        self.lyrics_artist_edit = QLineEdit()
        style_inset_edit(self.lyrics_artist_edit)
        self.lyrics_artist_edit.setObjectName("LyricsArtistEdit")
        self.lyrics_artist_edit.setFixedHeight(42)
        self.lyrics_artist_edit.returnPressed.connect(self._start_lyrics_search)
        self.lyrics_artist_edit.setVisible(False)
        # 歌名 / 歌手横向并排、平分可用宽度；UtaTen 时才显示歌手框，
        # 其它来源隐藏后歌名框自动占满原来的整行。
        self.lyrics_search_fields = QWidget(search_panel)
        search_fields_layout = QHBoxLayout(self.lyrics_search_fields)
        search_fields_layout.setContentsMargins(0, 0, 0, 0)
        search_fields_layout.setSpacing(10)
        search_fields_layout.addWidget(self.lyrics_keyword_edit, 1)
        search_fields_layout.addWidget(self.lyrics_artist_edit, 1)
        self.lyrics_search_button = PrimaryPushButton()
        style_primary_button(self.lyrics_search_button)
        self.lyrics_search_button.setObjectName("LyricsSearchButton")
        self.lyrics_search_button.setFixedSize(128, 42)
        self.lyrics_search_button.clicked.connect(self._start_lyrics_search)
        self.lyrics_status_label = QLabel()
        self.lyrics_status_label.setObjectName("LyricsStatusText")
        self.lyrics_status_label.setWordWrap(True)
        self.lyrics_status_label.setFont(build_lyrics_ui_font(point_size=9.5))
        # 来源/按钮固定 42px，UtaTen 把歌名+歌手堆成 92px 高时，默认网格
        # 会把它们垂直居中而和歌名框错开；显式顶对齐，切换来源不跳动。
        search_layout.addWidget(
            self.lyrics_source_combo, 0, 0, alignment=Qt.AlignmentFlag.AlignTop
        )
        search_layout.addWidget(self.lyrics_search_fields, 0, 1)
        search_layout.addWidget(
            self.lyrics_search_button, 0, 2, alignment=Qt.AlignmentFlag.AlignTop
        )
        search_layout.addWidget(self.lyrics_status_label, 1, 0, 1, 3)
        search_layout.setColumnStretch(1, 1)
        shell.addWidget(search_panel)

        content = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(14)
        self.lyrics_content_layout = content

        result_panel = CardWidget(radius=10, padding=(16, 16, 16, 16), spacing=12)
        result_panel.setObjectName("LyricsResultPanel")
        result_layout = result_panel.createVBoxLayout()
        self.lyrics_results_title = QLabel()
        self.lyrics_results_title.setObjectName("PanelTitle")
        self.lyrics_results_summary_label = QLabel()
        self.lyrics_results_summary_label.setWordWrap(True)
        self.lyrics_results_summary_label.setObjectName("LyricsResultsSummary")
        self.lyrics_results_summary_label.setFont(build_lyrics_ui_font(point_size=9.5))
        self.lyrics_results_table = QTableWidget()
        self.lyrics_results_table.setRowCount(0)
        self.lyrics_results_table.setColumnCount(5)
        self.lyrics_results_table.setObjectName("LyricsResultsTable")
        style_lyrics_results(self.lyrics_results_table)
        self.lyrics_results_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.lyrics_results_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lyrics_results_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.lyrics_results_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.lyrics_results_table.setAlternatingRowColors(False)
        self.lyrics_results_table.setShowGrid(False)
        self.lyrics_results_table.setMouseTracking(True)
        self.lyrics_results_table.viewport().setMouseTracking(True)
        self.lyrics_results_table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.lyrics_results_table.setWordWrap(False)
        self.lyrics_results_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.lyrics_results_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lyrics_results_table.setFont(build_lyrics_ui_font(point_size=10.5))
        self.lyrics_results_table.verticalHeader().setVisible(False)
        self.lyrics_results_table.verticalHeader().setDefaultSectionSize(50)
        self.lyrics_results_table.horizontalHeader().setStretchLastSection(False)
        self.lyrics_results_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.lyrics_results_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.lyrics_results_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.lyrics_results_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.lyrics_results_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.lyrics_results_table.delegate = LyricsResultsDelegate(self.lyrics_results_table)
        self.lyrics_results_table.setItemDelegate(self.lyrics_results_table.delegate)
        self.lyrics_results_table.installEventFilter(self)
        self.lyrics_results_table.currentCellChanged.connect(self._handle_lyrics_result_selected)
        self.lyrics_results_table.verticalScrollBar().valueChanged.connect(self._maybe_load_more_lyrics_results)
        result_layout.addWidget(self.lyrics_results_title)
        result_layout.addWidget(self.lyrics_results_summary_label)
        result_layout.addWidget(self.lyrics_results_table, 1)
        QTimer.singleShot(0, self._resize_lyrics_results_columns)
        content.addWidget(result_panel, 7)

        preview_panel = CardWidget(radius=10, padding=(16, 16, 16, 16), spacing=12)
        preview_panel.setObjectName("LyricsPreviewPanel")
        self.lyrics_preview_panel = preview_panel
        preview_layout = preview_panel.createVBoxLayout()
        preview_header = QHBoxLayout()
        preview_header.setContentsMargins(0, 0, 0, 0)
        preview_header.setSpacing(8)
        self.lyrics_preview_heading = QLabel()
        self.lyrics_preview_heading.setObjectName("PanelTitle")
        preview_header.addWidget(self.lyrics_preview_heading)
        preview_header.addStretch(1)

        preview_controls = QHBoxLayout()
        preview_controls.setContentsMargins(0, 0, 0, 0)
        preview_controls.setSpacing(8)

        self.copy_lyrics_button = QPushButton()
        self.copy_lyrics_button.setObjectName("LyricsCopyButton")
        self.copy_lyrics_button.setIcon(FIF.COPY)
        self.copy_lyrics_button.setIconSize(QSize(16, 16))
        self.copy_lyrics_button.clicked.connect(self._copy_current_lyrics_preview)
        self.copy_lyrics_button.setFixedHeight(36)
        preview_header.addWidget(self.copy_lyrics_button)
        self.lyrics_strip_intro_checkbox = QCheckBox()
        self.lyrics_strip_intro_checkbox.setObjectName("LyricsStripIntroCheck")
        self.lyrics_strip_intro_checkbox.setMinimumHeight(36)
        self.lyrics_strip_intro_checkbox.setChecked(True)
        self.lyrics_strip_intro_checkbox.toggled.connect(lambda _: self._refresh_lyrics_preview())
        self.lyrics_strip_intro_checkbox.toggled.connect(self._persist_lyrics_preferences)
        preview_controls.addWidget(self.lyrics_strip_intro_checkbox)
        self.lyrics_language_combo = StyledComboBox()
        self.lyrics_language_combo.setObjectName("LyricsLanguageCombo")
        for label, value in LYRICS_LANGUAGE_OPTIONS:
            self.lyrics_language_combo.addItem(_t(label), userData=value)
        self.lyrics_language_combo.setFixedWidth(112)
        self.lyrics_language_combo.setFixedHeight(36)
        self.lyrics_language_combo.currentIndexChanged.connect(lambda _: self._refresh_lyrics_preview())
        self.lyrics_language_combo.currentIndexChanged.connect(self._persist_lyrics_preferences)
        self._host.install_single_click_combo_behavior(self.lyrics_language_combo)
        preview_controls.addWidget(self.lyrics_language_combo)
        self.lyrics_preview_mode_combo = StyledComboBox()
        self.lyrics_preview_mode_combo.setObjectName("LyricsPreviewModeCombo")
        for label, mode in LYRICS_PREVIEW_MODE_OPTIONS:
            self.lyrics_preview_mode_combo.addItem(_t(label), userData=mode)
        self.lyrics_preview_mode_combo.setFixedWidth(138)
        self.lyrics_preview_mode_combo.setFixedHeight(36)
        self.lyrics_preview_mode_combo.currentIndexChanged.connect(lambda _: self._refresh_lyrics_preview())
        self.lyrics_preview_mode_combo.currentIndexChanged.connect(self._persist_lyrics_preferences)
        self._host.install_single_click_combo_behavior(self.lyrics_preview_mode_combo)
        preview_controls.addWidget(self.lyrics_preview_mode_combo)
        self.import_lyrics_to_timing_button = PrimaryPushButton(preview_panel)
        style_primary_button(self.import_lyrics_to_timing_button)
        self.import_lyrics_to_timing_button.setObjectName("LyricsImportButton")
        self.import_lyrics_to_timing_button.setIcon(FIF.SEND)
        self.import_lyrics_to_timing_button.setIconSize(QSize(16, 16))
        self.import_lyrics_to_timing_button.clicked.connect(self._host.import_current_lyrics_to_timing)
        self.import_lyrics_to_timing_button.setFixedSize(138, 36)
        preview_header.addWidget(self.import_lyrics_to_timing_button)
        preview_controls.addStretch(1)

        self.lyrics_preview_title_label = ElidedLabel("")
        self.lyrics_preview_title_label.setObjectName("LyricsPreviewTitle")
        self.lyrics_preview_title_label.setFont(build_lyrics_ui_font(point_size=14, bold=True))
        self.lyrics_preview_meta_label = QLabel()
        self.lyrics_preview_meta_label.setObjectName("LyricsPreviewMeta")
        self.lyrics_preview_meta_label.setWordWrap(True)
        self.lyrics_preview_meta_label.setFont(build_lyrics_ui_font(point_size=10.5))
        self.lyrics_match_summary_label = QLabel()
        self.lyrics_match_summary_label.setObjectName("LyricsMatchSummary")
        self.lyrics_match_summary_label.setWordWrap(True)
        self.lyrics_match_summary_label.setFont(build_lyrics_ui_font(point_size=9.5))
        self.lyrics_preview_hint_label = QLabel()
        self.lyrics_preview_hint_label.setObjectName("LyricsPreviewHint")
        self.lyrics_preview_hint_label.setWordWrap(True)
        self.lyrics_preview_hint_label.setFont(build_lyrics_ui_font(point_size=9.5))

        self.lyrics_preview_edit = QPlainTextEdit()
        style_inset_edit(self.lyrics_preview_edit)
        self.lyrics_preview_edit.setReadOnly(True)
        self._timestamps = _TimestampHighlighter(self.lyrics_preview_edit.document())
        self.lyrics_preview_edit.setObjectName("LyricsPreviewText")
        self.lyrics_preview_edit.setFont(build_lyrics_ui_font(point_size=11))
        self.lyrics_preview_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.lyrics_preview_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.lyrics_preview_edit.setTabStopDistance(QFontMetrics(self.lyrics_preview_edit.font()).horizontalAdvance(" ") * 4)

        preview_layout.addLayout(preview_header)
        preview_layout.addLayout(preview_controls)
        preview_layout.addWidget(self.lyrics_preview_title_label)
        preview_layout.addWidget(self.lyrics_preview_meta_label)
        preview_layout.addWidget(self.lyrics_match_summary_label)
        preview_layout.addWidget(self.lyrics_preview_hint_label)
        preview_layout.addWidget(self.lyrics_preview_edit, 1)
        content.addWidget(preview_panel, 6)

        shell.addLayout(content, 1)
        self._refresh_lyrics_layout_direction()
        self._clear_lyrics_results()

    def _start_lyrics_search(self, *, load_more: bool = False) -> None:
        if self._search_task is not None and self._search_task.isRunning():
            return
        if load_more and not self.lyrics_has_more_results:
            return
        keyword = self.lyrics_search_keyword if load_more else self.lyrics_keyword_edit.text().strip()
        artist = self.lyrics_search_artist if load_more else self._current_lyrics_artist()
        if not keyword and not artist:
            message = "请输入歌名或歌手。" if self._is_utaten_selected() else "请输入搜索关键词。"
            self._status_source = message
            self._refresh_search_feedback()
            self._show_search_info_bar("info", _t(message))
            return

        self.lyrics_search_button.setEnabled(False)
        provider_ids = self.lyrics_search_provider_ids if load_more else self._current_lyrics_source_ids()
        if load_more:
            self._lyrics_loading_more = True
            selected_key = self.lyrics_selected_candidate.key if self.lyrics_selected_candidate is not None else ""
            self._render_lyrics_results_table(selected_key=selected_key)
            self._status_source = "已加载 {count} 条结果，正在加载更多…"
        else:
            self._lyrics_loading_more = False
            self._status_source = "正在搜索歌词候选歌曲…"
            self.lyrics_search_keyword = keyword
            self.lyrics_search_artist = artist
            self.lyrics_search_provider_ids = provider_ids
            self.lyrics_next_provider_pages = {}
            self.lyrics_has_more_results = False
            self.lyrics_pending_results = []
            self._clear_lyrics_results()
        self._refresh_search_feedback()

        def runner(logger: Callable[[str], None]) -> tuple[bool, LyricsSearchBatch]:
            _ = logger
            return (
                load_more,
                self._search_service.search_batch(
                    keyword,
                    provider_ids=provider_ids,
                    limit=DEFAULT_LYRICS_SEARCH_LIMIT,
                    provider_pages=self.lyrics_next_provider_pages if load_more else None,
                    artist=artist,
                ),
            )

        task = self._register_task("_search_task", BackgroundTask(runner))
        task.task_succeeded.connect(self._finish_lyrics_search_success)
        task.task_failed.connect(self._finish_lyrics_search_failure)
        task.start()

    def _finish_lyrics_search_success(self, results: object) -> None:
        self.lyrics_search_button.setEnabled(True)
        load_more = False
        payload = results
        if isinstance(results, tuple) and len(results) == 2 and isinstance(results[0], bool):
            load_more = results[0]
            payload = results[1]

        batch = payload if isinstance(payload, LyricsSearchBatch) else None
        batch_results = list(batch.results) if batch is not None else (list(results) if isinstance(results, list) else [])
        if batch is not None:
            self.lyrics_pending_results.extend(batch.overflow_results)
        self.lyrics_next_provider_pages = dict(batch.next_provider_pages) if batch is not None else {}
        self.lyrics_has_more_results = bool(batch.has_more or self.lyrics_pending_results) if batch is not None else False

        if load_more:
            existing_keys = {candidate.key for candidate in self.lyrics_search_results}
            for candidate in batch_results:
                if candidate.key not in existing_keys:
                    self.lyrics_search_results.append(candidate)
                    existing_keys.add(candidate.key)
        else:
            self.lyrics_search_results = batch_results

        if not self.lyrics_search_results:
            self._clear_lyrics_results()
            self._status_source = self._summary_source = "没有找到匹配的歌词结果。"
            self._refresh_search_feedback()
            if batch is not None and batch.errors:
                self._show_search_info_bar(
                    "warning",
                    _t("部分来源搜索失败：{errors}").format(errors="\n".join(batch.errors)),
                    title="歌词搜索未找到结果",
                )
            return

        selected_key = self.lyrics_selected_candidate.key if self.lyrics_selected_candidate is not None else ""
        # 只要这次搜索拿到了结果，就不弹错误提示：失败的来源已经不影响用户
        # 继续选歌，错误细节留在日志里即可。
        self._set_results_feedback()
        self._lyrics_loading_more = False
        self._render_lyrics_results_table(selected_key=selected_key if load_more else "")

    def _finish_lyrics_search_failure(self, message: str) -> None:
        """后台任务异常时的兜底反馈。

        正常的分源失败已经收敛进 :class:`LyricsSearchBatch.errors`，不会走到
        这里；这里只处理意外异常。仍然不弹模态框：结果表保持原样，状态栏和
        InfoBar 说同一件事。
        """
        self.lyrics_search_button.setEnabled(True)
        self._lyrics_loading_more = False
        text = message or _t("歌词搜索失败。")
        if self.lyrics_search_results:
            selected_key = self.lyrics_selected_candidate.key if self.lyrics_selected_candidate is not None else ""
            self._render_lyrics_results_table(selected_key=selected_key)
            self._status_source = "歌词搜索失败，已保留 {count} 条已有结果。"
            self._refresh_search_feedback()
            return
        self._clear_lyrics_results()
        self._status_source = self._summary_source = "歌词搜索失败。"
        self._refresh_search_feedback()
        self._show_search_info_bar("warning", text, title="歌词搜索失败")

    def _set_results_feedback(self) -> None:
        # Describe the completed query even if the user has already selected another source.
        self._status_source = (
            "已加载 {count} 条候选结果，来源优先级：QQ > 酷狗 > 网易云 > LRCLIB。"
            if self.lyrics_search_provider_ids == DEFAULT_LYRICS_PROVIDER_IDS else
            "已加载 {count} 条候选结果，结果来自{provider}。"
        )
        self._summary_source = (
            "UtaTen：第一条人气最高，第二条为其余歌曲中发行日期最新的一首，第三条起按相关性排序。"
            if self.lyrics_search_provider_ids == ("utaten",) else
            "结果优先保留各来源原始搜索顺位，再按歌曲、艺术家、专辑匹配度修正；同一首歌会保留不同来源。"
        )
        self._refresh_search_feedback()

    def _refresh_search_feedback(self) -> None:
        provider = next((label for label, ids in LYRICS_SOURCE_OPTIONS if ids == self.lyrics_search_provider_ids), "")
        self.lyrics_status_label.setText(_t(self._status_source).format(
            count=len(self.lyrics_search_results), provider=_t(provider),
        ))
        summary = _t(self._summary_source)
        if self.lyrics_search_results and self.lyrics_has_more_results:
            summary += " " + _t("向下滚动可继续加载更多结果。")
        self.lyrics_results_summary_label.setText(summary)

    def _resize_lyrics_results_columns(self) -> None:
        table = self.lyrics_results_table
        viewport_width = table.viewport().width()
        if viewport_width <= 0:
            return

        duration_width = max(90, table.fontMetrics().horizontalAdvance("88:88.888") + 18)
        source_font = QFont(table.font())
        source_font.setPointSizeF(9.5)
        source_font.setBold(True)
        source_metrics = QFontMetrics(source_font, table)
        longest_source = max(
            source_metrics.horizontalAdvance(_t(name)) for name, _ in LYRICS_SOURCE_OPTIONS[1:]
        )
        source_width = max(100, longest_source + 30)
        remaining = max(120, viewport_width - duration_width - source_width)
        song_width = int(remaining * 0.36)
        artist_width = int(remaining * 0.27)
        album_width = max(0, remaining - song_width - artist_width)

        self.lyrics_results_table.setColumnWidth(0, song_width)
        self.lyrics_results_table.setColumnWidth(1, artist_width)
        self.lyrics_results_table.setColumnWidth(2, album_width)
        self.lyrics_results_table.setColumnWidth(3, duration_width)
        self.lyrics_results_table.setColumnWidth(4, source_width)

    def _render_lyrics_results_table(self, *, selected_key: str = "") -> None:
        row_count = len(self.lyrics_search_results) + (1 if self._lyrics_loading_more and self.lyrics_search_results else 0)
        self.lyrics_results_table.clearSpans()
        self.lyrics_results_table.setRowCount(row_count)
        self._resize_lyrics_results_columns()
        # Leave the font family unresolved so existing items inherit the table's live UI font.
        title_font = QFont()
        title_font.setBold(True)
        detail_font = QFont()
        detail_font.setPointSizeF(9.5)
        source_font = QFont(detail_font)
        source_font.setBold(True)
        selected_row = -1
        for row, candidate in enumerate(self.lyrics_search_results):
            duration_text = format_media_duration(candidate.duration_seconds) if candidate.duration_seconds else "-"
            items = [
                QTableWidgetItem(candidate.title or "-"),
                QTableWidgetItem(candidate.artist or "-"),
                QTableWidgetItem(candidate.album or "-"),
                QTableWidgetItem(duration_text),
                QTableWidgetItem(_t(candidate.provider_name)),
            ]
            for column, item in enumerate(items):
                item.setData(Qt.ItemDataRole.UserRole, row)
                if column < 3:
                    item.setToolTip(f"<qt>{escape(item.text())}</qt>")
                if column == 0:
                    item.setFont(title_font)
                if column == 3:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif column == 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setFont(source_font)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self.lyrics_results_table.setItem(row, column, item)
            if selected_key and candidate.key == selected_key:
                selected_row = row

        if self._lyrics_loading_more and self.lyrics_search_results:
            loading_row = len(self.lyrics_search_results)
            loading_item = QTableWidgetItem(_t("加载中..."))
            loading_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            loading_item.setFont(detail_font)
            loading_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.lyrics_results_table.setSpan(loading_row, 0, 1, self.lyrics_results_table.columnCount())
            self.lyrics_results_table.setItem(loading_row, 0, loading_item)

        if selected_row < 0 and self.lyrics_search_results:
            selected_row = 0
        if selected_row >= 0:
            self.lyrics_results_table.selectRow(selected_row)
            self._handle_lyrics_result_selected(selected_row, 0, -1, -1)

    def _maybe_load_more_lyrics_results(self) -> None:
        if not self.lyrics_has_more_results or self._lyrics_loading_more:
            return
        if self._search_task is not None and self._search_task.isRunning():
            return
        scrollbar = self.lyrics_results_table.verticalScrollBar()
        if scrollbar.maximum() <= 0:
            return
        if scrollbar.value() < scrollbar.maximum() - 12:
            return
        if not self.lyrics_search_keyword and not self.lyrics_search_artist:
            return
        if self.lyrics_pending_results:
            self._append_pending_lyrics_results()
            return
        self._start_lyrics_search(load_more=True)

    def _append_pending_lyrics_results(self) -> None:
        if not self.lyrics_pending_results:
            self.lyrics_has_more_results = bool(self.lyrics_next_provider_pages)
            return
        selected_key = self.lyrics_selected_candidate.key if self.lyrics_selected_candidate is not None else ""
        chunk = self.lyrics_pending_results[:DEFAULT_LYRICS_SEARCH_LIMIT]
        self.lyrics_pending_results = self.lyrics_pending_results[DEFAULT_LYRICS_SEARCH_LIMIT:]
        existing_keys = {candidate.key for candidate in self.lyrics_search_results}
        for candidate in chunk:
            if candidate.key not in existing_keys:
                self.lyrics_search_results.append(candidate)
                existing_keys.add(candidate.key)
        self.lyrics_has_more_results = bool(self.lyrics_pending_results or self.lyrics_next_provider_pages)
        self._render_lyrics_results_table(selected_key=selected_key)
        self._set_results_feedback()

    def _handle_lyrics_result_selected(
        self,
        current_row: int,
        current_column: int,
        previous_row: int,
        previous_column: int,
    ) -> None:
        _ = current_column, previous_row, previous_column
        if current_row < 0 or current_row >= len(self.lyrics_search_results):
            self.lyrics_selected_candidate = None
            self._refresh_lyrics_preview()
            return
        self.lyrics_selected_candidate = self.lyrics_search_results[current_row]
        self._ensure_selected_lyrics_loaded()
        self._refresh_lyrics_preview()

    def _refresh_lyrics_preview(self) -> None:
        candidate = self.lyrics_selected_candidate
        self._update_lyrics_language_combo_state(candidate)
        self.lyrics_preview_meta_label.setVisible(candidate is not None)
        self.lyrics_match_summary_label.setVisible(candidate is not None)
        if candidate is None:
            self.lyrics_preview_title_label.setText(_t("未选择歌曲"))
            self.lyrics_preview_meta_label.setText(_t("来源: -"))
            self.lyrics_match_summary_label.setText(_t("匹配字段: -"))
            self.lyrics_preview_hint_label.setText(_t("搜索后选择一首歌，即可查看逐行或按字的 LRC 预览。"))
            self.lyrics_preview_edit.clear()
            self._refresh_lyrics_import_button(None)
            return

        provider = _t(candidate.provider_name)
        self.lyrics_preview_title_label.setText(candidate.title or _t("未命名"))
        self.lyrics_preview_meta_label.setText(_t("歌手: {artist}    专辑: {album}    来源: {provider}").format(
            artist=candidate.artist or "-", album=candidate.album or "-", provider=provider,
        ))
        if candidate.load_error:
            self.lyrics_match_summary_label.setText(_t("歌词加载失败"))
            self.lyrics_preview_hint_label.setText(candidate.load_error)
            self._set_preview_text(candidate.load_error)
            self._refresh_lyrics_import_button(None)
            return

        scores = _t("匹配字段: {field}；歌名 {title:.0f} / 歌手 {artist:.0f} / 专辑 {album:.0f}").format(
            field=_t(candidate.match_source), title=candidate.title_score,
            artist=candidate.artist_score, album=candidate.album_score,
        )
        if not candidate.lyrics_loaded:
            self.lyrics_match_summary_label.setText(scores)
            self.lyrics_preview_hint_label.setText(_t("正在从 {provider} 加载歌词…").format(provider=provider))
            self._set_preview_text(_t("正在加载歌词…"))
            self._refresh_lyrics_import_button(None)
            return

        preview = self._build_current_lyrics_preview(candidate)
        self.lyrics_match_summary_label.setText(
            scores + _t(" / 歌词 {lyrics:.0f}").format(lyrics=candidate.lyrics_score)
        )
        self.lyrics_preview_hint_label.setText(self._build_lyrics_preview_hint(candidate, preview))
        self._set_preview_text(preview.text or _t("当前结果没有可显示的歌词。"))
        self._refresh_lyrics_import_button(preview)

    def _set_preview_text(self, text: str) -> None:
        # Replacing an unchanged document resets text selection and scrolling.
        if self.lyrics_preview_edit.toPlainText() != text:
            self.lyrics_preview_edit.setPlainText(text)

    def _build_current_lyrics_preview(self, candidate: LyricsSearchCandidate) -> LyricsPreview:
        return build_lyrics_preview(
            candidate,
            self._current_lyrics_preview_mode(),
            strip_intro_lines=self.lyrics_strip_intro_checkbox.isChecked(),
            language=self._current_lyrics_language(),
        )

    def _refresh_lyrics_import_button(self, preview: LyricsPreview | None) -> None:
        button = getattr(self, "import_lyrics_to_timing_button", None)
        if button is None:
            return
        has_lyrics = bool(preview is not None and preview.text.strip())
        button.setEnabled(has_lyrics)
        # The preview also shows loading and error messages; those are not lyrics to copy.
        self.copy_lyrics_button.setEnabled(has_lyrics)

    def _build_lyrics_preview_hint(self, candidate: LyricsSearchCandidate, preview: LyricsPreview) -> str:
        if candidate.provider_id == "utaten" and UTATEN_RUBY_MARKER in (preview.text or ""):
            return _t(
                "{provider} 提供带注音的无时间戳 LRC；"
                "导入打轴后会按 ruby 块自动连词、不会重新注音。"
            ).format(provider=_t(candidate.provider_name))
        if preview.timestamps_removed:
            return _t("已去掉时间戳，复制和导入打轴都不带时间。")
        if preview.used_synced_lyrics and preview.used_estimated_char_timing:
            return _t(
                "{provider} 提供了逐行同步歌词；当前“按字 LRC”是基于相邻行时间做的轻量估算，"
                "方便先预览卡拉 OK 节奏。"
            ).format(provider=_t(candidate.provider_name))
        if preview.used_synced_lyrics:
            return _t("{provider} 提供了同步歌词，当前优先显示这个来源的字幕。").format(provider=_t(candidate.provider_name))
        return _t("{provider} 当前只有纯文本歌词，暂时无法提供真实时间轴。").format(provider=_t(candidate.provider_name))

    def _copy_current_lyrics_preview(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        text = self.lyrics_preview_edit.toPlainText()
        clipboard.setText(text)
        if text:
            show_success(self.copy_lyrics_button)
        show_fluent_tooltip(
            _t("歌词已复制到剪切板"),
            parent=self.copy_lyrics_button,
            global_pos=self.copy_lyrics_button.mapToGlobal(self.copy_lyrics_button.rect().center()),
            duration=1600,
        )

    def _ensure_selected_lyrics_loaded(self) -> None:
        candidate = self.lyrics_selected_candidate
        if candidate is None or candidate.lyrics_loaded:
            return
        if self._fetch_task is not None and self._fetch_task.isRunning():
            return

        self._lyrics_loading_key = candidate.key

        def runner(logger: Callable[[str], None]) -> LyricsSearchCandidate:
            _ = logger
            return self._search_service.fetch_lyrics(candidate)

        task = self._register_task("_fetch_task", BackgroundTask(runner))
        task.task_succeeded.connect(self._finish_lyrics_fetch_success)
        task.task_failed.connect(self._finish_lyrics_fetch_failure)
        task.start()

    def _finish_lyrics_fetch_success(self, result: object) -> None:
        self._lyrics_loading_key = ""
        loaded_candidate = result if isinstance(result, LyricsSearchCandidate) else None
        if loaded_candidate is not None:
            for index, candidate in enumerate(self.lyrics_search_results):
                if candidate.key == loaded_candidate.key:
                    self.lyrics_search_results[index] = loaded_candidate
                    if self.lyrics_selected_candidate is not None and self.lyrics_selected_candidate.key == loaded_candidate.key:
                        self.lyrics_selected_candidate = loaded_candidate
                    break
        self._refresh_lyrics_preview()
        if self.lyrics_selected_candidate is not None and not self.lyrics_selected_candidate.lyrics_loaded:
            QTimer.singleShot(0, self._ensure_selected_lyrics_loaded)

    def _finish_lyrics_fetch_failure(self, message: str) -> None:
        failed_key = self._lyrics_loading_key
        self._lyrics_loading_key = ""
        for candidate in self.lyrics_search_results:
            if candidate.key == failed_key:
                candidate.load_error = message or _t("{provider} 歌词加载失败。").format(provider=_t(candidate.provider_name))
                if self.lyrics_selected_candidate is not None and self.lyrics_selected_candidate.key == failed_key:
                    self.lyrics_selected_candidate = candidate
                break
        self._refresh_lyrics_preview()
        if self.lyrics_selected_candidate is not None and not self.lyrics_selected_candidate.lyrics_loaded and not self.lyrics_selected_candidate.load_error:
            QTimer.singleShot(0, self._ensure_selected_lyrics_loaded)

    def _clear_lyrics_results(self) -> None:
        self.lyrics_search_results = []
        self.lyrics_pending_results = []
        self.lyrics_selected_candidate = None
        self.lyrics_next_provider_pages = {}
        self.lyrics_has_more_results = False
        self._lyrics_loading_more = False
        self._lyrics_loading_key = ""
        self.lyrics_results_table.clearContents()
        self.lyrics_results_table.setRowCount(0)
        self._summary_source = "还没有搜索结果。"
        self._refresh_search_feedback()
        self._refresh_lyrics_preview()

    def reset_workflow_state(self) -> None:
        if self.running_tasks():
            raise RuntimeError("lyrics search is busy")
        self.lyrics_keyword_edit.clear()
        self.lyrics_artist_edit.clear()
        self.lyrics_search_keyword = ""
        self.lyrics_search_artist = ""
        self._status_source = "不确定歌曲版本时，可选「聚合」，对照不同来源的歌手、专辑和时长。"
        self._clear_lyrics_results()

    def _restore_lyrics_preferences(self) -> None:
        saved_source_ids = tuple(str(item) for item in (self._host.settings.lyrics_source_ids or DEFAULT_LYRICS_PROVIDER_IDS) if str(item))
        if not saved_source_ids:
            saved_source_ids = DEFAULT_LYRICS_PROVIDER_IDS
        for index, (label, provider_ids) in enumerate(LYRICS_SOURCE_OPTIONS):
            if provider_ids == saved_source_ids:
                self.lyrics_source_combo.setCurrentIndex(index)
                break

        saved_preview_mode = str(self._host.settings.lyrics_preview_mode or LYRICS_PREVIEW_LINE)
        for index, (label, mode) in enumerate(LYRICS_PREVIEW_MODE_OPTIONS):
            if mode == saved_preview_mode:
                self.lyrics_preview_mode_combo.setCurrentIndex(index)
                break
        saved_language = str(self._host.settings.lyrics_language or LYRICS_LANGUAGE_ORIGINAL)
        for index, (label, value) in enumerate(LYRICS_LANGUAGE_OPTIONS):
            if value == saved_language:
                self.lyrics_language_combo.setCurrentIndex(index)
                break
        self.lyrics_strip_intro_checkbox.setChecked(bool(self._host.settings.lyrics_strip_intro_lines))
        self._sync_lyrics_artist_visibility()

    def _refresh_lyrics_source_guide(self) -> None:
        """随明暗主题调整页头链接的对比度，窄窗沿用标签自动换行。"""
        from krok_helper.theme_workbench import palette

        colors = palette()
        link_color = colors.accent_primary if colors.is_dark else colors.accent_pressed
        self.lyrics_source_guide.setText(
            f"<style>a {{ color: {link_color}; }}</style>"
            + _t("按用途选源&nbsp;&nbsp; {ruby} &nbsp;│&nbsp; {timed}。选歌后可在预览中核对注音和时间轴。").format(
                ruby='<a href="utaten">' + _t("日语注音 · UtaTen") + "</a>",
                timed='<a href="qm">' + _t("逐行时间轴 · QQ音乐") + "</a>",
            )
        )

    def _select_recommended_lyrics_source(self, provider_id: str) -> None:
        """快捷入口只切换下拉选项，沿用原有的来源偏好保存和歌手框联动。"""
        for index, (_, provider_ids) in enumerate(LYRICS_SOURCE_OPTIONS):
            if provider_ids == (provider_id,):
                self.lyrics_source_combo.setCurrentIndex(index)
                return

    def _current_lyrics_source_ids(self) -> tuple[str, ...]:
        return self.lyrics_source_combo.currentData() or DEFAULT_LYRICS_PROVIDER_IDS

    def _is_utaten_selected(self) -> bool:
        return self._current_lyrics_source_ids() == ("utaten",)

    def _current_lyrics_artist(self) -> str:
        """只有 UtaTen 使用独立歌手字段；其它来源永远忽略它。"""
        if not self._is_utaten_selected():
            return ""
        return self.lyrics_artist_edit.text().strip()

    def _sync_lyrics_artist_visibility(self, *_args) -> None:
        """UtaTen 才显示歌手输入框，切换来源时同步收起。"""
        visible = self._is_utaten_selected()
        self.lyrics_artist_edit.setVisible(visible)
        if visible:
            self.lyrics_keyword_edit.setPlaceholderText(_t("输入完整歌名（可含空格）"))
        else:
            self.lyrics_keyword_edit.setPlaceholderText(_t("例如：Recollect / Reweave / Redo / Realize（也可以把歌词文件拖到这里自动提取歌名）"))

    def _current_lyrics_preview_mode(self) -> str:
        return self.lyrics_preview_mode_combo.currentData() or LYRICS_PREVIEW_LINE

    def _current_lyrics_language(self) -> str:
        return self.lyrics_language_combo.currentData() or LYRICS_LANGUAGE_ORIGINAL

    def _update_lyrics_language_combo_state(self, candidate: LyricsSearchCandidate | None) -> None:
        combo = getattr(self, "lyrics_language_combo", None)
        if combo is None:
            return
        has_translation = bool(candidate is not None and candidate.has_translation)
        translation_index = next(
            (i for i, (_label, value) in enumerate(LYRICS_LANGUAGE_OPTIONS) if value == LYRICS_LANGUAGE_TRANSLATION),
            -1,
        )
        if translation_index >= 0:
            set_item_enabled = getattr(combo, "setItemEnabled", None)
            if callable(set_item_enabled):
                set_item_enabled(translation_index, has_translation)
            else:
                # Fallback for plain QComboBox / future swap.
                model = combo.model() if hasattr(combo, "model") else None
                item = model.item(translation_index) if model is not None and hasattr(model, "item") else None
                if item is not None:
                    flags = item.flags()
                    if has_translation:
                        item.setFlags(flags | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    else:
                        item.setFlags(flags & ~(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable))
        # If user has selected translation but the currently loaded song doesn't
        # have one, silently fall back to original *without* persisting, so the
        # saved preference is preserved for the next song that does have a
        # translation.
        if (
            candidate is not None
            and candidate.lyrics_loaded
            and not has_translation
            and self._current_lyrics_language() == LYRICS_LANGUAGE_TRANSLATION
        ):
            previous = self._restoring_preferences
            self._restoring_preferences = True
            try:
                for index, (_label, value) in enumerate(LYRICS_LANGUAGE_OPTIONS):
                    if value == LYRICS_LANGUAGE_ORIGINAL:
                        combo.setCurrentIndex(index)
                        break
            finally:
                self._restoring_preferences = previous

    def _persist_lyrics_preferences(self, *_args) -> None:
        if self._restoring_preferences:
            return
        source_ids = self._current_lyrics_source_ids()
        preview_mode = self._current_lyrics_preview_mode()
        language = self._current_lyrics_language()
        self._host.settings.lyrics_source_ids = tuple(source_ids)
        self._host.settings.lyrics_preview_mode = preview_mode
        self._host.settings.lyrics_language = language
        self._host.settings.lyrics_strip_intro_lines = self.lyrics_strip_intro_checkbox.isChecked()
        save_app_settings(self._host.settings)
