"""作品文件夹的界面：第 1 步左栏卡片、新建对话框与顶栏标签。

状态与目录解析在 :mod:`krok_helper.project_folder`，这里只负责交互。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    ToolButton,
    TransparentPushButton,
)

from krok_helper.localization import LocalizedText, bind_text, refresh_bound_text
from krok_helper.project_folder import ProjectFolderState, current_project_folder, sanitize_folder_name
from krok_helper.qfluent_compat import (
    ModelessDialog,
    exec_modeless_dialog,
    resolve_fluent_dialog_parent,
    show_fluent_info,
)
from krok_helper.windows import open_in_explorer


log = logging.getLogger(__name__)

CONTEXT = "ProjectFolder"


def _t(source: str, /, **fields) -> LocalizedText:
    return LocalizedText(CONTEXT, source, **fields)


def _nearest_existing(path: Path) -> str:
    for candidate in (path, *path.parents):
        if candidate.is_dir():
            return str(candidate)
    return str(Path.home())


def output_override_hint(key: str, own: str | Path | None = None) -> LocalizedText | None:
    """输出目录旁的说明：作品文件夹接管时告诉用户关闭后会恢复成什么。"""
    folder = current_project_folder()
    if folder.active_dir() is None:
        return None
    if folder.manual_output(key) is not None:
        return _t("只在当前作品里使用这个目录，关闭作品文件夹后恢复原设置。")
    if not folder.overrides_output(key):
        return None
    if own:
        return _t("作品文件夹生效中；关闭作品文件夹后恢复为 {path}。", path=str(own))
    return _t("作品文件夹生效中；关闭作品文件夹后恢复为原来的位置。")


def choose_output_dir(parent: QWidget | None, key: str, title: str, current: str | Path | None) -> Path | None:
    """输出目录的「浏览」：作品文件夹接管时只记作本作品的手动选择。

    返回值为 ``None`` 表示用户取消，或选择已记作手动选择（调用方只需刷新显示）；
    否则是应当写回页面自身设置的目录。
    """
    folder = current_project_folder()
    start = folder.dialog_start_dir(current)
    chosen = QFileDialog.getExistingDirectory(parent, title, _nearest_existing(Path(start)) if start else "")
    if not chosen:
        return None
    if folder.controls_output(key):
        folder.remember_manual_output(key, chosen)
        return None
    return Path(chosen)


DIALOG_WIDTH = 520


class ProjectFolderCreateDialog(ModelessDialog):
    """新建作品文件夹：名称（预填视频标题）+ 新建位置。"""

    def __init__(self, folder: ProjectFolderState, suggested_name: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._folder = folder
        self.created_path: Path | None = None
        self.setFixedWidth(DIALOG_WIDTH)
        bind_text(self.setWindowTitle, CONTEXT, "新建作品文件夹")
        if parent is not None:
            self.setWindowIcon(parent.window().windowIcon())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(0)

        def field(caption_text: str, widget_or_layout) -> None:
            label = BodyLabel(self)
            bind_text(label.setText, CONTEXT, caption_text)
            layout.addWidget(label)
            layout.addSpacing(6)
            if isinstance(widget_or_layout, QWidget):
                layout.addWidget(widget_or_layout)
            else:
                layout.addLayout(widget_or_layout)

        self.name_edit = LineEdit(self)
        self.name_edit.setText(sanitize_folder_name(suggested_name))
        bind_text(self.name_edit.setPlaceholderText, CONTEXT, "例如歌曲名")
        self.name_edit.setClearButtonEnabled(True)
        field("文件夹名称", self.name_edit)
        layout.addSpacing(16)

        location_row = QHBoxLayout()
        location_row.setSpacing(8)
        self.location_edit = LineEdit(self)
        self.location_edit.setText(str(folder.root_dir()))
        location_row.addWidget(self.location_edit, 1)
        browse = PushButton(FIF.FOLDER, "", self)
        bind_text(browse.setText, CONTEXT, "浏览…")
        browse.clicked.connect(self._browse_location)
        location_row.addWidget(browse, 0)
        field("新建位置", location_row)
        layout.addSpacing(8)

        # 完整路径常常很长：只占一行，从中间省略，悬停看全路径。
        self.preview_label = CaptionLabel(self)
        self.preview_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.preview_label)
        self._preview_path = ""

        layout.addSpacing(20)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.create_button = PrimaryPushButton(self)
        bind_text(self.create_button.setText, CONTEXT, "新建")
        self.create_button.clicked.connect(self._create)
        cancel = PushButton(self)
        bind_text(cancel.setText, CONTEXT, "取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.create_button)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

        self.name_edit.textChanged.connect(self._refresh_preview)
        self.location_edit.textChanged.connect(self._refresh_preview)
        self.name_edit.returnPressed.connect(self._create)
        self._refresh_preview()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _browse_location(self) -> None:
        start = _nearest_existing(Path(self.location_edit.text().strip() or str(self._folder.root_dir())))
        chosen = QFileDialog.getExistingDirectory(self, _t("选择新建位置"), start)
        if chosen:
            self.location_edit.setText(chosen)

    def _refresh_preview(self) -> None:
        name = sanitize_folder_name(self.name_edit.text())
        location = self.location_edit.text().strip()
        self.create_button.setEnabled(bool(name and location))
        self._preview_path = str(Path(location) / name) if name and location else ""
        self._elide_preview()

    def _elide_preview(self) -> None:
        if not self._preview_path:
            self.preview_label.setText("")
            self.preview_label.setToolTip("")
            return
        prefix = _t("将创建：{path}", path="")
        metrics = self.preview_label.fontMetrics()
        available = max(80, self.width() - 48 - metrics.horizontalAdvance(prefix) - 4)
        shown = metrics.elidedText(self._preview_path, Qt.TextElideMode.ElideMiddle, available)
        self.preview_label.setText(_t("将创建：{path}", path=shown))
        self.preview_label.setToolTip(self._preview_path)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._elide_preview()

    def _create(self) -> None:
        name = self.name_edit.text()
        location = self.location_edit.text().strip()
        if not sanitize_folder_name(name) or not location:
            return
        try:
            self.created_path = self._folder.create(name, root=location)
        except OSError as exc:
            show_fluent_info(self, _t("无法创建作品文件夹：{error}", error=str(exc)))
            return
        self.accept()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)
            self._refresh_preview()


def create_project_folder_interactive(parent: QWidget | None, suggested_name: str = "") -> Path | None:
    folder = current_project_folder()
    # 挂到顶层窗口：页面内各层卡片的样式和调色板不应影响独立弹窗。
    dialog = ProjectFolderCreateDialog(folder, suggested_name, resolve_fluent_dialog_parent(parent))
    try:
        exec_modeless_dialog(dialog)
        return dialog.created_path
    finally:
        dialog.deleteLater()


def open_project_folder_interactive(parent: QWidget | None) -> Path | None:
    folder = current_project_folder()
    start = folder.active_dir() or folder.root_dir()
    chosen = QFileDialog.getExistingDirectory(parent, _t("打开作品文件夹"), _nearest_existing(Path(start)))
    if not chosen:
        return None
    folder.set_active(chosen)
    return folder.active_dir()


def build_project_folder_menu(
    parent: QWidget,
    *,
    suggested_name: Callable[[], str] | None = None,
    include_create_open: bool = False,
) -> RoundMenu:
    """作品文件夹的操作菜单：最近使用、打开所在位置、关闭。"""
    folder = current_project_folder()
    menu = RoundMenu(parent=parent)
    active = folder.active_dir()
    if include_create_open:
        create = Action(FIF.ADD, _t("新建作品文件夹…"), menu)
        create.triggered.connect(
            lambda _c=False: create_project_folder_interactive(parent, suggested_name() if suggested_name else "")
        )
        menu.addAction(create)
        open_action = Action(FIF.FOLDER, _t("打开作品文件夹…"), menu)
        open_action.triggered.connect(lambda _c=False: open_project_folder_interactive(parent))
        menu.addAction(open_action)
        menu.addSeparator()

    recent = [path for path in folder.recent_dirs() if active is None or path != active]
    if recent:
        recent_menu = RoundMenu(_t("最近使用"), menu)
        recent_menu.setIcon(FIF.HISTORY.icon())
        for path in recent:
            action = Action(FIF.FOLDER, path.name or str(path), recent_menu)
            action.setToolTip(str(path))
            action.triggered.connect(lambda _c=False, p=path: folder.set_active(p))
            recent_menu.addAction(action)
        menu.addMenu(recent_menu)
    else:
        empty = Action(FIF.HISTORY, _t("暂无最近使用的作品文件夹"), menu)
        empty.setEnabled(False)
        menu.addAction(empty)

    menu.addSeparator()
    reveal = Action(FIF.FOLDER, _t("在文件管理器中打开"), menu)
    reveal.setEnabled(active is not None)
    if active is not None:
        reveal.triggered.connect(lambda _c=False, p=active: open_in_explorer(p))
    menu.addAction(reveal)
    close = Action(FIF.CLOSE, _t("关闭作品文件夹"), menu)
    close.setEnabled(active is not None)
    close.triggered.connect(lambda _c=False: folder.clear())
    menu.addAction(close)
    return menu


class ProjectFolderPanel(QWidget):
    """第 1 步左栏「作品文件夹」卡片的内容（标题由页面统一样式提供）。"""

    def __init__(self, suggested_name: Callable[[], str] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._suggested_name = suggested_name or (lambda: "")
        self._folder = current_project_folder()
        # 只作用于面板自身：不带选择器的样式会层叠到以面板为父对象的弹窗和菜单，
        # 让新建弹窗变成全透明，在屏幕上显示为黑底。
        self.setObjectName("ProjectFolderPanel")
        self.setStyleSheet("QWidget#ProjectFolderPanel { background: transparent; border: 0; }")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.info_box = QFrame(self)
        self.info_box.setObjectName("ProjectFolderInfo")
        from krok_helper.theme_workbench import palette as _wb_pal, style_primary_button, themed as _wb_th

        _wb_th(self.info_box, lambda: f"""
            QFrame#ProjectFolderInfo {{
                background: {_wb_pal().input_bg};
                border: 1px solid {_wb_pal().input_border};
                border-radius: 8px;
            }}
            QFrame#ProjectFolderInfo QLabel {{ background: transparent; border: 0; }}
        """)
        info_layout = QVBoxLayout(self.info_box)
        info_layout.setContentsMargins(12, 10, 12, 10)
        info_layout.setSpacing(2)
        self.name_label = QLabel(self.info_box)
        self.name_label.setWordWrap(True)
        _wb_th(self.name_label, lambda: f"color: {_wb_pal().text_primary}; font-weight: 600;")
        self.path_label = QLabel(self.info_box)
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        _wb_th(self.path_label, lambda: f"color: {_wb_pal().text_hint}; font-size: 9pt;")
        info_layout.addWidget(self.name_label)
        info_layout.addWidget(self.path_label)
        layout.addWidget(self.info_box)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.create_button = PrimaryPushButton(FIF.ADD, "", self)
        style_primary_button(self.create_button)
        bind_text(self.create_button.setText, CONTEXT, "新建")
        bind_text(self.create_button.setToolTip, CONTEXT, "在新建位置下建一个文件夹，名称默认取当前解析的视频标题。")
        self.create_button.clicked.connect(self._create)
        self.open_button = PushButton(FIF.FOLDER, "", self)
        bind_text(self.open_button.setText, CONTEXT, "打开")
        bind_text(self.open_button.setToolTip, CONTEXT, "把已有的文件夹设为作品文件夹。")
        self.open_button.clicked.connect(lambda: open_project_folder_interactive(self))
        self.more_button = ToolButton(FIF.MORE, self)
        bind_text(self.more_button.setToolTip, CONTEXT, "更多")
        bind_text(self.more_button.setAccessibleName, CONTEXT, "更多")
        self.more_button.clicked.connect(self._show_menu)
        for button in (self.create_button, self.open_button):
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row.addWidget(self.create_button, 1)
        row.addWidget(self.open_button, 1)
        row.addWidget(self.more_button, 0)
        layout.addLayout(row)

        self._folder.changed.connect(self.refresh)
        self.refresh()

    def _create(self) -> None:
        create_project_folder_interactive(self, self._suggested_name())

    def _show_menu(self) -> None:
        menu = build_project_folder_menu(self, suggested_name=self._suggested_name)
        menu.exec(self.more_button.mapToGlobal(QPoint(0, self.more_button.height())))

    def refresh(self) -> None:
        active = self._folder.active_dir()
        if active is None:
            self.name_label.setText(_t("未设置作品文件夹"))
            self.path_label.setText(_t("新建或打开后，各步默认存到这里。"))
            self.path_label.setToolTip("")
        else:
            self.name_label.setText(active.name or str(active))
            # 只在路径分隔符处折行，避免「C:」单独占一行。
            self.path_label.setText(str(active).replace("\\", "\\\u200b").replace("/", "/\u200b"))
            self.path_label.setToolTip(str(active))

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)
            self.refresh()


class ProjectFolderChip(TransparentPushButton):
    """顶栏上的当前作品文件夹标签；没有作品文件夹时隐藏。"""

    MAX_NAME_CHARS = 10

    def __init__(self, parent: QWidget | None = None) -> None:
        # qfluentwidgets 的按钮构造是重载分派，子类只能走 (parent) 这一种签名。
        super().__init__(parent)
        self.setIcon(FIF.FOLDER)
        self.setObjectName("ProjectFolderChip")
        self._folder = current_project_folder()
        self.clicked.connect(self._show_menu)
        self._folder.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        active = self._folder.active_dir()
        self.setVisible(active is not None)
        if active is None:
            return
        name = active.name or str(active)
        if len(name) > self.MAX_NAME_CHARS:
            name = name[: self.MAX_NAME_CHARS - 1] + "…"
        self.setText(name)
        tip = _t("作品文件夹：{path}", path=str(active))
        self.setToolTip(tip)
        self.setAccessibleName(tip)

    def _show_menu(self) -> None:
        menu = build_project_folder_menu(self, include_create_open=True)
        menu.exec(self.mapToGlobal(QPoint(0, self.height())))

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.refresh()
