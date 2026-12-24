"""Small controls for selecting and auditioning the two ends of a video."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QEvent, QSignalBlocker, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImageReader, QPixmap
from PyQt6.QtWidgets import (
    QBoxLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QSlider, QVBoxLayout, QWidget,
)
from qfluentwidgets import CheckBox, DoubleSpinBox, FluentIcon as FIF, TransparentToolButton

from ....domain.background import background_sequence_frame_path
from ....domain.roll import roll_transition_interval
from ...widgets.theme import palette, themed
from ..layout_preview import LayoutSource, VideoStill
from ..text import bind, caption, icon_tip
from .widgets import ToggleSwitch


def clock(ms: float) -> str:
    hours, rest = divmod(max(round(ms), 0), 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    prefix = f"{hours:02d}:" if hours else ""
    return f"{prefix}{minutes:02d}:{rest // 1000:02d}.{rest % 1000:03d}"


def tool(icon, text, slot, parent):
    button = TransparentToolButton(icon, parent)
    button.setFixedSize(30, 30)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    icon_tip(button, text)
    button.clicked.connect(lambda: slot())
    return button


def note(parent):
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    themed(label, lambda: f"color:{palette().text_secondary}; font-size:9pt;")
    return label


class RollDurationSpin(DoubleSpinBox):
    def wheelEvent(self, event):  # noqa: N802
        # Scrolling past this field must not shift every title in the project.
        event.ignore()


class AdaptiveRow(QWidget):
    """Wrap a pair of related groups without imposing their combined width on the page."""

    def __init__(self, parent, breakpoint, spacing=8):
        super().__init__(parent)
        self.breakpoint = breakpoint
        self.row = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(spacing)

    def minimumSizeHint(self):  # noqa: N802
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._reflow()

    def event(self, event):
        if event.type() == QEvent.Type.LayoutRequest:
            self._reflow()
        return super().event(event)

    def _reflow(self):
        direction = QBoxLayout.Direction
        required = self.breakpoint() if callable(self.breakpoint) else self.breakpoint
        self.row.setDirection(direction.LeftToRight if self.width() >= required else direction.TopToBottom)


class RollTile(QFrame):
    """A segment selector and its independent enable switch, or the read-only main clip."""

    selected = pyqtSignal(str)

    def __init__(self, key, parent):
        super().__init__(parent)
        self.key = key
        self._selected = False
        self._keyboard_focus = False
        self._source = None
        self._video = VideoStill(LayoutSource(), self, keep=1)
        self._video.finished.connect(self._video_ready)
        self.setObjectName("RollTile")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(64)
        outer = self.outer = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        outer.setContentsMargins(2, 1, 8, 1)
        outer.setSpacing(2)
        if key == "main":
            area = QWidget(self)
        else:
            area = QPushButton(self)
            area.setCheckable(True)
            area.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            area.installEventFilter(self)
            area.setCursor(Qt.CursorShape.PointingHandCursor)
            area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            icon_tip(area, "编辑前黑" if key == "pre" else "编辑后黑")
            area.clicked.connect(lambda: self.selected.emit(key))
            self.toggle = ToggleSwitch(self)
            self.toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            icon_tip(self.toggle, "启用前黑" if key == "pre" else "启用后黑")
            outer.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignCenter)
        self.area = area
        outer.insertWidget(0, area, 1)
        row = QHBoxLayout(area)
        row.setContentsMargins(7, 1, 1, 1)
        row.setSpacing(8)
        self.thumb = QLabel(area)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.setFixedSize(56, 34)
        row.addWidget(self.thumb)
        labels = QVBoxLayout()
        labels.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        labels.setSpacing(2)
        self.title = caption(QLabel({"pre": "前黑", "main": "正片", "post": "后黑"}[key], area))
        self.duration = QLabel(area)
        for label in (self.title, self.duration):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            labels.addWidget(label)
        for label in area.findChildren(QLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addLayout(labels, 1)
        themed(self, self._style)
        themed(self.duration, lambda: f"color:{palette().text_secondary}; font-size:9pt;")
        themed(self.title, self._title_style)

    def _style(self):
        p = palette()
        color = p.accent_primary if self._selected else p.card_border
        if self._keyboard_focus:
            color = p.text_primary
        bg = p.accent_subtle_bg if self._selected else p.card_bg
        style = (
            f"QFrame#RollTile {{background:{bg}; border:1px solid {color}; border-radius:8px;}}"
            "QFrame#RollTile QPushButton {border:none; outline:none; background:transparent;}"
        )
        if self.key != "main" and not self._selected:
            style += f"QFrame#RollTile:hover {{background:{p.secondary_button_hover_bg};}}"
        return style

    def eventFilter(self, watched, event):  # noqa: N802
        # Keep focus on the whole card. A mouse click should only show the selection.
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut, QEvent.Type.MouseButtonPress):
            keyboard = event.type() == QEvent.Type.FocusIn and event.reason() in (
                Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                Qt.FocusReason.ShortcutFocusReason,
            )
            if keyboard != self._keyboard_focus:
                self._keyboard_focus = keyboard
                self.setStyleSheet(self._style())
        return super().eventFilter(watched, event)

    def _title_style(self):
        color = palette().result_accent_text if self._selected else palette().title_text
        return f"color:{color};font-size:10pt;font-weight:700;"

    def select(self, selected):
        self.area.setChecked(selected)
        self._selected = selected
        self.setStyleSheet(self._style())
        self.title.setStyleSheet(self._title_style())

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.fit_thumbnail()

    def event(self, event):
        if event.type() == QEvent.Type.LayoutRequest:
            self.fit_thumbnail()
        return super().event(event)

    def fit_thumbnail(self):
        need = max(self.title.sizeHint().width(), self.duration.sizeHint().width())
        compact = self.width() < (90 if self.key == "main" else 120)
        if self.key != "main":
            direction = QBoxLayout.Direction
            self.outer.setDirection(direction.TopToBottom if compact else direction.LeftToRight)
            self.outer.setContentsMargins(2, 1, 2 if compact else 8, 6 if compact else 1)
        self.setFixedHeight(80 if compact else 64)
        room = self.width() - need - (32 if self.key == "main" else 73)
        self.thumb.setVisible(room >= 32)
        if room >= 32 and self.thumb.width() != min(room, 56):
            width = min(room, 56)
            self.thumb.setFixedSize(width, round(width * 0.6))
            if self._source and self._loaded:
                self._paint_thumb()

    def set_source(self, source, ffmpeg_dir):
        value = (source, ffmpeg_dir)
        if value != self._source:
            self._source = value
            self._loaded = False
            self._video.set_source(LayoutSource())
            self._pixmap = QPixmap()
            self.thumb.clear()
            self.setToolTip(source.path or source.color)
        if self.isVisible():
            self._load()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._load()

    def hideEvent(self, event):  # noqa: N802
        self._video.stop()
        super().hideEvent(event)

    def _load(self):
        if self._source is None or self._loaded:
            return
        source, ffmpeg_dir = self._source
        if source.kind == "solid":
            self._pixmap = QPixmap(112, 68)
            self._pixmap.fill(QColor(source.color))
        elif source.path:
            if source.kind == "video":
                self._video.set_source(LayoutSource(video=Path(source.path), ffmpeg_dir=ffmpeg_dir))
                frame = self._video.frame(0)
                if frame is None:
                    return
            else:
                path = background_sequence_frame_path(source, 0) or source.path
                reader = QImageReader(str(path))
                if reader.size().isValid():
                    reader.setScaledSize(reader.size().scaled(112, 68, Qt.AspectRatioMode.KeepAspectRatio))
                frame = reader.read()
            if not frame.isNull():
                self._pixmap = QPixmap.fromImage(frame).scaled(
                    112, 68, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
                )
                self._video.frames.clear()
        self._loaded = True
        self._paint_thumb()

    def _paint_thumb(self):
        if not self._pixmap.isNull():
            self.thumb.setPixmap(self._pixmap.scaled(
                self.thumb.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
        else:
            self.thumb.setPixmap(FIF.FOLDER.icon().pixmap(20, 20))

    def _video_ready(self, ok):
        if ok:
            self._load()
        else:
            self._loaded = True
            self._paint_thumb()


class AuditionBar(QWidget):
    """A local seek range for the real floating preview; no second clock or decoder."""

    def __init__(self, parent):
        super().__init__(parent)
        self.player = None
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self.interval = note(self)
        column.addWidget(self.interval)
        row = QHBoxLayout()
        self.play = tool(FIF.PLAY, "播放", lambda: self.player.toggle(), self)
        row.addWidget(self.play)
        self.scrub = QSlider(Qt.Orientation.Horizontal, self)
        icon_tip(self.scrub, "转场试看进度")
        self.scrub.valueChanged.connect(lambda ms: self.player.seek(ms))
        row.addWidget(self.scrub, 1)
        self.clock = QLabel(self)
        row.addWidget(self.clock)
        self.loop = caption(CheckBox("循环", self))
        self.loop.setChecked(True)
        self.loop.toggled.connect(self._loop_changed)
        row.addWidget(self.loop)
        row.addWidget(tool(FIF.CLOSE, "结束试看并返回原位置", lambda: self.player.stop(), self))
        column.addLayout(row)
        self.hide()

    def _loop_changed(self, checked):
        self.player.loop = checked

    def position(self, ms):
        self.clock.setText(clock(ms))
        with QSignalBlocker(self.scrub):
            self.scrub.setValue(ms)

    def update_player(self, player, plan):
        self.player = player
        self.setVisible(bool(player and player.key))
        if not player or not player.key:
            return
        left, right = roll_transition_interval(plan, *player.key)
        if right > left:
            bind(self.interval.setText, "画面转场  {start} – {end}", start=clock(left), end=clock(right))
        else:
            bind(self.interval.setText, "{time}  直接切换画面", time=clock(left))
        with QSignalBlocker(self.scrub), QSignalBlocker(self.loop):
            self.scrub.setRange(player.start_ms, player.end_ms - 1)
            self.loop.setChecked(player.loop)
        self.position(player.transport.current_time_ms)
        playing = player.transport.is_playing()
        self.play.setIcon(FIF.PAUSE if playing else FIF.PLAY)
        icon_tip(self.play, "暂停" if playing else "播放")
