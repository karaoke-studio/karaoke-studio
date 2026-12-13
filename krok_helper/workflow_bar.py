"""顶部工作流步条。

六个步骤的元数据 + 步条控件。控件不碰宿主任何状态：点哪一步通过
``stepClicked`` 抛出去，当前步、状态文案、紧凑模式都由外壳调进来。
"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QRect,
    QRectF,
    QTimer,
    Qt,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPalette
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from krok_helper.localization import tr
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.ui_kit import ElidedLabel
from krok_helper.ui_motion import FeedbackMotion, HoverMotion, can_animate
from krok_helper.workflow import (
    WORKFLOW_BILIBILI_PUBLISH,
    WORKFLOW_HIRES_MIX,
    WORKFLOW_LYRICS_SEARCH,
    WORKFLOW_LYRICS_TIMING,
    WORKFLOW_SUBTITLE_RENDER,
    WORKFLOW_VIDEO_DOWNLOAD,
    WORKFLOW_WAVEFORM_ALIGN,
)

__all__ = ["WORKFLOW_STEPS", "WorkflowStepButton", "WorkflowStepItem", "WorkflowStepper"]


@dataclass(frozen=True)
class WorkflowStepItem:
    module_id: str
    number: int
    title: str
    description: str
    implemented: bool


WORKFLOW_STEPS = [
    WorkflowStepItem(WORKFLOW_VIDEO_DOWNLOAD, 1, "视频下载", "下载在线视频", False),
    WorkflowStepItem(WORKFLOW_WAVEFORM_ALIGN, 2, "音视频处理", "波形对齐与音频分离", True),
    WorkflowStepItem(WORKFLOW_LYRICS_SEARCH, 3, "歌词检索", "搜索并获取歌词", True),
    WorkflowStepItem(WORKFLOW_LYRICS_TIMING, 4, "歌词打轴", "逐字 / 逐句打轴", False),
    WorkflowStepItem(WORKFLOW_SUBTITLE_RENDER, 5, "字幕视频生成", "渲染字幕样式", False),
    WorkflowStepItem(WORKFLOW_HIRES_MIX, 6, "Hi-Res 混流", "音视频混流导出", True),
    WorkflowStepItem(WORKFLOW_BILIBILI_PUBLISH, 7, "B 站投稿", "上传并管理稿件", True),
]


def _set_text_color(label: QLabel, color: str) -> None:
    colors = label.palette()
    colors.setColor(QPalette.ColorRole.WindowText, QColor(color))
    label.setPalette(colors)


def _set_label_font(label: QLabel, pixels: int, weight: QFont.Weight) -> None:
    font = QFont()
    font.setPixelSize(pixels)
    font.setWeight(weight)
    label.setFont(windows_ui_font(font, device=label))


class _StepUnderline(QFrame):
    def paintEvent(self, event) -> None:  # noqa: N802
        from krok_helper.theme_workbench import palette

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        color = QColor(palette().accent_search)
        color.setAlpha(72)
        painter.setBrush(color)
        painter.drawRoundedRect(self.rect(), 1, 1)


class WorkflowStepButton(HoverMotion, QWidget):
    clicked = Signal(int)

    def __init__(self, step: WorkflowStepItem, index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.step = step
        self.index = index
        self._active = False
        self._selection = FeedbackMotion(self, 160)
        self._compact = False
        # 宿主 WorkflowStepper 置 True 后，活跃下划线由 stepper 的共享滑块绘制，
        # 本按钮内的静态 bottom_line 不再显示（避免双线）。
        self._shared_underline = False
        # 由宿主写入的瞬时状态文本（如打轴步骤的「当前 .sug 文件名 + 未保存」），
        # None 时回退到步骤的默认描述。
        self._status_text: str | None = None
        self._dirty = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setObjectName("WorkflowStepItem")

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self._content_layout = QHBoxLayout()
        self._content_layout.setContentsMargins(18, 10, 18, 8)
        self._content_layout.setSpacing(10)

        self.number_label = QLabel(str(step.number))
        self.number_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.number_label.setFixedSize(32, 32)
        self.number_label.setObjectName("WorkflowStepNumber")

        self._text_layout = QVBoxLayout()
        self._text_layout.setContentsMargins(0, 0, 0, 0)
        self._text_layout.setSpacing(1)

        self.title_label = ElidedLabel()
        self.title_label.setObjectName("WorkflowStepTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.desc_label = ElidedLabel()
        self.desc_label.setObjectName("WorkflowStepDescription")
        self.desc_label.setTextFormat(Qt.TextFormat.PlainText)
        # Labels display the step's content; the whole button owns hover and clicks.
        for label in (self.number_label, self.title_label, self.desc_label):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.bottom_line = _StepUnderline(self)
        self.bottom_line.setObjectName("WorkflowStepUnderline")
        self.bottom_line.setFixedHeight(2)
        self.bottom_line.hide()

        self._text_layout.addWidget(self.title_label)
        self._text_layout.addWidget(self.desc_label)

        self._content_layout.addWidget(self.number_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self._content_layout.addLayout(self._text_layout, 1)
        outer_layout.addLayout(self._content_layout)
        outer_layout.addWidget(self.bottom_line)
        self._update_fonts()
        self._refresh_style()
        self.retranslate_ui()
        self.title_label.installEventFilter(self)
        from krok_helper.theme_workbench import theme
        theme.changed.connect(self._refresh_style)

    def setActive(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self._selection.set_active(active)
        self._refresh_style()

    def setSharedUnderline(self, shared: bool) -> None:
        """开关共享滑动下划线模式（由 WorkflowStepper 注入）。"""
        if self._shared_underline == shared:
            return
        self._shared_underline = shared
        self._refresh_style()

    def set_status_text(self, text: str | None, *, dirty: bool = False) -> None:
        """接受宿主已本地化的工程状态；单独传入脏标记以避免解析文件名。"""
        self._status_text = text or None
        self._dirty = dirty
        self._render_text()

    def retranslate_ui(self) -> None:
        self._title = tr("Workflow", self.step.title)
        self._description = tr("Workflow", self.step.description)
        self._render_text()

    def _render_text(self) -> None:
        detail = self._status_text or self._description
        self.desc_label.setText(detail)
        self.desc_label.setVisible(not self._compact)
        self.setAccessibleName(self._title)
        self.setAccessibleDescription(detail)
        self.setToolTip(f"{self._title}\n{detail}")
        self._fit_title_margins()
        self._render_title()

    def _render_title(self) -> None:
        title = self._title
        if self._compact and self._status_text:
            metrics = self.title_label.fontMetrics()
            width = self.title_label.contentsRect().width()
            full = f"{title} · {self._status_text}"
            if metrics.horizontalAdvance(full) <= width:
                title = full
            else:
                # 仅在状态行放不下时，将可能被截去的脏标记提到标题前。
                if self._dirty:
                    title = f"* {title}"
                available = width - metrics.horizontalAdvance(f"{title} · ")
                suffix = metrics.elidedText(self._status_text, Qt.TextElideMode.ElideRight, available)
                if available > 0 and suffix:
                    title = f"{title} · {suffix}"
        self.title_label.setText(title)

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.title_label and event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange):
            if event.type() == QEvent.Type.FontChange:
                self._fit_title_margins()
            self._render_title()
        return super().eventFilter(watched, event)

    def _fit_title_margins(self) -> None:
        # 给步骤名让出横向空间，长文件名只使用余量，不参与布局宽度协商。
        spacing = 6 if self._compact else 10
        title = f"* {self._title}" if self._compact and self._dirty else self._title
        text_width = self.title_label.fontMetrics().horizontalAdvance(title)
        spare = self.width() - self.number_label.width() - spacing - text_width
        margin = max(4, min(10 if self._compact else 18, spare // 2))
        layout = self._content_layout
        if layout.contentsMargins().left() != margin:
            layout.setContentsMargins(
                margin, 2 if self._compact else 10,
                margin, 2 if self._compact else 8,
            )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_title_margins()

    def setCompact(self, compact: bool) -> None:
        if self._compact == compact:
            return
        self._compact = compact
        self._apply_compact_layout()
        self._update_fonts()
        self._refresh_style()
        self._render_text()

    def _apply_compact_layout(self) -> None:
        # 紧凑模式：编号 + 标题保留 → 整条像 ①视频下载 ②波形对齐 …；副标题（含
        # 状态）则由 _render_text 决定——非紧凑显示在描述行，紧凑并入标题行。
        if self._compact:
            self.setFixedHeight(32)
            self._content_layout.setContentsMargins(10, 2, 10, 2)
            self._content_layout.setSpacing(6)
            self.number_label.setFixedSize(22, 22)
        else:
            self.setFixedHeight(60)
            self._content_layout.setContentsMargins(18, 10, 18, 8)
            self._content_layout.setSpacing(10)
            self.number_label.setFixedSize(32, 32)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._selection.set_active(self._active, animate=False)
        super().hideEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.index)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _update_fonts(self) -> None:
        _set_label_font(self.number_label, 11 if self._compact else 12, QFont.Weight.Bold)
        _set_label_font(self.title_label, 13 if self._compact else 14, QFont.Weight.Bold)
        _set_label_font(self.desc_label, 11, QFont.Weight.Normal)

    def paintEvent(self, event) -> None:  # noqa: N802
        from krok_helper.theme_workbench import palette

        p = palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = self._selection.currentValue()
        hover = self.hover_progress() * (1 - selected)
        if hover:
            painter.setOpacity(hover)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.step_hover_bg))
            painter.drawRoundedRect(self.rect(), 10, 10)
        if selected:
            painter.setOpacity(selected)
            fill = QColor(p.step_active_bg)
            sheen = QLinearGradient(0, 0, 0, self.height())
            sheen.setColorAt(0, fill.lighter(110 if p.is_dark else 103))
            sheen.setColorAt(1, fill)
            edge = QColor(p.accent_search)
            edge.setAlpha(32)
            painter.setPen(edge)
            painter.setBrush(sheen)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
        painter.setOpacity(1.0)
        # The number remains a real label for layout, accessibility and font changes.
        circle = QRectF(self.number_label.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
        # Keep the number and its contrasting fill in sync. Only the rim and
        # surrounding light follow the transition, including in compact mode.
        glow = 4 * selected * (1 - selected) if self._active else 0.0
        if glow or hover:
            tint = QColor(p.accent_search)
            tint.setAlpha(round(48 * glow + 26 * hover))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            pad = (1 if self._compact else 3) * max(glow, hover)
            painter.drawEllipse(circle.adjusted(-pad, -pad, pad, pad))
        painter.setPen(QColor(p.accent_search if self._active else p.step_number_border))
        painter.setBrush(QColor(p.accent_search if self._active else p.secondary_button_bg))
        painter.drawEllipse(circle)

    def _refresh_style(self) -> None:
        from krok_helper.theme_workbench import palette

        p = palette()
        _set_text_color(self.number_label, p.on_accent if self._active else p.step_number_text)
        _set_text_color(self.title_label, p.step_active_title if self._active else p.text_primary)
        _set_text_color(self.desc_label, p.step_active_desc if self._active else p.text_hint)
        self.update()
        # 紧凑模式下不显示底部下划线，避免活跃步的下划线把窄行撑出 2px 错位；
        # 共享滑块模式下静态线让位给 stepper 的滑动下划线
        self.bottom_line.setVisible(self._active and not self._compact and not self._shared_underline)


class WorkflowStepper(QWidget):
    currentChanged = Signal(int)
    stepClicked = Signal(int)

    def __init__(self, steps: list[WorkflowStepItem], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._steps = steps
        self._items: list[WorkflowStepButton] = []
        self._separators: list[QLabel] = []
        self._current_index = 0
        self._compact = False
        self.setObjectName("WorkflowStepper")

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        for index, _step in enumerate(steps):
            item = self.createStepItem(index)
            self._items.append(item)
            self._layout.addWidget(item, 1)
            if index < len(steps) - 1:
                separator = QLabel("›")
                separator.setAlignment(Qt.AlignmentFlag.AlignCenter)
                _set_label_font(separator, 18, QFont.Weight.Medium)
                separator.setFixedWidth(24)
                self._layout.addWidget(separator, 0, Qt.AlignmentFlag.AlignVCenter)
                self._separators.append(separator)

        # 共享滑动下划线：替代各按钮内部的静态下划线，切换步骤时在按钮间平滑滑动。
        # 浮在 stepper 上绘制，不拦截鼠标；几何位置与按钮 bottom_line 完全一致。
        self._underline_anim: QPropertyAnimation | None = None
        self._underline = _StepUnderline(self)
        self._underline.setObjectName("WorkflowStepUnderlineSlider")
        self._underline.setFixedHeight(2)
        self._underline.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        from krok_helper.theme_workbench import theme
        theme.changed.connect(self._refresh_accents)
        self._refresh_accents()
        self._underline.hide()
        for item in self._items:
            item.setSharedUnderline(True)

        self.updateStepStyles()

    def _refresh_accents(self) -> None:
        from krok_helper.theme_workbench import palette

        color = palette().text_disabled
        for separator in self._separators:
            _set_text_color(separator, color)
        self._underline.update()

    def createStepItem(self, index: int) -> WorkflowStepButton:
        item = WorkflowStepButton(self._steps[index], index, self)
        item.clicked.connect(self._handleStepClicked)
        return item

    def currentIndex(self) -> int:
        return self._current_index

    def setCurrentIndex(self, index: int) -> None:
        if index < 0 or index >= len(self._steps):
            return
        if self._current_index == index:
            self.updateStepStyles()
            return
        previous_index = self._current_index
        self._current_index = index
        self.updateStepStyles()
        self._slide_underline(previous_index, index)
        self.currentChanged.emit(index)

    def _underline_rect(self, index: int) -> QRect:
        """第 ``index`` 个按钮对应的下划线矩形（stepper 自身坐标系）。"""
        geo = self._items[index].geometry()
        inset = min(16, geo.width() // 5)
        return QRect(geo.x() + inset, geo.bottom() - 1, geo.width() - 2 * inset, 2)

    def _stop_underline_anim(self) -> None:
        anim, self._underline_anim = self._underline_anim, None
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass

    def _snap_underline(self) -> None:
        """无动画地把滑动下划线贴到当前步骤（布局未就绪时先隐藏）。"""
        try:
            if self._compact or self._items[self._current_index].isHidden():
                self._underline.hide()
                return
            target = self._underline_rect(self._current_index)
            if target.width() <= 0:
                return
            self._underline.setGeometry(target)
            self._underline.show()
        except RuntimeError:
            pass

    def _slide_underline(self, from_index: int, to_index: int) -> None:
        """切换步骤时让下划线从旧按钮平滑滑到新按钮。"""
        try:
            if self._compact:
                self._underline.hide()
                return
            target = self._underline_rect(to_index)
            if target.width() <= 0:
                # 布局尚未排布（如构造期），等 showEvent/resizeEvent 再 snap
                self._underline.hide()
                return
            start = (
                self._underline.geometry()
                if self._underline.isVisible() and self._underline.geometry().width() > 0
                else self._underline_rect(from_index)
            )
            if start.width() <= 0:
                start = target
            self._stop_underline_anim()
            if start == target or not can_animate(self):
                self._underline.setGeometry(target)
                self._underline.show()
                return
            self._underline.setGeometry(start)
            self._underline.show()
            anim = QPropertyAnimation(self._underline, b"geometry", self)
            anim.setDuration(160)
            anim.setStartValue(start)
            anim.setEndValue(target)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            # 动画期间若按钮几何因 stylesheet polish 等原因微调，收尾时贴准最终位置
            anim.finished.connect(self._snap_underline)
            anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
            self._underline_anim = anim
        except RuntimeError:
            pass

    def hideEvent(self, event) -> None:  # noqa: N802
        self._stop_underline_anim()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # 等布局排完后把下划线贴到当前步骤（构造期按钮几何还是 0 宽）
        QTimer.singleShot(0, self._snap_underline)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 窗口拉伸改变按钮几何：停掉进行中的滑动，直接贴到新位置
        self._stop_underline_anim()
        self._snap_underline()

    def setCurrentModule(self, module_id: str) -> None:
        for index, step in enumerate(self._steps):
            if step.module_id == module_id:
                self.setCurrentIndex(index)
                return

    def moduleIdAt(self, index: int) -> str:
        return self._steps[index].module_id

    def isStepVisible(self, module_id: str) -> bool:
        for index, step in enumerate(self._steps):
            if step.module_id == module_id:
                return not self._items[index].isHidden()
        return False

    def setStepVisible(self, module_id: str, visible: bool) -> None:
        """显示或隐藏某一步的按钮；分隔符 › 只留在两个可见步骤之间。

        隐藏当前步不会自动换步 —— 换到哪一步由宿主决定。
        """
        for index, step in enumerate(self._steps):
            if step.module_id == module_id:
                self._items[index].setHidden(not visible)
                break
        else:
            return
        shown = [not item.isHidden() for item in self._items]
        for index, separator in enumerate(self._separators):
            separator.setHidden(not (shown[index] and any(shown[index + 1:])))
        # 其余按钮会重新分宽，下划线等布局排完后贴回当前步
        self._stop_underline_anim()
        QTimer.singleShot(0, self._snap_underline)

    def setStepStatus(self, module_id: str, text: str | None, *, dirty: bool = False) -> None:
        """把某一步的描述行替换为瞬时状态文本（None 恢复默认描述）。"""
        for index, step in enumerate(self._steps):
            if step.module_id == module_id:
                self._items[index].set_status_text(text, dirty=dirty)
                return

    def retranslate_ui(self) -> None:
        for item in self._items:
            item.retranslate_ui()

    def updateStepStyles(self) -> None:
        for index, item in enumerate(self._items):
            item.setActive(index == self._current_index)

    def updateStyles(self) -> None:
        self.updateStepStyles()

    def isCompact(self) -> bool:
        return self._compact

    def setCompact(self, compact: bool) -> None:
        if self._compact == compact:
            return
        self._compact = compact
        for item in self._items:
            item.setCompact(compact)
        for sep in self._separators:
            sep.setFixedWidth(12 if compact else 24)
            _set_label_font(sep, 12 if compact else 18, QFont.Weight.Medium)
        # 滑动下划线遵循原按钮下划线语义：紧凑模式隐藏；展开时等布局排完后贴回
        self._stop_underline_anim()
        if compact:
            self._underline.hide()
        else:
            QTimer.singleShot(0, self._snap_underline)

    def _handleStepClicked(self, index: int) -> None:
        self.stepClicked.emit(index)
