"""Player transport controls shared by every subtitle preview canvas.

``TransportBar`` owns the media clock (audio-anchored wall clock), the progress
slider and the quality/volume controls. It has no renderer dependency.
"""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import bind, caption, choice, t
from krok_helper.localization import refresh_bound_text

import os
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import (
    QElapsedTimer,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QIcon,
    QMouseEvent,
    QPainter,
    QPen,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QToolButton,
    QWidget,
)
from qfluentwidgets import (
    Action, ComboBox, FluentIcon, FluentStyleSheet, MenuAnimationType, RoundMenu,
    Theme, setCustomStyleSheet,
)

from krok_helper.background_throttle import UiActivityGuard
from krok_helper.qt_audio import follow_default_audio_output
from krok_helper.ui_kit import workbench_ui_fonts
from krok_helper.subtitle_render.frontend import SUBTITLE_RENDER_ASSET_DIR
from krok_helper.subtitle_render.frontend.preview.media_player import PreviewMediaPlayer
from krok_helper.subtitle_render.frontend.preview.preview_quality import (
    DEFAULT_PREVIEW_QUALITY,
    PREVIEW_QUALITY_OPTIONS,
    normalize_preview_quality,
)
from krok_helper.subtitle_render.frontend.preview.preview_media import (
    qt_playback_source,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed

_DEFAULT_PREVIEW_FPS = 60
_TICK_INTERVAL_MS = int(1000 / _DEFAULT_PREVIEW_FPS)
"""默认 tick / 位置轮询间隔（~60Hz，对齐主流显示器 vsync）。

历史上这里曾是 8ms（120Hz）来追求"丝滑"，但实测：

- Qt 的 ``QWidget.update()`` 会自动 coalesce 到下一次 paintEvent，超过 vsync
  的额外 tick 全部被合并丢弃——重绘并不会变快
- 但 Python 端 ``elapsed → setValue → valueChanged → timeChanged → set_time``
  那条 signal-slot 链每次 tick 都要完整走一遍；125Hz 比 60Hz 多一倍纯
  Python 开销，挤占了 paintEvent 自己的时间
- 现在固定 16ms：保证 60Hz 时间精度（卡拉ok 填色单帧间隔），同时把时钟
  路径的 Python 开销直接砍半

无音频路径与有音频路径共用此常量。有音频路径下 QMediaPlayer 本身的
``positionChanged`` 粒度约 100ms，所以仍然需要这一档高频轮询配 elapsed
时钟做插值；只是不再过度采样。"""

# 音频锚定时钟（KROK_SUBTITLE_AUDIO_CLOCK，默认开，=0 回退纯墙钟）：播放时把墙钟插值出来的
# UI 时间周期性向 QMediaPlayer.position()（音频真实播放位置）收敛，使字幕/视频跟随**音频**
# 而非自走墙钟——根治「字幕跑在音频前 / 音画失步」（§10 诉求 #3）。当未来统一成单播放器时，
# 这套收敛逻辑原样复用（只是 position 来自那个唯一播放器）。
_AUDIO_CLOCK_RESYNC_MS = 250
"""偏差 > 此值（如卡顿 / seek 后）→ 直接吸附到音频位置。"""
_AUDIO_CLOCK_DEADBAND_MS = 30
"""偏差 ≤ 此值视为正常抖动，不纠（避免来回纠偏自激抖动）。"""
_AUDIO_CLOCK_GAIN = 0.1
"""中等偏差按比例缓慢收敛（每 tick 纠 10%），不产生可见跳变。"""

_FPS_REFRESH_MS = 500
"""FPS 读数刷新周期：固定节奏更新，避免「按 paint 事件更新」导致的忽高(>100)忽低(<10)。
读数语义 = **字幕预览渲染帧率**（新字幕帧/秒，不含视频重绘触发的同帧重 blit）。"""

_TRANSPORT_ICON_DIR = SUBTITLE_RENDER_ASSET_DIR


def _transport_icon(*, playing: bool) -> QIcon:
    """Load the app-owned white SVG used by the video transport overlay."""
    name = "pause.svg" if playing else "play.svg"
    return QIcon(str(_TRANSPORT_ICON_DIR / name))


def _audio_clock_enabled() -> bool:
    return os.environ.get("KROK_SUBTITLE_AUDIO_CLOCK", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _audio_clock_anchor_correction(target_ms: int, audio_pos_ms: int) -> int:
    """让墙钟外推时间向音频真实位置收敛时，应施加到锚点的校正量（ms）。

    纯函数（便于无 Qt 单测）。``drift = 音频位置 − 当前墙钟外推时间``：
    - ``|drift| ≤ deadband``：返回 0（正常抖动不纠）；
    - ``|drift| > resync``：返回整个 drift（大偏差直接吸附，如卡顿 / seek 后）；
    - 其间：返回 drift 的一个小比例（缓慢收敛，无可见跳变）。

    常见的「字幕跑在音频前」= 墙钟比音频快 → ``drift < 0`` 小负值 → 轻微回拉，平滑消除。
    """
    drift = audio_pos_ms - target_ms
    if abs(drift) <= _AUDIO_CLOCK_DEADBAND_MS:
        return 0
    if abs(drift) > _AUDIO_CLOCK_RESYNC_MS:
        return drift
    return int(drift * _AUDIO_CLOCK_GAIN)


class PlayerProgressSlider(QSlider):
    """播放器风格进度条：细圆角轨道 + 圆形拖点，避免默认方形 handle。"""

    def __init__(self, orientation: Qt.Orientation, parent: Optional[QWidget] = None) -> None:
        super().__init__(orientation, parent)
        self.setMouseTracking(True)
        self.setFixedHeight(24)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(360, 24)

    def paintEvent(self, event):  # noqa: N802
        if self.orientation() != Qt.Orientation.Horizontal:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        margin = 7.0
        track_h = 3.5
        y = self.height() / 2.0
        track_w = max(1.0, self.width() - margin * 2)
        minimum = self.minimum()
        span = max(1, self.maximum() - minimum)
        ratio = max(0.0, min(1.0, (self.value() - minimum) / span))

        base = QRectF(margin, y - track_h / 2.0, track_w, track_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 105))
        painter.drawRoundedRect(base, track_h / 2.0, track_h / 2.0)

        if ratio > 0:
            played = QRectF(margin, y - track_h / 2.0, track_w * ratio, track_h)
            painter.setBrush(QColor("#5AA9FF"))
            painter.drawRoundedRect(played, track_h / 2.0, track_h / 2.0)

        x = margin + track_w * ratio
        painter.setBrush(QColor(0, 0, 0, 80))
        painter.drawEllipse(QRectF(x - 7.5, y - 7.5, 15.0, 15.0))
        painter.setBrush(QColor("#FFFFFF"))
        painter.setPen(QPen(QColor("#5AA9FF"), 2.0))
        painter.drawEllipse(QRectF(x - 5.5, y - 5.5, 11.0, 11.0))

    def mousePressEvent(self, event: QMouseEvent):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._set_value_from_x(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._set_value_from_x(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _set_value_from_x(self, x: float) -> None:
        margin = 7.0
        track_w = max(1.0, self.width() - margin * 2)
        ratio = max(0.0, min(1.0, (x - margin) / track_w))
        self.setValue(int(round(self.minimum() + (self.maximum() - self.minimum()) * ratio)))


TIMECODE_COPY_FORMATS = ("display", "milliseconds_clock", "lrc", "milliseconds")
"""时间码可复制的格式；第一个是单击复制使用的格式（与显示一致）。"""

_COPY_FLASH_MS = 800


def format_timecode(ms: int, fmt: str = "display") -> str:
    """把播放时间（毫秒）格式化为可复制的文本。"""
    ms = max(0, int(ms))
    minutes, rest_ms = divmod(ms, 60_000)
    seconds, millis = divmod(rest_ms, 1000)
    clock = f"{minutes:02d}:{seconds:02d}"
    if fmt == "display":
        return f"{clock}.{millis // 10:02d}"
    if fmt == "milliseconds_clock":
        return f"{clock}.{millis:03d}"
    if fmt == "lrc":
        return f"[{clock}.{millis // 10:02d}]"
    if fmt == "milliseconds":
        return str(ms)
    raise ValueError(f"Unknown timecode format: {fmt!r}")


_COPY_FORMAT_CAPTIONS = {
    "display": "{text}（与显示一致）",
    "milliseconds_clock": "{text}（毫秒精度）",
    "lrc": "{text}（LRC）",
    "milliseconds": "{text}（总毫秒数）",
}


def copy_timecode(ms: int, fmt: str = "display") -> str:
    """把时间按 ``fmt`` 放进剪贴板，返回复制的文本（Widgets 与 QML 预览共用）。"""
    text = format_timecode(ms, fmt)
    QApplication.clipboard().setText(text)
    return text


def timecode_copy_choices(ms: int) -> list[tuple[str, str]]:
    """右键菜单的 ``(格式键, 菜单文字)``；菜单文字直接写出要复制的内容。"""
    return [
        (fmt, t(_COPY_FORMAT_CAPTIONS[fmt], text=format_timecode(ms, fmt)))
        for fmt in TIMECODE_COPY_FORMATS
    ]


class _OverlayLabel(QLabel):
    """White text with a thin dark outline over the preview."""

    def __init__(self, text: str, parent: QWidget) -> None:
        super().__init__(text, parent)
        self.setStyleSheet("background: transparent; font-size: 9.5pt;")

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        rect = self.contentsRect().adjusted(1, 0, -1, 0)
        text = self.text()
        alignment = self.alignment()
        painter.setPen(QColor(0, 0, 0, 180))
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            painter.drawText(rect.translated(dx, dy), alignment, text)
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(rect, alignment, text)


class _TimecodeLabel(_OverlayLabel):
    """时间码：单击复制当前时间，右键选择复制格式。"""

    copyRequested = Signal()
    menuRequested = Signal(QContextMenuEvent)

    def mousePressEvent(self, event: QMouseEvent):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.copyRequested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent):  # noqa: N802
        self.menuRequested.emit(event)
        event.accept()


class _PreviewQualityCombo(ComboBox):
    """Match the dark PlayerCombo in the Quick player across workbench themes."""

    def __init__(self, parent):
        super().__init__(parent)
        style = """
            ComboBox {
                background: #292D34;
                color: #F8FAFC;
                border: 1px solid rgba(255, 255, 255, 64);
                border-radius: 5px;
                padding: 0 24px 0 8px;
                font-size: 9pt;
            }
            ComboBox:hover { background: #353B44; }
            ComboBox:pressed { background: #394352; color: #F8FAFC; }
            ComboBox:focus { border-color: #6CA9EB; }
        """
        setCustomStyleSheet(self, style, style)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _createComboMenu(self):  # noqa: N802
        menu = super()._createComboMenu()
        FluentStyleSheet.MENU.apply(menu, Theme.DARK)
        return menu

    def paintEvent(self, event):  # noqa: N802
        # Fluent's default arrow follows the workbench theme even on a dark button.
        QPushButton.paintEvent(self, event)
        painter = QPainter(self)
        painter.setOpacity(0.82)
        rect = QRectF(self.width() - 19, (self.height() - 10) / 2 + self.arrowAni.y, 10, 10)
        FluentIcon.ARROW_DOWN.render(painter, rect, Theme.DARK)

    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space, Qt.Key.Key_F4) or (
            key == Qt.Key.Key_Down and event.modifiers() & Qt.KeyboardModifier.AltModifier
        ):
            self._toggleComboMenu()
            return
        index = {
            Qt.Key.Key_Up: self.currentIndex() - 1,
            Qt.Key.Key_Down: self.currentIndex() + 1,
            Qt.Key.Key_Home: 0,
            Qt.Key.Key_End: self.count() - 1,
        }.get(key)
        if index is None:
            super().keyPressEvent(event)
        elif 0 <= index < self.count():
            self._onItemClicked(index)


class TransportBar(QWidget):
    """播放控件 + 时间码 + 进度条。

    播放路径：
    - **有音频** → ``QMediaPlayer`` 推音频流，``positionChanged`` 反馈滑块位置
    - **无音频** → 内部 ``QTimer`` 视觉 tick，根据 ``QElapsedTimer`` 累加时间

    任意一条路径推进 → 同步刷新滑块 → emit :pyattr:`timeChanged`，画布订阅
    重绘。用户拖滑块也走同一条路径回写到 player / 重置 tick 锚点。
    """

    timeChanged = Signal(int)
    """滑块拖动 / 程序设值 / 播放推进时 emit 当前时间（毫秒）。"""
    seekRequested = Signal(int)
    """只有显式 seek 才会开启新的媒体时间代次。"""

    playbackStarting = Signal()
    playbackStateChanged = Signal(bool)
    previewFrameRateChanged = Signal(float)
    """播放 / 暂停状态变化时 emit，供视频预览层同步静音视频播放器。"""

    previewQualityChanged = Signal(str)
    """用户切换预览质量时 emit 稳定的 low / medium / high 键。"""

    previewVolumeChanged = Signal(int)
    """预览音量变化时 emit 0-100（前黑/后黑段音频跟随同一音量）。"""

    controlsChanged = Signal()
    """Programmatic changes to the presentation state (no user-edit signal)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("TransportBar")
        self.setFixedHeight(44)
        themed(
            self,
            lambda: (
                f"#TransportBar {{ background: transparent; "
                f"border-top: 1px solid {palette().card_border}; }}"
            ),
        )

        # ── 子控件 ─────────────────────────────────────────────────
        self._play_btn = QToolButton(self)
        self._play_btn.setIcon(_transport_icon(playing=False))
        self._play_btn.setIconSize(QSize(24, 24))
        bind(self._play_btn.setAccessibleName, "播放")
        bind(self._play_btn.setToolTip, "播放 / 暂停 (Space)")
        self._play_btn.setFixedSize(32, 32)
        self._play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        themed(
            self._play_btn,
            lambda: (
                """
                QToolButton {
                    background: transparent;
                    border: 0;
                    border-radius: 16px;
                }
                QToolButton:hover {
                    background: rgba(255, 255, 255, 40);
                }
                QToolButton:pressed {
                    background: rgba(255, 255, 255, 64);
                }
                """
            ),
        )
        self._play_btn.clicked.connect(self.toggle_play)

        self._slider = PlayerProgressSlider(Qt.Orientation.Horizontal, self)
        self._slider.setMinimum(0)
        self._slider.setMaximum(60_000)
        self._slider.setValue(0)
        self._slider.setSingleStep(50)
        self._slider.setPageStep(1000)
        self._slider.valueChanged.connect(self._on_slider_changed)

        self._timecode = _TimecodeLabel("00:00.00", self)
        workbench_ui_fonts().bind_fixed(self._timecode)
        self._timecode.setMinimumWidth(80)
        self._timecode.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._timecode.setCursor(Qt.CursorShape.PointingHandCursor)
        bind(self._timecode.setToolTip, "单击复制时间，右键选择格式")
        bind(self._timecode.setAccessibleName, "当前时间，单击复制")
        self._timecode.copyRequested.connect(self.copy_current_time)
        self._timecode.menuRequested.connect(self._show_timecode_menu)
        # 复制后短暂显示「已复制」；期间播放推进只记下最新时间，结束后再显示。
        self._timecode_text = "00:00.00"
        self._copy_flash_timer = QTimer(self)
        self._copy_flash_timer.setSingleShot(True)
        self._copy_flash_timer.setInterval(_COPY_FLASH_MS)
        self._copy_flash_timer.timeout.connect(self._end_copy_flash)

        self._fps_label = _OverlayLabel("FPS --", self)
        workbench_ui_fonts().bind_fixed(self._fps_label)
        self._fps_label.setFixedWidth(58)
        self._fps_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self._preview_quality_label = caption(QLabel("预览质量", self))
        self._preview_quality_label.setFixedWidth(56)
        self._preview_quality_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._preview_quality_label.setStyleSheet(
            f"color: {palette().text_secondary}; font-size: 9pt;"
        )

        self._preview_quality_combo = _PreviewQualityCombo(self)
        bind(self._preview_quality_combo.setAccessibleName, "预览质量")
        self._preview_quality_combo.setFixedWidth(108)
        self._preview_quality_combo.setMinimumHeight(28)
        for key, label, _scale in PREVIEW_QUALITY_OPTIONS:
            choice(self._preview_quality_combo, label, userData=key)
        self.set_preview_quality(DEFAULT_PREVIEW_QUALITY)
        self._preview_quality_combo.currentIndexChanged.connect(
            self._on_preview_quality_changed
        )

        self._volume_label = caption(_OverlayLabel("音量", self))
        bind(self._volume_label.setToolTip, "预览音量")
        self._volume_label.setMinimumWidth(28)
        self._volume_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # 复用自绘播放轨道，避免 Windows 原生 QSlider 在深色悬浮栏上
        # 绘制一块白色的控件底板。
        self._volume_slider = PlayerProgressSlider(Qt.Orientation.Horizontal, self)
        self._volume_slider.setObjectName("PreviewVolumeSlider")
        bind(self._volume_slider.setAccessibleName, "预览音量")
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setValue(100)
        self._volume_slider.setFixedWidth(64)
        bind(self._volume_slider.setToolTip, "预览音量：100%")
        self._volume_slider.valueChanged.connect(self._on_volume_changed)

        # ── 布局 ───────────────────────────────────────────────────
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(10)
        layout.addWidget(self._play_btn)
        layout.addWidget(self._slider, 1)
        layout.addWidget(self._timecode, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._fps_label)
        layout.addWidget(self._preview_quality_label)
        layout.addWidget(self._preview_quality_combo)
        layout.addWidget(self._volume_label)
        layout.addWidget(self._volume_slider)

        # ── 音频播放（QMediaPlayer，真实非空音频文件才懒创建） ────────
        self._player: Optional[QMediaPlayer] = None
        self._audio_out: Optional[QAudioOutput] = None
        self._has_audio = False
        # 单播放器统一：attach_playback_controller 后用共享 controller
        # 取代自建音频 player（同一个播放器同时驱动音视频）。controller=None → 旧路径完全不变。
        self._controller = None

        # ── 无音频时的视觉 tick ─────────────────────────────────────
        self._preview_fps = _DEFAULT_PREVIEW_FPS
        self._tick_timer = QTimer(self)
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick_timer.setInterval(_TICK_INTERVAL_MS)
        self._tick_timer.timeout.connect(self._on_tick)
        self._tick_anchor_ms: int = 0
        self._tick_anchor_real = QElapsedTimer()

        # ── 有音频时的预览主时钟 ─────────────────────────────────
        # QMediaPlayer.position()/positionChanged 在 Windows 后端上经常只有几十
        # ms 甚至 100ms 粒度。字幕填色要稳定接近预览帧率，所以播放期用
        # QElapsedTimer 推进 UI 时间，QMediaPlayer 只负责音频输出。
        self._position_poll_timer = QTimer(self)
        self._position_poll_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._position_poll_timer.setInterval(_TICK_INTERVAL_MS)
        self._position_poll_timer.timeout.connect(self._on_audio_clock_tick)

        # 抑制 player ↔ slider 反馈环
        self._suppress_seek: bool = False
        self._playing_state: bool = False
        # 前黑/后黑：主媒体 display 偏移（0 = 未启用）。
        self._roll_offset_ms: int = 0
        # 跨段音频锚定源：display t → 段音频 display 位置（None = 无）。
        self._roll_audio_position_provider = None
        # FPS = 字幕预览渲染帧率。计数来自「新字幕帧」（异步 worker 产出 / 同步新 t 重栅），
        # 固定 _FPS_REFRESH_MS 周期刷新读数（不再按 paint 事件刷新 → 不忽高忽低）。
        self._fps_timer = QElapsedTimer()
        self._fps_window_frames = 0
        self._fps_timer.start()
        self._fps_update_timer = QTimer(self)
        self._fps_update_timer.setInterval(_FPS_REFRESH_MS)
        self._fps_update_timer.timeout.connect(self._refresh_fps_label)
        self._fps_update_timer.start()
        # FPS 读数是纯 UI 文本：页面切走/窗口最小化时停，恢复时立即补一次
        self._ui_guard = UiActivityGuard(self)
        self._ui_guard.manage(self._fps_update_timer, on_resume=self._refresh_fps_label)

    # ------------------------------------------------------------------ public API

    def set_duration(self, ms: int) -> None:
        """设置时间轴总长（毫秒），决定滑块最大值。"""
        ms = max(ms, 1000)
        self._slider.setMaximum(ms)
        self.controlsChanged.emit()

    def set_roll_plan(self, plan: object) -> None:
        """前黑/后黑时间线：主媒体按 display = 媒体位置 + 前黑偏移 映射。

        前黑区间（媒体头之前）与后黑尾段走视觉时钟（QElapsedTimer tick），
        与既有「媒体早于时间轴结束」的 tail 机制同一思路；若该段配了音频，
        ``_roll_audio_position_provider`` 提供的段播放器位置作为锚定源收敛
        （跨段音画锁相，与主媒体音频时钟同一 deadband/收敛参数）。
        """
        offset = int(getattr(plan, "pre_ms", 0) or 0)
        if offset == self._roll_offset_ms:
            return
        self._roll_offset_ms = offset
        self._on_slider_changed(self.current_time_ms)

    def _media_head_active(self) -> bool:
        """当前 display 时刻落在前黑区间（主媒体尚未开始）。"""
        if self._roll_offset_ms <= 0:
            return False
        player = self._controller if self._use_controller() else self._player
        if player is None:
            return False
        return self.current_time_ms < self._roll_offset_ms

    def set_roll_audio_position_provider(self, provider) -> None:
        """注入段音频锚定源（``fn(display_ms) -> display 位置或 None``）。"""
        self._roll_audio_position_provider = provider

    def set_preview_fps(self, fps: int | float) -> None:
        """设置预览播放时钟帧率；预览定时器只控制刷新请求频率。"""
        normalized = max(float(fps), 0.001)
        self._preview_fps = normalized
        interval = max(1, int(1000 / normalized))
        self._tick_timer.setInterval(interval)
        self._position_poll_timer.setInterval(interval)
        self.previewFrameRateChanged.emit(normalized)

    def set_preview_quality(self, quality: object) -> None:
        """Select a preview-quality tier without emitting a user-change signal."""
        normalized = normalize_preview_quality(quality)
        index = self._preview_quality_combo.findData(normalized)
        blocked = self._preview_quality_combo.blockSignals(True)
        try:
            self._preview_quality_combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self._preview_quality_combo.blockSignals(blocked)
        self._update_preview_quality_tooltip()
        self.controlsChanged.emit()

    def preview_quality(self) -> str:
        return normalize_preview_quality(self._preview_quality_combo.currentData())

    def set_time(self, ms: int) -> None:
        """程序设置当前时间，会触发 :pyattr:`timeChanged`。"""
        ms = max(0, min(ms, self._slider.maximum()))
        if ms == self._slider.value():
            self._update_timecode(ms)
            return
        self._slider.setValue(ms)  # 触发 valueChanged → timeChanged

    def attach_playback_controller(self, controller) -> None:
        """单播放器统一（步骤2）：用共享 PlaybackController 取代自建音频 player。

        attach 后 set_audio_source / play / pause / seek / 时钟都走 controller（同一个
        播放器同时驱动音视频）；不 attach（controller=None）时旧的自建音频 player 路径完全不变。
        """
        self._controller = controller
        if controller is not None and hasattr(controller, "set_volume"):
            controller.set_volume(self._volume_slider.value() / 100.0)

    def set_volume(self, percent: int) -> None:
        """设置预览音量（0–100），并同步到当前播放路径。"""
        self._volume_slider.setValue(max(0, min(100, int(percent))))

    def _use_controller(self) -> bool:
        return self._controller is not None and self._controller.has_media()

    def set_audio_source(
        self,
        path: Optional[Path],
        *,
        interlaced: bool = False,
    ) -> None:
        """喂音频文件给播放器；``None`` 清空。attach controller 后交给共享 controller。"""
        was_playing = self.is_playing()
        self.pause()
        if self._controller is not None:
            if interlaced:
                self._controller.set_media(path, interlaced=True)
            else:
                self._controller.set_media(path)
            if was_playing and self._controller.has_media():
                self.play()
            return
        if path is None:
            if self._player is not None:
                self._player.setSource(QUrl())
            self._has_audio = False
            return
        if not _is_real_media_file(path):
            if self._player is not None:
                self._player.setSource(QUrl())
            self._has_audio = False
            return
        playback_path = (
            qt_playback_source(path, interlaced=True)
            if interlaced
            else qt_playback_source(path)
        )
        player = self._ensure_audio_player()
        player.setSource(QUrl.fromLocalFile(str(playback_path)))
        self._has_audio = True
        # 切音源后回到 0 而不是续播旧位置
        player.setPosition(0)
        if was_playing:
            self.play()

    def set_playback_sources(
        self,
        *,
        video_path: Optional[Path],
        audio_path: Optional[Path],
        video_interlaced: bool = False,
    ) -> None:
        """同步背景画面与可听音源：独立音频存在时只播放它，视频静音跟随。"""
        audible = (
            audio_path
            if audio_path is not None and audio_path != video_path
            else video_path
        )
        was_playing = self.is_playing()
        self.pause()
        if self._controller is not None and hasattr(self._controller, "set_sources"):
            self._controller.set_sources(
                video_path=video_path,
                audio_path=audio_path,
                video_interlaced=video_interlaced,
            )
            if was_playing and self._controller.has_media():
                self.play()
            return
        interlaced = bool(
            audible == video_path and video_path is not None and video_interlaced
        )
        self.set_audio_source(audible, interlaced=interlaced)
        if was_playing and audible is not None:
            self.play()

    def play(self) -> None:
        """开始播放。有音频用 ``QMediaPlayer``；无音频走视觉 tick。"""
        self.playbackStarting.emit()
        if self._playback_is_at_end():
            self.set_time(0)
        self._tick_anchor_ms = self._slider.value()
        self._tick_anchor_real.start()
        if self._media_tail_active() or self._media_head_active():
            self._tick_timer.start()
            self._update_play_button(True)
            return
        if self._use_controller():
            # Slider edits already seek. On resume the media clock is the
            # authority; the last UI tick may trail it by a few milliseconds.
            if _audio_clock_enabled():
                self._tick_anchor_ms = self._controller.position() + self._roll_offset_ms
            self._controller.play()
            self._position_poll_timer.start()
        elif self._has_audio:
            player = self._ensure_audio_player()
            if _audio_clock_enabled():
                self._tick_anchor_ms = int(player.position()) + self._roll_offset_ms
            player.play()
            self._position_poll_timer.start()
        else:
            self._tick_timer.start()
        self._update_play_button(True)

    def pause(self) -> None:
        """暂停。"""
        if self._use_controller():
            self._controller.pause()
        elif self._has_audio and self._player is not None:
            self._player.pause()
        self._tick_timer.stop()
        self._position_poll_timer.stop()
        self._update_play_button(False)

    def stop(self) -> None:
        """停止播放并将时间轴复位到起点。"""
        if self._use_controller():
            self._controller.stop()
        elif self._has_audio and self._player is not None:
            self._player.stop()
        self._tick_timer.stop()
        self._position_poll_timer.stop()
        self._update_play_button(False)
        self.set_time(0)

    def toggle_play(self) -> None:
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def seek_relative(self, delta_ms: int) -> None:
        """以当前时间为基准前后跳转，并自动限制在时间轴范围内。"""
        self.set_time(self.current_time_ms + int(delta_ms))

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self._update_preview_quality_tooltip()

    def is_playing(self) -> bool:
        if self._tick_timer.isActive():
            return True
        if self._use_controller():
            return self._controller.is_playing()
        if self._has_audio and self._player is not None:
            if not hasattr(self._player, "playbackState"):
                return False
            return (
                self._player.playbackState()
                == QMediaPlayer.PlaybackState.PlayingState
            )
        return self._tick_timer.isActive()

    def _playback_is_at_end(self) -> bool:
        """Return whether a new play action should restart from the beginning."""
        if self.current_time_ms >= self._slider.maximum():
            return True

        player = None
        if self._use_controller():
            player = getattr(self._controller, "media_player", None)
        elif self._has_audio:
            player = self._player
        if player is None:
            return False

        try:
            duration = int(player.duration())
            if duration > 0:
                if duration < self._slider.maximum():
                    return False
                return int(player.position()) >= duration - 1
            return player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia
        except (AttributeError, RuntimeError, TypeError):
            return False

    @property
    def current_time_ms(self) -> int:
        return self._slider.value()

    def note_preview_frame_painted(self) -> None:
        """记一次「新字幕帧」渲染（读数在 _refresh_fps_label 按固定周期统计，不在此刷新）。"""
        self._fps_window_frames += 1

    def _refresh_fps_label(self) -> None:
        """固定周期刷新 FPS 读数 = 字幕预览渲染帧率（新字幕帧/秒）。暂停 / 无渲染时显示 --。"""
        elapsed = self._fps_timer.elapsed()
        frames = self._fps_window_frames
        self._fps_window_frames = 0
        self._fps_timer.restart()
        if not self.is_playing() or frames <= 0 or elapsed <= 0:
            self._fps_label.setText("FPS --")
            return
        fps = frames * 1000.0 / elapsed
        self._fps_label.setText(f"FPS {fps:02.0f}")

    # ------------------------------------------------------------------ events

    def _on_slider_changed(self, value: int) -> None:
        self._update_timecode(value)
        if not self._suppress_seek:
            self.seekRequested.emit(value)
        self.timeChanged.emit(value)
        if self._suppress_seek:
            return
        # 用户拖动 / 外部 set_time → 同步给 player / tick 锚点
        media_position = max(value - self._roll_offset_ms, 0)
        if self._use_controller():
            self._controller.seek(media_position)
        elif self._has_audio and self._player is not None:
            self._player.setPosition(media_position)
        if self._tick_timer.isActive() or self._position_poll_timer.isActive():
            self._tick_anchor_ms = value
            self._tick_anchor_real.restart()
            if self._media_head_active() or self._media_tail_active():
                if self._use_controller():
                    self._controller.pause()
                elif self._has_audio and self._player is not None:
                    self._player.pause()
                self._position_poll_timer.stop()
                self._tick_timer.start()
                return
            if (
                self._tick_timer.isActive()
                and not self._media_tail_active()
                and not self._media_head_active()
            ):
                if self._use_controller():
                    self._tick_timer.stop()
                    self._controller.play()
                    self._position_poll_timer.start()
                elif self._has_audio and self._player is not None:
                    self._tick_timer.stop()
                    self._player.play()
                    self._position_poll_timer.start()

    def _on_player_position(self, ms: int) -> None:
        if not self._has_audio:
            return
        if self._position_poll_timer.isActive():
            return
        # 前黑区：主媒体被钳在 0 播放/定位，播放器回报的 0 不能把播放头
        # 推回前黑末尾（否则在头区暂停拖动会被瞬间弹到正片起点）。
        if self._roll_offset_ms > 0 and self.current_time_ms < self._roll_offset_ms:
            return
        # 反馈到滑块，但抑制下游回写 player（避免循环 seek）
        self._set_slider_silently(ms + self._roll_offset_ms)

    def _on_player_state_changed(self, state) -> None:
        if state == QMediaPlayer.PlaybackState.StoppedState and self._has_audio:
            if self._playing_state and self._media_tail_active():
                return
            # 音频自然结束 → 停轮询 + 复位按钮
            self._position_poll_timer.stop()
            self._update_play_button(False)

    def _on_volume_changed(self, percent: int) -> None:
        volume = max(0, min(100, int(percent))) / 100.0
        bind(self._volume_slider.setToolTip, "预览音量：{percent}%", percent=int(percent))
        if self._controller is not None and hasattr(self._controller, "set_volume"):
            self._controller.set_volume(volume)
        if self._audio_out is not None:
            self._audio_out.setVolume(volume)
        # 前黑/后黑段音频走独立播放器，同样跟随预览音量。
        self.previewVolumeChanged.emit(int(percent))

    def _on_preview_quality_changed(self, _index: int) -> None:
        self._update_preview_quality_tooltip()
        self.previewQualityChanged.emit(self.preview_quality())

    def _update_preview_quality_tooltip(self) -> None:
        quality = self.preview_quality()
        scale = next(
            (scale for key, _label, scale in PREVIEW_QUALITY_OPTIONS if key == quality),
            1.0,
        )
        video_hint = {
            "low": t("视频预览使用最高 540p 代理"),
            "medium": t("视频预览使用最高 1080p 代理"),
            "high": t("视频预览保留源分辨率"),
        }[quality]
        tooltip = (
            t("预览质量：字幕最多按工程分辨率的 {scale:g} 倍渲染；{video_hint}；只影响交互预览，不影响视频导出。", scale=scale, video_hint=video_hint)
        )
        self._preview_quality_label.setToolTip(tooltip)
        self._preview_quality_combo.setToolTip(tooltip)

    def _on_audio_clock_tick(self) -> None:
        if self._media_tail_active() or self._media_head_active():
            # 用户把播放头拖回前黑区间 / 越过媒体尾：主媒体停走，视觉时钟接管。
            self._position_poll_timer.stop()
            if self._use_controller():
                self._controller.pause()
            elif self._has_audio and self._player is not None:
                self._player.pause()
            self._tick_anchor_ms = self.current_time_ms
            self._tick_anchor_real.restart()
            self._tick_timer.start()
            return
        if self._use_controller():
            audio_pos_source = self._controller.position() + self._roll_offset_ms
        elif self._player is not None and self._has_audio:
            audio_pos_source = self._player.position() + self._roll_offset_ms
        else:
            return
        elapsed = self._tick_anchor_real.elapsed()
        target = self._tick_anchor_ms + int(elapsed)
        # 向音频真实播放位置收敛（默认开）：字幕/视频跟随音频，不自走墙钟 → 不会跑在音频前。
        if _audio_clock_enabled():
            audio_pos = audio_pos_source
            if audio_pos > 0:
                correction = _audio_clock_anchor_correction(target, audio_pos)
                if correction:
                    self._tick_anchor_ms += correction
                    target += correction
        if target >= self._slider.maximum():
            target = self._slider.maximum()
            self._set_slider_silently(target)
            self.pause()
            return
        self._set_slider_silently(target)

    def _media_tail_active(self) -> bool:
        player = self._controller if self._use_controller() else self._player
        if player is None:
            return False
        duration = int(getattr(player, "duration", lambda: 0)())
        media_end_display = duration + self._roll_offset_ms
        return (
            0 < media_end_display < self._slider.maximum()
            and (
                self.current_time_ms >= media_end_display
                or int(player.position()) >= duration - 1
            )
        )

    def _on_tick(self) -> None:
        elapsed = self._tick_anchor_real.elapsed()
        target = self._tick_anchor_ms + int(elapsed)
        if target >= self._slider.maximum():
            target = self._slider.maximum()
            self._set_slider_silently(target)
            self.pause()
            return
        # 前黑/后黑段配了音频时，用段播放器位置收敛视觉时钟（跨段锁相）。
        if self._roll_audio_position_provider is not None and _audio_clock_enabled():
            segment_audio_pos = None
            try:
                segment_audio_pos = self._roll_audio_position_provider(target)
            except Exception:  # noqa: BLE001 - 锚定源异常不阻断播放
                segment_audio_pos = None
            if segment_audio_pos is not None and segment_audio_pos > 0:
                correction = _audio_clock_anchor_correction(target, segment_audio_pos)
                if correction:
                    self._tick_anchor_ms += correction
                    target += correction
        # 视觉时钟跨过前黑边界：主媒体可以从 (target - 前黑) 精确接续。
        if (
            self._roll_offset_ms > 0
            and target >= self._roll_offset_ms
            and not self._media_tail_active()
            and (self._use_controller() or (self._has_audio and self._player is not None))
        ):
            self._set_slider_silently(target)
            if self._use_controller():
                self._controller.seek(target - self._roll_offset_ms)
                self._controller.play()
                self._tick_timer.stop()
                self._tick_anchor_ms = target
                self._position_poll_timer.start()
                return
            if self._player is not None:
                self._player.setPosition(target - self._roll_offset_ms)
                self._player.play()
                self._tick_timer.stop()
                self._tick_anchor_ms = target
                self._position_poll_timer.start()
                return
        self._set_slider_silently(target)

    # ------------------------------------------------------------------ helpers

    def _set_slider_silently(self, ms: int) -> None:
        """更新滑块位置但不让 _on_slider_changed 反向 seek 来源。"""
        self._suppress_seek = True
        try:
            self._slider.setValue(ms)
        finally:
            self._suppress_seek = False

    def _update_timecode(self, ms: int) -> None:
        self._timecode_text = format_timecode(ms)
        if not self._copy_flash_timer.isActive():
            self._timecode.setText(self._timecode_text)

    # ------------------------------------------------------------------ copy time

    def copy_current_time(self, fmt: str = "display", ms: Optional[int] = None) -> str:
        """把当前（或给定）时间按 ``fmt`` 复制到剪贴板，返回复制的文本。"""
        text = copy_timecode(self.current_time_ms if ms is None else ms, fmt)
        self._timecode.setText(t("已复制"))
        self._copy_flash_timer.start()
        return text

    def _end_copy_flash(self) -> None:
        self._timecode.setText(self._timecode_text)

    def _build_timecode_menu(self, ms: int) -> RoundMenu:
        """右键菜单：每项显示该格式下的实际文本，复制打开菜单那一刻的时间。"""
        menu = RoundMenu(parent=self)
        for fmt, caption_text in timecode_copy_choices(ms):
            action = Action(caption_text, menu)
            action.setData(fmt)
            action.triggered.connect(
                lambda _checked=False, f=fmt: self.copy_current_time(f, ms)
            )
            menu.addAction(action)
        return menu

    def _show_timecode_menu(self, event: QContextMenuEvent) -> None:
        menu = self._build_timecode_menu(self.current_time_ms)
        menu.exec(event.globalPos(), aniType=MenuAnimationType.NONE)

    def _update_play_button(self, playing: bool) -> None:
        if playing != self._playing_state:
            self._playing_state = playing
            self.playbackStateChanged.emit(playing)
        self._play_btn.setIcon(_transport_icon(playing=playing))
        bind(self._play_btn.setAccessibleName, "暂停" if playing else "播放")

    def _ensure_audio_player(self) -> QMediaPlayer:
        if self._player is not None:
            return self._player
        self._player = PreviewMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        follow_default_audio_output(self._audio_out)
        self._audio_out.setVolume(self._volume_slider.value() / 100.0)
        self._player.setAudioOutput(self._audio_out)
        self._player.positionChanged.connect(self._on_player_position)
        self._player.playbackStateChanged.connect(self._on_player_state_changed)
        return self._player


def _is_real_media_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False
