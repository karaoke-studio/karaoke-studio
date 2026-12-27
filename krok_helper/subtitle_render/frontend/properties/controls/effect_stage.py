"""特效舞台：循环播放一行歌词，叠加当前全部特效，改设置后立刻看到结果。"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from PyQt6.QtCore import QCoreApplication, QRect, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QToolButton, QWidget
from qfluentwidgets import FluentIcon, Theme

from krok_helper.subtitle_render.engine.text.font_capabilities import capabilities_generation
from krok_helper.subtitle_render.engine.value_signature import value_signature
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.settings.preferences import EffectViewPreferences
from ..text import bind, caption, icon_tip, t
from .stage_feed import FRAME_STEP_MS, StageFeed, StageFrames, StageScene, stage_scene
from .stage_lyrics import StageLyric
from .stage_picker import StagePicker
from .stage_progress import StageProgress

_log = logging.getLogger(__name__)

_BACKDROP = "#11141B"
_MAX_PIXEL_WIDTH = 1080
_SETTLE_MS = 30
_WAIT_NOTICE_S = .2


class _HeightGrip(QWidget):
    """用屏幕坐标计算拖动距离，布局在拖动中从并排切到整行也不会跳。"""

    def __init__(self, stage: QWidget, resize: Callable[[int], None]) -> None:
        super().__init__(stage)
        self._resize = resize
        self._origin = None
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        icon_tip(self, "拖动调整预览高度，双击恢复自适应")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.globalPosition().y() - self.parentWidget().height()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._origin is not None:
            self._resize(max(1, round(event.globalPosition().y() - self._origin)))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._origin = None

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = None
            self._resize(0)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.setPen(QPen(QColor("#8490A5"), 2, cap=Qt.PenCapStyle.RoundCap))
        painter.drawLine(self.width() // 2 - 13, 3, self.width() // 2 + 13, 3)


class EffectStage(QWidget):
    """只负责播放和重画；要画哪一行、什么样式，在需要重画时向特效页取。

    画面来不及画好时先停在当前这一帧，显示「加载中」，攒够能连续播完的画面再继续。
    """

    def __init__(self, parent: Optional[QWidget] = None, *, feed: Optional[StageFeed] = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bind(self.setAccessibleName, "特效舞台")
        self._feed = feed or StageFeed()
        self._feed.framesReady.connect(self._on_frames)
        self._feed.failed.connect(self._on_failed)
        self._source: Optional[Callable[[], tuple[StageLyric, int]]] = None
        self._scene: Optional[StageScene] = None
        self._effect = ""
        self._signature = None
        self._shown: Optional[StageFrames] = None
        self._revision = 0
        self._failed = False
        self._drawn = None
        self._ms = 0.0
        self._last_tick = 0.0
        self._loading = True
        self._waiting_since: Optional[float] = None

        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_STEP_MS)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(_SETTLE_MS)
        self._settle.timeout.connect(self._refresh_scene)

        self.play_button = QToolButton(self)
        self.play_button.setIconSize(QSize(14, 14))
        self.play_button.clicked.connect(self.toggle_playing)
        self.picker = StagePicker(self)
        self.loop_button = self._option("循环特效", "只循环播放所选特效出现的那一段", FluentIcon.SYNC)
        self.loop_button.setChecked(True)
        self.loop_button.toggled.connect(self._send_position)
        self.solo_button = self._option("只看这项", "暂时不显示其他特效，不改动工程", FluentIcon.VIEW)
        self.solo_button.toggled.connect(self._refresh_scene)
        self.progress = StageProgress(self)
        self.progress.seeked.connect(self.seek)
        self.notice = QLabel(self)
        self.notice.setObjectName("EffectStageNotice")
        self.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.notice.hide()
        self._grip: _HeightGrip | None = None
        self._inline = False
        root = QGridLayout(self)
        root.setContentsMargins(8, 0, 8, 0)
        root.setSpacing(4)
        root.setRowStretch(0, 1)
        root.setColumnStretch(2, 1)
        root.addWidget(self.play_button, 1, 0)
        root.addWidget(self.picker, 1, 1, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(self.loop_button, 1, 3)
        root.addWidget(self.solo_button, 1, 4)
        root.addWidget(self.progress, 2, 0, 1, 5)
        # 画面总是深色底，按钮不随界面明暗变化。
        themed(self, lambda: f"""
            QToolButton {{
                color: #DCE3F0; background: rgba(255, 255, 255, 22); border: 0; border-radius: 6px;
                padding: 3px 8px; font-size: 9pt;
            }}
            QToolButton#StagePickerButton {{ padding-right: 20px; }}
            QToolButton:hover {{ background: rgba(255, 255, 255, 42); }}
            QToolButton:checked {{ color: {palette().on_accent}; background: {palette().accent_primary}; }}
            QLabel#EffectStageNotice {{
                color: #F2F5FA; background: rgba(0, 0, 0, 150); border-radius: 8px;
                padding: 3px 12px; font-size: 9pt;
            }}
        """)
        self._playing = True
        self._sync_play_button()

        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._feed.close)
        stop = self._feed.stop
        self.destroyed.connect(lambda *_: stop())

    def _option(self, title: str, tip: str, icon: FluentIcon) -> QToolButton:
        button = caption(QToolButton(self))
        bind(button.setText, title)
        bind(button.setAccessibleName, title)
        bind(button.setToolTip, tip)
        button.setIcon(icon.icon(Theme.DARK))
        button.setIconSize(QSize(14, 14))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def enable_resizing(self, resize: Callable[[int], None]) -> None:
        self._grip = _HeightGrip(self, resize)

    # ------------------------------------------------------------------ 内容

    INLINE_WIDTH = 660
    """播放按钮和进度条能排成一行的最小宽度。"""

    @classmethod
    def minimum_height_for(cls, width: int) -> int:
        return EffectViewPreferences.MIN_HEIGHT if width >= cls.INLINE_WIDTH else 100 + StageProgress.HEIGHT

    @classmethod
    def preview_height(cls, width: int, requested: int) -> int:
        """单排控制栏省下的空间留给设置。变窄后只临时补足两排控件需要的高度。"""
        minimum = cls.minimum_height_for(width)
        if requested:
            return max(requested, minimum)
        return minimum if width >= cls.INLINE_WIDTH else 112 + StageProgress.HEIGHT

    @staticmethod
    def height_for(width: int) -> int:
        return min(max(round(width * .26), 112), 176) + StageProgress.HEIGHT

    def _picture_height(self) -> int:
        """单排时进度条控件顶部也有留白，以实际播放按钮的上沿为界。"""
        if self._inline:
            return max(self.play_button.y(), 1)
        return max(self.height() - StageProgress.HEIGHT, 1)

    def set_source(self, source: Callable[[], tuple[StageLyric, int]]) -> None:
        """``source`` 返回要播放的歌词和成片高度，每次重画前现取。"""
        self._source = source
        self.refresh()

    def set_gpu_enabled(self, enabled: bool) -> None:
        self._feed.set_gpu_enabled(enabled)

    def refresh(self) -> None:
        """歌词或样式可能变了。拖动滑块时会连续调用，稍等一下再取最后一次的值。"""
        if self.isVisible() and not self._settle.isActive():
            self._settle.start()

    def set_effect(self, effect: str) -> None:
        """换成正在编辑的特效，从它出现的地方开始播放。"""
        if effect == self._effect:
            return
        self._effect = effect
        # 角色页一次编辑三个阶段，完整播放样句，保留演出轨原有的循环和独奏选择。
        self.loop_button.setVisible(bool(effect))
        self.solo_button.setVisible(bool(effect))
        if self._shown is not None and self.loop_button.isChecked():
            self._ms = self._shown.scene.timeline.span(effect)[0]
            self._loading = True
        self._send_position()
        if self.solo_button.isChecked():
            self._refresh_scene()

    def _refresh_scene(self, *_args) -> None:
        if self._source is None or not self.isVisible() or self.width() < 2:
            return
        ratio = max(self.devicePixelRatioF(), 1.0)
        pixel_width = min(round(self.width() * ratio), _MAX_PIXEL_WIDTH)
        # 样句连同左侧的音量柱大约 16 个字宽；上方还要放得下注音和指示灯。
        # 字号只看宽度，滚动时舞台变矮不必重画。
        picture = self.height_for(self.width()) - StageProgress.HEIGHT
        font_px = min(pixel_width / 16, picture * pixel_width / self.width() / 4.2)
        solo = self._effect if self.solo_button.isChecked() else ""
        try:
            lyric, output_height = self._source()
            # 字体增减后，同样的设置也可能画得不一样。
            signature = (value_signature((lyric.style, lyric.track)), pixel_width, round(font_px, 2), output_height,
                         solo, capabilities_generation())
            if signature == self._signature:
                return
            self._signature = signature
            before = self._scene
            same_line = before is not None and before.lyric.key == lyric.key
            scene = stage_scene(lyric, pixel_width, font_px, output_height=output_height, solo=solo,
                                canvas_width=before.clip.logical_size[0] if same_line else 0)
        except Exception:  # noqa: BLE001 - 舞台画不出来不能影响编辑
            _log.warning("特效舞台场景生成失败", exc_info=True)
            self._failed = True
            self.update()
            return
        self._failed = False
        self._scene = scene
        self._revision = self._feed.show(scene, signature)
        self._send_position()
        self.update()

    def _on_frames(self, frames: StageFrames) -> None:
        shown = self._shown
        if shown is None or frames.revision > shown.revision:
            timeline = frames.scene.timeline
            # 换了一行就从头播放；只是样式变了，时间长短可能不同，按所在阶段的相同位置接着播放。
            self._ms = (timeline.span(self._focus())[0]
                        if shown is None or shown.scene.lyric.key != frames.scene.lyric.key
                        else timeline.time_at(shown.scene.timeline.position(self._ms)))
            self._shown = frames
            self._failed = False
            self._loading = True
        if frames.revision == self._revision:
            self._scene = frames.scene  # 太长的行已经放宽了画布
        if frames is self._shown:
            self.progress.set_ready(frames.ready_ranges())
            self._send_position()
            self.update()

    def _on_failed(self, revision: int) -> None:
        if revision == self._revision:
            self._failed = True
            self._shown = None
            self.update()

    # ------------------------------------------------------------------ 播放

    def is_playing(self) -> bool:
        return self._playing

    def toggle_playing(self) -> None:
        self._playing = not self._playing
        self._sync_play_button()
        self._loading = True
        self._last_tick = time.monotonic()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        """和预览窗口一样，点画面就播放或暂停；按下后移出画面再松开不算。"""
        picture = QRect(0, 0, self.width(), self._picture_height())
        if event.button() == Qt.MouseButton.LeftButton and picture.contains(event.position().toPoint()):
            self.toggle_playing()
        else:
            super().mouseReleaseEvent(event)

    def is_loading(self) -> bool:
        """正在等画面：还没开始画、当前位置还没画到，或者攒的画面不够连续播放。"""
        shown = self._shown
        return not self._failed and (
            shown is None or shown.revision != self._revision or shown.frame(self._ms) is None
            or (self._playing and self._loading))

    def _sync_notice(self, now: float) -> None:
        """等得很短时不闪提示。"""
        if not self.is_loading():
            self._waiting_since = None
            self.notice.hide()
            return
        if self._waiting_since is None:
            self._waiting_since = now
        if now - self._waiting_since < _WAIT_NOTICE_S:
            return
        shown = self._shown
        percent = 0
        if shown is not None and shown.revision == self._revision:
            percent = int(shown.readiness(self._ms, shown.scene.timeline.span(self._focus())) * 100)
        if percent:
            bind(self.notice.setText, "加载中… {percent}%", percent=min(percent, 99))
        else:
            bind(self.notice.setText, "加载中…")
        self.notice.adjustSize()
        # 有画面时让到顶上，不挡歌词。
        top = 8 if self._drawn is not None else (self._picture_height() - self.notice.height()) // 2
        self.notice.move((self.width() - self.notice.width()) // 2, top)
        self.notice.show()

    def _sync_play_button(self) -> None:
        icon = FluentIcon.PAUSE_BOLD if self._playing else FluentIcon.PLAY_SOLID
        self.play_button.setIcon(icon.icon(Theme.DARK))
        icon_tip(self.play_button, "暂停" if self._playing else "播放")

    def seek(self, ms: float) -> None:
        """跳到进度条上的位置；播放中会从这里继续。"""
        if self._shown is None:
            return
        self._ms = ms
        self._loading = True
        self._send_position()
        self.update()

    def _focus(self) -> str:
        return self._effect if self.loop_button.isChecked() else ""

    def _send_position(self, *_args) -> None:
        shown, scene = self._shown, self._scene
        position = shown.scene.timeline.position(self._ms) if shown is not None else 0.0
        if scene is not None and (shown is None or shown.scene.lyric.key != scene.lyric.key):
            # 新的一行还没画出来，先画它开头要播的部分。
            self._feed.seek(scene.timeline.position(scene.timeline.span(self._focus())[0]), self._focus())
        else:
            self._feed.seek(position, self._focus())
        if shown is not None:
            timeline = shown.scene.timeline
            self.progress.set_position(self._ms, timeline.span(self._focus()), timeline.bounds)

    def _tick(self) -> None:
        now = time.monotonic()
        step = min((now - self._last_tick) * 1000, 100)
        self._last_tick = now
        shown = self._shown
        if shown is not None and self._playing:
            span = first, last = shown.scene.timeline.span(self._focus())
            if self._loading:
                self._loading = shown.readiness(self._ms, span) < 1.0
            if not self._loading and not self.progress.is_dragging():
                target = self._ms + step
                if self._ms < last <= target or target > shown.scene.clip.times_ms[-1]:
                    target = first
                if shown.frame(target) is None:
                    self._loading = True
                else:
                    self._ms = target
                    self.update(self.rect().adjusted(0, 1, 0, -1))  # 边框不变，固定在页面顶端时不必连着外框重画
        if shown is not None:
            self._send_position()
        self._sync_notice(now)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._last_tick = time.monotonic()
        self._timer.start()
        self._feed.set_active(True)
        self._settle.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()
        self._settle.stop()
        self._feed.set_active(False)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._grip is not None:
            self._grip.setGeometry(0, self.height() - 5, self.width(), 5)
            grid = self.layout()
            icons_only = self.width() < 450
            grid.setHorizontalSpacing(2 if icons_only else 4)
            style = Qt.ToolButtonStyle
            for button in (self.loop_button, self.solo_button):
                button.setToolButtonStyle(style.ToolButtonIconOnly if icons_only else style.ToolButtonTextOnly)
            # 窄舞台让进度条独占一行，避免阶段名称和选行按钮挤在一起。
            inline = self.width() >= self.INLINE_WIDTH
            if inline != self._inline:
                self._inline = inline
                grid.removeWidget(self.progress)
                if inline:
                    grid.addWidget(self.progress, 1, 2)
                else:
                    grid.addWidget(self.progress, 2, 0, 1, 5)
        if self.isVisible():
            self._settle.start()

    # ------------------------------------------------------------------ 绘制

    def _frame_rect(self, frame, canvas, bounds) -> QRectF:
        image, (left, top) = frame
        width, height = canvas
        scale = self.width() / width
        center = height / 2
        if self._inline and bounds is not None:
            # 单排控件上方按整行居中。只有双层注音等内容超高时才等比缩小。
            first, last = bounds
            center = (first + last) / 2
            room = max(self._picture_height() - 8, 1)
            scale = min(scale, room / max(last - first, 1))
        x = self.width() / 2 + (left - width / 2) * scale
        y = self._picture_height() / 2 + (top - center) * scale
        return QRectF(x, y, image.width() * scale, image.height() * scale)

    def paintEvent(self, event) -> None:  # noqa: N802, ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        box = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        painter.setPen(QPen(QColor(palette().preview_border), 1))
        painter.setBrush(QColor(_BACKDROP))
        painter.drawRoundedRect(box, 8, 8)
        frame = self._shown.frame(self._ms) if self._shown is not None else None
        if frame is not None:
            self._drawn = frame, self._shown.scene.clip.pixel_size, self._shown.lyric_bounds
        if self._shown is None or self._drawn is None:
            if self._failed:
                painter.setPen(QColor("#DCE3F0"))
                painter.drawText(box.adjusted(0, 0, 0, -StageProgress.HEIGHT), Qt.AlignmentFlag.AlignCenter, t("预览失败"))
            return
        clip = QPainterPath()
        clip.addRoundedRect(box.adjusted(.5, .5, -.5, -.5), 7.5, 7.5)
        painter.setClipPath(clip)
        # 跳到还没画好的位置时，先留着刚才那一帧。
        frame, canvas, bounds = self._drawn
        painter.drawImage(self._frame_rect(frame, canvas, bounds), frame[0])
        # 往下飘的粒子会经过进度条，压暗一点，阶段名称仍然看得清。
        painter.fillRect(QRectF(0, self._picture_height(), self.width(), StageProgress.HEIGHT), QColor(17, 20, 27, 190))


__all__ = ["EffectStage"]
