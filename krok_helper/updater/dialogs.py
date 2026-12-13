"""更新相关的两个对话框：发现新版本、下载源排序。

从 ``gui_qt`` 搬过来，和 :mod:`krok_helper.updater` 的其余部分放一起。
两者都是 ``ModelessDialog``：无遮罩、无 Qt 模态，弹出时工作台仍可操作。
"""

from __future__ import annotations

import sys

from PyQt6.QtCore import QEvent, QTimer, QUrl, Qt
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    FluentIcon as FIF,
    ListWidget as FluentListWidget,
    PrimaryPushButton,
    PushButton as QPushButton,
    TextBrowser,
    TitleLabel,
)

from krok_helper.config import APP_TITLE
from krok_helper.localization import add_choice, bind_text, bound_widget, refresh_bound_text, tr
from krok_helper.qfluent_compat import ModelessDialog
from krok_helper.theme_workbench import detach_fluent_qss, palette, themed
from krok_helper.ui_kit import StyledComboBox
from krok_helper.updater.sources import SOURCE_IDS, SOURCE_LABELS, normalize_order

__all__ = ["UpdateSourceOrderDialog", "WorkbenchUpdateDialog"]


class _UpdateDialog(ModelessDialog):
    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)


class UpdateSourceOrderDialog(_UpdateDialog):
    """更新源优先级编辑弹窗（拖拽重排 + 上移 / 下移 / 恢复默认）。

    确定后从 :attr:`order` 读出最终顺序（已 ``normalize_order``）。
    """

    def __init__(self, current_order: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.order: list[str] = normalize_order(current_order)
        bind_text(self.setWindowTitle, "Updater", "更新源优先级")
        self.setMinimumWidth(540)
        if parent is not None:
            self.setWindowIcon(parent.windowIcon())

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 20)
        root.setSpacing(12)

        title = bound_widget(TitleLabel("更新源优先级", self), "Updater")
        root.addWidget(title)

        hint = bound_widget(BodyLabel(
            "按顺序尝试，前一项失败时自动降级到下一项。\n"
            "可以直接拖动条目，或选中后用右侧按钮微调。",
            self,
        ), "Updater")
        hint.setWordWrap(True)
        root.addWidget(hint)

        body = QWidget(self)
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 4, 0, 4)
        body_layout.setSpacing(12)

        self.order_list = FluentListWidget(body)
        self.order_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.order_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.order_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.order_list.setMinimumWidth(340)
        self.order_list.setMinimumHeight(170)
        for source in self.order:
            item = QListWidgetItem(tr("Updater", SOURCE_LABELS[source]))
            item.setData(Qt.ItemDataRole.UserRole, source)
            self.order_list.addItem(item)
        body_layout.addWidget(self.order_list, 1)

        button_column = QWidget(body)
        column_layout = QVBoxLayout(button_column)
        column_layout.setContentsMargins(0, 0, 0, 0)
        column_layout.setSpacing(8)
        self.move_up_button = bound_widget(QPushButton(FIF.UP, "上移", button_column), "Updater")
        self.move_down_button = bound_widget(QPushButton(FIF.DOWN, "下移", button_column), "Updater")
        self.reset_button = bound_widget(QPushButton("恢复默认", button_column), "Updater")
        self.move_up_button.clicked.connect(lambda: self._move_selected(-1))
        self.move_down_button.clicked.connect(lambda: self._move_selected(1))
        self.reset_button.clicked.connect(self._reset_order)
        column_layout.addWidget(self.move_up_button)
        column_layout.addWidget(self.move_down_button)
        column_layout.addWidget(self.reset_button)
        column_layout.addStretch(1)
        body_layout.addWidget(button_column, 0)

        root.addWidget(body, 1)

        button_row = QHBoxLayout()
        button_row.setSpacing(12)
        self.yesButton = bound_widget(PrimaryPushButton("确定", self), "Updater")
        self.cancelButton = bound_widget(QPushButton("取消", self), "Updater")
        self.yesButton.clicked.connect(self.accept)
        self.cancelButton.clicked.connect(self.reject)
        button_row.addWidget(self.yesButton, 1)
        button_row.addWidget(self.cancelButton, 1)
        root.addLayout(button_row)

    def retranslate_ui(self) -> None:
        super().retranslate_ui()
        if hasattr(self, "order_list"):
            for row in range(self.order_list.count()):
                item = self.order_list.item(row)
                item.setText(tr("Updater", SOURCE_LABELS[item.data(Qt.ItemDataRole.UserRole)]))

    def _selected_row(self) -> int:
        items = self.order_list.selectedItems()
        return self.order_list.row(items[0]) if items else -1

    def _move_selected(self, delta: int) -> None:
        row = self._selected_row()
        target = row + delta
        if row < 0 or target < 0 or target >= self.order_list.count():
            return
        item = self.order_list.takeItem(row)
        if item is None:
            return
        self.order_list.insertItem(target, item)
        self.order_list.setCurrentRow(target)

    def _reset_order(self) -> None:
        self.order_list.clear()
        for source in SOURCE_IDS:
            item = QListWidgetItem(tr("Updater", SOURCE_LABELS[source]))
            item.setData(Qt.ItemDataRole.UserRole, source)
            self.order_list.addItem(item)
        self.order_list.setCurrentRow(0)

    def accept(self) -> None:  # noqa: N802
        raw: list[str] = []
        for row in range(self.order_list.count()):
            item = self.order_list.item(row)
            if item is not None:
                raw.append(str(item.data(Qt.ItemDataRole.UserRole)))
        self.order = normalize_order(raw)
        super().accept()


class WorkbenchUpdateDialog(_UpdateDialog):
    """展示更新说明，在开始下载前确认本次首选源及是否记住。"""

    def __init__(
        self,
        release,
        *,
        local_version: str,
        source_order: list[str] | None = None,
        download_candidates: list[tuple[str, str]] | None = None,
        all_releases: list | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.user_choice = "later"
        self.source_order = normalize_order(source_order or [])
        self._download_candidates = download_candidates or []
        self.remember_source = False
        self._release = release
        self._auto_update_available = True
        if sys.platform == "darwin":
            from krok_helper.updater.macos_feed import FEED_NAME
            from krok_helper.updater.macos_metadata import is_auto_update_available

            self._auto_update_available = is_auto_update_available()
            # Empty assets also occur with the existing HTML/API-limit fallback,
            # where absence of a signed feed has not been established yet.
            assets = getattr(release, "assets", [])
            if assets and not any(asset.name == FEED_NAME for asset in assets):
                self._auto_update_available = False
        self.setWindowTitle(APP_TITLE)
        self.setObjectName("WorkbenchUpdateDialog")
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(720, 560)
        self._build_ui(release, local_version, all_releases or [])
        themed(self, self._theme_qss)

    @staticmethod
    def _theme_qss() -> str:
        p = palette()
        # 浅色背景上用较深的品牌红，深色背景上用较亮的品牌红。
        recommendation_color = p.accent_primary if p.is_dark else p.accent_pressed
        return f"""
            QDialog#WorkbenchUpdateDialog {{
                background: {p.shell_bg};
            }}
            QLabel#UpdateTitle, QLabel#UpdateVersion, QLabel#UpdateMeta,
            QLabel#UpdateContentLabel {{
                color: {p.text_primary};
            }}
            QLabel#UpdateTitle {{
                font-size: 22pt;
                font-weight: 700;
                color: {p.panel_title};
            }}
            QLabel#UpdateVersion {{
                font-size: 15pt;
                font-weight: 700;
                color: {p.panel_title};
            }}
            QLabel#UpdateMeta {{
                font-size: 10pt;
                color: {p.text_secondary};
            }}
            QLabel#UpdateContentLabel {{ font-size: 10.5pt; }}
            QLabel#UpdateSourceRecommendation {{
                color: {recommendation_color};
                font-weight: 700;
            }}
            QTextBrowser#UpdateChangelog {{
                background: {p.panel_bg};
                border: 1px solid {p.input_border};
                border-radius: 8px;
                padding: 12px;
                font-size: 10.5pt;
                color: {p.text_primary};
                selection-background-color: {p.preview_selection_bg};
                selection-color: {p.preview_selection_text};
            }}
        """

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._bring_to_front)

    def _bring_to_front(self) -> None:
        self.raise_()
        self.activateWindow()

    @staticmethod
    def _compose_changelog(release, all_releases: list) -> tuple[str, int]:
        """聚合跨版本更新日志。

        返回 ``(markdown 文本, 版本数)``；只有 1 个版本时保持原样输出该版本 body。
        """
        releases = list(all_releases)
        if len(releases) <= 1:
            single = releases[0] if releases else release
            return (getattr(single, "body", "") or "").strip(), 1
        sections: list[str] = []
        for item in releases:
            date = (getattr(item, "published_at", "") or "")[:10]
            heading = f"## v{item.version}" + (f"（{date}）" if date else "")
            body = (getattr(item, "body", "") or "").strip() or tr("Updater", "（该版本没有填写发布说明）")
            sections.append(f"{heading}\n\n{body}")
        return "\n\n---\n\n".join(sections), len(releases)

    def _build_ui(self, release, local_version: str, all_releases: list) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 22)
        layout.setSpacing(14)

        title = bound_widget(QLabel("发现新版本"), "Updater")
        title.setObjectName("UpdateTitle")
        layout.addWidget(title)

        version = QLabel(f"v{release.version}")
        version.setObjectName("UpdateVersion")
        layout.addWidget(version)

        published_at = (getattr(release, "published_at", "") or "")[:10]
        meta = QLabel()
        if published_at:
            bind_text(meta.setText, "Updater", "当前版本 v{local}  |  发布于 {date}", local=local_version, date=published_at)
        else:
            bind_text(meta.setText, "Updater", "当前版本 v{local}  |  发布于 未知日期", local=local_version)
        meta.setObjectName("UpdateMeta")
        meta.setWordWrap(True)
        layout.addWidget(meta)

        body_text, release_count = self._compose_changelog(release, all_releases)
        content_label = QLabel()
        if release_count > 1:
            bind_text(content_label.setText, "Updater", "更新内容（当前版本之后共 {count} 个版本）：", count=release_count)
        else:
            bind_text(content_label.setText, "Updater", "更新内容：")
        content_label.setObjectName("UpdateContentLabel")
        layout.addWidget(content_label)

        body_view = TextBrowser()
        # Keep the Fluent menu and scrolling, let the dialog theme the rich text.
        detach_fluent_qss(body_view)
        body_view.setStyleSheet("")
        body_view.setObjectName("UpdateChangelog")
        body_view.setReadOnly(True)
        body_view.setOpenExternalLinks(True)
        body_view.setMinimumHeight(200)
        self._changelog_with_missing_notes = []
        if release_count > 1 and any(not (getattr(item, "body", "") or "").strip() for item in all_releases):
            self._changelog_with_missing_notes = all_releases
        self._body_view = body_view
        if body_text:
            try:
                body_view.setMarkdown(body_text)
            except Exception:
                body_view.setPlainText(body_text)
        else:
            bind_text(body_view.setPlainText, "Updater", "本次 Release 没有填写发布说明。")
        layout.addWidget(body_view, 1)

        html_url = (getattr(release, "html_url", "") or "").strip()
        if html_url:
            open_release_button = bound_widget(QPushButton(FIF.LINK, "在浏览器中查看完整发布说明"), "Updater")
            open_release_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(html_url)))
            layout.addWidget(open_release_button, 0, Qt.AlignmentFlag.AlignHCenter)

        source_row = QHBoxLayout()
        source_label = bound_widget(BodyLabel("本次首选更新源", self), "Updater")
        self.source_picker = StyledComboBox(self)
        bind_text(self.source_picker.setAccessibleName, "Updater", "本次首选更新源")
        for source in self.source_order:
            add_choice(self.source_picker, "Updater", SOURCE_LABELS[source], userData=source)
        source_label.setBuddy(self.source_picker)
        source_row.addWidget(source_label)
        source_row.addWidget(self.source_picker)
        recommendation = bound_widget(QLabel("国内用户推荐使用腾讯 CNB", self), "Updater")
        recommendation.setObjectName("UpdateSourceRecommendation")
        source_row.addWidget(recommendation)
        source_row.addStretch(1)
        layout.addLayout(source_row)
        self.remember_check = bound_widget(CheckBox("将此选择用于以后的更新检查和下载", self), "Updater")
        layout.addWidget(self.remember_check)
        if not self._auto_update_available:
            hint = bound_widget(BodyLabel("请使用浏览器下载此版本的安装包，然后手动安装。", self), "Updater")
            hint.setWordWrap(True)
            layout.addWidget(hint)

        button_row = QHBoxLayout()
        button_row.setSpacing(12)
        skip_button = bound_widget(QPushButton("跳过此版本"), "Updater")
        later_button = bound_widget(QPushButton("稍后再说"), "Updater")
        update_button = bound_widget(PrimaryPushButton("立即更新" if self._auto_update_available else "前往下载"), "Updater")
        update_button.setEnabled(self._auto_update_available or bool(self._download_candidates or html_url))
        skip_button.clicked.connect(self._choose_skip)
        later_button.clicked.connect(self._choose_later)
        update_button.clicked.connect(self._choose_update)
        button_row.addWidget(skip_button)
        button_row.addStretch(1)
        button_row.addWidget(later_button)
        button_row.addWidget(update_button)
        layout.addLayout(button_row)

    def retranslate_ui(self) -> None:
        super().retranslate_ui()
        if getattr(self, "_changelog_with_missing_notes", None):
            view = self._body_view
            scroll = view.verticalScrollBar()
            offset = scroll.value()
            markdown, _ = self._compose_changelog(self._release, self._changelog_with_missing_notes)
            view.setMarkdown(markdown)
            scroll.setValue(offset)

    def _choose_update(self) -> None:
        """只在确定更新时采纳选择，其他备用源保持原来的相对顺序。"""
        first = self.source_picker.currentData()
        self.source_order = normalize_order([first, *self.source_order])
        self.remember_source = self.remember_check.isChecked()
        if self._auto_update_available:
            self.user_choice = "update"
        else:
            # 手动安装只打开所选源的同版本包；旧的检查结果可能只有发布页。
            url = next((url for source, url in self._download_candidates if source == first), self._release.html_url)
            QDesktopServices.openUrl(QUrl(url))
            self.user_choice = "manual"
        self.accept()

    def _choose_later(self) -> None:
        self.user_choice = "later"
        self.reject()

    def _choose_skip(self) -> None:
        self.user_choice = "skip"
        self.accept()
