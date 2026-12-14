"""Clip UI, absolute render clocks, and real FFmpeg range regressions."""

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import wave

import numpy as np
import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtTest import QTest

from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import find_tool
from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.models import Style, TitleOverlay
from krok_helper.subtitle_render.domain.roll import RollSegmentConfig
from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.engine import renderer
from krok_helper.subtitle_render.engine.export.export_command import build_render_command
from krok_helper.subtitle_render.engine.export.export_range import resolve_export_range
from krok_helper.subtitle_render.engine.export.render_job import RenderJob
from krok_helper.subtitle_render.engine.export.render_job_policy import resolve_duration_ms
from test_subtitle_skia_protocol import binary  # noqa: F401 — real Skia exports need the sidecar
from krok_helper.subtitle_render.frontend.dialogs.export_clip import ClipRangeBar, ExportClipDialog, FrameTimeEdit, parse_clip_time


# 真实导出走 Skia sidecar：用系统必有的字体，测试平台的 Qt 字体库可能是空的。
_FONT_FAMILY = "Arial" if sys.platform in {"win32", "darwin"} else "DejaVu Sans"


def _job(tmp_path):
    return RenderJob(
        track=TimingTrack(lines=[TimingLine(chars=[TimingChar("a", 0), TimingChar("b", 1100)], end_ms=2000)]),
        style=Style(font_size_px=32, font_family=_FONT_FAMILY), background_video_path=None,
        background_source=BackgroundSource(kind="solid", color="#253050"),
        output_path=tmp_path / "full", output_format="png_composited",
        width=320, height=180, fps=10, duration_ms=2000,
        include_audio=False, gpu_export_enabled=False,
    )


@pytest.mark.parametrize("fps", [60, 120, 60000 / 1001])
def test_frame_grid_round_trip_and_full_tail(fps):
    from krok_helper.subtitle_render.domain.frame_rate import frame_timestamp
    start, stop = 71, 103
    selected = resolve_export_range(10000, fps, frame_timestamp(start, fps), frame_timestamp(stop, fps))
    assert (selected.start, selected.stop, selected.count) == (start, stop, 32)
    tail = resolve_export_range(1001, 60)
    assert tail.count == 61


@pytest.mark.parametrize("start,end", [(-1, 1000), (1000, 1000), (1200, 1000), (0, 2001), (1, 2)])
def test_invalid_ranges_fail_before_starting_export(start, end):
    with pytest.raises(ProcessingError):
        resolve_export_range(2000, 60, start, end)


def test_timecode_field_paste_and_frame_steps(qapp):
    edit = FrameTimeEdit(60000 / 1001, 600, 10010)
    assert parse_clip_time("1:02.345") == 62345
    assert parse_clip_time("62.345") == 62345
    for invalid in ("nan", "inf", "-1", "1:99", "1.5:00"):
        with pytest.raises(ValueError):
            parse_clip_time(invalid)
    edit.setValue(71)
    assert edit.valueFromText(edit.text()) == 71
    edit.stepUp()
    assert edit.value() == 72
    edit.close()


def test_open_clip_retranslates_without_changing_range_name_or_preview(qapp, tmp_path, monkeypatch):
    from PyQt6.QtCore import QEvent, QTranslator
    from krok_helper import localization

    dialog = ExportClipDialog(_job(tmp_path), position_ms=500, gpu_preview=False)
    try:
        dialog._set_range(6, 14)
        dialog._edit_name("导出片段")
        dialog.name_edit.setText("导出片段")
        dialog._audition()
        for code in ("en_US", "ja_JP"):
            catalog = QTranslator()
            assert catalog.load(str(localization._CATALOG_DIR / f"workbench.{code}.qm"))
            monkeypatch.setattr(localization, "_catalog", catalog)
            qapp.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
            assert dialog.windowTitle() == localization.tr("RenderWorkflow", "导出片段") != "导出片段"
            assert dialog.audition.text() == localization.tr("RenderWorkflow", "停止预览")
            assert dialog.proof_button.text() == localization.tr("RenderWorkflow", "预览 MP4 成片帧")
            assert dialog._auditioning
            assert dialog.range_ms == (600, 1400)
            assert dialog.output_path() == tmp_path / "导出片段"
            assert dialog.path_label.text() == localization.tr("RenderWorkflow", "输出位置：{path}").format(path=dialog.output_path())
    finally:
        dialog.shutdown()
        dialog.close()


def test_mp4_proof_frame_switches_back_to_live_preview(qapp, tmp_path, monkeypatch):
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
    from krok_helper.subtitle_render.frontend.dialogs import export_clip

    image = QImage(16, 9, QImage.Format.Format_RGB32)
    image.fill(QColor("#308060"))
    data = QByteArray()
    buffer = QBuffer(data)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    buffer.close()
    requested = []

    def proof(job, frame, ffmpeg_dir, cancelled, nvenc_ffmpeg_dir=None):
        requested.append((frame, job.output_format, cancelled.is_set(), nvenc_ffmpeg_dir))
        return bytes(data)

    monkeypatch.setattr(export_clip, "_render_mp4_proof_frame", proof)
    dialog = ExportClipDialog(replace(_job(tmp_path), output_format="mp4"),
                              position_ms=500, gpu_preview=False, nvenc_ffmpeg_dir=Path("legacy"))
    try:
        dialog._toggle_proof_frame()
        for _ in range(30):
            qapp.processEvents()
            if dialog.proof_stack.currentIndex() == 1:
                break
            QTest.qWait(20)
        assert requested == [(5, "mp4", False, Path("legacy"))]
        assert dialog.proof_stack.currentIndex() == 1
        assert not dialog.proof_image.pixmap().isNull()
        dialog._step_preview(1)
        assert dialog.proof_stack.currentIndex() == 0
    finally:
        dialog.shutdown()
        dialog.close()


def test_dialog_range_audition_names_and_cleanup(qapp, tmp_path, monkeypatch):
    dialog = ExportClipDialog(_job(tmp_path), position_ms=500, gpu_preview=False)
    try:
        assert dialog.range_ms == (500, 2000)
        dialog._set_range(6, 14)
        assert dialog.selected_job().export_start_ms == 600
        assert dialog.selected_job().export_end_ms == 1400
        assert dialog.output_path().name == "full_0000600-0001400"
        dialog._edit_name("custom")
        dialog.name_edit.setText("custom")
        dialog._set_range(7, 15)
        assert dialog.output_path().name == "custom"
        dialog._audition()
        assert dialog._auditioning
        monkeypatch.setattr(dialog, "_preview_clock", SimpleNamespace(elapsed=lambda: 800))
        dialog._advance_preview()
        assert not dialog._auditioning
        assert not dialog._preview_timer.isActive()
        assert dialog._position_ms == 1400
        dialog.start_edit.setValue(16)
        assert not dialog.export_button.isEnabled()
        assert not dialog.audition.isEnabled()
        dialog._set_range(6, 14)
        dialog.range_bar.resize(700, 38)
        QTest.mouseClick(dialog.range_bar, Qt.MouseButton.LeftButton, pos=dialog.range_bar.rect().center())
        assert 900 <= dialog._position_ms <= 1100
    finally:
        dialog.reject()
        dialog.shutdown()
        assert not dialog._preview_timer.isActive()
        dialog.deleteLater()


def test_range_handle_drag_keeps_keyboard_focus_and_never_crosses(qapp):
    bar = ClipRangeBar(600, fps=60)
    bar.resize(700, 78)
    bar.set_range(100, 300)
    bar.show()
    QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=QPoint(round(bar._x(300)), 29))
    QTest.mouseMove(bar, QPoint(round(bar._x(350)), 29))
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=QPoint(round(bar._x(350)), 29))
    assert bar.stop == 350
    QTest.keyClick(bar, Qt.Key.Key_Right)
    assert bar.stop == 351
    assert bar.start == 100
    QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=QPoint(round(bar._x(100)), 29))
    QTest.mouseMove(bar, QPoint(round(bar._x(500)), 29))
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=QPoint(round(bar._x(500)), 29))
    assert bar.start == 350 and bar.stop == 351
    bar.close()
    bar.deleteLater()


def test_clip_preview_has_no_transport_and_stays_silent_with_video_and_rolls(qapp, tmp_path):
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar

    audio = tmp_path / "audio.wav"
    with wave.open(str(audio), "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes(np.full(48000, 10000, dtype="<i2").tobytes())
    video = tmp_path / "video.mkv"
    subprocess.run([find_tool("ffmpeg.exe"), "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=10:duration=1", "-i", str(audio),
                    "-c:v", "ffv1", "-c:a", "pcm_s16le", str(video)],
                   check=True, capture_output=True, timeout=30)
    roll = RollSegmentConfig(enabled=True, duration_ms=500,
                             source=BackgroundSource(kind="solid"), audio_path=str(audio))
    job = replace(_job(tmp_path), include_audio=True, audio_path=audio,
                  background_source=BackgroundSource(kind="video", path=str(video)),
                  pre_roll=roll, post_roll=roll, main_media_end_ms=1000)
    dialog = ExportClipDialog(job, gpu_preview=False)
    try:
        assert not dialog.findChildren(TransportBar)
        assert dialog._picture_player.media_player.audioOutput() is None
        outputs = dialog.findChildren(QAudioOutput)
        assert outputs and all(output.volume() == 0 for output in outputs)
        assert dialog.selected_job().include_audio is True
        dialog._audition()
        QTest.qWait(150)
        assert dialog._position_ms > 0 and dialog._preview_timer.isActive()
        assert all(output.volume() == 0 for output in dialog.findChildren(QAudioOutput))
        dialog._seek_frame(7)
        assert dialog._picture_player.position() == 200
        dialog._step_preview(1)
        assert dialog._picture_player.position() == 300
    finally:
        dialog.reject()
        assert not dialog._preview_timer.isActive()
        assert all(player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
                   for player in dialog.findChildren(QMediaPlayer))
        dialog.deleteLater()


def test_skia_writer_uses_absolute_timestamps_and_local_progress(qapp, tmp_path, monkeypatch):
    job = replace(_job(tmp_path), fps=60, export_start_ms=1217, export_end_ms=1300)
    times, progress = [], []
    process = SimpleNamespace(stdin=BytesIO())

    def frames(_track, _style, timestamps, **_kwargs):
        times.extend(timestamps)
        for timestamp in timestamps:
            yield timestamp, bytes(320 * 180 * 4)

    monkeypatch.setattr(renderer, "iter_native_rgba_frames_at_times", frames)
    renderer._write_frames_skia(process, job, 5, Path("skia-sidecar"), None, lambda *p: progress.append(p))
    assert times == [1217, 1233, 1250, 1267, 1283]
    assert progress == [(i, 5) for i in range(1, 6)]


def test_real_png_clip_matches_full_frames_with_sequence_and_rolls(binary, qapp, tmp_path):
    for i in range(20):
        image = QImage(320, 180, QImage.Format.Format_RGB32)
        image.fill(QColor(i * 11, 60, 130))
        image.save(str(tmp_path / f"bg_{i:03}.png"))
    job = replace(
        _job(tmp_path),
        background_source=BackgroundSource(kind="image_sequence", path=str(tmp_path / "bg_%03d.png"), source_fps=10),
        pre_roll=RollSegmentConfig(enabled=True, duration_ms=500, source=BackgroundSource(kind="solid", color="#AA0000")),
        post_roll=RollSegmentConfig(enabled=True, duration_ms=500, source=BackgroundSource(kind="solid", color="#00AA00")),
        main_media_end_ms=2000,
        extra_tracks=(TimingTrack(lines=[TimingLine(chars=[TimingChar("c", 700)], end_ms=1700)]),),
        style=replace(_job(tmp_path).style, title_overlays=[TitleOverlay(enabled=True, text_template="tail", show_mode="tail")]),
    )
    progress = []
    renderer.render_subtitle_video(job)
    clip = replace(job, output_path=tmp_path / "clip", export_start_ms=300, export_end_ms=2800)
    renderer.render_subtitle_video(clip, on_progress=lambda *p: progress.append(p))
    full_frames, clip_frames = sorted(job.output_path.glob("*.png")), sorted(clip.output_path.glob("*.png"))
    assert len(full_frames) == 30
    assert len(clip_frames) == 25
    assert progress[-1] == (25, 25)
    for full, selected in zip(full_frames[3:28], clip_frames):
        assert QImage(str(full)) == QImage(str(selected))


def test_real_transparent_mov_keeps_selected_pcm_audio(binary, qapp, tmp_path):
    rate = 48000
    samples = np.arange(rate * 2)
    signal = (np.sin(samples * (0.003 + samples * 0.00000003)) * 10000).astype("<i2")
    audio = tmp_path / "source.wav"
    with wave.open(str(audio), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(signal.tobytes())
    job = replace(_job(tmp_path), output_path=tmp_path / "clip.mov", output_format="mov_qtrle",
                  include_audio=True, audio_path=audio, export_start_ms=500, export_end_ms=1300)
    renderer.render_subtitle_video(job)
    pcm = subprocess.run([find_tool("ffmpeg.exe"), "-v", "error", "-i", str(job.output_path),
                          "-map", "0:a:0", "-f", "s16le", "-acodec", "pcm_s16le", "-"],
                         check=True, capture_output=True, timeout=30).stdout
    assert pcm == signal[24000:62400].tobytes()


def test_roll_audio_range_is_applied_after_mix(tmp_path):
    audio = tmp_path / "a.wav"
    audio.touch()
    job = replace(_job(tmp_path), output_format="mov_qtrle", output_path=tmp_path / "clip.mov",
                  include_audio=True, audio_path=audio,
                  pre_roll=RollSegmentConfig(enabled=True, duration_ms=500, source=BackgroundSource(kind="solid")),
                  export_start_ms=300, export_end_ms=1300)
    command = build_render_command("ffmpeg", job)
    graph = command[command.index("-filter_complex") + 1]
    assert "[afull]apad,atrim=start=0.300000000:duration=1.000000000,asetpts=PTS-STARTPTS[aout]" in graph
    assert resolve_duration_ms(job) == 2500


@pytest.mark.parametrize("action", ["accept", "cancel", "change_project", "change_revision"])
def test_window_clip_dialog_lifecycle_and_project_range(qapp, tmp_path, monkeypatch, action):
    from krok_helper.subtitle_render.frontend import main_window as mw

    class Settings:
        def load(self):
            return {}

        def save(self, _data):
            pass

    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=Settings())
    selected, notices = [], []
    monkeypatch.setattr(win, "_build_render_job", lambda: _job(tmp_path))
    monkeypatch.setattr(win, "_start_render_export", selected.append)
    monkeypatch.setattr(mw, "fluent_info", lambda *args: notices.append(args))

    def execute(dialog):
        assert not win._export_start_button.isEnabled()
        assert not win._export_clip_button.isEnabled()
        assert win._export_clip_dialog is dialog
        dialog._set_range(4, 12)
        if action == "change_project":
            win._begin_project_generation()
        if action == "change_revision":
            win._mark_project_dirty()
        return 0 if action == "cancel" else 1

    monkeypatch.setattr(ExportClipDialog, "exec", execute)
    try:
        win._export_clip_button.click()
        assert win._export_start_button.isEnabled()
        assert win._export_clip_button.isEnabled()
        assert win._export_clip_dialog is None
        assert len(selected) == (1 if action == "accept" else 0)
        assert bool(notices) == action.startswith("change")
        if action == "accept":
            assert win._export_clip_range == (400, 1200)
            assert win._current_project_data()["output"]["clip_range"] == [400, 1200]
            win._export_clip_range = None
            win._apply_output_settings({"clip_range": [400, 1200]})
            assert win._export_clip_range == (400, 1200)
            win._clear_loaded_media()
            assert win._export_clip_range is None
    finally:
        win.close()
        win.deleteLater()


def test_video_background_clip_keeps_frame_resampling(binary, qapp, tmp_path):
    video = tmp_path / "video.mkv"
    subprocess.run([find_tool("ffmpeg.exe"), "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=30000/1001:duration=2", "-c:v", "ffv1", str(video)],
                   check=True, capture_output=True, timeout=30)
    job = replace(_job(tmp_path), fps=60,
                  background_source=BackgroundSource(kind="video", path=str(video), video_offset_ms=100))
    renderer.render_subtitle_video(job)
    clip = replace(job, output_path=tmp_path / "clip", export_start_ms=217, export_end_ms=717)
    renderer.render_subtitle_video(clip)
    full_frames, clip_frames = sorted(job.output_path.glob("*.png")), sorted(clip.output_path.glob("*.png"))
    assert len(clip_frames) == 30
    assert all(QImage(str(a)) == QImage(str(b)) for a, b in zip(full_frames[13:43], clip_frames))
