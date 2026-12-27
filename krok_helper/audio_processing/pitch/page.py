"""升降调页（第 2 步「音视频处理」的第四个页签）。

导入一条或多条音频（视频取其中的音轨），选若干个调，每条音频每个调各导出一个文件。
导出后可以直接放进第 6 步 Hi-Res 混流的伴奏卡，由那边逐条生成视频。

页面沿用音频合成页的版式与约定：重活丢给 :class:`BackgroundTask`，会碰控件的读取都在
GUI 线程先取好快照，runner 里只用纯 Python 状态。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Protocol, runtime_checkable

from PyQt6.QtCore import QRectF, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    IndeterminateProgressBar,
    PlainTextEdit,
    StrongBodyLabel,
    ToggleButton,
    ToolButton,
)
from qfluentwidgets.components.widgets import ScrollArea as FluentScrollArea

from krok_helper.app_paths import temp_dir
from krok_helper.audio_processing.merge.page import _MergeDropZone, _TimecodeEdit
from krok_helper.audio_processing.pitch.commands import (
    SEMITONE_CHOICES,
    pitch_output_path,
    rubberband_available,
    run_pitch_shift,
)
from krok_helper.audio_processing.responsive import ResponsiveGrid
from krok_helper.audio_processing.separation.audio_io import (
    ACCEPTED_AUDIO_EXTENSIONS,
    ACCEPTED_INPUT_EXTENSIONS,
    ACCEPTED_VIDEO_EXTENSIONS,
)
from krok_helper.audio_processing.separation.handoff import AccompanimentHandoffDialog
from krok_helper.audio_processing.separation.widgets import OutputSettingsCard
from krok_helper.background import BackgroundTask
from krok_helper.errors import ExportCancelled, ProcessingError
from krok_helper.ffmpeg import find_tool, terminate_process
from krok_helper.localization import bind_text, bound_widget, localized_processing_message, refresh_bound_text, tr
from krok_helper.messages import SourceMessage
from krok_helper.notifications import play_completion_sound
from krok_helper.project_folder import current_project_folder
from krok_helper.qfluent_compat import show_fluent_error
from krok_helper.ui_kit import CardWidget, ElidedLabel, workbench_ui_fonts
from krok_helper.ui_motion import PrimaryActionButton as PrimaryPushButton
from krok_helper.windows import open_in_explorer

__all__ = ["PitchHost", "PitchPage", "purge_stale_pitch_previews"]


@runtime_checkable
class PitchHost(Protocol):
    """升降调页需要外壳提供的全部能力。"""

    def track_background_task(self, task: BackgroundTask) -> BackgroundTask: ...

    def resolve_ffmpeg_dir(self) -> Path | None: ...

    def accept_separated_accompaniment(self, paths: list[Path]) -> list[Path]:
        """把导出的伴奏放进第 6 步 Hi-Res 混流，返回真正放进去的那些。"""


def _t(source: str, **fields) -> str:
    text = tr("Pitch", source)
    return text.format(**fields) if fields else text


def _bind(setter, source: str, **fields) -> None:
    bind_text(setter, "Pitch", source, **fields)


def _caption(widget):
    return bound_widget(widget, "Pitch")


def _palette():
    from krok_helper.theme_workbench import palette

    return palette()


def _preview_dir() -> Path:
    return temp_dir("pitch-preview")


def purge_stale_pitch_previews() -> None:
    """清掉试听临时文件；仍被占用的留到下次再试。"""
    try:
        stale = list(_preview_dir().glob("preview*.wav"))
    except OSError:
        return
    for path in stale:
        try:
            path.unlink()
        except OSError:
            pass


class _PitchDropZone(_MergeDropZone):
    _CONTEXT = "Pitch"
    _EMPTY_LABEL = "点击选择文件，或拖拽音频到此处"
    _FORMAT_HINT = "支持 wav / flac / mp3 / m4a / aac / ape / alac，视频取其中的音轨"


class _SourceRow(QFrame):
    """素材列表的一行。选中的那条用于试听。"""

    selected = pyqtSignal()
    removeRequested = pyqtSignal()

    def __init__(self, path: Path, parent: QWidget) -> None:
        super().__init__(parent)
        self.path = path
        self._selected = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 8, 6)
        row.setSpacing(8)
        self._name_label = ElidedLabel(path.name, self)
        self._name_label.setToolTip(str(path))
        row.addWidget(self._name_label, 1)
        self.remove_button = ToolButton(FIF.DELETE, self)
        _bind(self.remove_button.setToolTip, "移除")
        _bind(self.remove_button.setAccessibleName, "移除")
        self.remove_button.clicked.connect(self.removeRequested.emit)
        row.addWidget(self.remove_button)

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self.update()

    def is_selected(self) -> bool:
        return self._selected

    def paintEvent(self, event) -> None:  # noqa: N802
        p = _palette()
        background = QColor(p.accent_primary if self._selected else p.input_bg)
        if self._selected:
            background.setAlphaF(0.08)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(background)
            painter.setPen(QColor(p.accent_primary if self._selected else p.card_border))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit()
        super().mousePressEvent(event)


class PitchPage(QWidget):
    """升降调页。"""

    #: runner 线程里报进度：第几个、共几个、文件名。
    _stepStarted = pyqtSignal(int, int, str)

    def __init__(
        self,
        host: PitchHost,
        settings,
        save_settings,
        parent: QWidget | None = None,
        *,
        defer_layout: bool = False,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._settings = settings
        self._save_settings = save_settings
        self._sources: list[Path] = []
        self._rows: list[_SourceRow] = []
        self._selected: Path | None = None
        self._task: BackgroundTask | None = None
        self._engine_task: BackgroundTask | None = None
        #: 已确认带变调滤镜的 ffmpeg 路径；没确认过为空串。
        self._engine_path = ""
        self._engine_missing = False
        self._process: subprocess.Popen | None = None
        self._cancel_requested = False
        self._exported: list[Path] = []
        self._player = None
        self._audio_output = None
        self._preview_path: Path | None = None
        #: 当前试听文件对应的参数，参数没变时直接重播。
        self._preview_key: tuple | None = None

        if not defer_layout:
            for _ in self.prepare_layout():
                pass

    def prepare_layout(self):
        yield from self._build_ui()
        self._restore_settings()
        self._stepStarted.connect(self._on_step_started)

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self._output_card.retranslate_ui()
        self._drop_zone._refresh_zone(dragging=self._drop_zone._dragging)

    # ── UI 组装 ────────────────────────────────────────────────

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = FluentScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.enableTransparentBackground()
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget(scroll.viewport())
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 2, 10, 8)
        layout.setSpacing(12)

        self._output_card = OutputSettingsCard(content, title="输出", output_key="pitch")
        grid = ResponsiveGrid(min_column_width=360, max_columns=2, parent=content)
        grid.set_widgets([self._build_input_card(), self._output_card])
        layout.addWidget(grid)
        yield
        layout.addWidget(self._build_key_card())
        yield
        layout.addWidget(self._build_action_card())
        layout.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll)

    @staticmethod
    def _card_header(title: str, icon: FIF, color: str, parent: QWidget) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        icon_widget = IconWidget(icon.icon(color=QColor(color)), parent)
        icon_widget.setFixedSize(20, 20)
        header.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(_caption(StrongBodyLabel(title, parent)))
        header.addStretch(1)
        return header

    def _build_input_card(self) -> QWidget:
        card = CardWidget()
        layout = card.createVBoxLayout()
        layout.addLayout(self._card_header("音频素材", FIF.MUSIC, "#2F6BFF", card))
        self._drop_zone = _PitchDropZone(card)
        self._drop_zone.clicked.connect(self._browse_files)
        self._drop_zone.filesDropped.connect(self.add_sources)
        layout.addWidget(self._drop_zone)
        self._rows_layout = QVBoxLayout()
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(6)
        layout.addLayout(self._rows_layout)
        layout.addStretch(1)
        return card

    def _build_key_card(self) -> QWidget:
        from krok_helper.theme_workbench import detach_fluent_qss, style_combo_box, style_description, themed

        card = CardWidget()
        layout = card.createVBoxLayout()
        layout.addLayout(self._card_header("升降调", FIF.UNIT, "#2e9e5b", card))

        self._engine_hint = BodyLabel(card)
        self._engine_hint.setWordWrap(True)
        detach_fluent_qss(self._engine_hint)
        themed(self._engine_hint, lambda: (
            f"color: {_palette().error_text}; background: {_palette().error_bg};"
            " padding: 8px 10px; border-radius: 8px;"
        ))
        self._engine_hint.hide()
        layout.addWidget(self._engine_hint)

        keys = QGridLayout()
        keys.setContentsMargins(0, 0, 0, 0)
        keys.setHorizontalSpacing(8)
        keys.setVerticalSpacing(8)
        self._key_buttons: dict[int, ToggleButton] = {}
        for row, (title, steps) in enumerate((
            ("降调", [n for n in reversed(SEMITONE_CHOICES) if n < 0]),
            ("升调", [n for n in SEMITONE_CHOICES if n > 0]),
        )):
            keys.addWidget(_caption(CaptionLabel(title, card)), row, 0)
            for column, semitones in enumerate(steps, start=1):
                button = ToggleButton(f"{semitones:+d}", card)
                button.setFixedWidth(56)
                button.toggled.connect(lambda checked, n=semitones: self._on_key_toggled(n, checked))
                keys.addWidget(button, row, column)
                self._key_buttons[semitones] = button
        keys.setColumnStretch(len(SEMITONE_CHOICES), 1)
        layout.addLayout(keys)
        unit_hint = _caption(CaptionLabel("单位是半音，可以多选，每个调各导出一个文件。", card))
        style_description(unit_hint)
        layout.addWidget(unit_hint)

        self._formant_check = _caption(CheckBox("保留人声音色", card))
        _bind(self._formant_check.setToolTip, "处理带人声的音频时打开，避免升调后声音变尖、降调后变粗。")
        self._formant_check.stateChanged.connect(lambda _state: self._persist_settings())
        layout.addWidget(self._formant_check)

        preview_row = QHBoxLayout()
        preview_row.setContentsMargins(0, 0, 0, 0)
        preview_row.setSpacing(8)
        preview_row.addWidget(_caption(CaptionLabel("试听", card)))
        self._preview_combo = ComboBox(card)
        style_combo_box(self._preview_combo)
        for semitones in SEMITONE_CHOICES:
            self._preview_combo.addItem(f"{semitones:+d}", userData=semitones)
        self._preview_combo.setCurrentIndex(SEMITONE_CHOICES.index(1))
        self._preview_combo.setMinimumWidth(84)
        _bind(self._preview_combo.setAccessibleName, "试听的调")
        preview_row.addWidget(self._preview_combo)
        preview_row.addWidget(_caption(CaptionLabel("起点", card)))
        self._preview_start = _TimecodeEdit(card)
        self._preview_start.set_seconds(60.0)
        preview_row.addWidget(self._preview_start)
        self._play_button = ToolButton(FIF.PLAY, card)
        self._play_button.clicked.connect(self._on_play_clicked)
        preview_row.addWidget(self._play_button)
        preview_row.addStretch(1)
        layout.addLayout(preview_row)
        return card

    def _build_action_card(self) -> QWidget:
        from krok_helper.theme_workbench import style_primary_button

        card = CardWidget()
        layout = card.createVBoxLayout()
        row = QHBoxLayout()
        row.setSpacing(10)
        self._status_label = _caption(CaptionLabel("就绪", card))
        self._status_label.setWordWrap(True)
        row.addWidget(self._status_label, 1)
        self._open_output_button = ToolButton(FIF.FOLDER, card)
        _bind(self._open_output_button.setToolTip, "打开输出目录")
        self._open_output_button.setEnabled(False)
        self._open_output_button.clicked.connect(self._on_open_output_clicked)
        row.addWidget(self._open_output_button)
        self._stop_button = ToolButton(FIF.CLOSE, card)
        _bind(self._stop_button.setToolTip, "停止当前任务")
        self._stop_button.setEnabled(False)
        self._stop_button.clicked.connect(self._on_stop_clicked)
        row.addWidget(self._stop_button)
        self._export_button = _caption(PrimaryPushButton("导出", card))
        style_primary_button(self._export_button)
        self._export_button.setMinimumWidth(150)
        self._export_button.clicked.connect(self._on_export_clicked)
        row.addWidget(self._export_button)
        layout.addLayout(row)

        self._progress = IndeterminateProgressBar(card)
        self._progress.setVisible(False)
        layout.addWidget(self._progress)

        self._log_view = PlainTextEdit(card)
        self._log_view.setObjectName("LogText")
        workbench_ui_fonts().bind_fixed(self._log_view)
        self._log_view.setReadOnly(True)
        _bind(self._log_view.setPlaceholderText, "运行日志")
        self._log_view.setFixedHeight(120)
        layout.addWidget(self._log_view)
        return card

    # ── 设置持久化 ─────────────────────────────────────────────

    def _settings_ns(self) -> dict:
        namespace = getattr(self._settings, "audio_pitch", None)
        if not isinstance(namespace, dict):
            namespace = {}
            setattr(self._settings, "audio_pitch", namespace)
        return namespace

    def _persist_settings(self) -> None:
        # 选中的调不保存：每首歌要的调不同，沿用上一首的选择反而容易导错。
        ns = self._settings_ns()
        ns["keep_formant"] = self._formant_check.isChecked()
        ns["output_dir"] = self._output_card.output_dir()
        ns["output_format"] = self._output_card.output_format()
        if self._save_settings is not None:
            self._save_settings()

    def _restore_settings(self) -> None:
        ns = self._settings_ns()
        self._formant_check.blockSignals(True)
        self._formant_check.setChecked(bool(ns.get("keep_formant", False)))
        self._formant_check.blockSignals(False)
        if ns.get("output_dir"):
            self._output_card.set_output_dir(str(ns["output_dir"]), emit=False)
        self._output_card.set_output_format(str(ns.get("output_format") or "flac"))
        self._output_card.outputDirChanged.connect(lambda _v: self._persist_settings())
        self._output_card.formatChanged.connect(lambda _v: self._persist_settings())
        self._update_action_state()

    # ── 变调滤镜检测 ───────────────────────────────────────────

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._check_engine()

    def _check_engine(self) -> None:
        """确认当前 FFmpeg 带变调滤镜。找不到 FFmpeg 时不在这里提示，导出时有安装引导。"""
        if self._engine_task is not None:
            return
        try:
            ffmpeg_path = find_tool("ffmpeg.exe", self._host.resolve_ffmpeg_dir())
        except ProcessingError:
            return
        if ffmpeg_path == self._engine_path:
            return
        task = BackgroundTask(lambda _logger: (ffmpeg_path, rubberband_available(ffmpeg_path)))
        task.task_succeeded.connect(self._on_engine_checked)
        task.finished.connect(self._on_engine_task_finished)
        self._engine_task = self._host.track_background_task(task)
        task.start()

    def _on_engine_checked(self, result: object) -> None:
        ffmpeg_path, available = result
        # 只记住可用的结果：用户换装 FFmpeg 后路径可能不变，缺滤镜时每次显示都要重查。
        self._engine_path = ffmpeg_path if available else ""
        self._engine_missing = not available
        if not available:
            _bind(
                self._engine_hint.setText,
                "当前 FFmpeg 不带 rubberband 滤镜，无法升降调。可以用 Homebrew 安装 ffmpeg-full，"
                "再到「全局设置 → 工具 → FFmpeg」选择它的 bin 目录。"
                if sys.platform == "darwin" else
                "当前 FFmpeg 不带 rubberband 滤镜，无法升降调。请到「全局设置 → 工具 → FFmpeg」换用带此滤镜的版本。",
            )
        self._engine_hint.setVisible(not available)
        self._update_action_state()

    def _on_engine_task_finished(self) -> None:
        self._engine_task = None

    # ── 素材 ───────────────────────────────────────────────────

    def _browse_files(self) -> None:
        audio = " ".join(f"*{ext}" for ext in sorted(ACCEPTED_AUDIO_EXTENSIONS))
        video = " ".join(f"*{ext}" for ext in sorted(ACCEPTED_VIDEO_EXTENSIONS))
        filters = ";;".join((
            f"{_t('音频或视频')} ({audio} {video})",
            f"{_t('音频文件')} ({audio})",
            f"{_t('视频文件')} ({video})",
        ))
        start = current_project_folder().dialog_start_dir(self._sources[-1] if self._sources else None)
        files, _filter = QFileDialog.getOpenFileNames(self, _t("选择要升降调的素材"), start, filters)
        if files:
            self.add_sources(files)

    def add_sources(self, files: list) -> None:
        if self.is_busy():
            show_fluent_error(self, _t("当前有任务在运行，请等它结束或先停止。"))
            return
        known = {str(path.resolve()).lower() for path in self._sources}
        for path in map(Path, files):
            key = str(path.resolve()).lower()
            if key in known or path.suffix.lower() not in ACCEPTED_INPUT_EXTENSIONS:
                continue
            known.add(key)
            self._sources.append(path)
            self._selected = path
        self._rebuild_rows()

    def _remove_source(self, path: Path) -> None:
        if self.is_busy():
            return
        self._sources.remove(path)
        if self._selected == path:
            self._stop_playback()
            self._selected = self._sources[-1] if self._sources else None
        self._rebuild_rows()

    def _select_source(self, path: Path) -> None:
        self._selected = path
        for row in self._rows:
            row.set_selected(row.path == path)

    def _rebuild_rows(self) -> None:
        for row in self._rows:
            self._rows_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._rows = []
        for path in self._sources:
            row = _SourceRow(path, self._drop_zone.parentWidget())
            row.set_selected(path == self._selected)
            row.selected.connect(lambda p=path: self._select_source(p))
            row.removeRequested.connect(lambda p=path: self._remove_source(p))
            self._rows_layout.addWidget(row)
            self._rows.append(row)
        self._drop_zone.set_filled(bool(self._sources))
        self._update_action_state()

    # ── 选调 ───────────────────────────────────────────────────

    def selected_semitones(self) -> list[int]:
        return [n for n in SEMITONE_CHOICES if self._key_buttons[n].isChecked()]

    def _on_key_toggled(self, semitones: int, checked: bool) -> None:
        if checked:
            self._preview_combo.setCurrentIndex(SEMITONE_CHOICES.index(semitones))
        self._update_action_state()

    # ── 导出 ───────────────────────────────────────────────────

    def _resolve_ffmpeg_dir(self) -> tuple[bool, Path | None]:
        try:
            return True, self._host.resolve_ffmpeg_dir()
        except ProcessingError as exc:
            show_fluent_error(self.window(), localized_processing_message(exc))
            return False, None

    def _on_export_clicked(self) -> None:
        jobs = [(source, n) for source in self._sources for n in self.selected_semitones()]
        if self.is_busy() or not jobs:
            return
        ok, ffmpeg_dir = self._resolve_ffmpeg_dir()
        if not ok:
            return
        self._stop_playback()
        chosen = self._output_card.effective_output_dir()
        folder = Path(chosen) if chosen else None
        output_format = self._output_card.output_format()
        keep_formant = self._formant_check.isChecked()
        self._exported = exported = []

        def runner(logger) -> list[tuple[int, Path]]:
            results = []
            for index, (source, semitones) in enumerate(jobs, start=1):
                if self._cancel_requested:
                    raise ExportCancelled(SourceMessage("已停止导出。"))
                output = pitch_output_path(folder or source.parent, source, semitones, output_format)
                self._stepStarted.emit(index, len(jobs), output.name)
                run_pitch_shift(
                    source, output, semitones, ffmpeg_dir, logger,
                    keep_formant=keep_formant,
                    should_cancel=lambda: self._cancel_requested,
                    on_process_started=self._register_process,
                )
                exported.append(output)
                results.append((semitones, output))
            return results

        self._start_task(runner, self._on_export_succeeded, self._on_export_failed)

    def _start_task(self, runner, succeeded, failed) -> None:
        self._cancel_requested = False
        task = BackgroundTask(runner)
        task.log_message.connect(self._log_view.appendPlainText)
        task.task_succeeded.connect(succeeded)
        task.task_failed.connect(failed)
        task.finished.connect(self._on_task_finished)
        self._task = self._host.track_background_task(task)
        self._progress.setVisible(True)
        self._progress.start()
        self._update_action_state()
        task.start()

    def _on_task_finished(self) -> None:
        self._task = None
        self._process = None
        self._update_action_state()

    def _finish_busy(self, status: str, **fields) -> None:
        self._progress.stop()
        self._progress.setVisible(False)
        self._open_output_button.setEnabled(bool(self._exported))
        _bind(self._status_label.setText, status, **fields)

    def _register_process(self, process: subprocess.Popen | None) -> None:
        self._process = process

    def _on_step_started(self, index: int, total: int, name: str) -> None:
        if self.is_busy() and not self._cancel_requested:
            _bind(self._status_label.setText, "正在导出 {index}/{total}：{name}", index=index, total=total, name=name)

    def _on_export_succeeded(self, results: object) -> None:
        self._finish_busy("导出完成，共 {count} 个文件", count=len(results))
        play_completion_sound()
        dialog = AccompanimentHandoffDialog(
            [(f"{semitones:+d}", path) for semitones, path in results], self.window(), title="升降调完成",
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._host.accept_separated_accompaniment(dialog.selected_paths())

    def _on_export_failed(self, message: str) -> None:
        if self._cancel_requested:
            self._finish_busy("已停止")
            return
        self._finish_busy("导出失败")
        self._log_view.appendPlainText(message)
        show_fluent_error(self.window(), message)

    def _on_stop_clicked(self) -> None:
        self._cancel_requested = True
        process = self._process
        if process is not None and process.poll() is None:
            terminate_process(process)
        if self.is_busy():
            _bind(self._status_label.setText, "正在停止…")

    def _on_open_output_clicked(self) -> None:
        if self._exported:
            open_in_explorer(self._exported[-1])

    # ── 试听 ───────────────────────────────────────────────────

    def playback_active(self) -> bool:
        from PyQt6.QtMultimedia import QMediaPlayer

        return (
            self._player is not None
            and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        )

    def _on_play_clicked(self) -> None:
        if self.playback_active():
            self._stop_playback()
            return
        source = self._selected
        if self.is_busy() or source is None:
            return
        semitones = self._preview_combo.currentData()
        start = self._preview_start.seconds()
        keep_formant = self._formant_check.isChecked()
        key = (source, semitones, start, keep_formant)
        if key == self._preview_key and self._preview_path is not None and self._preview_path.is_file():
            self._play_preview()
            return
        ok, ffmpeg_dir = self._resolve_ffmpeg_dir()
        if not ok:
            return
        self._discard_preview()
        output = pitch_output_path(_preview_dir(), Path("preview"), semitones, "wav")

        def runner(logger) -> tuple[tuple, Path]:
            return key, run_pitch_shift(
                source, output, semitones, ffmpeg_dir, logger,
                keep_formant=keep_formant,
                preview_start=start,
                should_cancel=lambda: self._cancel_requested,
                on_process_started=self._register_process,
            )

        _bind(self._status_label.setText, "正在生成试听…")
        self._start_task(runner, self._on_preview_ready, self._on_preview_failed)

    def _on_preview_ready(self, result: object) -> None:
        self._preview_key, self._preview_path = result
        self._finish_busy("就绪")
        # 生成期间切走了页面就不再出声。
        if self.isVisible() and not self._cancel_requested:
            self._play_preview()

    def _on_preview_failed(self, message: str) -> None:
        if self._cancel_requested:
            self._finish_busy("已停止")
            return
        self._finish_busy("试听失败")
        self._log_view.appendPlainText(message)
        show_fluent_error(self.window(), message)

    def _play_preview(self) -> None:
        if self._player is None:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

            self._audio_output = QAudioOutput(self)
            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio_output)
            self._player.playbackStateChanged.connect(lambda _state: self._update_action_state())
        self._player.setSource(QUrl.fromLocalFile(str(self._preview_path)))
        self._player.play()

    def _stop_playback(self) -> None:
        if self._player is not None:
            self._player.stop()

    def _discard_preview(self) -> None:
        self._stop_playback()
        if self._player is not None:
            # 释放文件句柄，否则 Windows 上删不掉。
            self._player.setSource(QUrl())
        self._preview_key = self._preview_path = None
        purge_stale_pitch_previews()

    # ── 状态 / 生命周期 ────────────────────────────────────────

    def _update_action_state(self) -> None:
        busy = self.is_busy()
        playing = self.playback_active()
        count = len(self._sources) * len(self.selected_semitones())
        self._export_button.setEnabled(not busy and not self._engine_missing and count > 0)
        self._play_button.setEnabled(playing or (not busy and not self._engine_missing and self._selected is not None))
        self._play_button.setIcon(FIF.PAUSE if playing else FIF.PLAY)
        _bind(self._play_button.setToolTip, "停止试听" if playing else "试听选中的素材")
        _bind(self._play_button.setAccessibleName, "停止试听" if playing else "试听选中的素材")
        self._stop_button.setEnabled(busy)
        self._drop_zone.setEnabled(not busy)
        if count > 1:
            _bind(self._export_button.setText, "导出 {count} 个文件", count=count)
        else:
            _bind(self._export_button.setText, "导出")

    def is_busy(self) -> bool:
        return self._task is not None

    def running_tasks(self) -> list[BackgroundTask]:
        return [task for task in (self._task, self._engine_task) if task is not None and task.isRunning()]

    def update_blocking_labels(self) -> list[str]:
        return [_t("升降调－处理中")] if self.is_busy() else []

    def reset_workflow_state(self) -> None:
        """清空素材、选调和试听，保留输出偏好。"""
        if self.is_busy():
            raise RuntimeError("audio pitch is busy")
        self._discard_preview()
        self._sources.clear()
        self._selected = None
        self._exported = []
        for button in self._key_buttons.values():
            button.setChecked(False)
        self._preview_start.set_seconds(60.0)
        self._log_view.clear()
        self._open_output_button.setEnabled(False)
        _bind(self._status_label.setText, "就绪")
        self._rebuild_rows()

    def shutdown(self) -> None:
        """窗口关闭时由外壳调用：先于解释器收尾销毁播放器，避免 Qt 收尾竞态。"""
        self._on_stop_clicked()
        self._discard_preview()
        for item in (self._player, self._audio_output):
            if item is not None:
                item.deleteLater()
        self._player = self._audio_output = None

    def hideEvent(self, event) -> None:  # noqa: N802
        self._stop_playback()
        super().hideEvent(event)
