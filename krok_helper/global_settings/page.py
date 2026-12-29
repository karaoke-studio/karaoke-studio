"""全局设置与波形对齐设置两个对话框。

**这已经是独立对象**（不是 QWidget —— 它不常驻界面，只是按需搭对话框），
与外壳的往来全部经过构造时注入的 :class:`SettingsHost`。

设置的**读写生命周期**（``_load_settings_into_ui`` / ``_save_all_settings`` /
``set_ffmpeg_dir`` 这些）仍留在外壳：它们要把各页的设置接缝串起来，是外壳的活。
这里只负责「设置对话框」本身。
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Protocol, runtime_checkable

from PyQt6.QtCore import QEvent, QObject, QSignalBlocker, QThread, QTimer, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFontDatabase, QIcon, QPainter, QPixmap, QTextDocument
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QLabel,
    QListWidget,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    FluentIcon as FIF,
    HyperlinkCard,
    LineEdit as QLineEdit,
    Pivot,
    PushButton as QPushButton,
    PushSettingCard,
    ScrollArea as FluentScrollArea,
    RadioButton as QRadioButton,
    SettingCard,
    SettingCardGroup,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
)

from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu

from krok_helper.ui_motion import ActionButton, PrimaryActionButton, reveal_content, show_success
from krok_helper.config import (
    APP_LOGO_PATH,
    APP_TITLE,
    APP_VERSION,
    APP_WINDOW_TITLE,
    FFMPEG_DIR_PLACEHOLDER,
)
from krok_helper.errors import ProcessingError
from krok_helper.logging_config import get_active_log_dir
from krok_helper.localization import LocalizedText, language_options, localized_processing_message, tr
from krok_helper.media_tools_ui import MediaToolsController
from krok_helper.pipeline import (
    DEFAULT_MULTI_NAME_TEMPLATE,
    DEFAULT_OFF_NAME_TEMPLATE,
    DEFAULT_ON_NAME_TEMPLATE,
    OUTPUT_NAME_MODE_FIXED,
    OUTPUT_NAME_MODE_TEMPLATE,
    strip_multi_output_extension,
    validate_output_name_template,
)
from krok_helper.qfluent_compat import (
    dialog_actions,
    dialog_layout,
    vertical_scroll_area,
    ModelessDialog,
    ask_fluent_confirm,
    exec_modeless_dialog,
    show_fluent_error,
    show_fluent_info,
)
from krok_helper.settings import (
    AI_SEPARATION_TIMEOUT_MINUTES,
    DEFAULT_UI_ACCENT,
    normalize_ui_accent,
    import_legacy_sug_settings,
    save_app_settings,
    sync_baseline_field,
    write_appearance_settings,
)
from krok_helper.ui_kit import StyledComboBox, select_color, settings_card
from krok_helper.updater import ensure_updater_settings
from krok_helper.updater.dialogs import UpdateSourceOrderDialog
from krok_helper.updater.progress_text import localized_update_text
from krok_helper.updater.settings import UpdaterSettings
from krok_helper.updater.sources import SOURCE_LABELS, normalize_order

__all__ = [
    "SettingsDialogs",
    "SettingsHost",
    "add_setting_card_actions",
    "build_settings_tab_page",
    "relax_setting_card_height",
]


@runtime_checkable
class SettingsHost(Protocol):
    """设置对话框需要外壳提供的能力。

    分两组。前一组是普通的宿主服务；后一组是**波形对齐页的设置片段** ——
    对话框目前直接读写对齐页的状态，等对齐页也对象化之后，这一组应当收敛成
    "向对齐页要一段设置界面"，而不是隔空改它的属性。分组写在这里，是为了让
    那笔欠账看得见。
    """

    # ── 普通宿主服务 ──
    settings: object

    def set_ui_language(self, code: str) -> None: ...

    def set_ui_font_family(self, family: str) -> None: ...

    def set_bilibili_publish_visible(self, visible: bool) -> None: ...

    def set_ffmpeg_dir(self, path: Path | None) -> None: ...

    def sync_ffmpeg_labels(self) -> None: ...

    def sync_lyrics_timing_host_paths(self) -> None: ...

    def reload_lyrics_timing_settings(self) -> bool: ...

    def install_single_click_combo_behavior(self, combo: object) -> None: ...

    def start_workbench_update_check(
        self,
        *,
        manual: bool,
        updater_settings=None,
        status_label=None,
        trigger_button=None,
    ) -> None:
        """跑一次更新检查。手动触发时会把状态标签与触发按钮交给它自己管。"""
        ...

    #: 命名模板与输出模式 —— 设置的读写生命周期留在外壳，这里读它、写回它。
    output_name_mode_value: str
    on_name_template_value: str
    off_name_template_value: str
    ffmpeg_dir_text: str

    def build_alignment_settings_fragment(self, parent: QWidget | None = None) -> QWidget:
        """向对齐页要一段设置界面。

        以前这里是九项穿透（模板值、输出目录、连 ``align_video_zone`` 那张
        drop card 都直接摸），对话框等于在远程操作另一页的内部状态。现在只要
        一块填好值的 ``QWidget``，怎么排布、怎么校验都归它自己。
        """
        ...

    def collect_page_settings(self) -> None:
        """写盘前让外壳把各页当前的设置收进 ``settings`` —— 收谁是外壳的事。"""
        ...


def relax_setting_card_height(
    card: SettingCard,
    *,
    available_width: int = 0,
    min_content_lines: int = 0,
) -> None:
    """让 ``SettingCard`` 的说明文字换行，并把卡片撑到能放下的真实高度。

    ``SettingCardGroup`` 内部的 ExpandLayout 只按卡片**当前**高度垂直堆叠，
    不做宽度→高度协商；而且卡片构造时给 hBoxLayout 设的整体 AlignVCenter
    会把文字列高度锁死在 sizeHint（单行说明）。因此这里显式完成三件事：
    清掉构造时的 addStretch(1) 让文字列独占剩余宽度、按换行结果给
    contentLabel 写 minimumHeight、再按内容总高把卡片高度写死。
    对话框显示后可用真实卡宽再调一次以修正估算误差。
    """
    card.titleLabel.setWordWrap(True)
    card.contentLabel.setWordWrap(True)
    layout = card.hBoxLayout
    for index in range(layout.count()):
        item = layout.itemAt(index)
        spacer = item.spacerItem() if item is not None else None
        if spacer is not None and spacer.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding:
            layout.setStretch(index, 0)
    layout.setStretchFactor(card.vBoxLayout, 1)
    # vBox 里 title/content 构造时带 AlignLeft：label 不拉伸、宽度被锁在
    # sizeHint（约 30 字符），实际换行宽度远窄于文字列宽。清成 0 让 label
    # 填满文字列，换行位置才与测量一致。
    for index in range(card.vBoxLayout.count()):
        item = card.vBoxLayout.itemAt(index)
        if item is not None:
            item.setAlignment(Qt.AlignmentFlag(0))
    width = available_width or card.width()
    if width > 0:
        card.resize(width, card.height())
        layout.activate()
    text_width = max(card.vBoxLayout.geometry().width(), 40)
    # QLabel.heightForWidth 对 CJK 换行会低估；QLabel 渲染 wordWrap 文本走
    # 的就是 QTextDocument（含默认 4px documentMargin），直接用它量才精确。
    document = QTextDocument()
    document.setDocumentMargin(4)
    document.setDefaultFont(card.contentLabel.font())
    document.setPlainText(card.contentLabel.text())
    document.setTextWidth(text_width)
    content_height = math.ceil(document.size().height())
    if min_content_lines > 0:
        content_height = max(
            content_height,
            card.contentLabel.fontMetrics().height() * min_content_lines,
        )
    card.contentLabel.setMinimumHeight(content_height)
    # QLabel.heightForWidth 会被自身 minimumHeight 托底：构造期卡宽很窄时
    # 标题被量成多行并写进最小高度，之后再按真实宽度量也降不下来，标题行
    # 被撑高、说明文字被挤到卡片底部。量之前先清掉上一次写入的值。
    card.titleLabel.setMinimumHeight(0)
    title_height = max(card.titleLabel.fontMetrics().height(), card.titleLabel.heightForWidth(text_width))
    card.titleLabel.setMinimumHeight(title_height)
    block_height = title_height + content_height
    card.setFixedHeight(max(70 if card.contentLabel.text() else 50, block_height + 24))


def add_setting_card_actions(card: SettingCard, *widgets: QWidget, spacing: int = 8) -> None:
    """把一组控件依次挂到 ``SettingCard`` 右侧（右对齐，末尾补 16px 内边距）。"""
    for widget in widgets:
        card.hBoxLayout.addWidget(widget, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(spacing)
    if widgets:
        card.hBoxLayout.addSpacing(max(0, 16 - spacing))


def build_settings_tab_page(parent: QWidget, groups: list[SettingCardGroup]) -> FluentScrollArea:
    """把若干 ``SettingCardGroup`` 装进一个透明背景的纵向 Fluent 滚动页。"""
    page = vertical_scroll_area(parent)
    content = QWidget(page.viewport())
    layout = QVBoxLayout(content)
    layout.setContentsMargins(2, 8, 10, 4)
    layout.setSpacing(18)
    for group in groups:
        layout.addWidget(group)
    layout.addStretch(1)
    page.setWidget(content)
    return page


def _t(source: str, /, **fields) -> LocalizedText:
    return LocalizedText("Settings", source, **fields)


def set_update_status(label: QLabel, source: str, **values) -> None:
    """Store the live update message so an open settings window can retranslate it."""
    text = tr("Shell", source).format(**values)
    label.setProperty("workbenchUpdateStatus", (source, values, text))
    label.setText(text)


class _SettingsDialog(ModelessDialog):
    """Keep window geometry stable while the heading and actions ease in."""

    entry_widgets: tuple[QWidget, ...] = ()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not event.spontaneous():
            reveal_content(*self.entry_widgets, duration=160, scale_from=0.975)


class _DialogTexts:
    """Keep original captions for this dialog's static controls only."""

    def __init__(self, *widgets) -> None:
        self.captions = [(widget, widget.text()) for widget in widgets]

    def refresh(self) -> None:
        for widget, source in self.captions:
            widget.setText(_t(source))


class _StatusText:
    """Retain the message template while a settings-owned status is displayed."""

    def __init__(self, label: QLabel) -> None:
        self.label = label
        self.source = ""
        self.values = {}
        self.displayed = ""

    def set(self, source: str, **values) -> None:
        self.source, self.values = source, values
        rendered = _t(source)
        if values:
            rendered = rendered.format(**{key: value() if callable(value) else value
                                          for key, value in values.items()})
        self.displayed = rendered
        self.label.setText(self.displayed)

    def refresh(self) -> None:
        # The update checker can take ownership of the same status label.
        if self.source and self.label.text() == self.displayed:
            self.set(self.source, **self.values)


class _CardLayoutRefit(QObject):
    def __init__(self, stack, refit) -> None:
        super().__init__(stack)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(refit)
        stack.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange):
            self.timer.start(0)
        return False


class _InterfaceFontMenu(ComboBoxMenu):
    """Font names never have icons. Size the menu once after adding all rows."""

    def _hasItemIcon(self) -> bool:
        return False

    def addAction(self, action) -> None:
        # ComboBox calls setMaxVisibleItems after filling the menu, which
        # sizes both view and menu. Skip the per-item scan of every prior row.
        create_item = getattr(self, "_createActionItem", None)
        if callable(create_item) and isinstance(self.view, QListWidget):
            QListWidget.addItem(self.view, create_item(action))
        else:
            super().addAction(action)


class _InterfaceFontCombo(ComboBox):
    """Keep the selector compact while allowing the installed font list to scroll."""

    def __init__(self, family: str, parent: QWidget) -> None:
        super().__init__(parent)
        from krok_helper.theme_workbench import style_combo_box

        style_combo_box(self)
        self.setFixedWidth(226)
        self.setMaxVisibleItems(12)
        self.setObjectName("WorkbenchFontCombo")
        self.addItem("", userData="")
        self._families_by_name = {}
        for name in QFontDatabase.families():
            if QFontDatabase.isSmoothlyScalable(name) and not QFontDatabase.isPrivateFamily(name):
                self._families_by_name[name.casefold()] = name
                self.addItem(name, userData=name)
        self._missing_family = ""
        self.select_family(family)

    def _createComboMenu(self):
        return _InterfaceFontMenu(self)

    def select_family(self, family: str) -> None:
        family = self._families_by_name.get(family.casefold(), family)
        with QSignalBlocker(self):
            if self._missing_family and self._missing_family != family:
                self.removeItem(self.findData(self._missing_family))
                self._missing_family = ""
            index = self.findData(family)
            if index < 0:
                self._missing_family = family
                self.addItem(_t("{family}（不可用）", family=family), userData=family)
                index = self.count() - 1
                self.setItemEnabled(index, False)
            self.setCurrentIndex(index)

    def retranslate(self) -> None:
        self.setAccessibleName(_t("界面字体"))
        self.setItemText(0, _t("跟随界面语言"))
        if self._missing_family:
            self.setItemText(self.findData(self._missing_family),
                             _t("{family}（不可用）", family=self._missing_family))

    def setText(self, text: str) -> None:
        self.setToolTip(text)
        self.setAccessibleDescription(text)
        super().setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width() - 42))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "items"):
            self.setText(self.currentText())


class _AccentCombo(StyledComboBox):
    _options = (("凛红", "red"), ("海蓝", "blue"), ("藤紫", "violet"), ("薄荷", "mint"), ("琥珀", "amber"))

    def __init__(self, key: str, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("WorkbenchAccentCombo")
        self.setFixedWidth(150)
        for label, value in self._options:
            self.addItem(_t(label), self._swatch(value), userData=value)
        key = normalize_ui_accent(key)
        if key.startswith("#"):
            self.select_custom(key)
        else:
            self.setCurrentIndex(self.findData(key))

    @staticmethod
    def _swatch(key: str) -> QIcon:
        from krok_helper.theme_workbench import scheme_for_accent

        pixmap = QPixmap(40, 40)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(128, 128, 128, 120))
        painter.setBrush(QColor(key if key.startswith("#") else scheme_for_accent(key).light.primary))
        painter.drawEllipse(3, 3, 34, 34)
        painter.end()
        return QIcon(pixmap)

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        super().setCurrentIndex(index)
        if 0 <= index < self.count():
            self.setIcon(self.itemIcon(index))

    def select_custom(self, key: str) -> None:
        with QSignalBlocker(self):
            if self.count() > len(self._options):
                self.removeItem(len(self._options))
            self.addItem(key.upper(), self._swatch(key), userData=key)
            self.setCurrentIndex(self.count() - 1)

    def retranslate(self) -> None:
        self.setAccessibleName(_t("界面配色"))
        with QSignalBlocker(self):
            for i, (label, _) in enumerate(self._options):
                self.setItemText(i, _t(label))


class _ThemeWrite(QThread):
    """The worker owns a copy of the changed keys, never the live settings."""

    def __init__(self, changes: dict[str, str]) -> None:
        super().__init__(QApplication.instance())
        self.changes = changes.copy()
        self.saved = False

    def run(self) -> None:
        try:
            write_appearance_settings(self.changes)
            self.saved = True
        except Exception:
            logging.getLogger(__name__).warning("保存界面主题设置失败", exc_info=True)


class _ThemeSaveQueue(QObject):
    """One in-flight write and one latest choice, owned by the workbench."""

    def __init__(self, host: SettingsHost, parent: QObject) -> None:
        super().__init__(parent)
        self._host = host
        self._pending: dict[str, str] = {}
        self._worker: _ThemeWrite | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self._start)
        QApplication.instance().aboutToQuit.connect(self.flush)

    def request(self, value: str, *, field: str = "ui_theme") -> None:
        if value != getattr(self._host.settings, field):
            setattr(self._host.settings, field, value)
            self._pending[field] = value
            self._timer.start()

    def _start(self) -> None:
        if self._worker is not None or not self._pending:
            return
        task = self._worker = _ThemeWrite(self._pending)
        task.finished.connect(self._finished)
        task.finished.connect(task.deleteLater)
        task.start()

    def _finished(self) -> None:
        task = self._worker
        if task is None or task is not self.sender():
            return  # Already drained on shutdown.
        self._worker = None
        newer = self._pending != task.changes
        if task.saved:
            self._mark_saved(task.changes)
        if newer and not self._timer.isActive():
            self._start()

    def _mark_saved(self, changes: dict[str, str]) -> None:
        for field, value in changes.items():
            if self._pending.get(field) == value:
                del self._pending[field]
                if getattr(self._host.settings, field) == value:
                    sync_baseline_field(self._host.settings, field)
        if not self._pending:
            self._timer.stop()

    def flush(self) -> None:
        """Drain before Qt stops delivering timers and queued finished signals."""
        self._timer.stop()
        task = self._worker
        if task is not None:
            task.wait()
            self._worker = None
            if task.saved:
                self._mark_saved(task.changes)
        if self._pending:
            changes = self._pending.copy()
            try:
                write_appearance_settings(changes)
            except Exception:
                logging.getLogger(__name__).warning("退出前保存界面主题设置失败", exc_info=True)
            else:
                self._mark_saved(changes)


class SettingsDialogs(QObject):
    """按需搭建并弹出两个设置对话框。

    是 ``QObject`` 而不是普通对象：主题预览要用 ``schedule_theme_refresh`` 挂一个
    ``QTimer(self)``，Qt 的这类管道都要求宿主是 QObject。以前 ``self`` 是主窗口，
    天然满足；对象化之后如果只是个普通对象，换主题会在信号槽里静默抛 TypeError ——
    表现就是"选了主题没反应"。
    """

    source_order_saved = pyqtSignal(list)
    ui_font_family_changed = pyqtSignal(str)
    _language_changed = pyqtSignal()
    _appearance_changed = pyqtSignal(str, str)

    def retranslate_ui(self) -> None:
        self._language_changed.emit()

    def __init__(self, *, host: SettingsHost, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self._theme_saves = _ThemeSaveQueue(host, self)
        #: 对话框的父窗口，只用于定位与继承图标 —— 和 ``host`` 分开传，
        #: 这样 ``SettingsHost`` 不必顺带要求"你还得是个 QWidget"。
        self._parent = parent
        self._feedback = None
        #: 诊断包按钮卡与它的后台任务；任务进行中要一直持有引用，否则
        #: QThread 可能在运行期间被回收（见 generate_diagnostics_bundle）。
        self._diagnostics_card = None
        self._diagnostics_task = None
        self._media_tools = MediaToolsController(
            parent,
            directory=lambda: self._host.ffmpeg_dir_text,
            apply_directory=self._apply_media_tools_directory,
        )

    def flush_theme_save(self) -> None:
        self._theme_saves.flush()

    def open_feedback(self) -> None:
        from krok_helper.global_settings.feedback_dialog import FeedbackDialog

        if self._feedback is None:
            self._feedback = FeedbackDialog(self._parent, ffmpeg_directory=lambda: self._host.ffmpeg_dir_text)
            self._language_changed.connect(self._feedback.retranslate_ui)
        self._feedback.show()
        self._feedback.raise_()
        self._feedback.activateWindow()

    def _apply_media_tools_directory(self, path: Path) -> None:
        previous = self._host.settings.ffmpeg_dir
        self._host.settings.ffmpeg_dir = str(path)
        try:
            save_app_settings(self._host.settings)
        except Exception:
            self._host.settings.ffmpeg_dir = previous
            raise
        self._host.set_ffmpeg_dir(path)

    def media_tools_busy(self) -> bool:
        return self._media_tools.is_busy()

    def _forget_diagnostics_task(self, task) -> None:
        if self._diagnostics_task is task:
            self._diagnostics_task = None

    def _set_diagnostics_bundle_busy(self, busy: bool) -> None:
        card = self._diagnostics_card
        try:
            card.setEnabled(not busy)
        except (AttributeError, RuntimeError):
            pass

    def _parent_alive(self) -> bool:
        """False once Qt deleted the dialog parent.

        诊断包在后台线程里生成，用户完全可以在写盘期间关掉全局设置；此时
        父窗口可能已被销毁，再拿它弹提示会抛 ``RuntimeError``。
        """

        parent = self._parent
        if parent is None:
            return True
        from PyQt6 import sip

        return not sip.isdeleted(parent)

    def _on_diagnostics_bundle_ready(self, result) -> None:
        self._set_diagnostics_bundle_busy(False)
        path = getattr(result, "path", None)
        show_message = self._parent_alive()
        if path is None:
            if show_message:
                show_fluent_error(
                    self._parent,
                    _t("生成诊断包失败：{error}", error="unknown"),
                )
            return
        if show_message:
            problems = len(getattr(result, "errors", ()) or ())
            shorts = len(getattr(result, "notes", ()) or ())
            if problems or shorts:
                # A bundle can succeed while individual files were missing,
                # truncated or empty; say so instead of a bare "created".
                show_fluent_info(
                    self._parent,
                    _t(
                        "诊断包已生成：{path}\n收集问题 {errors} 条、缺失或截断 {notes} 条，详见 collection-errors.txt。",
                        path=path,
                        errors=problems,
                        notes=shorts,
                    ),
                )
            else:
                show_fluent_info(
                    self._parent,
                    _t("诊断包已生成：{path}", path=path),
                )
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))

    def _on_diagnostics_bundle_failed(self, message: str) -> None:
        self._set_diagnostics_bundle_busy(False)
        if self._parent_alive():
            show_fluent_error(
                self._parent,
                _t("生成诊断包失败：{error}", error=message),
            )

    @staticmethod
    def _settings_header(
        dialog: _SettingsDialog, outer: QVBoxLayout, title: str,
    ) -> tuple[SubtitleLabel, QPushButton, QPushButton]:
        from krok_helper.theme_workbench import style_primary_button

        heading = SubtitleLabel(title, dialog)
        save_button = PrimaryActionButton(FIF.SAVE, "保存设置", dialog)
        style_primary_button(save_button)
        close_button = ActionButton("关闭", dialog)
        close_button.clicked.connect(dialog.close)
        dialog.entry_widgets = (heading, save_button, close_button)
        outer.addLayout(dialog_actions(save_button, close_button, leading=heading))
        return dialog.entry_widgets

    def open_page_settings(self, context: str) -> None:
        dialog = _SettingsDialog(self._parent)
        title = "波形对齐设置" if context == "align" else "Hi-Res 生成设置"
        dialog.setWindowTitle(f"{APP_TITLE} - {title}")
        dialog.resize(860, 540)

        outer = dialog_layout(dialog, spacing=8)
        heading, save_button, close_button = self._settings_header(dialog, outer, title)
        scroll = vertical_scroll_area(dialog)
        content = QWidget(scroll.viewport())
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        shell = QVBoxLayout(content)
        shell.setContentsMargins(2, 8, 10, 4)
        shell.setSpacing(18)

        status_label = QLabel("")
        from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
        _wb_th(status_label, lambda: f'font-size: 9pt; color: {_wb_pal().text_hint};')
        status = _StatusText(status_label)
        static_widgets = [heading]

        alignment_fragment = None
        if context == "align":
            # 界面由对齐页自己提供，这里只负责摆进版式、保存时叫它一声。
            alignment_fragment = self._host.build_alignment_settings_fragment(dialog)
            shell.addWidget(alignment_fragment)
        else:
            naming_title = StrongBodyLabel("分别导出")
            naming_panel, naming_layout = settings_card(naming_title)
            mode_group = QButtonGroup(dialog)
            fixed_radio = QRadioButton("默认命名: on_vocal.mkv / off_vocal.mkv")
            template_radio = QRadioButton("自定义模板: 使用你自己的命名样式")
            mode_group.addButton(fixed_radio)
            mode_group.addButton(template_radio)
            if self._host.output_name_mode_value == OUTPUT_NAME_MODE_TEMPLATE:
                template_radio.setChecked(True)
            else:
                fixed_radio.setChecked(True)
            from krok_helper.theme_workbench import style_inset_edit

            on_template_edit = QLineEdit(dialog)
            style_inset_edit(on_template_edit)
            on_template_edit.setText(self._host.on_name_template_value)
            off_template_edit = QLineEdit(dialog)
            style_inset_edit(off_template_edit)
            off_template_edit.setText(self._host.off_name_template_value)

            def sync_template_enabled() -> None:
                enabled = template_radio.isChecked()
                on_template_edit.setEnabled(enabled)
                off_template_edit.setEnabled(enabled)

            fixed_radio.toggled.connect(lambda _checked: sync_template_enabled())
            template_radio.toggled.connect(lambda _checked: sync_template_enabled())
            sync_template_enabled()

            naming_help_1 = QLabel(
                "支持占位符 {video_name} 和 {audio_name}（这条音频自己的文件名）。"
                "不用写 .mkv。示例: {video_name}_karaoke_on"
            )
            naming_help_1.setWordWrap(True)
            from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
            _wb_th(naming_help_1, lambda: f'font-size: 9pt; color: {_wb_pal().text_hint};')
            naming_help_2 = QLabel(
                "默认: 原唱 on_vocal.mkv；伴奏 off_vocal.mkv。\n"
                "放多条伴奏时每条各出一个视频：模板里写了 {audio_name} 就按你写的位置放，"
                "没写则自动在末尾补上音频文件名以免重名。"
            )
            naming_help_2.setWordWrap(True)
            from krok_helper.theme_workbench import palette as _wb_pal, themed as _wb_th
            _wb_th(naming_help_2, lambda: f'font-size: 9pt; color: {_wb_pal().text_hint};')
            naming_layout.addWidget(fixed_radio, 1, 1)
            naming_layout.addWidget(template_radio, 2, 1)
            on_label = QLabel("原唱模板")
            off_label = QLabel("伴奏模板")
            naming_layout.addWidget(on_label, 3, 0)
            naming_layout.addWidget(on_template_edit, 3, 1)
            naming_layout.addWidget(off_label, 4, 0)
            naming_layout.addWidget(off_template_edit, 4, 1)
            naming_layout.addWidget(naming_help_1, 5, 1)
            naming_layout.addWidget(naming_help_2, 6, 1)
            shell.addWidget(naming_panel)
            static_widgets.extend((naming_title, fixed_radio, template_radio, on_label,
                                   off_label, naming_help_1, naming_help_2))
            multi_title = StrongBodyLabel("多音轨导出")
            multi_panel, multi_layout = settings_card(multi_title)
            multi_label = QLabel("多音轨模板")
            multi_template_edit = QLineEdit(dialog)
            multi_label.setBuddy(multi_template_edit)
            multi_template_edit.setObjectName("MultiTrackTemplate")
            style_inset_edit(multi_template_edit)
            multi_template_edit.setText(self._host.settings.multi_name_template)
            multi_template_edit.setPlaceholderText(DEFAULT_MULTI_NAME_TEMPLATE)
            multi_help = QLabel("多音轨 MKV 和 MP4 共用此模板，自动添加扩展名。仅支持 {video_name}，留空恢复默认。")
            multi_help.setWordWrap(True)
            _wb_th(multi_help, lambda: f'font-size: 9pt; color: {_wb_pal().text_hint};')
            multi_layout.addWidget(multi_label, 1, 0)
            multi_layout.addWidget(multi_template_edit, 1, 1)
            multi_layout.addWidget(multi_help, 2, 1)
            shell.addWidget(multi_panel)
            static_widgets.extend((multi_title, multi_label, multi_help))

        shell.addStretch(1)
        outer.addWidget(status_label)

        def save_settings_from_dialog() -> None:
            try:
                mode = self._host.output_name_mode_value
                on_template = self._host.on_name_template_value
                off_template = self._host.off_name_template_value
                if alignment_fragment is not None:
                    # 对齐那一页的校验与写回都归它自己，不合法照样抛 ProcessingError。
                    alignment_fragment.apply()
                else:
                    mode = OUTPUT_NAME_MODE_TEMPLATE if template_radio.isChecked() else OUTPUT_NAME_MODE_FIXED
                    # 仅在选择「自定义模板」时才采用对话框里填写的模板；保存为「默认命名」
                    # 时保持既有的已校验模板值不变，避免未经路径合法性校验的输入被写入 settings。
                    if mode == OUTPUT_NAME_MODE_TEMPLATE:
                        on_template = on_template_edit.text().strip() or DEFAULT_ON_NAME_TEMPLATE
                        off_template = off_template_edit.text().strip() or DEFAULT_OFF_NAME_TEMPLATE

                saved_path = self._save_settings_payload(
                    output_name_mode=mode,
                    on_template=on_template,
                    off_template=off_template,
                    multi_template=multi_template_edit.text() if alignment_fragment is None else None,
                    ffmpeg_dir_text=self._host.ffmpeg_dir_text,
                )
            except ProcessingError as exc:
                show_fluent_error(dialog, localized_processing_message(exc))
                return

            status.set("设置已保存到本地。")
            show_success(save_button)
            show_fluent_info(dialog, _t("设置已保存：\n{path}", path=saved_path))

        save_button.clicked.connect(save_settings_from_dialog)
        captions = _DialogTexts(*static_widgets, save_button, close_button)

        def refresh() -> None:
            captions.refresh()
            status.refresh()
            dialog.setWindowTitle(f"{APP_TITLE} - {_t(title)}")

        def dispose() -> None:
            self._language_changed.disconnect(refresh)
            dialog.deleteLater()

        refresh()
        self._language_changed.connect(refresh)
        dialog.finished.connect(dispose)
        dialog.exec()

    def _choose_ffmpeg_for_dialog(self, parent: QWidget, target: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(parent, _t("选择 ffmpeg 所在目录"))
        if path:
            target.setText(path)

    def _import_legacy_sug_for_dialog(self, parent: QWidget) -> None:
        path = QFileDialog.getExistingDirectory(
            parent, _t("选择旧版 StrangeUtaGame 数据目录（含 config.json / dictionary.json 等）")
        )
        if not path:
            return
        src = Path(path)
        # 二次确认（主 config 是覆盖，词典/演唱者是合并）
        if not ask_fluent_confirm(
            parent,
            _t("将从该目录导入旧版 SUG 数据到工作台：\n\n"
            "  {src}\n\n"
            "• 主配置：未知项会被忽略，缺失项使用默认值，整体覆盖现有配置\n"
            "• 词典 / 演唱者：按名称合并，工作台已有的同名条目优先保留\n"
            "• 网络词典缓存：整体覆盖\n\n"
            "是否继续？").format(src=src),
            yes_text=_t("导入"),
        ):
            return

        try:
            report = import_legacy_sug_settings(src, self._host.settings)
            save_app_settings(self._host.settings)
        except Exception as exc:
            show_fluent_info(parent, _t("导入失败：\n{error}", error=exc))
            return

        applied_immediately = False
        if report["imported"]:
            applied_immediately = self._host.reload_lyrics_timing_settings()

        lines: list[str] = []
        if report["imported"]:
            lines.append(_t("已导入：{items}").format(items=_t("、").join(report["imported"])))
        if report["missing"]:
            lines.append(_t("未找到（已跳过）：{items}").format(items=_t("、").join(report["missing"])))
        if report["added_dict_entries"]:
            lines.append(_t("词典新增条目：{count}").format(count=report["added_dict_entries"]))
        if report["added_singers"]:
            lines.append(_t("演唱者新增：{count}").format(count=report["added_singers"]))
        if report["skipped_unknown_keys"]:
            unknown = report["skipped_unknown_keys"]
            sample = _t("、").join(unknown[:5])
            extra = _t("…（共 {count} 个）").format(count=len(unknown)) if len(unknown) > 5 else ""
            lines.append(_t("主配置忽略未知项：{items}").format(items=sample + extra))
        if report["errors"]:
            lines.append(_t("以下文件解析失败：{items}").format(items=_t("、").join(name for name, _ in report["errors"])))
        if not lines:
            lines.append(_t("该目录下未找到任何可导入的 SUG 数据文件。"))
        elif report["imported"]:
            lines.append("")
            if applied_immediately:
                lines.append(_t("已立即应用到打轴模块，无需重启工作台。"))
            else:
                lines.append(_t("导入已保存；打轴模块热刷新失败，重启工作台后即可生效。"))

        show_fluent_info(parent, "\n".join(lines))

    def open_global_settings(self) -> None:
        updater_settings = ensure_updater_settings(self._host.settings)
        dialog = _SettingsDialog(self._parent)
        dialog.setWindowTitle(f"{APP_TITLE} - 全局设置")
        dialog.resize(880, 640)
        dialog.setMinimumSize(820, 560)

        from krok_helper.theme_workbench import style_inset_edit

        outer = dialog_layout(dialog, spacing=8)
        heading, save_button, close_button = self._settings_header(dialog, outer, "全局设置")
        heading.setObjectName("GlobalSettingsTitle")

        pivot = Pivot(dialog)
        outer.addWidget(pivot)

        settings_stack = QStackedWidget(dialog)
        outer.addWidget(settings_stack, 1)

        # Parent cards under their final viewport from the start. Moving a
        # populated group twice would propagate font, palette and style events
        # through every label and control each time.
        tools_page, ui_page, network_page, about_page = (
            build_settings_tab_page(settings_stack, []) for _ in range(4)
        )
        for page in (tools_page, ui_page, network_page, about_page):
            settings_stack.addWidget(page)

        def add_group(page, title):
            content = page.widget()
            group = SettingCardGroup(title, content)
            content.layout().insertWidget(content.layout().count() - 1, group)
            return group

        # ── 界面 → 主题 ────────────────────────────────────────────────
        # 实时预览：变更 ComboBox 后延迟推 ``theme.mode``。不能在
        # currentIndexChanged 同步链里直接切主题，因为此时 qfluentwidgets 的
        # 下拉 popup 可能还没收尾，直接刷新样式容易和 popup
        # 销毁/重绘撞 native crash。
        from krok_helper.theme_workbench import apply_appearance, schedule_theme_refresh, scheme_for_accent
        from krok_helper.settings import (
            UI_THEME_AUTO as _T_AUTO,
            UI_THEME_LIGHT as _T_LIGHT,
            UI_THEME_DARK as _T_DARK,
        )

        theme_group = add_group(ui_page, "外观")
        theme_card = SettingCard(
            FIF.PALETTE,
            "界面主题",
            "自动跟随系统在 Win10/Win11 上均生效；强制浅色 / 深色会覆盖系统 Mica 材质。",
            theme_group,
        )
        theme_combo = StyledComboBox(theme_card)
        _theme_options = [("跟随系统", _T_AUTO), ("浅色", _T_LIGHT), ("深色", _T_DARK)]
        theme_combo.setObjectName("WorkbenchThemeCombo")
        for label, key in _theme_options:
            theme_combo.addItem(label, userData=key)
        theme_combo.setCurrentIndex(max(0, theme_combo.findData(self._host.settings.ui_theme)))
        theme_combo.setMinimumWidth(150)
        self._host.install_single_click_combo_behavior(theme_combo)
        add_setting_card_actions(theme_card, theme_combo)
        theme_group.addSettingCard(theme_card)

        accent_card = SettingCard(
            FIF.BRUSH,
            "界面配色",
            "按钮和选中项会随明暗模式调整色调，不影响字幕颜色。",
            theme_group,
        )
        accent_combo = _AccentCombo(getattr(self._host.settings, "ui_accent", DEFAULT_UI_ACCENT), accent_card)
        self._host.install_single_click_combo_behavior(accent_combo)
        custom_accent = ActionButton("自选颜色", accent_card)
        custom_accent.setObjectName("WorkbenchCustomAccent")
        add_setting_card_actions(accent_card, accent_combo, custom_accent)
        theme_group.addSettingCard(accent_card)

        def sync_appearance(field: str, value: str) -> None:
            combo = theme_combo if field == "ui_theme" else accent_combo
            if combo.currentData() == value:
                return
            with QSignalBlocker(combo):
                if value.startswith("#"):
                    accent_combo.select_custom(value)
                else:
                    combo.setCurrentIndex(combo.findData(value))

        def preview(field: str, value: str) -> None:
            self._theme_saves.request(value, field=field)
            self._appearance_changed.emit(field, value)
            schedule_theme_refresh(
                self,
                lambda: apply_appearance(self._host.settings),
                timer_attr="_global_settings_theme_preview_timer",
            )

        def choose_accent() -> None:
            key = accent_combo.currentData()
            initial = key if key.startswith("#") else scheme_for_accent(key).light.primary
            color = select_color(QColor(initial), dialog, _t("自选颜色"), rgb_only=True)
            if color.isValid():
                accent_combo.select_custom(color.name())
                preview("ui_accent", color.name())

        custom_accent.clicked.connect(choose_accent)
        theme_combo.currentIndexChanged.connect(lambda _: preview("ui_theme", theme_combo.currentData()))
        accent_combo.currentIndexChanged.connect(lambda _: preview("ui_accent", accent_combo.currentData()))

        language_card = SettingCard(FIF.LANGUAGE, "界面语言", "同步切换工作台和歌词打轴的界面语言。", theme_group)
        language_combo = StyledComboBox(language_card)
        language_combo.setObjectName("WorkbenchLanguageCombo")
        languages = language_options()
        for code, native_name in languages:
            language_combo.addItem(native_name, userData=code)
        self._host.install_single_click_combo_behavior(language_combo)
        add_setting_card_actions(language_card, language_combo)
        theme_group.addSettingCard(language_card)

        language_combo.currentIndexChanged.connect(
            lambda _index: self._host.set_ui_language(language_combo.currentData())
        )

        font_card = SettingCard(FIF.FONT, "界面字体", "用于工作台和歌词打轴的菜单、按钮及对话框。", theme_group)
        font_combo = _InterfaceFontCombo(self._host.settings.ui_font_family, font_card)
        add_setting_card_actions(font_card, font_combo)
        theme_group.addSettingCard(font_card)
        # Let the Fluent popup finish closing before the global font repolishes its widgets.
        font_combo.currentIndexChanged.connect(
            lambda index: self._host.set_ui_font_family(font_combo.itemData(index)),
            Qt.ConnectionType.QueuedConnection,
        )

        modules_group = add_group(ui_page, "工作流模块")
        publish_module_card = SettingCard(
            FIF.SEND,
            "显示 B 站投稿模块",
            "开启后工作流栏显示第 7 步「B 站投稿」，第 6 步「分别导出」的成片可直接送去投稿。"
            "关闭只隐藏入口，投稿设置和登录状态保留。",
            modules_group,
        )
        publish_module_switch = SwitchButton(publish_module_card)
        publish_module_switch.setChecked(bool(getattr(self._host.settings, "show_bilibili_publish", False)))
        add_setting_card_actions(publish_module_card, publish_module_switch)
        modules_group.addSettingCard(publish_module_card)
        publish_module_switch.checkedChanged.connect(self._host.set_bilibili_publish_visible)

        tools_group = add_group(tools_page, "外部工具")
        ffmpeg_card = SettingCard(
            FIF.FOLDER,
            "FFmpeg 目录",
            "推荐选择 ffmpeg 的 bin 目录，例如 D:\\tools\\ffmpeg\\bin。"
            "波形对齐、Hi-Res 混流和嵌入式打轴模块都会使用这里的设置。",
            tools_group,
        )
        ffmpeg_display = QLineEdit(ffmpeg_card)
        style_inset_edit(ffmpeg_display)
        ffmpeg_display.setText(self._host.ffmpeg_dir_text)
        ffmpeg_display.setPlaceholderText(FFMPEG_DIR_PLACEHOLDER)
        ffmpeg_display.setMinimumWidth(160)
        choose_button = ActionButton("选择目录", ffmpeg_card)
        choose_button.clicked.connect(lambda: self._choose_ffmpeg_for_dialog(dialog, ffmpeg_display))
        system_button = ActionButton("使用系统 PATH", ffmpeg_card)
        system_button.clicked.connect(lambda: ffmpeg_display.setText(""))
        add_setting_card_actions(ffmpeg_card, ffmpeg_display, choose_button, system_button)
        tools_group.addSettingCard(ffmpeg_card)
        nvenc_ffmpeg_card = SettingCard(
            FIF.FOLDER,
            "NVENC 兼容 FFmpeg（可选）",
            "通常无需设置。一键安装会在旧 NVIDIA 驱动需要时自动安装兼容副本。"
            "这里仅用于覆盖自动安装的副本；其他任务仍使用主 FFmpeg。",
            tools_group,
        )
        nvenc_ffmpeg_card.setObjectName("NvencFfmpegCard")
        nvenc_ffmpeg_display = QLineEdit(nvenc_ffmpeg_card)
        nvenc_ffmpeg_display.setObjectName("NvencFfmpegDirectory")
        style_inset_edit(nvenc_ffmpeg_display)
        nvenc_ffmpeg_display.setText(self._host.settings.nvenc_ffmpeg_dir)
        nvenc_ffmpeg_display.setPlaceholderText(_t("留空则使用自动安装的兼容副本"))
        nvenc_ffmpeg_display.setMinimumWidth(160)
        nvenc_choose_button = ActionButton("选择目录", nvenc_ffmpeg_card)
        nvenc_choose_button.clicked.connect(
            lambda: self._choose_ffmpeg_for_dialog(dialog, nvenc_ffmpeg_display)
        )
        nvenc_clear_button = ActionButton("清除", nvenc_ffmpeg_card)
        nvenc_clear_button.clicked.connect(lambda: nvenc_ffmpeg_display.setText(""))
        add_setting_card_actions(nvenc_ffmpeg_card, nvenc_ffmpeg_display, nvenc_choose_button, nvenc_clear_button)
        tools_group.addSettingCard(nvenc_ffmpeg_card)
        ffmpeg_setup_card = PushSettingCard(
            "安装 / 检测", FIF.DOWNLOAD, "FFmpeg 工具包",
            "一键安装 FFmpeg、FFprobe 和 FFplay；旧 NVIDIA 驱动需要时自动安装 NVENC 兼容副本。"
            "也可检测已有工具，通过后立即应用。",
            tools_group,
        )
        ffmpeg_setup_card.clicked.connect(self._media_tools.open)
        self._media_tools.configured.connect(ffmpeg_display.setText)
        tools_group.addSettingCard(ffmpeg_setup_card)

        timing_group = add_group(tools_page, "AI 打轴")
        timeout_card = SettingCard(
            FIF.HISTORY,
            "人声分离无响应时限",
            "分离期间每次收到进度或输出都会重新计时。连续无响应达到所选时长后，自动取消分离。",
            timing_group,
        )
        timeout_combo = StyledComboBox(timeout_card)
        timeout_combo.setObjectName("AiSeparationTimeoutCombo")
        for minutes in AI_SEPARATION_TIMEOUT_MINUTES:
            timeout_combo.addItem(_t("{minutes} 分钟", minutes=minutes), userData=minutes)
        timeout_combo.setCurrentIndex(timeout_combo.findData(self._host.settings.ai_separation_timeout_minutes))
        timeout_combo.setMinimumWidth(150)
        self._host.install_single_click_combo_behavior(timeout_combo)
        add_setting_card_actions(timeout_card, timeout_combo)
        timing_group.addSettingCard(timeout_card)

        from krok_helper.project_folder import current_project_folder

        project_folder = current_project_folder()
        folder_group = add_group(tools_page, "作品文件夹")
        folder_root_card = SettingCard(
            FIF.FOLDER_ADD,
            "新建位置",
            "第 1 步「新建」作品文件夹时，在这个目录下建文件夹。",
            folder_group,
        )
        folder_root_edit = QLineEdit(folder_root_card)
        style_inset_edit(folder_root_edit)
        folder_root_edit.setText(str(project_folder.root_dir()))
        folder_root_edit.setMinimumWidth(220)
        folder_root_button = ActionButton("选择目录", folder_root_card)

        def _choose_folder_root() -> None:
            start = folder_root_edit.text().strip() or str(project_folder.root_dir())
            candidate = Path(start).expanduser()
            while not candidate.is_dir() and candidate != candidate.parent:
                candidate = candidate.parent
            chosen = QFileDialog.getExistingDirectory(
                dialog, _t("选择作品文件夹的新建位置"), str(candidate if candidate.is_dir() else Path.home())
            )
            if chosen:
                folder_root_edit.setText(chosen)

        folder_root_button.clicked.connect(_choose_folder_root)
        add_setting_card_actions(folder_root_card, folder_root_edit, folder_root_button)
        folder_group.addSettingCard(folder_root_card)
        folder_unify_card = SettingCard(
            FIF.SAVE_AS,
            "各步输出统一放进作品文件夹",
            "开启后，有作品文件夹时下载、对齐、分离、合成、字幕视频导出等默认输出到作品文件夹；"
            "在当前作品里手动改过的目录仍以手动为准。关闭后只影响打开对话框的起始位置。",
            folder_group,
        )
        folder_unify_switch = SwitchButton(folder_unify_card)
        folder_unify_switch.setChecked(project_folder.unify_output())
        add_setting_card_actions(folder_unify_card, folder_unify_switch)
        folder_group.addSettingCard(folder_unify_card)

        migrate_group = add_group(tools_page, "数据迁移")
        import_card = PushSettingCard(
            "选择旧版 SUG 数据目录…",
            FIF.DOWNLOAD,
            "打轴模块数据导入",
            "导入旧版 StrangeUtaGame standalone 的设置、词典、演唱者和网络词典缓存。"
            "主配置未知项会被忽略，缺失项使用默认值；词典 / 演唱者按名称去重合并，"
            "工作台已有的同名条目优先保留。导入完成后会立即应用，无需重启工作台。",
            migrate_group,
        )
        import_card.clicked.connect(lambda: self._import_legacy_sug_for_dialog(dialog))
        migrate_group.addSettingCard(import_card)

        proxy_group = add_group(network_page, "网络与代理")

        proxy_mode_card = SettingCard(
            FIF.GLOBE,
            "代理模式",
            "选择检查更新和下载安装包时使用的网络代理。",
            proxy_group,
        )
        proxy_combo = StyledComboBox(proxy_mode_card)
        proxy_options = [("使用系统代理", "system"), ("自动检测代理", "auto"), ("不使用代理", "off"), ("手动指定代理", "manual")]
        proxy_combo.addItems([label for label, _value in proxy_options])
        for index, (_label, value) in enumerate(proxy_options):
            if value == updater_settings.proxy_mode:
                proxy_combo.setCurrentIndex(index)
                break
        proxy_combo.setMinimumWidth(170)
        self._host.install_single_click_combo_behavior(proxy_combo)
        add_setting_card_actions(proxy_mode_card, proxy_combo)
        proxy_group.addSettingCard(proxy_mode_card)

        proxy_manual_card = SettingCard(
            FIF.LINK,
            "手动代理地址",
            "仅「手动指定代理」模式生效，例如 http://127.0.0.1:7890。",
            proxy_group,
        )
        proxy_manual_edit = QLineEdit(proxy_manual_card)
        style_inset_edit(proxy_manual_edit)
        proxy_manual_edit.setText(updater_settings.proxy_manual_url)
        proxy_manual_edit.setPlaceholderText("http://127.0.0.1:7890")
        proxy_manual_edit.setMinimumWidth(240)
        add_setting_card_actions(proxy_manual_card, proxy_manual_edit)
        proxy_group.addSettingCard(proxy_manual_card)

        proxy_status_card = SettingCard(
            FIF.WIFI,
            "当前生效代理",
            "正在解析代理…",
            proxy_group,
        )
        proxy_status_label = proxy_status_card.contentLabel
        proxy_status = _StatusText(proxy_status_label)
        auto_detect_button = ActionButton("自动检测", proxy_status_card)
        test_proxy_button = ActionButton("测试连通性", proxy_status_card)
        add_setting_card_actions(proxy_status_card, auto_detect_button, test_proxy_button)
        proxy_group.addSettingCard(proxy_status_card)

        def current_proxy_mode() -> str:
            return proxy_options[proxy_combo.currentIndex()][1]

        def refresh_proxy_status() -> bool:
            try:
                from krok_helper.network import resolve_proxy

                info, _proxies = resolve_proxy(current_proxy_mode(), proxy_manual_edit.text().strip())
                if info is not None and info.is_valid:
                    source_names = {"system": "系统代理", "scan": "自动检测", "manual": "手动代理"}
                    name = source_names.get(info.source, info.source or "代理")
                    proxy_status.set("当前生效代理: {url}（{source}）", url=info.url, source=lambda: _t(name))
                elif current_proxy_mode() == "off":
                    proxy_status.set("当前不使用代理。")
                else:
                    proxy_status.set("当前未检测到可用代理。")
                    return False
            except Exception as exc:  # noqa: BLE001
                proxy_status.set("代理解析失败: {error}", error=str(exc))
            finally:
                relax_setting_card_height(proxy_status_card, min_content_lines=2)
            return True

        def auto_detect_proxy() -> None:
            previous_index = proxy_combo.currentIndex()
            for index, (_label, value) in enumerate(proxy_options):
                if value == "auto":
                    proxy_combo.setCurrentIndex(index)
                    break
            if not refresh_proxy_status():
                proxy_combo.setCurrentIndex(previous_index)

        def test_proxy_connectivity() -> None:
            proxy_status.set("正在测试 GitHub 连通性…")
            relax_setting_card_height(proxy_status_card, min_content_lines=2)
            QApplication.processEvents()
            try:
                from krok_helper.updater.worker import probe_github_connectivity

                ok, message = probe_github_connectivity(
                    current_proxy_mode(),
                    proxy_manual_edit.text().strip(),
                )
                if not ok:
                    proxy_status.set("{message}", message=lambda: localized_update_text(message))
                else:
                    proxy_status.set(message)
            except Exception as exc:  # noqa: BLE001
                proxy_status.set("连通性测试失败: {error}", error=str(exc))
            relax_setting_card_height(proxy_status_card, min_content_lines=2)

        auto_detect_button.clicked.connect(auto_detect_proxy)
        test_proxy_button.clicked.connect(test_proxy_connectivity)

        update_group = add_group(network_page, "应用更新")

        auto_update_card = SettingCard(
            FIF.UPDATE,
            "启用工作台自动更新",
            "关闭后工作台不再自动检查和提示新版本。",
            update_group,
        )
        updater_enabled_check = SwitchButton(auto_update_card)
        updater_enabled_check.setOnText("开")
        updater_enabled_check.setOffText("关")
        updater_enabled_check.setChecked(updater_settings.enabled)
        add_setting_card_actions(auto_update_card, updater_enabled_check)
        update_group.addSettingCard(auto_update_card)

        startup_check_card = SettingCard(
            FIF.SYNC,
            "启动时静默检查更新",
            "每次启动工作台时在后台检查一次新版本。",
            update_group,
        )
        startup_check = SwitchButton(startup_check_card)
        startup_check.setOnText("开")
        startup_check.setOffText("关")
        startup_check.setChecked(updater_settings.check_on_startup)
        add_setting_card_actions(startup_check_card, startup_check)
        update_group.addSettingCard(startup_check_card)

        interval_card = SettingCard(
            FIF.HISTORY,
            "启动检查间隔",
            "两次启动时检查更新之间的最小时间间隔。",
            update_group,
        )
        interval_edit = QLineEdit(interval_card)
        style_inset_edit(interval_edit)
        interval_edit.setText(str(updater_settings.min_check_interval_hours))
        interval_edit.setFixedWidth(72)
        hours_label = BodyLabel("小时", interval_card)
        add_setting_card_actions(interval_card, interval_edit, hours_label)
        update_group.addSettingCard(interval_card)

        source_order = list(updater_settings.source_order)
        order_card = SettingCard(
            FIF.MOVE,
            "更新源优先级",
            " → ".join(SOURCE_LABELS.get(source, source) for source in source_order),
            update_group,
        )
        source_order_label = order_card.contentLabel
        edit_order_button = ActionButton("编辑顺序", order_card)
        add_setting_card_actions(order_card, edit_order_button)
        update_group.addSettingCard(order_card)

        check_now_card = SettingCard(
            FIF.SEARCH,
            "立即检查更新",
            f"当前版本 v{APP_VERSION}",
            update_group,
        )
        update_status_label = check_now_card.contentLabel
        update_status = _StatusText(update_status_label)
        update_status.set("当前版本 v{version}", version=APP_VERSION)
        check_now_button = ActionButton("检查更新", check_now_card)
        add_setting_card_actions(check_now_card, check_now_button)
        update_group.addSettingCard(check_now_card)

        def refresh_source_order_label() -> None:
            source_order_label.setText(" → ".join(_t(SOURCE_LABELS.get(source, source)) for source in source_order))
            relax_setting_card_height(order_card)

        def edit_source_order() -> None:
            nonlocal source_order
            order_dialog = UpdateSourceOrderDialog(source_order, dialog)
            if exec_modeless_dialog(order_dialog):
                source_order = order_dialog.order
                refresh_source_order_label()

        def apply_saved_source_order(order: list[str]) -> None:
            """同步更新弹窗中已确认的偏好，避免这里再保存时写回旧顺序。"""
            nonlocal source_order
            source_order = list(order)
            refresh_source_order_label()

        edit_order_button.clicked.connect(edit_source_order)
        refresh_source_order_label()

        def current_update_settings_from_ui() -> UpdaterSettings | None:
            try:
                interval = int(interval_edit.text().strip() or "0")
                if interval < 0:
                    raise ValueError
            except ValueError:
                update_status.set("启动检查间隔必须是 0 或正整数。")
                return None
            updated = UpdaterSettings.load(self._host.settings)
            updated.enabled = updater_enabled_check.isChecked()
            updated.check_on_startup = startup_check.isChecked()
            updated.min_check_interval_hours = interval
            updated.proxy_mode = current_proxy_mode()
            updated.proxy_manual_url = proxy_manual_edit.text().strip()
            updated.source_order = normalize_order(source_order)
            return updated

        def check_now_with_current_ui() -> None:
            settings_for_check = current_update_settings_from_ui()
            if settings_for_check is None:
                return
            self._host.start_workbench_update_check(
                manual=True,
                updater_settings=settings_for_check,
                status_label=update_status_label,
                trigger_button=check_now_button,
            )

        check_now_button.clicked.connect(check_now_with_current_ui)

        def sync_proxy_manual_enabled() -> None:
            value = current_proxy_mode()
            proxy_manual_edit.setEnabled(value == "manual")
            refresh_proxy_status()

        proxy_combo.currentIndexChanged.connect(lambda _index: sync_proxy_manual_enabled())
        proxy_manual_edit.textChanged.connect(lambda _text: refresh_proxy_status())
        sync_proxy_manual_enabled()

        github_url = "https://github.com/karaoke-studio/karaoke-studio"
        about_group = add_group(about_page, "关于")

        product_icon: QIcon | FIF = QIcon(str(APP_LOGO_PATH)) if APP_LOGO_PATH.exists() else FIF.INFO
        product_card = SettingCard(
            product_icon,
            APP_WINDOW_TITLE,
            f"版本 v{APP_VERSION}  |  B站 @凛夜delin",
            about_group,
        )
        about_group.addSettingCard(product_card)

        github_card = HyperlinkCard(
            github_url,
            "打开",
            FIF.GITHUB,
            "GitHub",
            github_url,
            about_group,
        )
        about_group.addSettingCard(github_card)

        feedback_card = PushSettingCard(
            "打开反馈中心",
            FIF.FEEDBACK,
            "问题与建议",
            "向 Lin-K 或 SUG 提交公开反馈，按编号查看进度和回复。无需 GitHub 账号。",
            about_group,
        )
        about_group.addSettingCard(feedback_card)
        feedback_card.clicked.connect(self.open_feedback)

        log_card = PushSettingCard(
            "打开日志目录",
            FIF.DOCUMENT,
            "诊断日志",
            "查看本机日志。反馈问题时，请在下方「诊断信息」中生成诊断包。",
            about_group,
        )
        about_group.addSettingCard(log_card)

        def open_log_directory() -> None:
            try:
                directory = get_active_log_dir()
                directory.mkdir(parents=True, exist_ok=True)
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                    raise OSError(_t("系统未能打开该目录"))
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).exception("打开日志目录失败")
                show_fluent_info(dialog, _t("无法打开日志目录：{error}", error=exc))

        log_card.clicked.connect(open_log_directory)

        bundle_card = PushSettingCard(
            _t("生成诊断包"),
            FIF.ZIP_FOLDER,
            _t("诊断信息"),
            _t("打包日志、卡死快照、系统信息与脱敏后的设置，不包含工程内容。"),
            about_group,
        )
        about_group.addSettingCard(bundle_card)

        def _screen_entry(screen) -> dict:
            geometry = screen.geometry()
            return {
                "name": screen.name(),
                "size": [geometry.width(), geometry.height()],
                "device_pixel_ratio": screen.devicePixelRatio(),
                "logical_dpi": screen.logicalDotsPerInch(),
            }

        def _screen_snapshot() -> dict:
            app = QApplication.instance()
            screens = list(app.screens()) if app is not None else []
            primary = app.primaryScreen() if app is not None else None
            if primary is None and not screens:
                return {}
            snapshot = _screen_entry(primary) if primary is not None else {}
            # DPI 不一致（虚拟机显卡、扩展屏、缩放 125%/150%）会改变预览与
            # 导出的像素对齐；只记主屏会漏掉这类现场。
            snapshot["screens"] = [_screen_entry(item) for item in screens]
            return snapshot

        def generate_diagnostics_bundle() -> None:
            from krok_helper.background import BackgroundTask
            from krok_helper.diagnostics_bundle import create_diagnostics_bundle

            if self._diagnostics_task is not None and self._diagnostics_task.isRunning():
                return
            self._diagnostics_card = bundle_card
            self._set_diagnostics_bundle_busy(True)
            screen = _screen_snapshot()
            task = BackgroundTask(
                lambda _log: create_diagnostics_bundle(screen=screen)
            )
            # 任务对象由这里持有到 finished：中途被回收会由 Qt 直接 abort
            # （"QThread: Destroyed while thread is still running"）。
            self._diagnostics_task = task
            task.finished.connect(lambda task=task: self._forget_diagnostics_task(task))
            task.finished.connect(task.deleteLater)

            # Bound QObject methods: PyQt queues them back onto the GUI thread.
            task.task_succeeded.connect(self._on_diagnostics_bundle_ready)
            task.task_failed.connect(self._on_diagnostics_bundle_failed)
            task.start()

        bundle_card.clicked.connect(generate_diagnostics_bundle)
        if self._diagnostics_task is not None and self._diagnostics_task.isRunning():
            # 上一次打开的对话框里开始的打包还在跑：新卡片接管忙碌状态，
            # 完成回调会把它恢复可用，而不是让按钮看起来可点却没反应。
            self._diagnostics_card = bundle_card
            self._set_diagnostics_bundle_busy(True)

        # 统一在卡片全部装配完后计算换行高度（右侧控件宽度需参与文字列宽）。
        # 先用估算卡宽算一次，对话框显示后再用真实卡宽精调。两张状态卡的文本
        # 会动态变长（连通性 / 检查结果），按两行预留。
        _card_min_lines = {proxy_status_card: 2, check_now_card: 2, bundle_card: 2}

        def _refit_setting_cards() -> None:
            # Only the current tab has a reliable viewport width. Measuring
            # hidden tabs also forces the layout of every off-screen card.
            page = settings_stack.currentWidget()
            width = page.viewport().width() - 12 if page.isVisible() else 740
            for card in page.findChildren(SettingCard):
                relax_setting_card_height(
                    card,
                    available_width=width,
                    min_content_lines=_card_min_lines.get(card, 0),
                )
            for group in page.findChildren(SettingCardGroup):
                group.adjustSize()

        settings_stack.currentChanged.connect(_refit_setting_cards)
        tabs = (("tools", "工具"), ("ui", "界面"), ("network", "网络与更新"), ("about", "关于"))
        for index, (route, caption) in enumerate(tabs):
            pivot.addItem(routeKey=route, text=caption,
                          onClick=lambda _checked, i=index: settings_stack.setCurrentIndex(i))
        pivot.setCurrentItem("tools")
        settings_stack.setCurrentIndex(0)

        def save_global_settings() -> None:
            try:
                ffmpeg_dir_text = ffmpeg_display.text().strip()
                ffmpeg_dir = Path(ffmpeg_dir_text).expanduser() if ffmpeg_dir_text else None
                if ffmpeg_dir is not None and not ffmpeg_dir.is_dir():
                    raise ProcessingError(_t("所选 ffmpeg 目录无效，请重新选择。"))
                nvenc_ffmpeg_dir_text = nvenc_ffmpeg_display.text().strip()
                nvenc_ffmpeg_dir = Path(nvenc_ffmpeg_dir_text).expanduser() if nvenc_ffmpeg_dir_text else None
                if nvenc_ffmpeg_dir is not None and not nvenc_ffmpeg_dir.is_dir():
                    raise ProcessingError(_t("所选 NVENC 兼容 FFmpeg 目录无效，请重新选择。"))
                interval = int(interval_edit.text().strip() or "0")
                if interval < 0:
                    raise ValueError
            except ValueError:
                show_fluent_info(dialog, _t("启动检查间隔必须是 0 或正整数。"))
                return
            except ProcessingError as exc:
                show_fluent_info(dialog, localized_processing_message(exc))
                return

            self._host.set_ffmpeg_dir(ffmpeg_dir)
            self._host.settings.ffmpeg_dir = self._host.ffmpeg_dir_text
            self._host.settings.nvenc_ffmpeg_dir = nvenc_ffmpeg_dir_text
            self._host.settings.ai_separation_timeout_minutes = timeout_combo.currentData()
            project_folder.set_root_dir(folder_root_edit.text().strip())
            project_folder.set_unify_output(folder_unify_switch.isChecked())
            updated = UpdaterSettings.load(self._host.settings)
            updated.enabled = updater_enabled_check.isChecked()
            updated.check_on_startup = startup_check.isChecked()
            updated.min_check_interval_hours = interval
            updated.proxy_mode = current_proxy_mode()
            updated.proxy_manual_url = proxy_manual_edit.text().strip()
            updated.source_order = normalize_order(source_order)
            updated.save(self._host.settings)
            self._host.sync_lyrics_timing_host_paths()
            update_status.set("设置已保存到本地。")
            show_success(save_button)

        groups = (theme_group, modules_group, tools_group, timing_group, folder_group, migrate_group, proxy_group, update_group, about_group)
        static_cards = (theme_card, accent_card, language_card, font_card, publish_module_card, ffmpeg_card, nvenc_ffmpeg_card,
                        ffmpeg_setup_card, import_card,
                        timeout_card, folder_root_card, folder_unify_card,
                        proxy_mode_card, proxy_manual_card, auto_update_card, startup_check_card,
                        interval_card, feedback_card, log_card, bundle_card)
        captions = _DialogTexts(
            heading, save_button, close_button, hours_label, custom_accent,
            choose_button, system_button, nvenc_choose_button, nvenc_clear_button, folder_root_button, auto_detect_button,
            test_proxy_button, edit_order_button,
            check_now_button, import_card.button, ffmpeg_setup_card.button, log_card.button, bundle_card.button,
            github_card.linkButton, feedback_card.button,
            *(group.titleLabel for group in groups),
            *(card.titleLabel for card in (*static_cards, check_now_card, order_card, proxy_status_card)),
            *(card.contentLabel for card in static_cards),
        )
        refit = _CardLayoutRefit(settings_stack, _refit_setting_cards)

        def refresh() -> None:
            captions.refresh()
            dialog.setWindowTitle(f"{APP_TITLE} - {_t('全局设置')}")
            product_card.contentLabel.setText(_t("版本 v{version}  |  B站 @凛夜delin").format(version=APP_VERSION))
            ffmpeg_display.setPlaceholderText(_t(FFMPEG_DIR_PLACEHOLDER))
            nvenc_ffmpeg_display.setPlaceholderText(_t("留空则使用自动安装的兼容副本"))
            for route, caption in tabs:
                pivot.setItemText(route, _t(caption))
            for combo, options in ((theme_combo, _theme_options), (proxy_combo, proxy_options)):
                with QSignalBlocker(combo):
                    for i, (label, _) in enumerate(options):
                        combo.setItemText(i, _t(label))
            with QSignalBlocker(language_combo):
                language_combo.setCurrentIndex(language_combo.findData(self._host.settings.ui_language))
            with QSignalBlocker(timeout_combo):
                timeout_combo.setAccessibleName(timeout_card.titleLabel.text())
                for i, minutes in enumerate(AI_SEPARATION_TIMEOUT_MINUTES):
                    timeout_combo.setItemText(i, _t("{minutes} 分钟", minutes=minutes))
            theme_combo.setAccessibleName(_t("界面主题"))
            accent_combo.retranslate()
            font_combo.retranslate()
            for switch in (updater_enabled_check, startup_check, folder_unify_switch, publish_module_switch):
                switch.setOnText(_t("开"))
                switch.setOffText(_t("关"))
            refresh_source_order_label()
            proxy_status.refresh()
            message = update_status_label.property("workbenchUpdateStatus")
            if message and message[2] == update_status_label.text():
                set_update_status(update_status_label, message[0], **message[1])
            else:
                update_status.refresh()
            refit.timer.start(0)

        def dispose() -> None:
            # A second modeless settings window may still own the innermost
            # event loop. Disconnect on close, not when the older exec returns.
            self.source_order_saved.disconnect(apply_saved_source_order)
            self.ui_font_family_changed.disconnect(font_combo.select_family)
            self._appearance_changed.disconnect(sync_appearance)
            self._language_changed.disconnect(refresh)
            if self._diagnostics_card is bundle_card:
                self._diagnostics_card = None
            dialog.deleteLater()

        refresh()
        _refit_setting_cards()
        save_button.clicked.connect(save_global_settings)
        self.source_order_saved.connect(apply_saved_source_order)
        self.ui_font_family_changed.connect(font_combo.select_family)
        self._appearance_changed.connect(sync_appearance)
        self._language_changed.connect(refresh)
        dialog.finished.connect(dispose)
        dialog.exec()

    def _save_settings_payload(
        self,
        *,
        output_name_mode: str,
        on_template: str,
        off_template: str,
        ffmpeg_dir_text: str,
        multi_template: str | None = None,
    ) -> Path:
        """校验对话框自己那几项，再连同各页的设置一起落盘。

        对齐那几项原先也在这里校验和写回（模板、输出目录），现在归对齐页的
        设置片段 —— 保存时它已经先跑过 ``apply()`` 了。
        """
        ffmpeg_dir = Path(ffmpeg_dir_text).expanduser() if ffmpeg_dir_text.strip() else None
        if ffmpeg_dir is not None and not ffmpeg_dir.is_dir():
            raise ProcessingError(_t("所选 ffmpeg 目录无效，请重新选择。"))

        if output_name_mode not in {OUTPUT_NAME_MODE_FIXED, OUTPUT_NAME_MODE_TEMPLATE}:
            raise ProcessingError(_t("输出命名模式无效，请重新选择。"))
        if output_name_mode == OUTPUT_NAME_MODE_TEMPLATE:
            on_template = validate_output_name_template(on_template, _t("原唱"))
            off_template = validate_output_name_template(off_template, _t("伴奏"))
        if multi_template is not None:
            self._host.settings.multi_name_template = validate_output_name_template(
                strip_multi_output_extension(multi_template.strip() or DEFAULT_MULTI_NAME_TEMPLATE),
                _t("多音轨"), {"video_name"},
            )

        self._host.output_name_mode_value = output_name_mode
        self._host.on_name_template_value = on_template
        self._host.off_name_template_value = off_template
        self._host.ffmpeg_dir_text = str(ffmpeg_dir) if ffmpeg_dir else ""
        self._host.sync_ffmpeg_labels()
        self._host.settings.output_name_mode = self._host.output_name_mode_value
        self._host.settings.on_name_template = self._host.on_name_template_value
        self._host.settings.off_name_template = self._host.off_name_template_value
        self._host.settings.ffmpeg_dir = self._host.ffmpeg_dir_text
        self._host.sync_lyrics_timing_host_paths()
        self._host.collect_page_settings()
        return save_app_settings(self._host.settings)
