"""Hi-Res 混流页（工作流第 6 步）。

**这一页已经是独立对象**，不再是混进主窗口的 mixin：它自己的 15 个属性挂在
自己身上，和外壳的全部往来只有一条路 —— 构造时注入的 :class:`HiResHost`。

本页是工作流的产物终点：``set_video_path`` / ``set_on_vocal_path`` /
``add_off_vocal_paths`` 是其他步骤把素材交过来的入口，外壳的
:mod:`krok_helper.workflow_host` 契约转调它们。

后台任务由本页自己持有（``running_tasks`` / ``is_busy`` 供外壳关窗前查询），
不再往宿主身上挂 ``hires_task`` 槽位。
"""

from __future__ import annotations

import math
import subprocess
import time
from pathlib import Path
from typing import Callable, Protocol, Sequence, runtime_checkable

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QLocale,
    QPropertyAnimation,
    QRectF,
    Qt,
    pyqtProperty,
    pyqtSignal as Signal,
    pyqtSlot,
)
from PyQt6.QtGui import QBrush, QColor, QDoubleValidator, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QProgressBar,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon as FIF,
    IconWidget,
    TransparentToolButton,
    LineEdit as FluentLineEdit,
    PlainTextEdit as QPlainTextEdit,
)

from krok_helper.ui_motion import (
    ActionButton as QPushButton,
    DropHighlight,
    TaskStatusLabel,
    reveal_material,
    show_success,
    PrimaryActionButton as PrimaryPushButton,
)
from krok_helper.qfluent_compat import show_fluent_error, show_fluent_info
from krok_helper.background import BackgroundTask
from krok_helper.config import FFMPEG_DIR_PLACEHOLDER
from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import terminate_process
from krok_helper.localization import localized_processing_message, tr
from krok_helper.media_formats import HIRES_AUDIO_EXTENSIONS, VIDEO_EXTENSIONS
from krok_helper.notifications import play_completion_sound
from krok_helper.pipeline import (
    OUTPUT_NAME_MODE_TEMPLATE,
    resolve_off_output_paths,
    resolve_output_dir,
    resolve_output_paths,
    run_pipeline,
)
from krok_helper.ui_kit import (
    CardWidget,
    ControlBar,
    apply_safe_label_metrics,
    workbench_ui_fonts,
)
from krok_helper.project_folder import current_project_folder
from krok_helper.windows import open_in_explorer

# 作品文件夹记录「本作品手动选过的输出目录」时用的键。
HIRES_OUTPUT_KEY = "hires"

__all__ = ["CardFlipOverlay", "CornerBadge", "DropZoneCard", "HiResHost", "HiResPage"]


def _t(source: str, **values) -> str:
    text = tr("HiRes", source)
    return text.format(**values) if values else text


@runtime_checkable
class HiResHost(Protocol):
    """Hi-Res 页需要外壳提供的全部能力 —— 这一页只能碰到这些。

    这是页面对象化之后 host 面的完整形态：清单从"测试描述现状"变成了真接口，
    页面拿不到接口之外的任何东西。
    """

    def track_background_task(self, task: BackgroundTask) -> BackgroundTask:
        """登记后台任务，让外壳在关窗/强退时统一收尾。"""
        ...

    def resolve_ffmpeg_dir(self) -> Path | None:
        """全局设置里的 ffmpeg 目录（未设置时返回 None，走系统 PATH）。"""
        ...

    def resolve_output_name_mode(self) -> str:
        """输出命名模式：固定名 / 模板。"""
        ...

    def resolve_output_name_templates(self, *, require_valid: bool = False) -> tuple[str, str]:
        """原唱 / 伴奏两个输出文件名模板。

        ``require_valid=True`` 时会校验模板，非法直接抛 ``ProcessingError``。
        """
        ...

    def notify_handoff(self, title: str, content: str) -> None:
        """右下角提示：素材从别的步骤转交过来了。"""
        ...

    def open_settings_window(self, context: str) -> None:
        """打开全局设置对话框的指定分页。"""
        ...

    def is_publish_module_visible(self) -> bool:
        """第 7 步 B 站投稿是否已在全局设置里打开；关着时不提供送去投稿。"""
        ...

    def accept_publish_videos(self, paths: Sequence[Path]) -> int:
        """把导出的成片交给第 7 步 B 站投稿（作为分P），返回实际放入的个数。"""
        ...


class _MaterialPath(QLabel):
    """Keep the complete path for accessibility and elide only its painted text."""

    def __init__(self, text: str):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event) -> None:  # noqa: N802
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, rect.width())
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


class _MuxProgress(QProgressBar):
    """Mixing has no measured percentage. Use a static striped track while busy."""

    def paintEvent(self, event) -> None:  # noqa: N802
        from krok_helper.theme_workbench import palette

        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        track = QRectF(self.rect())
        radius = track.height() / 2
        painter.setBrush(QColor(p.progress_bg))
        painter.drawRoundedRect(track, radius, radius)
        if self.minimum() == self.maximum():
            painter.setBrush(QBrush(QColor(p.progress_chunk), Qt.BrushStyle.BDiagPattern))
        elif self.value() == self.maximum():
            painter.setBrush(QColor(p.success_text))
        else:
            return
        painter.drawRoundedRect(track, radius, radius)


class CornerBadge(QLabel):
    """卡片右上角的小角标；左右键分别发不同的信号。"""

    clicked = Signal()
    rightClicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.rightClicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        # 右键已经用来翻上一条了，别再弹系统菜单。
        event.accept()


class CardFlipOverlay(QWidget):
    """卡片翻页时的翻转覆盖层。

    把切换前的样子拍成位图，横向压扁到 0 再展开成新的一张，看起来像卡片翻了个面。
    覆盖层自己铺满整张卡并填上卡片底色，压住下面真实的控件——否则位图缩窄时会露出
    底下没变的内容，动画就白做了。
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._scale = 1.0
        self._background = QColor("#ffffff")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def prepare(self, pixmap: QPixmap, background: QColor) -> None:
        self._pixmap = pixmap
        self._background = background

    def _get_scale(self) -> float:
        return self._scale

    def _set_scale(self, value: float) -> None:
        self._scale = float(value)
        self.update()

    scale = pyqtProperty(float, fget=_get_scale, fset=_set_scale)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._background)
        if self._pixmap.isNull() or self._scale <= 0.001:
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        ratio = self._pixmap.devicePixelRatio() or 1.0
        width = self._pixmap.width() / ratio
        height = self._pixmap.height() / ratio
        painter.translate(self.width() / 2.0, 0.0)
        painter.scale(max(0.0, self._scale), 1.0)
        painter.drawPixmap(QRectF(-width / 2.0, 0.0, width, height), self._pixmap,
                           QRectF(0, 0, self._pixmap.width(), self._pixmap.height()))


class DropZoneCard(DropHighlight, CardWidget):
    pathChanged = Signal(Path)
    #: 点击移除角标后发出，供页面同步依赖该素材的字段。
    pathsChanged = Signal()
    browseRequested = Signal()

    def __init__(
        self,
        *,
        title: str,
        hint: str,
        extensions: set[str],
        min_height: int = 220,
        icon_text: str | FIF = "",
        accent_key: str = "blue",
        multiple: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.extensions = {ext.lower() for ext in extensions}
        self._accent_key = accent_key
        #: 唯一真相；单文件模式下最多一个元素，``path`` 只是它的视图。
        self.paths: list[Path] = []
        self.multiple = multiple
        self._index = 0
        self._drag_state = "idle"
        #: 当前拖入里能收下的文件数，用来写「松开即可追加 N 个」。
        self._drag_count = 0
        #: 当前这条已不在磁盘上（被移动/删除）。
        self._missing = False
        self._source_title = title
        self._icon_source = icon_text if isinstance(icon_text, FIF) else None
        #: 已画上的 (图标, 颜色)，避免每次拖拽经过都重建图标。
        self._painted_icons: dict[str, tuple] = {}
        self._default_action_text = "点击选择文件，或直接拖进这个区域"

        self.setObjectName("DropZoneCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAcceptDrops(True)
        self.setMinimumHeight(min_height)

        layout = self.createVBoxLayout()
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)
        self._layout = layout

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)

        # 带 self 作 parent：无父 QLabel 在 setVisible(True) 时会作为独立
        # 顶层窗口闪现，随后 addWidget reparent 才把它收回（启动闪小窗根因）。
        # Avoid loading a full color emoji face at several sizes on first
        # paint. Keep text support for custom drop zones.
        if isinstance(icon_text, FIF):
            self.icon_label = IconWidget(self)
            self.icon_label.setFixedSize(20, 20)
        else:
            self.icon_label = QLabel(icon_text, self)
            self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setObjectName("DropZoneIcon")
        self.icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.icon_label.setVisible(bool(icon_text))

        self.title_label = QLabel(title)
        self.title_label.setObjectName("DropZoneTitle")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title_font = self.font()
        title_font.setPointSizeF(11.5)
        title_font.setBold(True)
        apply_safe_label_metrics(self.title_label, title_font)
        title_row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)

        # 多条伴奏时在文件名上方说明「共 N 条」；其余时候文字保留格式说明但不显示。
        self._base_hint = hint
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("DropZoneHint")
        self.hint_label.setWordWrap(True)
        self.hint_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        # 放入后先给醒目的文件名，再给小一号的所在目录；完整路径在悬停提示里。
        self.name_label = _MaterialPath("")
        self.name_label.setObjectName("DropZoneName")
        name_font = self.font()
        name_font.setPointSizeF(12)
        name_font.setBold(True)
        self.name_label.setFont(name_font)
        apply_safe_label_metrics(self.name_label, name_font, top_padding=2, bottom_padding=1)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.name_label.hide()

        self.path_label = _MaterialPath("未选择文件")
        self.path_label.setObjectName("DropZonePath")
        workbench_ui_fonts().bind_fixed(self.path_label)
        self.path_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.path_label.hide()

        self.action_label = QLabel(self._default_action_text)
        self.action_label.setObjectName("DropZoneAction")
        self.action_label.setWordWrap(True)
        self.action_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.action_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._status_badge = QLabel("✓", self)
        self._status_badge.setObjectName("DropZoneStatusBadge")
        self._status_badge.setFixedHeight(22)
        self._status_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status_badge.hide()

        # 多文件卡用序号翻页，所有卡片都可移除当前素材。
        self._page_badge = CornerBadge("1 / 1", self)
        self._page_badge.setObjectName("DropZonePageBadge")
        self._page_badge.setFixedHeight(22)
        self._page_badge.setMinimumWidth(46)
        self._page_badge.clicked.connect(self.show_next)
        self._page_badge.rightClicked.connect(self.show_previous)
        self._page_badge.hide()

        self._remove_badge = CornerBadge("✕", self)
        self._remove_badge.setObjectName("DropZoneRemoveBadge")
        self._remove_badge.setFixedSize(22, 22)
        self._remove_badge.setToolTip("移除当前素材")
        self._remove_badge.clicked.connect(self._on_remove_clicked)
        self._remove_badge.hide()

        title_row.addWidget(self._status_badge)
        title_row.addWidget(self._page_badge)
        title_row.addWidget(self._remove_badge)
        self._flip_overlay = CardFlipOverlay(self)
        self._flip_anim: QPropertyAnimation | None = None

        # 操作区：空卡时铺满卡片、居中放「图标 + 提示 + 支持格式」（与音频合成页的
        # 拖放区同款）；放入后收成底部一行「替换 / 追加」。
        action = QWidget(self)
        action.setObjectName("DropZoneTarget")
        action.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        action.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._action_box = action
        column = QVBoxLayout(action)
        column.setContentsMargins(10, 8, 10, 8)
        column.setSpacing(4)
        self._action_column = column
        self._drop_icon = IconWidget(action)
        self._drop_icon.setFixedSize(26, 26)
        self._format_label = QLabel(hint, action)
        self._format_label.setObjectName("DropZoneFormat")
        self._format_label.setWordWrap(True)
        self._format_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addStretch(1)
        column.addWidget(self._drop_icon, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(self.action_label)
        column.addWidget(self._format_label)
        column.addStretch(1)

        layout.addLayout(title_row)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.name_label)
        layout.addWidget(self.path_label)
        layout.addStretch(1)
        layout.addWidget(action)
        self.retranslate_ui()
        # 跟随主题切换重刷颜色（延迟到下个 event loop iter，参见
        # WorkflowStepButton 同名说明）。
        from krok_helper.theme_workbench import theme
        theme.changed.connect(self._on_theme_changed)

    @pyqtSlot()
    def _on_theme_changed(self) -> None:
        from krok_helper.theme_workbench import schedule_theme_refresh
        schedule_theme_refresh(self, self._refresh_style_safe)

    def _refresh_style_safe(self) -> None:
        try:
            self._refresh_style()
        except RuntimeError:
            pass

    def retranslate_ui(self) -> None:
        self.title_label.setText(_t(self._source_title))
        self._remove_badge.setToolTip(_t("移除当前素材"))
        self._refresh_paths_ui()

    def _current_background(self) -> str:
        return getattr(self, "_background_color", "#FFFFFF")

    @property
    def path(self) -> Path | None:
        """当前显示的那条；多文件模式下随序号变化。"""
        if not self.paths:
            return None
        return self.paths[min(self._index, len(self.paths) - 1)]

    def accepts(self, path: Path) -> bool:
        return path.is_file() and path.suffix.lower() in self.extensions

    def set_path(self, path: Path) -> None:
        """设为唯一一条（多文件模式下等于清空后重放）。"""
        changed = self.path != path
        self.paths = [path]
        self._index = 0
        self._drag_state = "idle"
        self._refresh_paths_ui()
        if changed:
            reveal_material(self.name_label, self.path_label)

    def add_paths(self, paths: Sequence[Path]) -> list[Path]:
        """追加若干条并跳到第一条新加入的；返回真正加进去的（去重后）。"""
        if not self.multiple:
            if paths:
                self.set_path(Path(paths[-1]))
                return [Path(paths[-1])]
            return []
        existing = {str(item).lower() for item in self.paths}
        added = [Path(item) for item in paths if str(item).lower() not in existing]
        if not added:
            return []
        first_new = len(self.paths)
        self.paths.extend(added)
        self._drag_state = "idle"
        self._go_to(first_new, animate=bool(first_new))
        if not first_new:
            reveal_material(self.name_label, self.path_label)
        return added

    def remove_current(self) -> None:
        """移除当前显示的这条，停在原位（即自动落到下一条）。"""
        if not self.paths:
            return
        index = min(self._index, len(self.paths) - 1)
        self.paths.pop(index)
        self._index = min(index, max(0, len(self.paths) - 1))
        self._refresh_paths_ui()

    def clear_path(self) -> None:
        self.paths = []
        self._index = 0
        self._drag_state = "idle"
        self._refresh_paths_ui()

    # ── 多文件翻页 ────────────────────────────────────────────────
    def _go_to(self, index: int, *, animate: bool = True) -> None:
        if not self.paths:
            return
        index %= len(self.paths)
        if index == self._index:
            self._refresh_paths_ui()
            return
        if not animate or not self.isVisible():
            self._index = index
            self._refresh_paths_ui()
            return
        self._flip_to(index)

    def show_next(self) -> None:
        self._go_to(self._index + 1)

    def show_previous(self) -> None:
        self._go_to(self._index - 1)

    def _refresh_paths_ui(self) -> None:
        current = self.path
        self._missing = current is not None and not current.is_file()
        self.name_label.setText(current.name if current is not None else "")
        self.name_label.setVisible(current is not None)
        self.path_label.setVisible(current is not None)
        self.path_label.setText(str(current.parent) if current is not None else _t("未选择文件"))
        self.setToolTip(str(current) if current is not None else "")
        total = len(self.paths)
        show_pager = self.multiple and total > 1
        self._page_badge.setVisible(show_pager)
        if show_pager:
            self._page_badge.setText(f"{min(self._index, total - 1) + 1} / {total}")
            self._page_badge.setToolTip(_t("左键下一条，右键上一条"))
        self._remove_badge.setVisible(current is not None)
        if show_pager:
            self.hint_label.setText(_t("已放入 {total} 个伴奏音频，将各生成一个混流视频。", total=total))
        else:
            self.hint_label.setText(_t(self._base_hint))
        self._format_label.setText(_t(self._base_hint))
        # 格式说明只在空卡的居中提示里出现；多条伴奏时在文件名上方说明「共 N 条」。
        self.hint_label.setVisible(show_pager)
        self._refresh_style()

    def _flip_to(self, index: int) -> None:
        anim, self._flip_anim = self._flip_anim, None
        try:
            # 动画用的是 DeleteWhenStopped，跑完 C++ 对象就没了；这里可能拿到一个
            # 已经析构的壳子（连点翻页就会撞上），所以要兜住 RuntimeError。
            if anim is not None and anim.state() == QAbstractAnimation.State.Running:
                anim.stop()
        except RuntimeError:
            pass

        overlay = self._flip_overlay
        overlay.setGeometry(self.rect())
        overlay.prepare(self.grab(), QColor(self._current_background()))
        overlay.show()
        overlay.raise_()

        forward = QPropertyAnimation(overlay, b"scale", self)
        forward.setDuration(110)
        forward.setStartValue(1.0)
        forward.setEndValue(0.0)
        forward.setEasingCurve(QEasingCurve.Type.InCubic)

        def _swap() -> None:
            self._index = index
            self._refresh_paths_ui()
            overlay.hide()  # 抓图时别把覆盖层自己也抓进去
            overlay.prepare(self.grab(), QColor(self._current_background()))
            overlay.show()
            overlay.raise_()
            back = QPropertyAnimation(overlay, b"scale", self)
            back.setDuration(130)
            back.setStartValue(0.0)
            back.setEndValue(1.0)
            back.setEasingCurve(QEasingCurve.Type.OutCubic)

            def _done() -> None:
                overlay.hide()
                self._flip_anim = None  # 别留下指向已析构对象的引用

            back.finished.connect(_done)
            self._flip_anim = back
            back.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

        forward.finished.connect(_swap)
        self._flip_anim = forward
        forward.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    _hover_radius = 10

    def _highlight_color(self) -> str | None:
        from krok_helper.theme_workbench import palette, scheme_for_accent

        if self._drag_state == "reject":
            return None
        scheme = scheme_for_accent(self._accent_key)
        return (scheme.dark if palette().is_dark else scheme.light).primary

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.browseRequested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def _accepted_drops(self, mime) -> list[Path]:
        """拖进来的东西里挑出能收的；单文件模式只取第一个。"""
        paths = [Path(url.toLocalFile()).expanduser() for url in mime.urls()]
        usable = [path for path in paths if str(path) and self.accepts(path)]
        if not self.multiple:
            return usable[:1]
        return usable

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        accepted = self._accepted_drops(event.mimeData())
        self._drag_count = len(accepted)
        if accepted:
            self._drag_state = "accept"
            self._refresh_style()
            event.acceptProposedAction()
            return
        self._drag_state = "reject"
        self._refresh_style()
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._drag_state = "idle"
        self._refresh_style()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        accepted = self._accepted_drops(event.mimeData())
        self._drag_state = "idle"
        if not accepted:
            self._refresh_style()
            event.ignore()
            return
        added = self.add_paths(accepted)
        event.acceptProposedAction()
        if added:
            self.pathChanged.emit(added[0])

    def _on_remove_clicked(self) -> None:
        self.remove_current()
        self.pathsChanged.emit()

    def _paint_icon(self, widget: IconWidget, key: str, source: FIF | None, color: str) -> None:
        if source is None or self._painted_icons.get(key) == (source, color):
            return
        self._painted_icons[key] = (source, color)
        widget.setIcon(source.icon(color=QColor(color)))

    def _refresh_style(self) -> None:
        from krok_helper.theme_workbench import palette, scheme_for_accent

        p = palette()
        scheme = scheme_for_accent(self._accent_key)
        role = scheme.dark if p.is_dark else scheme.light
        selected = self.path is not None
        missing = selected and self._missing
        dragging = self._drag_state != "idle"
        action_values: dict[str, int] = {}
        self._set_drop_active(self._drag_state == "accept")

        if selected:
            # 已放入：整张卡染上本卡的强调色、加粗描边；底部「替换 / 追加」一行
            # 用透明底同色描边，和卡片融成一体。
            background, border, line, width = role.selection_bg, role.primary, "solid", 2
            accent, edge = role.result_text, role.hover_border
            action_text = "点击或拖入更多伴奏以追加" if self.multiple else "点击或拖入新文件以替换"
            if missing:
                background, border = p.error_bg, p.error_text
                accent = edge = p.error_text
        else:
            # 空卡：凹进去的浅底虚线框，像音频合成页的拖放区。
            background, border, line, width = p.input_bg, p.input_border_hover, "dashed", 1
            accent, edge = p.text_primary, role.hover_border
            action_text = self._default_action_text
        drop_icon = FIF.FOLDER_ADD
        icon_color = p.error_text if missing else role.primary
        if self._drag_state == "reject":
            background, border, line, width = p.error_bg, p.error_text, "dashed", 2
            accent = icon_color = p.error_text
            action_text = "这个文件类型不支持，请换一个文件"
        elif self._drag_state == "accept":
            background = role.selection_bg if selected else role.subtle_bg
            border, line, width = role.primary, "dashed", 2
            accent, drop_icon = role.result_text, FIF.DOWNLOAD
            if self.multiple and selected:
                action_text = "松开鼠标即可追加 {count} 个文件"
                action_values = {"count": max(self._drag_count, 1)}
            elif selected:
                action_text = "松开鼠标即可替换当前文件"
            else:
                action_text = "松开鼠标即可导入这个文件"

        # 空卡（或拖拽经过空卡）时操作区铺满并居中；放入后收到底部一行。
        centered = not selected
        self._layout.setStretch(4, 0 if centered else 1)
        self._layout.setStretch(5, 1 if centered else 0)
        self._action_column.setStretch(0, 1 if centered else 0)
        self._action_column.setStretch(4, 1 if centered else 0)
        self._action_column.setContentsMargins(10, 8, 10, 8)
        self._drop_icon.setVisible(centered)
        self._format_label.setVisible(centered)
        self._paint_icon(self._drop_icon, "drop", drop_icon, icon_color)
        if isinstance(self.icon_label, IconWidget):
            self._paint_icon(self.icon_label, "title", self._icon_source,
                             p.error_text if missing else role.primary)
        self.action_label.setText(_t(action_text, **action_values))
        self._status_badge.setVisible(selected)
        self._status_badge.setText(_t("! 文件不存在") if missing else _t("✓ 已放入"))
        self._status_badge.setToolTip(
            _t("这个文件已被移动或删除，请重新选择或移除。") if missing else ""
        )
        badge_bg = p.error_text if missing else p.success_text
        target_border = (border if dragging else edge) if selected else "transparent"
        self._background_color = background
        # Changing the current file or paging through accompaniments usually
        # needs only a label update. Avoid repolishing the entire card then.
        sheet = f"""
            QFrame#DropZoneCard {{
                background: {background};
                border: {width}px {line} {border};
                border-radius: 10px;
            }}
            QFrame#DropZoneCard QLabel {{ background: transparent; border: 0; }}
            QLabel#DropZoneTitle {{
                color: {p.title_text}; font-size: 11.5pt; font-weight: 700;
            }}
            QLabel#DropZoneHint {{ color: {p.text_secondary}; font-size: 9.5pt; }}
            QLabel#DropZoneName {{
                color: {p.error_text if missing else p.text_primary};
                font-size: 12pt; font-weight: 700;
            }}
            QLabel#DropZonePath {{ color: {p.text_secondary}; font-size: 9pt; }}
            QWidget#DropZoneTarget {{
                background: transparent; border-radius: 7px;
                border: 1px solid {target_border};
            }}
            QLabel#DropZoneAction {{
                color: {accent}; font-size: {"10.5pt" if centered else "10pt"}; font-weight: 600;
            }}
            QLabel#DropZoneFormat {{ color: {p.text_hint}; font-size: 9pt; }}
            QFrame#DropZoneCard QLabel#DropZoneStatusBadge {{
                background: {badge_bg}; color: {p.card_bg};
                border-radius: 11px; font-size: 9.5pt; font-weight: 700; padding: 0 9px;
            }}
            QFrame#DropZoneCard QLabel#DropZonePageBadge {{
                background: transparent; color: {accent};
                border: 1px solid {edge};
                border-radius: 11px; font-size: 10pt; font-weight: 700; padding: 0 8px;
            }}
            QFrame#DropZoneCard QLabel#DropZonePageBadge:hover {{
                border-color: {role.primary};
            }}
            QFrame#DropZoneCard QLabel#DropZoneRemoveBadge {{
                background: transparent; color: {p.text_secondary};
                border: 1px solid {edge}; border-radius: 11px;
            }}
            QFrame#DropZoneCard QLabel#DropZoneRemoveBadge:hover {{
                background: {p.error_bg}; border-color: {p.error_text}; color: {p.error_text};
            }}
        """
        if sheet != self.styleSheet():
            self.setStyleSheet(sheet)


class HiResPage(QWidget):
    """Hi-Res 混流页 —— 独立控件，不再混进主窗口。

    与外壳的全部往来都经过 :class:`HiResHost`；除此之外它只碰自己的成员。
    """

    def __init__(
        self, *, host: HiResHost, parent: QWidget | None = None, defer_layout: bool = False,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._task: BackgroundTask | None = None
        self._hires_cancel_requested = False
        self._hires_process: subprocess.Popen | None = None
        self._hires_expected_outputs: list[Path] = []
        self._hires_completed_outputs: list[Path] = []
        self._hires_preexisting_outputs: set[Path] = set()
        self._pre_roll_audio_path: Path | None = None
        self._post_roll_audio_path: Path | None = None
        self._static_texts: list[tuple[Callable[[str], None], str]] = []
        self._status_source = "准备就绪"
        self._status_values = {}
        self._ffmpeg_dir_text = ""
        if not defer_layout:
            for _ in self.prepare_layout():
                pass

    def prepare_layout(self):
        """Keep the page private until all controls and bindings are ready."""
        yield from self._build_ui()
        current_project_folder().changed.connect(self._refresh_output_dir_label)
        self.retranslate_ui()

    def _register_task(self, task: BackgroundTask) -> BackgroundTask:
        self._task = task
        task.finished.connect(self._forget_task)
        return self._host.track_background_task(task)

    def _forget_task(self) -> None:
        self._task = None

    def set_ffmpeg_dir_text(self, text: str) -> None:
        """外壳改了 ffmpeg 目录后调一次 —— 页面上那行说明文字跟着更新。"""
        self._ffmpeg_dir_text = text
        self.hires_ffmpeg_label.setText(text or _t(FFMPEG_DIR_PLACEHOLDER))

    def _set_hires_status(self, source: str, **values) -> None:
        self._status_source = source
        self._status_values = values
        self.hires_status_label.setText(_t(source, **values))

    def retranslate_ui(self) -> None:
        for setter, source in self._static_texts:
            setter(_t(source))
        for zone in (self.video_zone, self.on_vocal_zone, self.off_vocal_zone):
            zone.retranslate_ui()
        self._refresh_output_dir_label()
        self.set_ffmpeg_dir_text(self._ffmpeg_dir_text)
        self._update_roll_audio_field("pre", self._pre_roll_audio_path)
        self._update_roll_audio_field("post", self._post_roll_audio_path)
        self._set_hires_status(self._status_source, **self._status_values)

    def is_busy(self) -> bool:
        """本页是否有活儿在跑 —— 外壳关窗前会问。"""
        return self._is_hires_running()

    def running_tasks(self) -> list[BackgroundTask]:
        return [self._task] if self._task is not None and self._task.isRunning() else []

    def update_blocking_labels(self) -> list[str]:
        return [_t("Hi-Res 混流－混流处理中")] if self.is_busy() else []

    def accept_separated_accompaniment(self, paths: Sequence[Path]) -> list[Path]:
        """第 2 步分离出的伴奏放进第 6 步的伴奏卡（追加，不顶掉已有的）。

        只放素材、不切页面：用户往往还要在第 2 步接着分下一首，跳走反而打断。
        """
        accepted = self.add_off_vocal_paths(paths)
        if accepted:
            detail = (
                _t("「{name}」已放入第 6 步 Hi-Res 混流的伴奏卡。", name=accepted[0].name)
                if len(accepted) == 1
                else _t("{count} 个伴奏已放入第 6 步 Hi-Res 混流的伴奏卡。", count=len(accepted))
            )
            self._host.notify_handoff(_t("伴奏已交给下一步"), detail)
        return accepted

    def accept_source_as_on_vocal(self, path: Path) -> bool:
        """第 2 步分离用的那份原始音频放进原唱卡。

        原唱只有一张卡，所以这里是**覆盖**而不是追加 —— 用户是在分离完成的
        对话框里明确勾选了才会走到这条路，覆盖了什么在提示里说清楚。
        同样只放素材、不切页面（跟伴奏转交一致）。
        """
        path = Path(path)
        if not path.is_file():
            return False
        previous = self.on_vocal_zone.path
        self.set_on_vocal_path(path)
        detail = _t("「{name}」已放入第 6 步 Hi-Res 混流的原唱卡。", name=path.name)
        if previous is not None and previous != path:
            detail += "\n" + _t("原先的「{name}」已被替换。", name=previous.name)
        self._host.notify_handoff(_t("原唱已交给下一步"), detail)
        return True

    def _build_ui(self):
        from qfluentwidgets import CaptionLabel, StrongBodyLabel

        from krok_helper.theme_workbench import (
            palette as _wb_pal,
            style_description,
            style_inset_edit,
            style_primary_button,
            themed as _wb_th,
        )

        def bind_captions(*widgets):
            self._static_texts.extend((w.setText, w.text()) for w in widgets)

        def card_header(source: str, icon: FIF, color: str, parent: QWidget) -> QHBoxLayout:
            """卡片标题行：彩色图标 + 粗体标题，与音频合成 / 投稿页同款。"""
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            icon_widget = IconWidget(icon.icon(color=QColor(color)), parent)
            icon_widget.setFixedSize(20, 20)
            title = StrongBodyLabel(source, parent)
            bind_captions(title)
            row.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
            return row

        def field_label(source: str, parent: QWidget) -> QLabel:
            label = QLabel(source, parent)
            _wb_th(label, lambda: f"color: {_wb_pal().text_secondary}; font-size: 10pt; background: transparent;")
            bind_captions(label)
            return label

        shell = QVBoxLayout(self)
        shell.setContentsMargins(20, 14, 20, 14)
        shell.setSpacing(12)

        # ── 素材：三张拖放卡 ───────────────────────────────────────────
        material_card = CardWidget(radius=10, padding=(16, 14, 16, 16), spacing=12)
        material_layout = material_card.createVBoxLayout()
        material_header = card_header("素材", FIF.LIBRARY, "#F04452", material_card)
        material_hint = CaptionLabel("至少放入一条音频；字幕视频决定输出文件名和输出目录。", material_card)
        style_description(material_hint)
        bind_captions(material_hint)
        material_header.addSpacing(4)
        material_header.addWidget(material_hint, 1, Qt.AlignmentFlag.AlignVCenter)
        material_layout.addLayout(material_header)

        card_row = QHBoxLayout()
        card_row.setContentsMargins(0, 0, 0, 0)
        card_row.setSpacing(12)
        self.video_zone = DropZoneCard(
            title="字幕视频",
            hint="支持 mkv / mp4 / mov / avi",
            extensions=VIDEO_EXTENSIONS,
            min_height=168,
            icon_text=FIF.MOVIE,
            accent_key="blue",
            parent=material_card,
        )
        self.video_zone.browseRequested.connect(self._choose_video)
        self.video_zone.pathChanged.connect(self.set_video_path)
        self.video_zone.pathsChanged.connect(self._refresh_video_fields)

        self.on_vocal_zone = DropZoneCard(
            title="原唱音频",
            hint="支持 flac / wav / mp3 / m4a / aac / ape / alac / mkv / mp4",
            extensions=HIRES_AUDIO_EXTENSIONS,
            min_height=168,
            icon_text=FIF.MICROPHONE,
            accent_key="violet",
            parent=material_card,
        )
        self.on_vocal_zone.browseRequested.connect(self._choose_on_audio)
        self.on_vocal_zone.pathChanged.connect(self.set_on_vocal_path)

        self.off_vocal_zone = DropZoneCard(
            title="伴奏音频",
            hint="可放入多条，每条各出一个视频\n支持 flac / wav / mp3 / m4a / aac / ape / alac / mkv / mp4",
            extensions=HIRES_AUDIO_EXTENSIONS,
            min_height=168,
            icon_text=FIF.MUSIC,
            accent_key="mint",
            multiple=True,
            parent=material_card,
        )
        self.off_vocal_zone.browseRequested.connect(self._choose_off_audio)
        # 不接 pathChanged -> set_off_vocal_path：多文件卡在拖放里已经把自己更新好了，
        # 再回写一次等于 set_path，会把整份列表塌成一条。

        card_row.addWidget(self.video_zone, 1)
        card_row.addWidget(self.on_vocal_zone, 1)
        card_row.addWidget(self.off_vocal_zone, 1)
        material_layout.addLayout(card_row)
        shell.addWidget(material_card)
        yield

        # ── 输出：目录 + 视频内前后黑 ─────────────────────────────────
        settings_card = CardWidget(radius=10, padding=(16, 14, 16, 16), spacing=10)
        settings_layout = settings_card.createGridLayout()
        settings_layout.setHorizontalSpacing(12)
        settings_layout.setVerticalSpacing(10)
        settings_header = card_header("输出", FIF.FOLDER, "#2F6BFF", settings_card)
        settings_header.addStretch(1)
        settings_button = QPushButton(FIF.SETTING, "命名设置", settings_card)
        settings_button.setToolTip("输出文件命名、FFmpeg 目录等偏好在设置窗口中调整。")
        settings_button.clicked.connect(lambda: self._host.open_settings_window("hires"))
        settings_header.addWidget(settings_button)
        settings_layout.addLayout(settings_header, 0, 0, 1, 2)

        # 未挂到布局：FFmpeg 目录只在设置窗口里改，这里保留文字供外壳同步。
        self.hires_ffmpeg_label = QLabel(FFMPEG_DIR_PLACEHOLDER)
        self.hires_ffmpeg_label.setWordWrap(True)

        output_field = QWidget(settings_card)
        output_field.setObjectName("HiResOutputField")
        output_field.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        output_field.setMinimumHeight(34)
        output_row = QHBoxLayout(output_field)
        output_row.setContentsMargins(12, 0, 12, 0)
        self.output_dir_label = _MaterialPath("跟随字幕视频所在目录")
        output_row.addWidget(self.output_dir_label, 1)
        _wb_th(output_field, lambda: (
            f"QWidget#HiResOutputField {{ background: {_wb_pal().input_bg};"
            f" border: 1px solid {_wb_pal().input_border}; border-radius: 8px; }}"
            f" QWidget#HiResOutputField QLabel {{ background: transparent; border: 0;"
            f" color: {_wb_pal().text_primary}; font-size: 10.5pt; }}"
        ))
        settings_layout.addWidget(field_label("输出目录", settings_card), 1, 0)
        settings_layout.addWidget(output_field, 1, 1)
        settings_layout.setColumnStretch(1, 1)
        yield

        timing_hint = (
            "从字幕成片转交时自动带入；手动选择成片时按秒填写，例如 1.200。"
        )

        def _make_roll_row(title: str, segment: str) -> QHBoxLayout:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            time_edit = self._make_roll_seconds_edit(timing_hint)
            style_inset_edit(time_edit)
            time_edit.setFixedWidth(88)
            seconds_label = field_label("秒", settings_card)
            path_label = field_label("音频路径", settings_card)
            path_edit = FluentLineEdit(self)
            style_inset_edit(path_edit)
            path_edit.setReadOnly(True)
            path_edit.setPlaceholderText("未设置（从原视频截取）")
            tag = QLabel("原视频截取", settings_card)
            tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tag.setFixedHeight(24)
            _wb_th(tag, lambda: (
                f"background: {_wb_pal().accent_subtle_bg}; color: {_wb_pal().result_accent_text};"
                " border-radius: 12px; padding: 0 10px; font-size: 9pt; font-weight: 600;"
            ))
            tag.setToolTip("没有单独的音频时，从所选字幕视频中截取这一段。")
            browse = QPushButton(FIF.FOLDER, "浏览")
            browse.clicked.connect(
                lambda _checked=False, key=segment: self._choose_roll_audio(key)
            )
            row.addWidget(time_edit)
            row.addWidget(seconds_label)
            row.addSpacing(14)
            row.addWidget(path_label)
            row.addWidget(path_edit, 1)
            row.addWidget(tag)
            row.addWidget(browse)
            bind_captions(tag, browse)
            self._static_texts.extend((
                (time_edit.setToolTip, timing_hint),
                (path_edit.setPlaceholderText, path_edit.placeholderText()),
                (tag.setToolTip, tag.toolTip()),
            ))
            if segment == "pre":
                self.pre_roll_edit = time_edit
                self.pre_roll_audio_edit = path_edit
                self.pre_roll_audio_tag = tag
            else:
                self.post_roll_edit = time_edit
                self.post_roll_audio_edit = path_edit
                self.post_roll_audio_tag = tag
            return row

        settings_layout.addWidget(field_label("视频内前黑时长", settings_card), 2, 0)
        settings_layout.addLayout(_make_roll_row("视频内前黑时长", "pre"), 2, 1)
        yield
        settings_layout.addWidget(field_label("视频内后黑时长", settings_card), 3, 0)
        settings_layout.addLayout(_make_roll_row("视频内后黑时长", "post"), 3, 1)
        shell.addWidget(settings_card)
        yield

        # ── 处理日志 ──────────────────────────────────────────────────
        log_panel = CardWidget(radius=10, padding=(16, 14, 16, 16), spacing=10)
        log_layout = log_panel.createVBoxLayout()
        log_header = card_header("处理日志", FIF.COMMAND_PROMPT, "#7A5AF8", log_panel)
        log_header.addStretch(1)
        copy_log_btn = TransparentToolButton(FIF.COPY)
        copy_log_btn.setFixedSize(28, 28)
        copy_log_btn.setToolTip("复制全部日志")
        copy_log_btn.clicked.connect(self._copy_hires_log)
        self._copy_log_button = copy_log_btn
        clear_log_btn = TransparentToolButton(FIF.DELETE)
        clear_log_btn.setFixedSize(28, 28)
        clear_log_btn.setToolTip("清空日志")
        log_header.addWidget(copy_log_btn)
        log_header.addWidget(clear_log_btn)
        self.hires_log = QPlainTextEdit()
        self.hires_log.setObjectName("LogText")
        workbench_ui_fonts().bind_fixed(self.hires_log)
        self.hires_log.setReadOnly(True)
        self.hires_log.setMinimumHeight(52)
        clear_log_btn.clicked.connect(self.hires_log.clear)
        self.hires_log.setPlaceholderText("运行后将在此显示 FFmpeg 输出与处理进度...")
        _wb_th(self.hires_log, lambda: (
            "QPlainTextEdit#LogText {{"
            " background: {bg};"
            " border: 1px solid {border};"
            " border-radius: 8px;"
            " color: {color};"
            " font-size: 10pt;"
            " padding: 10px;"
            "}}"
        ).format(
            bg=_wb_pal().log_bg,
            border=_wb_pal().input_border,
            color=_wb_pal().log_text,
        ))
        log_layout.addLayout(log_header)
        log_layout.addWidget(self.hires_log, 1)
        shell.addWidget(log_panel, 1)
        yield

        # ── 操作栏 ────────────────────────────────────────────────────
        controls_bar = ControlBar()
        controls = controls_bar.createHBoxLayout()
        self.hires_start_button = PrimaryPushButton(FIF.PLAY, "开始生成")
        style_primary_button(self.hires_start_button)
        self.hires_start_button.clicked.connect(self._start_hires)
        self.hires_cancel_button = QPushButton(FIF.CANCEL_MEDIUM, "取消生成")
        self.hires_cancel_button.setEnabled(False)
        self.hires_cancel_button.clicked.connect(self._stop_hires)
        clear_button = QPushButton(FIF.BROOM, "清空已选文件")
        clear_button.clicked.connect(self._clear_hires_inputs)
        open_output_button = QPushButton(FIF.FOLDER, "打开输出目录")
        open_output_button.clicked.connect(self._open_hires_output_dir)
        self.hires_progress = _MuxProgress()
        self.hires_progress.setRange(0, 1)
        self.hires_progress.setValue(0)
        self.hires_progress.setMaximumWidth(220)
        self.hires_progress.setMinimumWidth(60)
        self.hires_progress.setFixedHeight(6)
        self.hires_progress.setTextVisible(False)
        self.hires_status_label = TaskStatusLabel("准备就绪")
        self.hires_status_label.setStyleSheet("font-size: 10pt; font-weight: 400;")
        # 由 ``_set_hires_status_color`` 在状态变化时单独驱动 —— 不挂 themed()，
        # 否则会把动态 success/error/processing 颜色覆盖回 idle 文字色。
        self._set_hires_status_color(None)
        controls.addWidget(self.hires_start_button)
        controls.addWidget(self.hires_cancel_button)
        controls.addWidget(clear_button)
        controls.addWidget(open_output_button)
        controls.addStretch(1)
        controls.addWidget(self.hires_progress, 1)
        controls.addSpacing(12)
        controls.addWidget(self.hires_status_label)
        controls_bar.apply_button_metrics(self.hires_start_button, self.hires_cancel_button, clear_button, open_output_button)
        self.hires_start_button.setMinimumWidth(120)
        shell.addWidget(controls_bar)
        bind_captions(settings_button, self.hires_start_button, self.hires_cancel_button,
                      clear_button, open_output_button)
        self._static_texts.extend((
            (settings_button.setToolTip, settings_button.toolTip()),
            (copy_log_btn.setToolTip, copy_log_btn.toolTip()),
            (copy_log_btn.setAccessibleName, copy_log_btn.toolTip()),
            (clear_log_btn.setToolTip, clear_log_btn.toolTip()),
            (clear_log_btn.setAccessibleName, clear_log_btn.toolTip()),
            (self.hires_log.setPlaceholderText, self.hires_log.placeholderText()),
        ))

    @staticmethod
    def _format_roll_seconds(value_ms: int | None) -> str:
        return f"{max(int(value_ms or 0), 0) / 1000.0:.3f}"

    def _make_roll_seconds_edit(self, tooltip: str) -> FluentLineEdit:
        edit = FluentLineEdit(self)
        edit.setFixedWidth(90)
        edit.setAlignment(Qt.AlignmentFlag.AlignRight)
        edit.setPlaceholderText("0.000")
        edit.setToolTip(tooltip)
        validator = QDoubleValidator(0.0, 3_600.0, 3, edit)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        validator.setLocale(QLocale.c())
        edit.setValidator(validator)
        edit.setText("0.000")
        return edit

    def _roll_seconds_value(self, edit: FluentLineEdit, label: str) -> int:
        text = edit.text().strip()
        if not text:
            return 0
        try:
            value = float(text)
        except ValueError as exc:
            raise ProcessingError(_t("{label}需填写秒数，例如 1.200。", label=_t(label))) from exc
        if not math.isfinite(value) or value < 0:
            raise ProcessingError(_t("{label}需填写不小于 0 的秒数，例如 1.200。", label=_t(label)))
        return int(round(value * 1000))

    def set_video_path(
        self,
        path: Path,
        *,
        pre_roll_ms: int | None = None,
        post_roll_ms: int | None = None,
        pre_roll_audio_path: str | None = None,
        post_roll_audio_path: str | None = None,
    ) -> None:
        self.video_zone.set_path(path)
        self._refresh_video_fields(
            pre_roll_ms=pre_roll_ms,
            post_roll_ms=post_roll_ms,
            pre_roll_audio_path=pre_roll_audio_path,
            post_roll_audio_path=post_roll_audio_path,
        )

    def _refresh_video_fields(
        self,
        *,
        pre_roll_ms: int | None = None,
        post_roll_ms: int | None = None,
        pre_roll_audio_path: str | None = None,
        post_roll_audio_path: str | None = None,
    ) -> None:
        """同步当前视频的输出目录和前后黑设置，移除视频时恢复空态。"""
        self._refresh_output_dir_label()
        # 工作流转交会显式带入；手动选择视频则回到“无前后黑”，由用户按秒填写。
        self.pre_roll_edit.setText(self._format_roll_seconds(pre_roll_ms or 0))
        self.post_roll_edit.setText(self._format_roll_seconds(post_roll_ms or 0))
        self._pre_roll_audio_path = (
            Path(pre_roll_audio_path) if pre_roll_audio_path else None
        )
        self._post_roll_audio_path = (
            Path(post_roll_audio_path) if post_roll_audio_path else None
        )
        self._update_roll_audio_field("pre", self._pre_roll_audio_path)
        self._update_roll_audio_field("post", self._post_roll_audio_path)

    def _update_roll_audio_field(self, segment: str, path: Path | None) -> None:
        edit = (
            self.pre_roll_audio_edit if segment == "pre" else self.post_roll_audio_edit
        )
        tag = (
            self.pre_roll_audio_tag if segment == "pre" else self.post_roll_audio_tag
        )
        available = path is not None and path.is_file()
        edit.setText(str(path) if available else "")
        # 没有显式路径时从所选的视频成片截取；有路径则一律用路径。
        tag.setVisible(not available)
        edit.setToolTip(
            str(path)
            if available
            else _t("未设置路径时从所选视频成片截取；第五步交接会自动带入路径。")
        )

    def _choose_roll_audio(self, segment: str) -> None:
        current = (
            self._pre_roll_audio_path if segment == "pre" else self._post_roll_audio_path
        )
        start_dir = current_project_folder().dialog_start_dir(current)
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            _t("选择视频内前黑音频") if segment == "pre" else _t("选择视频内后黑音频"),
            start_dir,
            _t("音频/视频文件 (*.flac *.wav *.mp3 *.m4a *.aac *.ape *.alac *.mp4 *.mkv *.mov *.avi);;所有文件 (*.*)"),
        )
        if not path_str:
            return
        path = Path(path_str)
        if segment == "pre":
            self._pre_roll_audio_path = path
        else:
            self._post_roll_audio_path = path
        self._update_roll_audio_field(segment, path)

    def set_on_vocal_path(self, path: Path) -> None:
        self.on_vocal_zone.set_path(path)

    def set_off_vocal_path(self, path: Path) -> None:
        self.off_vocal_zone.set_path(path)

    def add_off_vocal_paths(self, paths: Sequence[Path]) -> list[Path]:
        """追加伴奏（不覆盖已有的）；音频分离的转交也走这里。"""
        return self.off_vocal_zone.add_paths(list(paths))

    def _choose_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("选择字幕视频"), current_project_folder().dialog_start_dir(self.video_zone.path), _t("视频文件 (*.mkv *.mp4 *.mov *.avi);;所有文件 (*.*)"))
        if path:
            self.set_video_path(Path(path))

    def _audio_start_dir(self, current_audio: Path | None) -> str:
        folder = current_project_folder()
        project = folder.active_dir()
        if project is not None:
            return str(project)
        video = self.video_zone.path
        if video is not None and video.parent.is_dir():
            return str(video.parent)
        return folder.dialog_start_dir(current_audio)

    def _choose_on_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            _t("选择原唱音频"),
            self._audio_start_dir(self.on_vocal_zone.path),
            _t("音频文件 (*.flac *.wav *.mp3 *.m4a *.aac *.ape *.alac *.mkv *.mp4);;所有文件 (*.*)"),
        )
        if path:
            self.set_on_vocal_path(Path(path))

    def _choose_off_audio(self) -> None:
        # 伴奏可以有多条，每条各出一个混流视频，所以这里允许多选。
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            _t("选择伴奏音频（可多选）"),
            self._audio_start_dir(self.off_vocal_zone.path),
            _t("音频文件 (*.flac *.wav *.mp3 *.m4a *.aac *.ape *.alac *.mkv *.mp4);;所有文件 (*.*)"),
        )
        if paths:
            self.add_off_vocal_paths([Path(item) for item in paths])

    def _validate_hires_inputs(
        self,
    ) -> tuple[
        Path,
        Path | None,
        list[Path],
        Path,
        Path | None,
        str,
        str | None,
        str | None,
        int,
        int,
        Path | None,
        Path | None,
    ]:
        video_path = self.video_zone.path
        on_vocal_path = self.on_vocal_zone.path
        off_vocal_paths = list(self.off_vocal_zone.paths)
        ffmpeg_dir = self._host.resolve_ffmpeg_dir()
        output_name_mode = self._host.resolve_output_name_mode()

        missing: list[str] = []
        if video_path is None or not video_path.is_file():
            missing.append(_t("字幕视频"))
        if on_vocal_path is not None and not on_vocal_path.is_file():
            missing.append(_t("原唱音频"))
        if any(not path.is_file() for path in off_vocal_paths):
            missing.append(_t("伴奏音频"))
        if missing:
            raise ProcessingError(_t("请先选择有效的文件: {files}", files=", ".join(missing)))
        assert video_path is not None

        if on_vocal_path is None and not off_vocal_paths:
            raise ProcessingError(_t("请至少选择原唱音频或伴奏音频中的一个。"))
        if on_vocal_path is not None:
            on_resolved = on_vocal_path.resolve()
            if any(path.resolve() == on_resolved for path in off_vocal_paths):
                raise ProcessingError(_t("原唱音频和伴奏音频不能是同一个文件。"))

        output_dir = self._resolve_hires_output_dir(video_path)
        if output_name_mode == OUTPUT_NAME_MODE_TEMPLATE:
            on_template, off_template = self._host.resolve_output_name_templates(require_valid=True)
        else:
            on_template, off_template = None, None

        return (
            video_path,
            on_vocal_path,
            off_vocal_paths,
            output_dir,
            ffmpeg_dir,
            output_name_mode,
            on_template,
            off_template,
            self._roll_seconds_value(self.pre_roll_edit, "视频内前黑时长"),
            self._roll_seconds_value(self.post_roll_edit, "视频内后黑时长"),
            self._pre_roll_audio_path,
            self._post_roll_audio_path,
        )

    def collect_settings(self) -> None:
        """本页没有自己的持久化项 —— 输出命名/目录都归全局设置。

        明写成空实现，是为了让外壳能一视同仁地遍历各页，不必按方法名去猜。
        """

    def rerender_after_theme_change(self) -> None:
        self._set_hires_status_color(self.hires_status_label.role)
        self.hires_progress.update()

    def _set_hires_status_color(self, role: str | None) -> None:
        self.hires_status_label.set_role(role)

    def _copy_hires_log(self) -> None:
        text = self.hires_log.toPlainText()
        QApplication.clipboard().setText(text)
        if text:
            show_success(self._copy_log_button)

    def _is_hires_running(self) -> bool:
        return self._task is not None and self._task.isRunning()

    def _register_hires_process(self, process: subprocess.Popen | None) -> None:
        self._hires_process = process

    def _cleanup_incomplete_hires_outputs(self) -> None:
        completed = set(self._hires_completed_outputs)
        for path in self._hires_expected_outputs:
            if path in completed or path in self._hires_preexisting_outputs or not path.exists():
                continue
            try:
                path.unlink()
                self._append_hires_log(_t("已清理未完成的输出文件: {path}", path=path))
            except OSError as exc:
                self._append_hires_log(_t("清理未完成的输出文件失败: {path} ({error})", path=path, error=exc))

    def _reset_hires_cancel_state(self) -> None:
        self._hires_cancel_requested = False
        self._hires_process = None
        self._hires_expected_outputs = []
        self._hires_completed_outputs = []
        self._hires_preexisting_outputs = set()

    def _stop_hires(self) -> None:
        if not self._is_hires_running():
            return
        if not self._hires_cancel_requested:
            self._hires_cancel_requested = True
            self.hires_cancel_button.setEnabled(False)
            self._set_hires_status("正在取消…")
            self._set_hires_status_color(None)
            self._append_hires_log(_t("正在取消生成…"))
        process = self._hires_process
        if process is not None:
            terminate_process(process)

    def _start_hires(self) -> None:
        if self._is_hires_running():
            show_fluent_info(self, _t("当前任务还在处理中，请稍等。"))
            return

        try:
            args = self._validate_hires_inputs()
        except ProcessingError as exc:
            show_fluent_error(self, localized_processing_message(exc))
            return

        self.hires_log.clear()
        (
            video_path,
            on_vocal_path,
            off_vocal_paths,
            output_dir,
            _ffmpeg_dir,
            output_name_mode,
            on_template,
            off_template,
            pre_roll_ms,
            post_roll_ms,
            pre_roll_audio_path,
            post_roll_audio_path,
        ) = args
        # 这里才会用真实的视频文件名渲染模板，可能因文件名导致生成的输出名为空
        # 等情况抛 ProcessingError；必须在主线程上兜住，否则异常会逃逸出 Qt 槽。
        try:
            on_output: Path | None = None
            if on_vocal_path is not None:
                on_output, _ = resolve_output_paths(
                    video_path,
                    output_dir,
                    output_name_mode,
                    on_name_template=on_template,
                    include_on=True,
                    include_off=False,
                    on_audio_path=on_vocal_path,
                )
            off_outputs = resolve_off_output_paths(
                video_path, output_dir, output_name_mode, off_template, off_vocal_paths
            )
        except ProcessingError as exc:
            show_fluent_error(self, localized_processing_message(exc))
            return
        self._hires_cancel_requested = False
        self._hires_process = None
        self._hires_expected_outputs = ([on_output] if on_output is not None else []) + off_outputs
        self._hires_completed_outputs = []
        self._hires_preexisting_outputs = {path for path in self._hires_expected_outputs if path.exists()}
        self.hires_start_button.setEnabled(False)
        self.hires_cancel_button.setEnabled(True)
        self.hires_progress.setRange(0, 0)
        total = len(self._hires_expected_outputs)
        self._set_hires_status("处理中…" if total < 2 else "处理中…（共 {total} 个输出）", total=total)
        self._set_hires_status_color("processing")

        def runner(logger: Callable[[str], None]) -> list[Path]:
            (
                video_path,
                on_vocal_path,
                off_vocal_paths,
                output_dir,
                ffmpeg_dir,
                output_name_mode,
                on_template,
                off_template,
                pre_roll_ms,
                post_roll_ms,
                pre_roll_audio_path,
                post_roll_audio_path,
            ) = args
            outputs = run_pipeline(
                video_path=video_path,
                on_vocal_path=on_vocal_path,
                off_vocal_paths=off_vocal_paths,
                output_dir=output_dir,
                ffmpeg_dir=ffmpeg_dir,
                output_name_mode=output_name_mode,
                on_name_template=on_template,
                off_name_template=off_template,
                pre_roll_ms=pre_roll_ms,
                post_roll_ms=post_roll_ms,
                pre_audio_path=pre_roll_audio_path,
                post_audio_path=post_roll_audio_path,
                logger=logger,
                should_cancel=lambda: self._hires_cancel_requested,
                on_process_started=self._register_hires_process,
            )
            self._hires_completed_outputs.extend(outputs)
            return outputs

        task = self._register_task(BackgroundTask(runner))
        task.log_message.connect(self._append_hires_log)
        task.task_succeeded.connect(self._finish_hires_success)
        task.task_failed.connect(self._finish_hires_failure)
        task.start()

    def _append_hires_log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        self.hires_log.appendPlainText(f"[{timestamp}] {message}")

    def _finish_hires_success(self, outputs: object) -> None:
        was_cancelled = self._hires_cancel_requested
        self._hires_process = None
        self.hires_progress.setRange(0, 1)
        self.hires_progress.setValue(0 if was_cancelled else 1)
        self.hires_start_button.setEnabled(True)
        self.hires_cancel_button.setEnabled(False)
        if was_cancelled:
            self._cleanup_incomplete_hires_outputs()
            self._set_hires_status("生成已取消")
            self._set_hires_status_color(None)
            self._append_hires_log(_t("生成已取消，临时文件和未完成输出已清理。"))
            self._reset_hires_cancel_state()
            return
        self._set_hires_status("完成")
        self._set_hires_status_color("success")
        self._reset_hires_cancel_state()
        paths = [Path(path) for path in outputs] if isinstance(outputs, list) else [Path(str(outputs))]
        lines = "\n".join(str(path) for path in paths)
        play_completion_sound()
        from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import fluent_choice, fluent_info

        if not self._host.is_publish_module_visible():
            # 只有一个按钮：fluent_choice 至少要两个，给一个会抛 ValueError。
            fluent_info(
                self,
                _t("Hi-Res 导出完成"),
                _t("文件已成功导出：\n{lines}", lines=lines),
                copyable=True,
            )
            return
        choice = fluent_choice(
            self,
            _t("Hi-Res 导出完成"),
            _t("文件已成功导出：\n{lines}\n\n是否送入第 7 步 B 站投稿？将自动新建投稿并按顺序作为分P上传。", lines=lines),
            [_t("去 B 站投稿"), _t("确定")],
            default=0,
            copyable=True,
        )
        if choice == 0:
            self._host.accept_publish_videos(paths)

    def _finish_hires_failure(self, message: str) -> None:
        was_cancelled = self._hires_cancel_requested
        self._hires_process = None
        self.hires_progress.setRange(0, 1)
        self.hires_progress.setValue(0)
        self.hires_start_button.setEnabled(True)
        self.hires_cancel_button.setEnabled(False)
        if was_cancelled:
            self._cleanup_incomplete_hires_outputs()
            self._set_hires_status("生成已取消")
            self._set_hires_status_color(None)
            self._append_hires_log(_t("生成已取消，临时文件和未完成输出已清理。"))
            self._reset_hires_cancel_state()
            return
        self._set_hires_status("失败")
        self._set_hires_status_color("error")
        self._reset_hires_cancel_state()
        self._append_hires_log(_t("处理失败: {message}", message=message))
        show_fluent_error(self, message)

    def _clear_hires_inputs(self) -> None:
        if self._task is not None and self._task.isRunning():
            show_fluent_info(self, _t("当前生成任务还在处理中，请稍等。"))
            return
        self.video_zone.clear_path()
        self.on_vocal_zone.clear_path()
        self.off_vocal_zone.clear_path()
        self._refresh_video_fields()
        self._set_hires_status("已清空已选文件")
        self._set_hires_status_color(None)

    def reset_workflow_state(self) -> None:
        if self.is_busy():
            raise RuntimeError("Hi-Res mux is busy")
        self._clear_hires_inputs()
        self.hires_log.clear()
        self._pre_roll_audio_path = None
        self._post_roll_audio_path = None
        self._update_roll_audio_field("pre", None)
        self._update_roll_audio_field("post", None)
        self.pre_roll_edit.setText(self._format_roll_seconds(0))
        self.post_roll_edit.setText(self._format_roll_seconds(0))

    def _resolve_hires_output_dir(self, video_path: Path) -> Path:
        """作品文件夹接管时输出到作品文件夹，否则跟随字幕视频所在目录。"""
        original = resolve_output_dir(video_path)
        return current_project_folder().output_dir(HIRES_OUTPUT_KEY, original) or original

    def _refresh_output_dir_label(self) -> None:
        path = self.video_zone.path
        folder_dir = current_project_folder().output_dir(HIRES_OUTPUT_KEY)
        if path is not None:
            text = str(self._resolve_hires_output_dir(path))
        elif folder_dir is not None:
            text = str(folder_dir)
        else:
            self.output_dir_label.setText(_t("跟随字幕视频所在目录"))
            self.output_dir_label.setToolTip("")
            return
        self.output_dir_label.setText(text)
        self.output_dir_label.setToolTip(text)

    def _open_hires_output_dir(self) -> None:
        video_path = self.video_zone.path
        folder_dir = current_project_folder().output_dir(HIRES_OUTPUT_KEY)
        if video_path is None and folder_dir is None:
            show_fluent_info(self, _t("请先选择字幕视频。"))
            return
        output_dir = self._resolve_hires_output_dir(video_path) if video_path is not None else folder_dir
        output_dir.mkdir(parents=True, exist_ok=True)
        open_in_explorer(output_dir)
