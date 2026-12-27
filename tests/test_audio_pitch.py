from __future__ import annotations

import ast
import shutil
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEventLoop, QTimer

from krok_helper import localization
from krok_helper.audio_processing.pitch import commands
from krok_helper.audio_processing.pitch import page as pitch_page
from krok_helper.audio_processing.pitch.commands import (
    SEMITONE_CHOICES,
    build_pitch_command,
    pitch_offset_ms,
    pitch_output_path,
    rubberband_available,
    run_pitch_shift,
)
from krok_helper.errors import ExportCancelled, ProcessingError

FFMPEG = shutil.which("ffmpeg")
needs_rubberband = pytest.mark.skipif(
    not FFMPEG or not shutil.which("ffprobe") or not rubberband_available(FFMPEG),
    reason="需要带 rubberband 滤镜的 FFmpeg",
)
RATE = 44100


def _write_clicks(path: Path, *, seconds: int = 4, channels: int = 2) -> list[int]:
    """每秒一个短促的脉冲串，用来核对变调后的起音位置。"""
    samples = array("h", bytes(2 * channels * seconds * RATE))
    starts = [n * RATE for n in range(1, seconds)]
    for start in starts:
        for i in range(900):
            value = int(16000 * (1 - i / 900) * (1 if (i // 40) % 2 else -1))
            for channel in range(channels):
                samples[(start + i) * channels + channel] = value
    with wave.open(str(path), "wb") as file:
        file.setnchannels(channels)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(samples.tobytes())
    return starts


def _read(path: Path) -> tuple[int, int, list[int]]:
    with wave.open(str(path), "rb") as file:
        width, channels, frames = file.getsampwidth(), file.getnchannels(), file.getnframes()
        raw = file.readframes(frames)
    step = width * channels
    return frames, channels, [
        abs(int.from_bytes(raw[i:i + width], "little", signed=True)) for i in range(0, len(raw), step)
    ]


def test_command_maps_only_the_shifted_audio(tmp_path):
    command = build_pitch_command(
        ffmpeg_path="ffmpeg", source=tmp_path / "in.mp4", output_path=tmp_path / "out.flac", semitones=-3,
        keep_formant=True,
    )
    graph = command[command.index("-filter_complex") + 1]
    assert f"pitch={2 ** (-3 / 12):.12f}" in graph
    assert "window=536870912" in graph and "formant=preserved" in graph
    assert "alimiter" in graph
    assert command[command.index("-map") + 1] == "[out]"
    assert command[command.index("-c:a") + 1] == "flac"
    assert "-ss" not in command and "-t" not in command


@pytest.mark.parametrize("semitones, name", [(0, "out.wav"), (7, "out.wav"), (2, "out.mp3")])
def test_command_rejects_unsupported_requests(tmp_path, semitones, name):
    with pytest.raises(ProcessingError):
        build_pitch_command(
            ffmpeg_path="ffmpeg", source=tmp_path / "in.wav", output_path=tmp_path / name, semitones=semitones,
        )


def test_offset_correction_covers_both_directions(tmp_path):
    for semitones in SEMITONE_CHOICES:
        graph = commands.build_pitch_filter(semitones, keep_formant=False, channels=2)
        assert ("atrim=start=" in graph) == (pitch_offset_ms(semitones) >= 0)
        assert ("adelay=" in graph) == (pitch_offset_ms(semitones) < 0)


def test_output_name_keeps_the_source_name_and_never_overwrites(tmp_path):
    source = tmp_path / "曲名_伴奏.wav"
    first = pitch_output_path(tmp_path, source, 2, "flac")
    assert first.name == "曲名_伴奏_+2key.flac"
    first.touch()
    second = pitch_output_path(tmp_path, source, 2, "flac")
    assert second != first and not second.exists()


@needs_rubberband
@pytest.mark.parametrize("semitones", [-5, 5])
def test_shift_keeps_length_and_timing(tmp_path, semitones):
    source, output = tmp_path / "in.wav", tmp_path / "out.wav"
    starts = _write_clicks(source)
    run_pitch_shift(source, output, semitones, None, lambda _m: None)
    frames, channels, samples = _read(output)
    assert (frames, channels) == (4 * RATE, 2)
    for start in starts:
        window = samples[start - RATE // 5:start + RATE // 5]
        threshold = max(window) * 0.5
        onset = next(i for i, value in enumerate(window) if value > threshold) - RATE // 5
        assert abs(onset) < RATE * 0.01, f"{onset / RATE * 1000:.1f}ms"


@needs_rubberband
def test_mono_and_preview_clip(tmp_path):
    source, full, clip = tmp_path / "in.wav", tmp_path / "full.wav", tmp_path / "clip.wav"
    _write_clicks(source, seconds=20, channels=1)
    run_pitch_shift(source, full, 2, None, lambda _m: None, keep_formant=True)
    assert _read(full)[:2] == (20 * RATE, 1)
    # 起点越过末尾时取最后一段。
    run_pitch_shift(source, clip, 2, None, lambda _m: None, preview_start=60.0)
    assert _read(clip)[0] == int(commands.PREVIEW_SECONDS * RATE)


def test_cancel_and_failure_remove_partial_output(tmp_path, monkeypatch):
    output = tmp_path / "out.wav"
    monkeypatch.setattr(commands, "find_tool", lambda name, _dir: name)
    monkeypatch.setattr(commands, "rubberband_available", lambda _path: True)
    monkeypatch.setattr(commands, "probe_media", lambda *_a: SimpleNamespace(audio_streams=1, duration=9.0, channels=2))
    for error in (ExportCancelled("stop"), ProcessingError("boom")):
        def fail(*_args, **_kwargs):
            output.write_bytes(b"partial")
            raise error

        monkeypatch.setattr(commands, "run_command", fail)
        with pytest.raises(type(error)):
            run_pitch_shift(tmp_path / "in.wav", output, 1, None, lambda _m: None)
        assert not output.exists()


def test_missing_filter_is_reported_before_running(tmp_path, monkeypatch):
    monkeypatch.setattr(commands, "find_tool", lambda name, _dir: name)
    monkeypatch.setattr(commands, "rubberband_available", lambda _path: False)
    monkeypatch.setattr(commands, "run_command", lambda *_a, **_k: pytest.fail("must not run"))
    with pytest.raises(ProcessingError, match="rubberband"):
        run_pitch_shift(tmp_path / "in.wav", tmp_path / "out.wav", 1, None, lambda _m: None)


# ── 页面 ─────────────────────────────────────────────────────────


class _Host:
    def __init__(self) -> None:
        self.received: list[Path] = []

    def track_background_task(self, task):
        return task

    def resolve_ffmpeg_dir(self):
        return None

    def accept_separated_accompaniment(self, paths):
        self.received = list(paths)
        return self.received


@pytest.fixture
def page(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(pitch_page, "_preview_dir", lambda: tmp_path / "preview")
    monkeypatch.setattr(pitch_page, "play_completion_sound", lambda: None)
    monkeypatch.setattr(pitch_page, "show_fluent_error", lambda _parent, message: errors.append(str(message)))
    errors: list[str] = []
    saves: list[bool] = []
    widget = pitch_page.PitchPage(_Host(), SimpleNamespace(audio_pitch={}), lambda: saves.append(True))
    widget.errors, widget.saves = errors, saves
    yield widget
    widget.shutdown()
    _wait(widget)
    widget.deleteLater()


def _wait(widget, timeout_ms: int = 10_000) -> None:
    loop = QEventLoop()
    poll = QTimer()
    poll.timeout.connect(lambda: None if widget.is_busy() or widget.running_tasks() else loop.quit())
    poll.start(10)
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()
    assert not widget.is_busy()


def _sources(tmp_path, *names) -> list[Path]:
    paths = [tmp_path / name for name in names]
    for path in paths:
        path.touch()
    return paths


def test_page_exports_every_file_in_every_key_then_hands_off(page, tmp_path, monkeypatch):
    calls = []

    def fake_shift(source, output, semitones, _dir, _logger, *, keep_formant, **_kwargs):
        calls.append((source.name, output.name, semitones, keep_formant))
        output.touch()
        return output

    offered = []

    class Dialog:
        def __init__(self, candidates, _parent, *, title):
            offered.append((candidates, title))

        def exec(self):
            return pitch_page.QDialog.DialogCode.Accepted

        def selected_paths(self):
            return [offered[0][0][0][1]]

    monkeypatch.setattr(pitch_page, "run_pitch_shift", fake_shift)
    monkeypatch.setattr(pitch_page, "AccompanimentHandoffDialog", Dialog)
    assert not page._export_button.isEnabled()
    page.add_sources(_sources(tmp_path, "a.wav", "b.mp4", "note.txt", "a.wav"))
    assert [path.name for path in page._sources] == ["a.wav", "b.mp4"]
    assert not page._export_button.isEnabled(), "还没选调"
    page._key_buttons[-3].click()
    page._key_buttons[2].click()
    page._formant_check.setChecked(True)
    assert page._export_button.text() == "导出 4 个文件"
    page._on_export_clicked()
    _wait(page)

    assert calls == [
        ("a.wav", "a_-3key.flac", -3, True), ("a.wav", "a_+2key.flac", 2, True),
        ("b.mp4", "b_-3key.flac", -3, True), ("b.mp4", "b_+2key.flac", 2, True),
    ]
    assert [label for label, _path in offered[0][0]] == ["-3", "+2", "-3", "+2"]
    assert page._host.received == [tmp_path / "a_-3key.flac"]
    assert page._settings.audio_pitch["keep_formant"] is True and page.saves
    assert page._open_output_button.isEnabled() and not page.errors


def test_stopping_keeps_finished_files_and_shows_no_error(page, tmp_path, monkeypatch):
    def fake_shift(_source, output, *_args, should_cancel, **_kwargs):
        if page._exported:
            page._cancel_requested = True
        if should_cancel():
            raise ExportCancelled("stop")
        output.touch()
        return output

    monkeypatch.setattr(pitch_page, "run_pitch_shift", fake_shift)
    page.add_sources(_sources(tmp_path, "a.wav"))
    page._key_buttons[-1].click()
    page._key_buttons[1].click()
    page._on_export_clicked()
    assert page.update_blocking_labels() and not page._export_button.isEnabled()
    _wait(page)
    assert page._status_label.text() == "已停止"
    assert [path.name for path in page._exported] == ["a_-1key.flac"]
    assert not page.errors and not page._host.received


def test_missing_filter_disables_export_until_it_appears(page, tmp_path):
    page.add_sources(_sources(tmp_path, "a.wav"))
    page._key_buttons[1].click()
    page._on_engine_checked(("ffmpeg", False))
    assert not page._engine_hint.isHidden() and "rubberband" in page._engine_hint.text()
    assert not page._export_button.isEnabled() and not page._play_button.isEnabled()
    page._on_engine_checked(("ffmpeg", True))
    assert page._engine_hint.isHidden()
    assert page._export_button.isEnabled() and page._play_button.isEnabled()


def test_language_switch_keeps_choices_and_does_not_save(page, tmp_path, monkeypatch):
    page.add_sources(_sources(tmp_path, "移除.wav"))
    page._key_buttons[-2].click()
    page.saves.clear()
    for code, title, source_hint in (("en_US", "Export", "Remove"), ("ja_JP", "書き出し", "削除"), ("zh_CN", "导出", "移除")):
        monkeypatch.setattr(localization, "_catalog", None if code == "zh_CN" else localization.load_catalog(code))
        page.retranslate_ui()
        assert page._export_button.text() == title
        assert page._rows[0].remove_button.toolTip() == source_hint
        assert page._rows[0]._name_label.toolTip().endswith("移除.wav")
        assert page.selected_semitones() == [-2]
        assert page._preview_combo.currentData() == -2
    assert not page.saves


def test_reset_clears_sources_and_keys_but_keeps_preferences(page, tmp_path):
    page.add_sources(_sources(tmp_path, "a.wav"))
    page._key_buttons[4].click()
    page._formant_check.setChecked(True)
    page.reset_workflow_state()
    assert not page._sources and not page.selected_semitones()
    assert page._formant_check.isChecked()


def test_every_page_and_command_string_is_translated():
    english = localization.load_catalog("en_US")
    root = Path(pitch_page.__file__).parent
    for name, context in (("page.py", "Pitch"), ("commands.py", "MediaProcessing")):
        for node in ast.walk(ast.parse((root / name).read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "id", getattr(node.func, "attr", ""))
            wanted = {
                "_t", "_bind", "SourceMessage", "_finish_busy", "BodyLabel", "CaptionLabel", "StrongBodyLabel",
                "CheckBox", "PrimaryPushButton", "_card_header",
            }
            if called not in wanted:
                continue
            for argument in node.args:
                for constant in ast.walk(argument):
                    if isinstance(constant, ast.Constant) and isinstance(constant.value, str) and any(
                        "\u4e00" <= char <= "\u9fff" for char in constant.value
                    ):
                        table = "MediaProcessing" if called == "SourceMessage" else context
                        assert constant.value in english[table], (name, constant.value)
