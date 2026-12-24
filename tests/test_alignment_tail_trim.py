"""波形对齐的尾裁：对齐字幕视频和对齐原唱音频共用一套控件与计算。"""

from __future__ import annotations

import array
import shutil
import subprocess
import wave as wavefile
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication, QFileDialog

from krok_helper.alignment import WaveformView
from krok_helper.alignment import page as alignment_ui
from krok_helper.alignment.page import AlignmentPage
from krok_helper.audio_alignment import (
    WaveformData,
    build_aligned_audio_command,
    export_aligned_audio,
    tail_trim_duration,
)
from krok_helper.errors import ProcessingError
from krok_helper.settings import ALIGN_TARGET_AUDIO, ALIGN_TARGET_VIDEO
from tests.page_fakes import alignment_host


def _waveform(name: str, duration: float) -> WaveformData:
    return WaveformData(path=Path(name), duration=duration, peaks_per_second=1, peaks=[0.5] * int(duration))


@pytest.mark.parametrize(
    ("offset", "points", "expected"),
    [
        (0.0, (None, None), None),
        (0.0, (60.0, None), 60.0),
        (2.5, (None, 80.0), 80.0),
        (-3.0, (None, 80.0), 80.0),
        (0.0, (70.0, 80.0), 70.0),
        (0.0, (None, 120.0), None),  # 素材本来就比另一条短，不补长
        (-3.0, (98.0, None), None),  # 裁头后末尾已提前到 97 秒
        (0.0, (0.0, None), 0.001),
        (-200.0, (50.0, None), None),
    ],
)
def test_tail_trim_duration(offset, points, expected) -> None:
    assert tail_trim_duration(100.0, offset, *points) == expected


def test_command_without_tail_trim_is_unchanged() -> None:
    args = ("ffmpeg", Path("a.flac"), Path("out.wav"), 1.5)
    plain = build_aligned_audio_command(*args)
    trimmed = build_aligned_audio_command(*args, output_duration_seconds=12.25)
    assert "-t" not in plain
    index = trimmed.index("-t")
    assert trimmed[index + 1] == "12.250000"
    assert index > trimmed.index("-i")  # 限制的是输出时长，不是输入读取长度
    assert trimmed[:index] + trimmed[index + 2:] == plain


@pytest.fixture
def page(monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(alignment_ui, "save_app_settings", lambda settings: None)
    widget = AlignmentPage(host=alignment_host())
    widget.waveform_view.set_waveforms(
        video_waveform=_waveform("v.mp4", 80), audio_waveform=_waveform("a.flac", 100),
    )
    widget._refresh_align_target_ui()
    yield widget
    widget.deleteLater()


def test_audio_target_trims_to_the_video_end(page) -> None:
    page.align_target_audio_button.click()
    tail = page.align_audio_tail_trim
    assert page._compute_tail_trim_duration() is None

    tail.to_end_radio.click()
    for offset in (0.0, 5.0, -5.0):
        page.waveform_view.set_offset(offset)
        assert page._compute_tail_trim_duration() == 80
        assert page.align_audio_export_duration_label.text() == alignment_ui.format_media_duration(80)
    assert "80.000" in tail.status_label.text()
    assert not tail.mark_button.isEnabled()

    page.waveform_view.set_offset(-30.0)  # 裁头后只剩 70 秒，已经比视频短
    assert page._compute_tail_trim_duration() is None


def test_audio_target_uses_the_marked_point(page) -> None:
    page.align_target_audio_button.click()
    tail = page.align_audio_tail_trim
    page.waveform_view.set_playhead(42.5)
    tail.mark_button.click()
    assert page._compute_tail_trim_duration() == 42.5
    assert "42.500" in tail.status_label.text()
    assert not tail.to_end_radio.isEnabled()

    page.waveform_view.set_playhead(150.0)
    tail.mark_button.click()
    assert page._compute_tail_trim_duration() is None
    assert tail.status_label.text() == "尾裁点超出音频末尾"

    tail.clear_button.click()
    assert page.waveform_view.trim_end_seconds is None
    assert tail.to_end_radio.isEnabled() and not tail.clear_button.isEnabled()


def test_each_target_keeps_its_own_tail_trim(page) -> None:
    video, audio = page.align_video_tail_trim, page.align_audio_tail_trim
    page.waveform_view.set_trim_end(30.0)
    page.align_target_audio_button.click()
    assert page.waveform_view.trim_end_seconds is None
    assert page._compute_tail_trim_duration() is None
    audio.to_end_radio.click()

    page.align_target_video_button.click()
    assert page.waveform_view.trim_end_seconds == 30.0
    assert page._compute_tail_trim_duration() == 30.0
    assert not video.trims_to_end()

    page.waveform_view.set_waveforms(
        video_waveform=_waveform("v2.mp4", 80), audio_waveform=_waveform("a2.flac", 100),
    )
    assert page._compute_tail_trim_duration() is None


def test_video_target_still_trims_to_the_audio_end(page) -> None:
    page.waveform_view.set_waveforms(
        video_waveform=_waveform("v.mp4", 100), audio_waveform=_waveform("a.flac", 80),
    )
    page.align_video_tail_trim.to_end_radio.click()
    assert page._compute_tail_trim_duration() == 80
    page.waveform_view.set_offset(-30.0)
    assert page._compute_tail_trim_duration() is None


def _start_audio_export(page, monkeypatch, tmp_path):
    """点到导出为止，返回传给导出函数的参数、弹出的错误和问过几次保存位置。"""
    exported, errors, asked = {}, [], []
    video, audio = tmp_path / "v.mp4", tmp_path / "a.flac"
    monkeypatch.setattr(page, "_validate_alignment_inputs", lambda: (video, audio, None))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(
        lambda *a, **k: (asked.append(1), (str(tmp_path / "out.wav"), ""))[1]
    ))
    monkeypatch.setattr(alignment_ui, "show_fluent_error", lambda _parent, text: errors.append(text))
    monkeypatch.setattr(
        alignment_ui, "export_aligned_audio", lambda **kwargs: (exported.update(kwargs), kwargs["output_path"])[1]
    )
    monkeypatch.setattr(page, "_measure_alignment_loudness", lambda *a, **k: None)
    monkeypatch.setattr(alignment_ui.BackgroundTask, "start", lambda self, *a, **k: self._runner(lambda _m: None))
    page._start_aligned_export()
    return exported, errors, asked


def test_export_receives_the_tail_trim(page, monkeypatch, tmp_path) -> None:
    page.align_target_audio_button.click()
    page.align_audio_tail_trim.to_end_radio.click()
    page.waveform_view.set_offset(2.0)
    exported, errors, _asked = _start_audio_export(page, monkeypatch, tmp_path)
    assert not errors
    assert (exported["offset_seconds"], exported["output_duration_seconds"]) == (2.0, 80)


def test_point_before_the_audio_starts_is_refused_before_saving(page, monkeypatch, tmp_path) -> None:
    page.align_target_audio_button.click()
    page.waveform_view.set_offset(10.0)
    page.waveform_view.set_trim_end(6.0)
    assert page.align_audio_tail_trim.status_label.text() == "尾裁点早于音频开头"
    exported, errors, asked = _start_audio_export(page, monkeypatch, tmp_path)
    assert len(errors) == 1 and not exported and not asked


def test_open_page_follows_the_language(page) -> None:
    from krok_helper.localization import apply_language

    page.align_target_audio_button.click()
    tail = page.align_audio_tail_trim
    tail.to_end_radio.click()
    try:
        for code, caption, status in (
            ("en_US", "Trim to video end", "Auto-trim to 80.000s"),
            ("ja_JP", "動画末尾に揃える", "自動で 80.000 秒まで"),
            ("zh_CN", "裁到视频末尾", "自动尾裁到 80.000s"),
        ):
            apply_language(code)
            page.retranslate_ui()
            assert (tail.to_end_radio.text(), tail.status_label.text()) == (caption, status)
            assert tail.trims_to_end()
    finally:
        apply_language("zh_CN")


def test_marker_is_drawn_on_the_moved_track() -> None:
    QApplication.instance() or QApplication([])
    view = WaveformView()
    view.resize(880, 300)
    sample = _waveform("a.wav", 30)
    view.set_waveforms(video_waveform=sample, audio_waveform=sample)
    split = 24 + (300 - 24) // 2
    for target, changed_half in ((ALIGN_TARGET_VIDEO, 0), (ALIGN_TARGET_AUDIO, 1)):
        view.set_target_track(target)
        view.clear_trim_end()
        before = view.grab()
        view.set_trim_end(5.0)
        after = view.grab()
        ratio = before.devicePixelRatio()
        halves = [
            (0, int(24 * ratio), before.width(), int((split - 30) * ratio)),
            (0, int((split + 4) * ratio), before.width(), int((300 - split - 6) * ratio)),
        ]
        changed = [before.copy(*half).toImage() != after.copy(*half).toImage() for half in halves]
        assert changed == [changed_half == 0, changed_half == 1]
    view.deleteLater()


# ── 真 ffmpeg ────────────────────────────────────────────────────

RATE = 48_000


@pytest.fixture(scope="module")
def tone(tmp_path_factory) -> Path:
    """10 秒全程有声的立体声 FLAC。"""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or shutil.which("ffprobe") is None:
        pytest.skip("需要 ffmpeg / ffprobe")
    path = tmp_path_factory.mktemp("tail") / "tone.flac"
    subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={RATE}:duration=10",
         "-ac", "2", "-c:a", "flac", str(path)],
        check=True,
    )
    return path


def _export(tone: Path, output: Path, offset: float, duration: float | None) -> tuple[float, array.array]:
    export_aligned_audio(tone, output, offset, None, lambda _message: None, output_duration_seconds=duration)
    with wavefile.open(str(output)) as reader:
        assert reader.getsampwidth() == 2
        samples = array.array("h", reader.readframes(reader.getnframes()))
        return reader.getnframes() / reader.getframerate(), samples[::reader.getnchannels()]


@pytest.mark.parametrize(
    ("offset", "duration", "expected"),
    [(0.0, None, 10.0), (0.0, 7.25, 7.25), (1.5, 7.25, 7.25), (-1.5, 7.25, 7.25), (-1.5, None, 8.5), (1.5, None, 11.5)],
)
def test_exported_length_matches_the_tail_trim(tone, tmp_path, offset, duration, expected) -> None:
    seconds, samples = _export(tone, tmp_path / "out.wav", offset, duration)
    assert seconds == pytest.approx(expected, abs=1 / RATE)
    lead = int(max(0.0, offset) * RATE)
    assert not any(samples[:lead])
    assert any(samples[lead:lead + RATE // 10]) and any(samples[-RATE // 10:])

    if duration is not None:  # 裁掉的只有末尾，留下的每个采样都与不裁时相同
        _seconds, full = _export(tone, tmp_path / "full.wav", offset, None)
        assert samples == full[:len(samples)]


def test_export_refuses_a_silent_result(tone, tmp_path) -> None:
    with pytest.raises(ProcessingError):
        _export(tone, tmp_path / "out.wav", 3.0, 2.0)
    assert not (tmp_path / "out.wav").exists()
