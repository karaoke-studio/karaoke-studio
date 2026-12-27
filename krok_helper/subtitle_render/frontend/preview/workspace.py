"""Composition view for the subtitle preview workspace."""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import bind, caption

from dataclasses import dataclass
from typing import Mapping, Optional

from PyQt6.QtCore import QSize, Qt, pyqtSignal as Signal
from PyQt6.QtWidgets import QSplitter, QVBoxLayout, QWidget
from qfluentwidgets import (
    FluentIcon as FIF,
    PushButton as FluentPushButton,
    ToolButton as FluentToolButton,
)

from krok_helper.subtitle_render.domain.models import Style, StylePreset
from krok_helper.subtitle_render.frontend.dialogs.workspace_dialogs import (
    layout_issue_icon,
)
from krok_helper.subtitle_render.frontend.editor.lyrics_list import LyricsPanel
from krok_helper.subtitle_render.frontend.editor.timeline_view import TrackTimelineView
from krok_helper.subtitle_render.frontend.preview.player_window import (
    PreviewPlayerWindow,
)
from krok_helper.subtitle_render.frontend.preview.preview_panel import PreviewPanel
from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel


@dataclass(frozen=True)
class PreviewWorkspaceControls:
    """Explicit widget contract consumed by the application coordinator."""

    body_splitter: QSplitter
    workspace_splitter: QSplitter
    preview_window: PreviewPlayerWindow
    preview_panel: PreviewPanel
    transport_bar: TransportBar
    lyrics_panel: LyricsPanel
    property_panel: PropertyPanel
    layout_issues_button: FluentToolButton
    show_preview_button: FluentPushButton
    video_settings_panel: DropPanel
    tracks_view: TrackTimelineView


class PreviewWorkspaceView(QWidget):
    """Own the preview workspace composition without application orchestration."""

    layoutIssuesRequested = Signal()
    previewWindowRequested = Signal()
    backgroundVideoRequested = Signal()
    backgroundImageRequested = Signal()
    backgroundSequenceRequested = Signal()
    solidBackgroundRequested = Signal()
    audioVisualizerRequested = Signal()

    def __init__(
        self,
        *,
        owner: QWidget,
        style: Style,
        style_presets: Mapping[str, StylePreset],
        output_width: int,
        output_height: int,
        preview_fps: int,
        splitter_ratio: float,
        background_extensions: set[str],
        parent: Optional[QWidget] = None,
        defer_controls: bool = False,
        defer_editors: bool = False,
    ) -> None:
        super().__init__(parent)
        self._construction = self._build_controls(
            owner, style, style_presets, output_width, output_height,
            preview_fps, splitter_ratio, background_extensions, defer_editors,
        )
        if not defer_controls:
            for _ in self.prepare_controls():
                pass

    def prepare_controls(self):
        yield from self._construction

    def _build_controls(self, owner, style, style_presets, output_width, output_height,
                        preview_fps, splitter_ratio, background_extensions, defer_editors):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 4, 24, 4)
        outer.setSpacing(4)

        body = QSplitter(Qt.Orientation.Vertical)
        body.setChildrenCollapsible(False)
        workspace = QSplitter(Qt.Orientation.Horizontal)
        workspace.setChildrenCollapsible(False)

        # Attach empty containers first. Moving an already populated splitter
        # repolishes thousands of widgets at every level of the hierarchy.
        outer.addWidget(body, 1)
        body.addWidget(workspace)
        lyrics_panel = LyricsPanel()
        lyrics_panel.set_style(style)
        workspace.addWidget(lyrics_panel)

        video_settings_panel = DropPanel(
            extensions=set(background_extensions),
            empty_title="拖入背景素材",
            empty_hint=(
                "拖入视频、图片、GIF、Yurika 工程（.yurika）或 N3 项目（.n3proj）；"
                "图片序列、纯色与音频可视化请用下方按钮，也可在「背景/音频」卡片中选择"
            ),
            empty_icon=FIF.MOVIE,
        )
        # 属性卡片的最小宽度集合：角色页约 464、背景 434、布局双列约 425，
        # 导航行约 444。Panel 自身保留 320 供独立嵌入使用，但工作区里的
        # splitter 必须止步于 480，否则卡片右侧仍会被裁。
        video_settings_panel.setMinimumWidth(480)
        self._add_background_empty_actions(video_settings_panel)
        workspace.addWidget(video_settings_panel)
        yield
        # Build directly against the restored style. Otherwise every title,
        # role and font control is populated twice during the first visit.
        property_panel = PropertyPanel(
            video_settings_panel.content_parent(), defer_pages=True, initial_style=style,
        )
        video_settings_panel.set_content(property_panel)
        yield
        yield from property_panel.prepare_pages(defer_editors=defer_editors)
        yield
        layout_issues_button = FluentToolButton(
            layout_issue_icon(),
            property_panel,
        )
        layout_issues_button.setFixedWidth(34)
        layout_issues_button.setIconSize(QSize(20, 20))
        bind(layout_issues_button.setToolTip, "当前字幕诊断")
        bind(layout_issues_button.setAccessibleName, "当前字幕诊断")
        layout_issues_button.setCursor(Qt.CursorShape.PointingHandCursor)
        layout_issues_button.clicked.connect(
            lambda _checked=False: self.layoutIssuesRequested.emit()
        )
        layout_issues_button.hide()

        show_preview_button = caption(FluentPushButton("预览窗口", property_panel))
        show_preview_button.setFixedHeight(30)
        bind(show_preview_button.setToolTip, "打开 / 唤起字幕预览窗口")
        show_preview_button.clicked.connect(
            lambda _checked=False: self.previewWindowRequested.emit()
        )
        property_panel.set_navigation_actions(
            [layout_issues_button, show_preview_button]
        )
        property_panel.set_preset_schemes(dict(style_presets))
        property_panel.set_output_size(output_width, output_height)

        yield
        preview_window = PreviewPlayerWindow(owner)
        preview_panel = preview_window.preview_panel
        preview_panel.set_style(style)
        self._add_background_empty_actions(preview_panel)
        transport_bar = preview_window.transport_bar

        ratio = float(splitter_ratio)
        workspace.setSizes(
            [round(ratio * 10_000), round((1.0 - ratio) * 10_000)]
        )

        tracks_view = TrackTimelineView()
        body.addWidget(tracks_view)
        body.setStretchFactor(0, 5)
        body.setStretchFactor(1, 2)
        body.setSizes([520, 180])

        transport_bar.previewFrameRateChanged.connect(preview_panel.set_preview_fps)
        transport_bar.set_preview_fps(preview_fps)
        self.controls = PreviewWorkspaceControls(
            body_splitter=body,
            workspace_splitter=workspace,
            preview_window=preview_window,
            preview_panel=preview_panel,
            transport_bar=transport_bar,
            lyrics_panel=lyrics_panel,
            property_panel=property_panel,
            layout_issues_button=layout_issues_button,
            show_preview_button=show_preview_button,
            video_settings_panel=video_settings_panel,
            tracks_view=tracks_view,
        )

    def _add_background_empty_actions(self, panel: DropPanel) -> None:
        panel.add_empty_action("视频", self.backgroundVideoRequested.emit)
        panel.add_empty_action("图片 / GIF", self.backgroundImageRequested.emit)
        panel.add_empty_action(
            "图片序列",
            self.backgroundSequenceRequested.emit,
        )
        panel.add_empty_action("纯色", self.solidBackgroundRequested.emit)
        panel.add_empty_action("音频可视化", self.audioVisualizerRequested.emit)



__all__ = [
    "PreviewWorkspaceControls",
    "PreviewWorkspaceView",
]
