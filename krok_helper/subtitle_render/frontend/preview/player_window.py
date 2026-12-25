"""Detached subtitle preview player window and sizing primitives."""

from __future__ import annotations

from krok_helper.localization import refresh_bound_text
from krok_helper.subtitle_render.frontend.widgets.text import bind, t

import ctypes
import sys
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QMetaObject,
    QPoint,
    QRect,
    QSize,
    QTimer,
    Qt,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import QColor, QCursor, QGuiApplication, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)
from qfluentwidgets import CheckBox, setCustomStyleSheet

from krok_helper.subtitle_render.frontend import SUBTITLE_RENDER_ASSET_DIR
from krok_helper.subtitle_render.frontend.preview.preview_panel import PreviewPanel
from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar
from krok_helper.subtitle_render.frontend.widgets.theme import themed
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import FluentMessageDialog

class _LivePreviewCheckBox(CheckBox):
    """The video overlay stays dark even when the workbench is light."""

    def _borderColor(self):  # noqa: N802
        return super()._borderColor() if self.isChecked() else QColor(255, 255, 255, 160)


def fit_size_to_aspect(box: QSize, aspect_ratio: float) -> QSize:
    """把 ``box`` 缩到给定宽高比的最大内接尺寸（用于跟随画布形状的下限/建议值）。"""
    ratio = max(float(aspect_ratio), 0.1)
    width = max(box.width(), 1)
    height = max(box.height(), 1)
    if width / height >= ratio:
        return QSize(max(int(round(height * ratio)), 1), height)
    return QSize(width, max(int(round(width / ratio)), 1))

class AspectRatioBox(QWidget):
    """Keep one child centered at a fixed aspect ratio."""

    def __init__(
        self,
        child: QWidget,
        *,
        aspect_ratio: float = 16 / 9,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._child = child
        self._aspect_ratio = max(float(aspect_ratio), 0.1)
        self._child.setParent(self)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(self.minimumSizeHint())

    def sizeHint(self) -> QSize:  # noqa: N802
        return fit_size_to_aspect(QSize(960, 540), self._aspect_ratio)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return fit_size_to_aspect(QSize(426, 240), self._aspect_ratio)

    def set_aspect_ratio(self, width: int, height: int) -> None:
        """Update the child aspect ratio from an output size."""
        if width <= 0 or height <= 0:
            return
        ratio = max(float(width) / float(height), 0.1)
        if ratio == self._aspect_ratio:
            return
        self._aspect_ratio = ratio
        # 竖屏 / 4:3 画布的最小尺寸也要跟着换形，否则窗口被 16:9 的下限撑宽。
        self.setMinimumSize(self.minimumSizeHint())
        self._update_child_geometry()
        self.updateGeometry()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._update_child_geometry()

    def _update_child_geometry(self) -> None:
        w = max(self.width(), 1)
        h = max(self.height(), 1)
        target_w = w
        target_h = int(round(target_w / self._aspect_ratio))
        if target_h > h:
            target_h = h
            target_w = int(round(target_h * self._aspect_ratio))
        x = (w - target_w) // 2
        y = (h - target_h) // 2
        self._child.setGeometry(QRect(x, y, max(target_w, 1), max(target_h, 1)))

class WindowEdgeGrip(QWidget):
    """无边框窗口的边缘/角落拖拽调整手柄。

    覆盖在窗口内容之上的透明细条。缩放为**手动实现**（按下记录起始几何，
    拖动按边计算新几何）：Windows 上 ``startSystemResize`` 对无边框窗口
    会返回成功但实际不进入缩放循环（缺 ``WS_THICKFRAME``），不可依赖。
    """

    _EDGE_CURSORS = {
        Qt.Edge.LeftEdge.value: Qt.CursorShape.SizeHorCursor,
        Qt.Edge.RightEdge.value: Qt.CursorShape.SizeHorCursor,
        Qt.Edge.TopEdge.value: Qt.CursorShape.SizeVerCursor,
        Qt.Edge.BottomEdge.value: Qt.CursorShape.SizeVerCursor,
        (Qt.Edge.TopEdge | Qt.Edge.LeftEdge).value: Qt.CursorShape.SizeFDiagCursor,
        (Qt.Edge.BottomEdge | Qt.Edge.RightEdge).value: Qt.CursorShape.SizeFDiagCursor,
        (Qt.Edge.TopEdge | Qt.Edge.RightEdge).value: Qt.CursorShape.SizeBDiagCursor,
        (Qt.Edge.BottomEdge | Qt.Edge.LeftEdge).value: Qt.CursorShape.SizeBDiagCursor,
    }

    def __init__(self, window: QWidget, edges) -> None:
        super().__init__(window)
        self._window = window
        self._edges = edges
        self._edge_bits = int(edges.value)
        self._drag_start: Optional[QPoint] = None
        self._start_geometry: Optional[QRect] = None
        cursor = self._EDGE_CURSORS.get(edges.value)
        if cursor is not None:
            self.setCursor(cursor)

    def mousePressEvent(self, event):  # noqa: N802
        is_expanded = getattr(self._window, "_is_expanded", self._window.isMaximized)
        if event.button() == Qt.MouseButton.LeftButton and not is_expanded():
            self._drag_start = event.globalPosition().toPoint()
            self._start_geometry = QRect(self._window.geometry())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag_start is None or self._start_geometry is None:
            super().mouseMoveEvent(event)
            return
        delta = event.globalPosition().toPoint() - self._drag_start
        geometry = QRect(self._start_geometry)
        hint = self._window.minimumSizeHint()
        min_w = max(self._window.minimumWidth(), hint.width(), 1)
        min_h = max(self._window.minimumHeight(), hint.height(), 1)
        if self._edge_bits & Qt.Edge.LeftEdge.value:
            geometry.setLeft(min(geometry.left() + delta.x(), geometry.right() - min_w + 1))
        if self._edge_bits & Qt.Edge.RightEdge.value:
            geometry.setRight(max(geometry.right() + delta.x(), geometry.left() + min_w - 1))
        if self._edge_bits & Qt.Edge.TopEdge.value:
            geometry.setTop(min(geometry.top() + delta.y(), geometry.bottom() - min_h + 1))
        if self._edge_bits & Qt.Edge.BottomEdge.value:
            geometry.setBottom(max(geometry.bottom() + delta.y(), geometry.top() + min_h - 1))
        self._window.setGeometry(geometry)
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._drag_start is not None:
            self._drag_start = None
            self._start_geometry = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

class PreviewPlayerWindow(QWidget):
    """独立预览窗口：只承载视频预览画面，形状跟随当前输出画布。"""

    userClosed = Signal()
    gpuPreviewRequested = Signal()
    livePreviewChanged = Signal(bool)
    previewRefreshRequested = Signal()
    _TITLE_BAR_HEIGHT = 42
    _MIN_VIDEO_BOX = QSize(426, 240)
    _COLLAPSED_SIZE = QSize(220, 44)
    _COLLAPSED_CENTER_Y_RATIO = 0.70
    _MAX_WINDOW_SIZE = QSize(16_777_215, 16_777_215)
    _WINDOW_ICON_SIZE = QSize(14, 14)

    def __init__(self, owner: QWidget) -> None:
        flags = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
        # Windows 靠 owner 窗口关系保证预览不被主窗口遮挡；macOS/linux X11 的
        # 普通 Qt.Window 无此保证，需要各自处理。
        if sys.platform == "darwin":
            # 不能用全局置顶：开着台前调度时，点 Dock 图标会偶发只激活应用、不切换画面。
            # 工具窗只浮在本应用的窗口之上。
            flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
        elif sys.platform != "win32":
            # Linux Wayland 可能会报警告，但不影响使用
            flags |= Qt.WindowType.WindowStaysOnTopHint
        super().__init__(owner, flags)
        if sys.platform == "darwin":
            # 工具窗默认会在应用失去焦点时隐藏。
            self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
            QGuiApplication.instance().applicationStateChanged.connect(self._sync_macos_tool_window)
        self._owner = owner
        self._threaded_canvas = None
        self._drag_origin: Optional[QPoint] = None
        self._suppress_control_show = False
        # 所有输入路径共用坐标去重，包括直画子窗口转发到顶层的 move/enter。
        self._last_control_move_pos: Optional[QPoint] = None
        self._collapsed = False
        self._restore_geometry: Optional[QRect] = None
        self._gpu_preview_confirmation_open = False
        self._backend_action = "none"
        self._output_aspect = 16 / 9
        self._media_name = ""
        self.setWindowTitle(t("字幕视频预览"))
        self.setObjectName("SubtitlePreviewPlayerWindow")
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._preview_panel = PreviewPanel(self)
        self._preview_frame = AspectRatioBox(self._preview_panel, parent=self)
        self._preview_frame.setMouseTracking(True)
        self._preview_panel.setMouseTracking(True)
        self._install_video_interaction_filters()

        self._top_controls = QWidget(self)
        self._top_controls.setObjectName("PreviewTopControls")
        self._top_controls.setMouseTracking(True)
        top_layout = QHBoxLayout(self._top_controls)
        top_layout.setContentsMargins(12, 0, 8, 0)
        top_layout.setSpacing(8)
        self._title_label = QLabel(self._media_title, self._top_controls)
        self._title_label.setObjectName("PreviewTitleLabel")
        self._title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top_layout.addWidget(self._title_label, 1)

        self._transport_bar = TransportBar(self)
        self._transport_bar.setObjectName("PreviewTransportBar")
        self._bottom_controls = self._transport_bar
        canvas = self._preview_panel.canvas
        if hasattr(canvas, '_quick_canvas_factory'):
            canvas._quick_canvas_factory = self._create_threaded_canvas
        transport_layout = self._transport_bar.layout()
        transport_layout.removeWidget(self._transport_bar._preview_quality_label)
        transport_layout.removeWidget(self._transport_bar._preview_quality_combo)
        self._transport_bar._preview_quality_label.setParent(self._top_controls)
        self._transport_bar._preview_quality_combo.setParent(self._top_controls)
        self._transport_bar._preview_quality_label.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred
        )
        self._transport_bar._preview_quality_combo.setFixedSize(120, 28)
        self._transport_bar._preview_quality_combo.setObjectName(
            "PreviewQualityCombo"
        )
        # 实际渲染后端指示（GPU / CPU）：跟随最近一次真实出帧后端翻转，
        # 而不是用户/环境选择的渲染器——GPU 故障或能力回退时如实际显示 CPU。
        self._backend_label = QPushButton(self._top_controls)
        self._backend_label.setObjectName("PreviewBackendLabel")
        self._backend_label.clicked.connect(self._confirm_gpu_preview)
        top_layout.addWidget(self._backend_label)
        self._live_preview_check = _LivePreviewCheckBox(self._top_controls)
        check_style = "CheckBox { color: #F8FAFC; font-size: 9pt; spacing: 5px; }"
        setCustomStyleSheet(self._live_preview_check, check_style, check_style)
        self._live_preview_check.setChecked(True)
        bind(self._live_preview_check.setText, "实时预览")
        bind(self._live_preview_check.setToolTip, "关闭后，修改字幕时保留当前画面。按 F5 或播放时刷新。")
        self._live_preview_check.toggled.connect(self._on_live_preview_toggled)
        self._live_preview_check.clicked.connect(self.livePreviewChanged)
        self._refresh_button = QPushButton("↻", self._top_controls)
        self._refresh_button.setFixedSize(28, 28)
        self._refresh_button.hide()
        self._pending_button = QPushButton(self)
        self._pending_button.setObjectName("PreviewPendingButton")
        bind(self._pending_button.setText, "预览待刷新")
        self._pending_button.move(12, self._TITLE_BAR_HEIGHT + 10)
        self._pending_button.hide()
        for button in (self._refresh_button, self._pending_button):
            bind(button.setToolTip, "刷新预览 (F5)")
            bind(button.setAccessibleName, "刷新预览 (F5)")
            button.clicked.connect(self.refresh_preview)
        for control in (self._live_preview_check, self._refresh_button, self._pending_button):
            control.setCursor(Qt.CursorShape.PointingHandCursor)
            control.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        top_layout.addWidget(self._live_preview_check)
        top_layout.addWidget(self._refresh_button)
        canvas.previewPendingChanged.connect(self._sync_pending_button)
        self._transport_bar.playbackStarting.connect(self.refresh_preview)
        top_layout.addWidget(self._transport_bar._preview_quality_label)
        top_layout.addWidget(self._transport_bar._preview_quality_combo)

        self._minimize_icon = QIcon(str(SUBTITLE_RENDER_ASSET_DIR / "window-minimize.svg"))
        self._maximize_icon = QIcon(str(SUBTITLE_RENDER_ASSET_DIR / "window-maximize.svg"))
        self._restore_icon = QIcon(str(SUBTITLE_RENDER_ASSET_DIR / "window-restore.svg"))
        self._close_icon = QIcon(str(SUBTITLE_RENDER_ASSET_DIR / "window-close.svg"))

        self._minimize_button = QPushButton(self._top_controls)
        self._maximize_button = QPushButton(self._top_controls)
        self._close_button = QPushButton(self._top_controls)
        for button in (self._minimize_button, self._maximize_button, self._close_button):
            button.setFixedSize(28, 28)
            button.setIconSize(self._WINDOW_ICON_SIZE)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            top_layout.addWidget(button)
        self._minimize_button.setIcon(self._minimize_icon)
        self._close_button.setIcon(self._close_icon)
        self._minimize_button.clicked.connect(self._collapse_window)
        self._maximize_button.clicked.connect(self._toggle_maximized)
        self._close_button.clicked.connect(self.close)
        self._sync_window_state_controls()

        self._init_playback_shortcuts()

        canvas = self._preview_panel.canvas
        backend_changed = getattr(canvas, "renderBackendChanged", None)
        if backend_changed is not None:
            backend_changed.connect(self._set_render_backend_label)
            self._set_render_backend_label(canvas.render_backend_label())
        else:
            # raster 回退画布恒为 QPainter 绘制，无后端状态可接。
            self._set_render_backend_label("CPU")

        self._hide_controls_timer = QTimer(self)
        self._hide_controls_timer.setSingleShot(True)
        self._hide_controls_timer.setInterval(2600)
        self._hide_controls_timer.timeout.connect(self._on_controls_idle_timeout)
        self._apply_player_transport_style()

        self._apply_minimum_window_size()

        # 无边框窗口的八向拖拽调整手柄（边 + 角），叠在最上层。
        edge = Qt.Edge
        self._edge_grips = [
            WindowEdgeGrip(self, edge.LeftEdge),
            WindowEdgeGrip(self, edge.RightEdge),
            WindowEdgeGrip(self, edge.TopEdge),
            WindowEdgeGrip(self, edge.BottomEdge),
            WindowEdgeGrip(self, edge.TopEdge | edge.LeftEdge),
            WindowEdgeGrip(self, edge.TopEdge | edge.RightEdge),
            WindowEdgeGrip(self, edge.BottomEdge | edge.LeftEdge),
            WindowEdgeGrip(self, edge.BottomEdge | edge.RightEdge),
        ]

        themed(
            self,
            lambda: (
                """
                #SubtitlePreviewPlayerWindow {
                    background: #15171A;
                }
                #PreviewTopControls {
                    background: rgba(0, 0, 0, 178);
                }
                #PreviewTitleLabel {
                    color: #F8FAFC;
                    font-size: 9.5pt;
                }
                #PreviewPendingButton {
                    background: #242B34;
                    border: 1px solid #66788F;
                    border-radius: 5px;
                    padding: 4px 10px;
                    color: #F8FAFC;
                    font-size: 9pt;
                }
                #PreviewPendingButton:hover {
                    background: #354961;
                }
                #PreviewTopControls .QPushButton {
                    background: transparent;
                    color: #FFFFFF;
                    border: none;
                    border-radius: 4px;
                    font-size: 13pt;
                }
                #PreviewTopControls .QPushButton:hover {
                    background: rgba(255, 255, 255, 48);
                }
                #PreviewTopControls .QPushButton:pressed {
                    background: rgba(255, 255, 255, 72);
                }
                #PreviewTopControls QPushButton#PreviewBackendLabel {
                    color: rgba(255, 255, 255, 210);
                    border: 1px solid rgba(255, 255, 255, 36);
                    border-radius: 4px;
                    font-size: 9pt;
                }
                #PreviewTopControls QPushButton#PreviewBackendLabel[backendAlert="true"] {
                    color: #653600;
                    background: #FFE2A8;
                    border: 1px solid #E4A33C;
                    font-size: 8.5pt;
                    font-weight: 600;
                }
                #PreviewTopControls QPushButton#PreviewBackendLabel[backendAlert="true"]:hover {
                    background: #FFD58A;
                    border-color: #F0B34A;
                }
                #PreviewTopControls QPushButton#PreviewBackendLabel[backendAlert="true"]:pressed {
                    background: #F5C06A;
                }
                #PreviewTransportBar {
                    background: rgba(0, 0, 0, 0);
                    border-top: none;
                }
                #PreviewTransportBar QLabel {
                    color: #F8FAFC;
                }
                """
            ),
        )
        # 样式表在首次设置后端指示之后才挂上，字体变化后按新字体重新量宽。
        self._fit_backend_label()
        self._preview_frame.lower()
        self.show_controls()
        self.apply_workspace_geometry()

    @property
    def preview_panel(self) -> PreviewPanel:
        return self._preview_panel

    @property
    def transport_bar(self) -> TransportBar:
        return self._transport_bar

    def _install_video_interaction_filters(self) -> None:
        targets = [self._preview_frame, self._preview_panel]
        canvas = self._preview_panel.canvas
        targets.append(canvas)
        viewport = getattr(canvas, "viewport", lambda: None)()
        if viewport is not None:
            targets.append(viewport)
        for target in targets:
            target.installEventFilter(self)
            target.setMouseTracking(True)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self._preview_panel.canvas and event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            QTimer.singleShot(0, self._sync_threaded_surface)
        if self._video_interaction_target(watched):
            if event.type() == QEvent.Type.MouseMove:
                # 空闲超时无条件隐藏（force=True）后，唤出必须在这里做：
                # 画布是 QGraphicsView，viewport/场景会吃掉 mouse move，事件
                # 不会冒泡到窗口层 mouseMoveEvent——G5/CPU 形态下悬停视频区
                # 弹不出进度条（2026-10 用户实测），只能点暂停或移出再入。
                # 按全局坐标去重：直画时呈现中的原生子窗口会让系统对
                # 停住的光标持续重发 mouse move（空闲超时改 force=True 的
                # 根因），坐标未变视为无操作，只有真实移动才唤出控制栏。
                if self._video_area_contains(watched, event.position().toPoint()):
                    self._show_controls_for_cursor_change(event.globalPosition().toPoint())
            elif event.type() == QEvent.Type.MouseButtonRelease:
                if (
                    event.button() == Qt.MouseButton.LeftButton
                    and self._video_area_contains(watched, event.position().toPoint())
                ):
                    self._toggle_playback()
                    event.accept()
                    return True
            elif event.type() == QEvent.Type.MouseButtonDblClick:
                if (
                    event.button() == Qt.MouseButton.LeftButton
                    and self._video_area_contains(watched, event.position().toPoint())
                ):
                    self._toggle_maximized()
                    self.show_controls()
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def _video_interaction_target(self, watched: QObject) -> bool:
        if watched in {self._preview_frame, self._preview_panel}:
            return True
        canvas = self._preview_panel.canvas
        if watched is canvas:
            return True
        viewport = getattr(canvas, "viewport", lambda: None)()
        return watched is viewport

    def _video_area_contains(self, watched: QObject, pos: QPoint) -> bool:
        if self._collapsed or not self._preview_panel.is_populated():
            return False
        widget = watched if isinstance(watched, QWidget) else None
        if widget is None:
            return False
        window_pos = widget.mapTo(self, pos)
        frame_rect = QRect(
            self._preview_frame.mapTo(self, QPoint(0, 0)),
            self._preview_frame.size(),
        )
        return frame_rect.contains(window_pos)

    def min_video_size(self) -> QSize:
        """当前画布形状下的最小画面尺寸（16:9 时仍是原来的 426×240）。"""
        return fit_size_to_aspect(self._MIN_VIDEO_BOX, self._output_aspect)

    def _apply_minimum_window_size(self) -> None:
        min_video = self.min_video_size()
        self.setMinimumSize(
            QSize(
                min_video.width(),
                min_video.height() + self._TITLE_BAR_HEIGHT,
            )
        )

    def set_output_size(self, width: int, height: int) -> None:
        """跟随输出画布换形：非 16:9 的视频不再被补成 16:9 的预览画面。"""
        if width <= 0 or height <= 0:
            return
        aspect = max(float(width) / float(height), 0.1)
        if aspect == self._output_aspect:
            return
        self._output_aspect = aspect
        self._restore_geometry = None
        self._preview_frame.set_aspect_ratio(width, height)
        if self._collapsed:
            return
        self._apply_minimum_window_size()
        if self.isVisible() and not self._is_expanded():
            self.apply_workspace_geometry()
        self._layout_edge_grips()

    def apply_workspace_geometry(self) -> None:
        """根据当前工作区计算默认预览区域或折叠条的位置。"""
        if self._is_expanded():
            return
        if self._collapsed:
            self._apply_collapsed_geometry()
            return
        workspace_size = self._owner.size()
        min_video = self.min_video_size()
        width = max(min_video.width(), workspace_size.width() // 2)
        video_height = max(
            min_video.height(), int(round(width / self._output_aspect))
        )
        height = video_height + self._TITLE_BAR_HEIGHT
        max_height = max(
            min_video.height() + self._TITLE_BAR_HEIGHT,
            workspace_size.height() // 2 + self._TITLE_BAR_HEIGHT,
        )
        if height > max_height:
            height = max_height
            video_height = max(
                min_video.height(), height - self._TITLE_BAR_HEIGHT
            )
            width = max(
                min_video.width(), int(round(video_height * self._output_aspect))
            )
        top_left = self._owner.mapToGlobal(QPoint(0, 0))
        self.setGeometry(QRect(top_left, QSize(width, height)))

    def _apply_collapsed_geometry(self) -> None:
        size = self._COLLAPSED_SIZE
        owner_size = self._owner.size()
        owner_top_left = self._owner.mapToGlobal(QPoint(0, 0))
        left = owner_top_left.x() + (owner_size.width() - size.width()) // 2
        center_y = owner_top_left.y() + round(
            owner_size.height() * self._COLLAPSED_CENTER_Y_RATIO
        )
        top = center_y - size.height() // 2
        self.setGeometry(left, top, size.width(), size.height())

    def show_near_workspace(self) -> None:
        if self._collapsed:
            self._restore_from_collapsed()
            return
        if self._is_expanded():
            self._restore_windowed()
        self.apply_workspace_geometry()
        self.show()
        self.show_controls()

    @property
    def _media_title(self):
        return self._media_name or t("字幕视频预览")

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self._pending_button.adjustSize()
        self._title_label.setText(t("预览窗口") if self._collapsed else self._media_title)
        self.setWindowTitle(t("预览窗口") if self._collapsed else t("字幕视频预览"))
        self._set_render_backend_label(self._backend_label.property("renderBackend") or "CPU")
        self._sync_window_state_controls()
        if self._threaded_canvas is not None:
            self._threaded_canvas.controls.retranslate_ui()
        else:
            self._transport_bar.retranslate_ui()

    def set_media_title(self, path: Optional[Path]) -> None:
        self._media_name = path.name if path is not None else ""
        if not self._collapsed:
            self._title_label.setText(self._media_title)
        if self._threaded_canvas is not None:
            self._threaded_canvas.controls.changed.emit()

    def _create_threaded_canvas(self, qml_directory, _viewport):
        from .skia_threaded_canvas import SkiaThreadedCanvas
        self._threaded_canvas = SkiaThreadedCanvas(qml_directory, self)
        return self._threaded_canvas

    def shutdown(self) -> None:
        """Release scene work while the native window and media owner still exist."""
        self._transport_bar.pause()
        graphics = self._preview_panel.canvas
        quick = getattr(graphics, '_quick_preview', None)
        if quick is not None:
            quick.deactivate()
        if (stop := getattr(graphics, '_stop_async_renderer', None)) is not None:
            stop()

    def _sync_threaded_surface(self) -> bool:
        canvas = self._threaded_canvas
        active = (canvas is not None and canvas.active and not self._collapsed
                  and self._preview_panel.is_populated())
        if canvas is not None:
            canvas.resize_surface()
            canvas.container.setVisible(active)
            self._sync_pending_button()
        if active:
            self._hide_controls_timer.stop()
            self._top_controls.hide()
            self._bottom_controls.hide()
            for grip in self._edge_grips:
                grip.hide()
            canvas.container.raise_()
            canvas.controls.changed.emit()
        return active

    def _set_render_backend_label(self, label: str) -> None:
        """跟随真实出帧后端更新指示，Skia CPU 时提示可切换到 GPU。"""
        is_skia_cpu = label == "Skia Raster CPU"
        is_alert = is_skia_cpu
        action = "gpu" if is_skia_cpu else "none"
        self._backend_action = action
        can_trigger = action != "none"

        self._backend_label.setEnabled(
            can_trigger and not self._gpu_preview_confirmation_open
        )
        self._backend_label.setCursor(
            Qt.CursorShape.PointingHandCursor
            if can_trigger
            else Qt.CursorShape.ArrowCursor
        )
        self._backend_label.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus if can_trigger else Qt.FocusPolicy.NoFocus
        )
        if is_skia_cpu:
            text = t("Skia CPU渲染中\n建议开启 GPU")
            tooltip = (
                t("当前使用 Skia CPU（Raster）渲染，建议在「导出」页开启「使用 GPU 渲染字幕预览」，以提升预览流畅度。\n如果是从 Skia GPU 初始化失败自动降级到 CPU，可以点击此处确认后重新尝试开启 GPU 渲染。")
            )
        else:
            text = t("{label}渲染中", label=t(label))
            tooltip = (
                t("当前实际渲染后端。工程中 Skia 暂不支持的特效会被省略，其余画面照常显示。")
            )
        self._backend_label.setText(text)
        self._backend_label.setToolTip(tooltip)

        alert_value = "true" if is_alert else "false"
        props_changed = (
            self._backend_label.property("renderBackend") != label
            or self._backend_label.property("backendAlert") != alert_value
        )
        if props_changed:
            self._backend_label.setProperty("renderBackend", label)
            self._backend_label.setProperty("backendAlert", alert_value)
            style = self._backend_label.style()
            style.unpolish(self._backend_label)
            style.polish(self._backend_label)
            self._backend_label.update()
        self._fit_backend_label()
        self._update_quality_label_visibility()
        if self._threaded_canvas is not None:
            self._threaded_canvas.controls.changed.emit()

    _BACKEND_LABEL_MIN_WIDTH = 76
    _BACKEND_ALERT_MIN_WIDTH = 128
    _BACKEND_LABEL_PADDING = 10

    def _fit_backend_label(self) -> None:
        """按样式表字体实测文字宽度，避免「Vulkan GPU渲染中」或双行提醒被截断。"""
        label = self._backend_label
        label.ensurePolished()
        text_width = max(
            (label.fontMetrics().horizontalAdvance(line) for line in label.text().split("\n")),
            default=0,
        )
        if label.property("backendAlert") == "true":
            label.setFixedSize(
                max(self._BACKEND_ALERT_MIN_WIDTH, text_width + 2 * self._BACKEND_LABEL_PADDING),
                34,
            )
            return
        label.setFixedSize(
            max(self._BACKEND_LABEL_MIN_WIDTH, text_width + 2 * self._BACKEND_LABEL_PADDING),
            28,
        )

    def _can_trigger_backend_action(self) -> bool:
        return self._backend_action == "gpu"

    def _confirm_gpu_preview(self) -> None:
        if self._gpu_preview_confirmation_open or not self._can_trigger_backend_action():
            return
        # 无蒙版、非模态确认期间避免重复点击打开多个确认框。
        self._gpu_preview_confirmation_open = True
        self._backend_label.setEnabled(False)
        dialog = FluentMessageDialog(t("GPU 渲染"), t("是否尝试开启 GPU 渲染？"), self)
        dialog.yesButton.setText(t("是"))
        dialog.cancelButton.setText(t("否"))
        try:
            confirmed = bool(dialog.exec())
        finally:
            dialog.deleteLater()
            self._gpu_preview_confirmation_open = False
            self._backend_label.setEnabled(self._can_trigger_backend_action())
        if confirmed:
            self.gpuPreviewRequested.emit()

    def live_preview(self) -> bool:
        return self._live_preview_check.isChecked()

    def set_live_preview(self, enabled: bool) -> None:
        self._live_preview_check.setChecked(enabled)

    def _on_live_preview_toggled(self, enabled: bool) -> None:
        if enabled:
            self.previewRefreshRequested.emit()
        self._preview_panel.canvas.set_live_preview(enabled)
        self._update_quality_label_visibility()

    def refresh_preview(self) -> None:
        # The editor may still have a style change in its debounce timer.
        self.previewRefreshRequested.emit()
        self._preview_panel.canvas.refresh_pending_preview()

    def _sync_pending_button(self) -> None:
        visible = (
            not self._collapsed
            and self._preview_panel.canvas.preview_pending
            and not (self._threaded_canvas and self._threaded_canvas.active)
        )
        if visible and self._pending_button.isHidden():
            self._pending_button.adjustSize()
            self._pending_button.raise_()
        self._pending_button.setVisible(visible)

    def _update_quality_label_visibility(self) -> None:
        """Keep the manual refresh controls reachable in small windows."""
        expanded = not self._collapsed
        self._live_preview_check.setVisible(expanded)
        self._refresh_button.setVisible(expanded and not self.live_preview())
        optional = (
            self._transport_bar._preview_quality_label,
            self._backend_label,
            self._transport_bar._preview_quality_combo,
        )
        for widget in optional:
            widget.setVisible(expanded)
        if expanded:
            for widget in optional:
                if self.width() >= self._top_controls.layout().minimumSize().width():
                    break
                widget.hide()

    def _init_playback_shortcuts(self) -> None:
        self._refresh_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F5), self)
        self._refresh_shortcut.setAutoRepeat(False)
        self._refresh_shortcut.activated.connect(self.refresh_preview)
        self._space_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self._backward_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Z), self)
        self._forward_shortcut = QShortcut(QKeySequence(Qt.Key.Key_X), self)
        for shortcut in (
            self._space_shortcut,
            self._backward_shortcut,
            self._forward_shortcut,
        ):
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._space_shortcut.activated.connect(self._toggle_playback)
        self._backward_shortcut.activated.connect(lambda: self._seek_relative(-5_000))
        self._forward_shortcut.activated.connect(lambda: self._seek_relative(5_000))

    def _toggle_playback(self) -> None:
        self._transport_bar.toggle_play()
        self.show_controls()

    def _seek_relative(self, delta_ms: int) -> None:
        self._transport_bar.seek_relative(delta_ms)
        self.show_controls()

    def _show_controls_for_cursor_change(self, global_pos: QPoint) -> None:
        # 原生呈现子窗口可将静止光标的 WM_MOUSEMOVE 直接转发给顶层窗口；只在
        # viewport 过滤器去重会漏掉这条路径，不断续期空闲计时器。控件
        # 隐藏引起的 enter 也须共用此状态，避免刚隐藏就被原坐标唤回。
        if global_pos == self._last_control_move_pos:
            return
        self._last_control_move_pos = QPoint(global_pos)
        self.show_controls()

    def show_controls(self) -> None:
        if self._sync_threaded_surface():
            QMetaObject.invokeMethod(self._threaded_canvas.rootObject(), 'showControls')
            return
        if self._collapsed:
            self._hide_controls_timer.stop()
            self._top_controls.show()
            self._bottom_controls.hide()
            self._top_controls.raise_()
            return
        if self._suppress_control_show:
            return
        controls_hidden = self._top_controls.isHidden() or self._bottom_controls.isHidden()
        self._top_controls.show()
        self._bottom_controls.show()
        if controls_hidden:
            self._top_controls.raise_()
            self._bottom_controls.raise_()
            # 控制栏重新出现时恢复叠放顺序，缩放手柄必须在控制栏之上。
            # 已可见时不反复 raise，避免每次鼠标移动都使视频区失效重绘。
            self._raise_edge_grips()
        self._hide_controls_timer.start()

    def _on_controls_idle_timeout(self) -> None:
        if self._collapsed:
            self._top_controls.show()
            return
        # 光标正停在控制栏（标题栏/底部传输条）上时不隐藏：用户在瞄准按钮
        # 或拖动进度条，此时消失只能靠再动一下唤回。用真实光标的几何位置
        # 判断而不是 underMouse()——直画子窗口转发会持续产生合成 mouse move，
        # underMouse 恒真（2026-10 用户实测），位置判断不受合成事件影响。
        if self._cursor_over_control_bars():
            self._hide_controls_timer.start()
            return
        # 空闲即隐藏，不再因「光标停在窗口内」（underMouse）而续期：
        # 直画的输入转发修复后，光标悬停在视频上也持续有 mouse move
        # 事件到达，underMouse 恒真会导致控件永不自动隐藏（2026-10 用户
        # 实测）。任何真实移动都会经 eventFilter → show_controls 重新唤出。
        self.hide_controls(force=True)

    def _cursor_over_control_bars(self) -> bool:
        """真实光标是否停在控制栏矩形上（标题栏 / 底部传输条）。"""
        if not self.isVisible():
            return False
        pos = self.mapFromGlobal(QCursor.pos())
        if not QRect(QPoint(0, 0), self.size()).contains(pos):
            return False
        return (
            pos.y() < self._TITLE_BAR_HEIGHT
            or (self._bottom_controls.isVisible()
                and self._bottom_controls.geometry().contains(pos))
        )

    def hide_controls(self, *, force: bool = False) -> None:
        if self._sync_threaded_surface():
            self._threaded_canvas.rootObject().setProperty('controlsVisible', False)
            return
        if self._collapsed:
            self._hide_controls_timer.stop()
            self._top_controls.show()
            self._bottom_controls.hide()
            return
        if self.underMouse() and not force:
            self._hide_controls_timer.start()
            return
        self._hide_controls_timer.stop()
        self._suppress_control_show = True
        try:
            self._top_controls.setVisible(True)
            self._top_controls.raise_()
            self._bottom_controls.setVisible(False)
        finally:
            self._suppress_control_show = False

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        top_height = self.height() if self._collapsed else self._TITLE_BAR_HEIGHT
        video_top = 0 if self._collapsed else top_height
        self._preview_frame.setGeometry(
            0,
            video_top,
            self.width(),
            max(0, self.height() - video_top),
        )
        self._top_controls.setGeometry(0, 0, self.width(), top_height)
        self._update_quality_label_visibility()
        # Keep playback controls bottom-anchored, independent of subtitle frames.
        self._bottom_controls.setGeometry(0, max(0, self.height() - 58), self.width(), 58)
        self._top_controls.raise_()
        self._bottom_controls.raise_()
        self._layout_edge_grips()
        self._sync_threaded_surface()

    def _layout_edge_grips(self) -> None:
        w, h = self.width(), self.height()
        margin = 6  # 边条厚度
        corner = 14  # 角块边长
        edge = Qt.Edge
        rects = {
            edge.LeftEdge.value: QRect(0, corner, margin, max(h - corner * 2, 0)),
            edge.RightEdge.value: QRect(w - margin, corner, margin, max(h - corner * 2, 0)),
            edge.TopEdge.value: QRect(corner, 0, max(w - corner * 2, 0), margin),
            edge.BottomEdge.value: QRect(corner, h - margin, max(w - corner * 2, 0), margin),
            (edge.TopEdge | edge.LeftEdge).value: QRect(0, 0, corner, corner),
            (edge.TopEdge | edge.RightEdge).value: QRect(w - corner, 0, corner, corner),
            (edge.BottomEdge | edge.LeftEdge).value: QRect(0, h - corner, corner, corner),
            (edge.BottomEdge | edge.RightEdge).value: QRect(w - corner, h - corner, corner, corner),
        }
        maximized = self._is_expanded()
        for grip in self._edge_grips:
            grip.setGeometry(rects[grip._edges.value])
            grip.setVisible(not maximized and not self._collapsed)
        self._raise_edge_grips()

    def _raise_edge_grips(self) -> None:
        if not hasattr(self, "_edge_grips"):
            return
        for grip in self._edge_grips:
            grip.raise_()

    def focusInEvent(self, event):  # noqa: N802
        super().focusInEvent(event)
        self.show_controls()

    def focusOutEvent(self, event):  # noqa: N802
        super().focusOutEvent(event)
        self._hide_controls_timer.start(900)

    def enterEvent(self, event):  # noqa: N802
        super().enterEvent(event)
        self._show_controls_for_cursor_change(QCursor.pos())

    def mouseMoveEvent(self, event):  # noqa: N802
        super().mouseMoveEvent(event)
        if self._drag_origin is not None:
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            event.accept()
        elif not event.buttons() & Qt.MouseButton.LeftButton:
            self._show_controls_for_cursor_change(event.globalPosition().toPoint())

    def mousePressEvent(self, event):  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().y() <= self._top_controls.height()
        ):
            # 兜底命中：个别情况下（覆盖层/事件路由异常）标题栏按钮收不到点击，
            # 在窗口层按坐标直接分发，保证 最小化/最大化/关闭 永远可用。
            if self._dispatch_titlebar_button(event.position().toPoint()):
                event.accept()
                return
            if self._is_expanded():
                # 最大化状态下不允许手动拖动（会把窗口拖成"假最大化"状态）。
                event.accept()
                return
            self.show_controls()
            handle = self.windowHandle()
            # 由系统跟随鼠标移动窗口，避免播放/绘制繁忙时 Python move 事件
            # 排队导致窗口拖动滞后。不支持系统拖动的平台保留手动移动兜底。
            if handle is not None and handle.startSystemMove():
                self._drag_origin = None
                event.accept()
                return
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        # 顶栏双击 = 最大化/还原（与原生窗口一致）；避开按钮区域。
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().y() <= self._top_controls.height()
            and not self._titlebar_button_at(event.position().toPoint())
        ):
            self._toggle_maximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _titlebar_button_at(self, pos: QPoint) -> Optional[QPushButton]:
        if not self._top_controls.isVisible():
            return None
        for button in (self._minimize_button, self._maximize_button, self._close_button):
            rect = QRect(button.mapTo(self, QPoint(0, 0)), button.size())
            if rect.contains(pos):
                return button
        return None

    def _dispatch_titlebar_button(self, pos: QPoint) -> bool:
        button = self._titlebar_button_at(pos)
        if button is None:
            return False
        button.click()
        return True

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._drag_origin = None
        super().mouseReleaseEvent(event)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._sync_macos_tool_window()

    def _sync_macos_tool_window(self, *_args) -> None:
        """主窗口全屏（独立桌面空间）时，切走再切回，预览仍浮在主窗口上面。

        Qt 默认让工具窗移到当前空间，切回时会和主窗口分开；激活应用时 Qt 又只恢复
        当前空间内窗口的层级，留在其他空间的预览会沉到主窗口后面。
        """
        if QGuiApplication.platformName() != "cocoa" or not self.isVisible():
            return
        import AppKit
        import objc

        window = objc.objc_object(c_void_p=ctypes.c_void_p(int(self.winId()))).window()
        window.setCollectionBehavior_(
            window.collectionBehavior() & ~AppKit.NSWindowCollectionBehaviorMoveToActiveSpace
        )
        if QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive:
            window.setLevel_(AppKit.NSFloatingWindowLevel)

    def closeEvent(self, event):  # noqa: N802
        self._hide_controls_timer.stop()
        # Pause rather than stop: stopping resets the shared playhead to 0, so
        # reopening the preview window would restart from the beginning.  The
        # remembered position is restored by PreviewWindowController.
        self._transport_bar.pause()
        self._restore_geometry = None
        self.userClosed.emit()
        super().closeEvent(event)

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._layout_edge_grips()
            self._sync_window_state_controls()

    def _is_native_win32_maximized(self) -> bool:
        if (
            sys.platform != "win32"
            or QGuiApplication.platformName() != "windows"
            or not self.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
        ):
            return False
        try:
            hwnd = int(self.winId())
        except (TypeError, ValueError, RuntimeError):
            return False
        if not hwnd:
            return False
        return bool(ctypes.windll.user32.IsZoomed(hwnd))

    def _exit_expanded_state(self) -> None:
        if self._is_native_win32_maximized():
            # Windows 上 Qt 6 对 FramelessWindowHint 窗口调用 showNormal()/
            # setWindowState(WindowNoState) 不会清除 Win32 WS_MAXIMIZE（例如
            # 最大化后切页触发 hide()->show() 或 Win+Up 贴边后），窗口会被系统
            # 弹回全屏并在折叠时变成全屏黑屏；先以 SW_RESTORE 解除原生最大化。
            ctypes.windll.user32.ShowWindow(int(self.winId()), 9)
        expanded = Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen
        current = self.windowState()
        if current & expanded:
            self.setWindowState(current & ~expanded)
        elif self.isMaximized() or self.isFullScreen():
            self.showNormal()

    def _is_expanded(self) -> bool:
        expanded = Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen
        return (
            bool(self.windowState() & expanded)
            or self.isMaximized()
            or self.isFullScreen()
            or self._is_native_win32_maximized()
        )

    def _remember_windowed_geometry(self) -> None:
        if not self.isVisible() or self._collapsed or self._is_expanded():
            return
        rect = QRect(self.geometry())
        min_size = self.minimumSize()
        if rect.width() < min_size.width() or rect.height() < min_size.height():
            return
        screen = self.screen() or QGuiApplication.screenAt(rect.center())
        if screen is not None:
            avail = screen.availableGeometry()
            if rect.width() >= avail.width() and rect.height() >= avail.height():
                return
        self._restore_geometry = rect

    def _apply_restore_geometry(self) -> None:
        rect = self._restore_geometry
        if rect is not None:
            min_size = self.minimumSize()
            if rect.width() >= min_size.width() and rect.height() >= min_size.height():
                visible_on_screen = any(
                    screen.availableGeometry().intersected(rect).width() >= 64
                    and screen.availableGeometry().intersected(rect).height() >= self._TITLE_BAR_HEIGHT
                    for screen in QGuiApplication.screens()
                )
                if visible_on_screen:
                    self.setGeometry(rect)
                    return
        self.apply_workspace_geometry()

    def _sync_window_state_controls(self) -> None:
        expanded = not self._collapsed and self._is_expanded()
        min_tip = t("最小化")
        self._minimize_button.setToolTip(min_tip)
        self._minimize_button.setAccessibleName(min_tip)
        close_tip = t("关闭窗口")
        self._close_button.setToolTip(close_tip)
        self._close_button.setAccessibleName(close_tip)
        if self._collapsed:
            icon = self._maximize_icon
            tip = t("恢复预览窗口")
            role = "collapsed"
        elif expanded:
            icon = self._restore_icon
            tip = t("还原窗口")
            role = "restore"
        else:
            icon = self._maximize_icon
            tip = t("最大化")
            role = "maximize"
        self._maximize_button.setIcon(icon)
        self._maximize_button.setToolTip(tip)
        self._maximize_button.setAccessibleName(tip)
        self._maximize_button.setProperty("windowStateRole", role)
        if self._threaded_canvas is not None:
            self._threaded_canvas.controls.changed.emit()

    def is_collapsed(self) -> bool:
        return self._collapsed

    def _collapse_window(self) -> None:
        if self._collapsed:
            return
        self._remember_windowed_geometry()
        self._collapsed = True
        self._sync_threaded_surface()
        self._hide_controls_timer.stop()
        self._exit_expanded_state()
        self.setMinimumSize(self._COLLAPSED_SIZE)
        self.setMaximumSize(self._COLLAPSED_SIZE)
        self._preview_frame.hide()
        self._bottom_controls.hide()
        self._update_quality_label_visibility()
        self._sync_pending_button()
        self._minimize_button.hide()
        self._title_label.setText(t("预览窗口"))
        self.setWindowTitle(t("预览窗口"))
        self._apply_collapsed_geometry()
        self._top_controls.show()
        self._top_controls.raise_()
        self._layout_edge_grips()
        self._sync_window_state_controls()
        self.show()
        self.raise_()

    def _restore_from_collapsed(self) -> None:
        if not self._collapsed:
            return
        self._collapsed = False
        self.setMaximumSize(self._MAX_WINDOW_SIZE)
        self._exit_expanded_state()
        self._apply_minimum_window_size()
        self._update_quality_label_visibility()
        self._sync_pending_button()
        self._minimize_button.show()
        self._title_label.setText(self._media_title)
        self.setWindowTitle(t("字幕视频预览"))
        self._preview_frame.show()
        self._apply_restore_geometry()
        self._layout_edge_grips()
        self._sync_window_state_controls()
        self.show_controls()

    def _restore_windowed(self) -> None:
        if self._collapsed:
            self._restore_from_collapsed()
            return
        self._exit_expanded_state()
        self._apply_restore_geometry()
        self._layout_edge_grips()
        self._sync_window_state_controls()
        self.show_controls()

    def _toggle_maximized(self) -> None:
        if self._collapsed:
            self._restore_from_collapsed()
            return
        if self._is_expanded():
            self._restore_windowed()
        else:
            self._remember_windowed_geometry()
            self.showMaximized()
            self._sync_window_state_controls()

    def _apply_player_transport_style(self) -> None:
        self._transport_bar.setFixedHeight(58)
        self._transport_bar.setStyleSheet(
            """
            #PreviewTransportBar {
                background: rgba(0, 0, 0, 0);
                border-top: none;
            }
            """
        )
        self._transport_bar._play_btn.setFixedSize(36, 36)
        self._transport_bar._play_btn.setStyleSheet(
            """
            QToolButton {
                background: transparent;
                color: #FFFFFF;
                border: none;
                border-radius: 18px;
                font-size: 18pt;
                font-weight: 700;
            }
            QToolButton:hover {
                background: rgba(255, 255, 255, 42);
            }
            QToolButton:pressed {
                background: rgba(255, 255, 255, 66);
            }
            """
        )
        self._transport_bar._preview_quality_label.setStyleSheet(
            """
            QLabel {
                color: rgba(255, 255, 255, 160);
                background: transparent;
                font-size: 9pt;
            }
            """
        )

__all__ = [
    "AspectRatioBox",
    "PreviewPlayerWindow",
    "WindowEdgeGrip",
    "fit_size_to_aspect",
]
