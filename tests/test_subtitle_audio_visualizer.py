"""音频可视化 P1：领域模型、工程保存、特征分析、特征文件与缓存。"""

from __future__ import annotations

import os
import time
from dataclasses import fields, replace
from pathlib import Path

import numpy as np
import pytest
from PyQt6.QtGui import QColor

from krok_helper.errors import ProcessingError
from krok_helper.subtitle_render.domain.audio_visualizer import (
    DEFAULT_VISUALIZER_PRESET,
    INTENSITY_MAX,
    HIDDEN_VISUALIZER_PRESETS,
    VISUALIZER_PRESETS,
    VISUALIZER_PRESET_DOT_WAVE,
    PLACEMENT_RESET,
    AudioVisualizerConfig,
    VisualizerAnalysisParams,
    audio_visualizer_from_dict,
    audio_visualizer_to_dict,
    EDGE_BOTTOM,
    PLACEMENT_EDGES,
    edge_placement,
    strip_placement,
    variants_for,
    with_shape,
)
from krok_helper.subtitle_render.engine.visualizer import analysis
from krok_helper.subtitle_render.engine.visualizer import cache as visualizer_cache
from krok_helper.subtitle_render.engine.visualizer.analysis import (
    ANALYSIS_RATE,
    analyze_samples,
    frame_count_for,
    smooth_attack_release,
)
from krok_helper.subtitle_render.engine.visualizer.cache import (
    decode_command,
    feature_cache_key,
    file_sha256,
    load_or_analyze,
    prune_cache,
)
from krok_helper.subtitle_render.engine.visualizer.feature_file import (
    FeatureFileError,
    decode_features,
    encode_features,
    read_feature_header,
)
from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.engine.export.render_job_policy import validate_render_job
from krok_helper.subtitle_render.engine.visualizer.scene import (
    IMPLEMENTED_PRESETS,
    VisualizerScene,
    prepare_visualizer_scene,
    visualizer_audio_path,
)
from krok_helper.subtitle_render.frontend.workflow.export_controller import ExportJobController, ExportJobInputs
from krok_helper.subtitle_render.project.load import ProjectLoadPlan
from krok_helper.subtitle_render.project.session import SubtitleProjectDocument
from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

SAMPLE_RATE = analysis.ANALYSIS_SAMPLE_RATE


def _sine(freq: float, seconds: float, amplitude: float = 0.5) -> np.ndarray:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return (amplitude * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _kicks(times: list[float], seconds: float) -> np.ndarray:
    """静音底噪上的低频「鼓点」：每个起拍是 60 Hz 正弦的短促指数衰减。"""
    rng = np.random.default_rng(7)
    signal = (rng.standard_normal(int(SAMPLE_RATE * seconds)) * 1e-4).astype(np.float32)
    length = int(SAMPLE_RATE * 0.15)
    t = np.arange(length) / SAMPLE_RATE
    kick = (0.8 * np.sin(2 * np.pi * 60 * t) * np.exp(-t / 0.04)).astype(np.float32)
    for start in times:
        index = int(start * SAMPLE_RATE)
        signal[index:index + length] += kick[: max(0, min(length, signal.size - index))]
    return signal


# --------------------------------------------------------------------------- 领域模型


def test_config_normalizes_out_of_range_values() -> None:
    config = AudioVisualizerConfig(
        enabled=1,  # type: ignore[arg-type]
        preset="unknown",
        color_scheme="  ",
        band_count=10_000,
        min_freq_hz=float("nan"),
        max_freq_hz=30,
        attack_ms=-5,
        release_ms=99_999,
    ).normalized()
    assert config.enabled is True
    assert config.preset == DEFAULT_VISUALIZER_PRESET
    assert config.color_scheme == "default"
    assert config.band_count == 256
    assert config.min_freq_hz == 40.0
    assert config.max_freq_hz >= config.min_freq_hz * 2
    assert config.attack_ms == 0
    assert config.release_ms == 2000


def test_config_dict_round_trip_keeps_every_preset() -> None:
    assert len(VISUALIZER_PRESETS) == 10
    for preset in VISUALIZER_PRESETS:
        variant = variants_for(preset)[-1]
        config = AudioVisualizerConfig(enabled=True, preset=preset, color_scheme="ruby", variant=variant,
                                       show_background=False, intensity=1.75, band_count=96,
                                       min_freq_hz=60, max_freq_hz=12_000, attack_ms=5, release_ms=300)
        assert audio_visualizer_from_dict(audio_visualizer_to_dict(config)) == config


def test_unknown_scheme_and_variant_fall_back_to_defaults() -> None:
    config = AudioVisualizerConfig(color_scheme="fire", variant="spiral", intensity=99).normalized()
    assert config.color_scheme == "default"
    assert config.variant == "default"
    assert config.intensity == INTENSITY_MAX
    # 形态属于预设：别的预设的形态名不能借用。
    assert AudioVisualizerConfig(preset="dot_wave", variant="linear_bands").normalized().variant == "default"
    assert AudioVisualizerConfig(preset="neon_ring", variant="linear_bands").normalized().variant == "linear_bands"


def test_config_from_dict_tolerates_garbage() -> None:
    assert audio_visualizer_from_dict(None) == AudioVisualizerConfig()
    restored = audio_visualizer_from_dict({"enabled": "yes", "band_count": "abc", "preset": 3})
    assert restored.enabled is False
    assert restored.band_count == AudioVisualizerConfig().band_count
    assert restored.preset == DEFAULT_VISUALIZER_PRESET


def test_meter_is_saved_and_only_matters_to_the_pulse_shapes() -> None:
    config = AudioVisualizerConfig(enabled=True, preset="hud_radar", variant="pulse", meter="6/8")
    assert audio_visualizer_from_dict(audio_visualizer_to_dict(config)) == config
    assert audio_visualizer_from_dict({"enabled": True}).meter == "auto"
    assert AudioVisualizerConfig(meter="5/4").normalized().meter == "auto"
    assert config.analysis_params().meter == "6/8"
    # 其他形态不画小节，换拍号不必重新分析。
    assert replace(config, variant="default").analysis_params().meter == "auto"


def test_analysis_params_follow_normalized_config() -> None:
    params = AudioVisualizerConfig(band_count=3, release_ms=50).analysis_params()
    assert params.band_count == 8
    assert params.release_ms == 50


def test_project_round_trip_and_omitted_key(tmp_path: Path) -> None:
    options = dict(screen={}, selected_scheme_key="", output={})
    empty = SubtitleProjectDocument().to_project_data(**options)
    assert "audio_visualizer" not in empty
    assert ProjectLoadPlan.from_data(empty).audio_visualizer is None

    config = AudioVisualizerConfig(enabled=True, preset="hud_radar", band_count=48)
    document = SubtitleProjectDocument(audio_visualizer=config)
    path = tmp_path / "可视化.yurika"
    save_render_project(path, document.to_project_data(**options))
    data = load_render_project(path)
    assert ProjectLoadPlan.from_data(data).audio_visualizer == config


def test_project_moves_layer_files_and_does_not_restore_removed_settings(tmp_path):
    from krok_helper.subtitle_render.domain.audio_visualizer import new_visualizer_config
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming

    options = dict(screen={}, selected_scheme_key="", output={})
    plain = replace(new_visualizer_config(), enabled=True)
    picture = ImageElement(path=str(tmp_path / "图.png"))
    Path(picture.path).write_bytes(b"art")
    parts = plain.elements.insert(picture, 2).with_timing("spectrum", LayerTiming(show_mode="tail"))
    config = replace(plain, elements=parts)
    document = SubtitleProjectDocument(audio_visualizer=config)
    path = tmp_path / "图层.yurika"
    save_render_project(path, document.to_project_data(**options))
    assert ProjectLoadPlan.from_data(load_render_project(path)).audio_visualizer == config
    dest = tmp_path / "moved"
    dest.mkdir()
    Path(picture.path).rename(dest / "图.png")
    moved = path.rename(dest / path.name)
    loaded = load_render_project(moved)
    restored = ProjectLoadPlan.from_data(loaded).audio_visualizer
    assert restored.elements.part(picture.key).path == str(dest / "图.png")
    document.preserved_project_data = loaded
    document.audio_visualizer = plain
    save_render_project(moved, document.to_project_data(**options))
    assert ProjectLoadPlan.from_data(load_render_project(moved)).audio_visualizer == plain


def test_project_save_preserves_future_visualizer_fields() -> None:
    options = dict(screen={}, selected_scheme_key="", output={})
    document = SubtitleProjectDocument(audio_visualizer=AudioVisualizerConfig(enabled=True))
    document.preserved_project_data = {"audio_visualizer": {"enabled": False, "future_knob": 3}}
    saved = document.to_project_data(**options)
    assert saved["audio_visualizer"]["enabled"] is True
    assert saved["audio_visualizer"]["future_knob"] == 3


# --------------------------------------------------------------------------- 特征分析


def test_frame_count_covers_whole_audio() -> None:
    assert frame_count_for(0, SAMPLE_RATE) == 1
    assert frame_count_for(SAMPLE_RATE + 1, SAMPLE_RATE) == ANALYSIS_RATE + 1
    features = analyze_samples(_sine(440, 0.5), SAMPLE_RATE, VisualizerAnalysisParams())
    assert features.frame_count == frame_count_for(int(SAMPLE_RATE * 0.5), SAMPLE_RATE)
    assert features.duration_ms == 500


@pytest.mark.parametrize("extra", [1, 399, 401, 4097])
def test_lengths_between_frame_centers_are_analyzed(extra: int) -> None:
    samples = np.concatenate([_sine(440, 0.25), np.full(extra, 0.1, np.float32)])
    features = analyze_samples(samples, SAMPLE_RATE, VisualizerAnalysisParams())
    assert features.frame_count == frame_count_for(samples.size, SAMPLE_RATE)
    assert (features.frame_count - 1) / ANALYSIS_RATE >= (samples.size - 1) / SAMPLE_RATE


@pytest.mark.parametrize("freq", [80.0, 440.0, 1000.0, 5000.0])
def test_sine_energy_lands_in_its_band(freq: float) -> None:
    params = VisualizerAnalysisParams(attack_ms=0, release_ms=0)
    features = analyze_samples(_sine(freq, 1.0), SAMPLE_RATE, params)
    edges = features.band_edges_hz
    expected = int(np.searchsorted(edges, freq, side="right") - 1)
    middle = features.bands[features.frame_count // 2]
    assert abs(int(np.argmax(middle)) - expected) <= 1
    assert middle.max() > 0.9


@pytest.mark.parametrize("freq", [40.0, 130.0, 330.0, 1200.0])
@pytest.mark.parametrize("sample_rate", [8000, SAMPLE_RATE])
def test_linear_spectrum_peaks_at_the_tone(freq: float, sample_rate: int) -> None:
    times = np.arange(sample_rate) / sample_rate
    tone = (0.5 * np.sin(2 * np.pi * freq * times)).astype(np.float32)
    features = analyze_samples(tone, sample_rate, VisualizerAnalysisParams())
    middle = features.spectrum[len(features.spectrum) // 2]
    assert abs(features.spectrum_hz[int(np.argmax(middle))] - freq) <= 10.0
    assert middle.max() > 0.9
    # 离开这个音 30 Hz 以上就落回底部，相邻音高才能各自成峰。
    assert middle[np.abs(features.spectrum_hz - freq) > 30.0].max() < 0.05


def test_linear_spectrum_has_no_aliases_of_high_tones() -> None:
    loud = _sine(5900.0, 1.0) + _sine(200.0, 1.0, 0.1)
    features = analyze_samples(loud, SAMPLE_RATE, VisualizerAnalysisParams())
    middle = features.spectrum[len(features.spectrum) // 2]
    assert abs(features.spectrum_hz[int(np.argmax(middle))] - 200.0) <= 3.0
    assert middle[features.spectrum_hz < 170.0].max() < 0.1


@pytest.mark.parametrize("freq", [440, 5200])
def test_snap_spectrum_peaks_at_the_tone_and_follows_its_start(freq: int) -> None:
    samples = _sine(freq, 2.0, 0.5)
    samples[: SAMPLE_RATE] = 0.0
    features = analyze_samples(samples, SAMPLE_RATE, VisualizerAnalysisParams())
    row = features.snap[int(1.5 * features.snap_rate)]
    assert abs(features.snap_hz[int(np.argmax(row))] - freq) <= 50.0
    # 窗口只有 100 毫秒：起音前后各 60 毫秒就已经分明。
    tone = features.snap[:, int(np.argmax(row))]
    assert tone[int(0.94 * features.snap_rate)] < 0.02
    assert tone[int(1.06 * features.snap_rate)] > 0.95


def test_amplitude_follows_the_loudness_linearly() -> None:
    quiet, loud = _sine(440.0, 1.0, amplitude=0.2), _sine(440.0, 1.0, amplitude=0.8)
    samples = np.concatenate([np.zeros(SAMPLE_RATE, np.float32), quiet, loud])
    features = analyze_samples(samples, SAMPLE_RATE, VisualizerAnalysisParams())
    at = lambda seconds: float(features.amplitude[int(seconds * features.rate)])  # noqa: E731
    assert at(0.5) == 0.0
    assert at(1.5) == pytest.approx(0.25, abs=0.01)
    assert at(2.5) == pytest.approx(1.0, abs=0.01)
    assert at(0.96) < 0.01
    assert at(1.04) > 0.22
    assert float(features.amplitude.max()) <= 1.0


def test_silence_stays_dark() -> None:
    features = analyze_samples(np.zeros(SAMPLE_RATE, np.float32), SAMPLE_RATE, VisualizerAnalysisParams())
    assert float(features.bands.max()) == 0.0
    assert float(features.level.max()) == 0.0
    assert float(features.beat.max()) == 0.0
    assert float(np.abs(features.waveform).max()) == 0.0
    assert float(features.spectrum.max()) == 0.0
    assert float(features.snap.max()) == 0.0
    assert features.beats.shape == (0, 3) and float(features.energy.max()) == 0.0


def test_beats_are_detected_on_kicks() -> None:
    times = [0.5, 1.0, 1.5, 2.0, 2.5]
    features = analyze_samples(_kicks(times, 3.0), SAMPLE_RATE, VisualizerAnalysisParams())
    detected = np.nonzero(features.beat > 0)[0] / ANALYSIS_RATE
    assert len(detected) == len(times)
    assert np.all(np.abs(detected - np.array(times)) < 0.05)
    first = int(round(times[0] * ANALYSIS_RATE))
    assert features.pulse[first + 6] < features.pulse[first]
    assert features.low[first + 2] > features.low[first - 12]


def test_beat_grid_keeps_time_through_a_missing_kick() -> None:
    kicks = [0.5 * index for index in range(1, 16) if index != 8]
    features = analyze_samples(_kicks(kicks, 8.0) + _sine(440, 8.0, 0.2), SAMPLE_RATE, VisualizerAnalysisParams())
    times, strength, bar = features.beats.T
    gaps = np.diff(times)
    assert np.all(np.abs(gaps - 0.5) < 0.04)
    assert np.all(np.abs(times - np.rint(times * 2) / 2) < 0.04)
    skipped = int(np.argmin(np.abs(times - 4.0)))
    assert strength[skipped] < strength[skipped - 1] and strength[skipped] < strength[skipped + 1]
    assert set(np.diff(np.nonzero(bar)[0])) == {4}


def _song(per_bar: int, beat: float, bars: int, division: int = 2) -> np.ndarray:
    """每小节首拍底鼓重、换一个响满整小节的和弦，其余拍较轻；每拍再分 ``division`` 个短促的高音。"""
    out = np.zeros(int((bars * per_bar * beat + 1) * SAMPLE_RATE), np.float32)

    def put(at: float, freq: float, seconds: float, amplitude: float) -> None:
        t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
        start = int(at * SAMPLE_RATE)
        out[start:start + t.size] += (amplitude * np.sin(2 * np.pi * freq * t) * np.exp(-t * 6 / seconds)).astype(np.float32)

    for index in range(bars * per_bar):
        at, first = 0.25 + index * beat, index % per_bar == 0
        put(at, 60, 0.18, 0.6 if first else 0.2)
        root = (220, 262, 196, 294)[index // per_bar % 4]
        for ratio in (1.0, 1.26, 1.5) if first else ():
            put(at, root * ratio, per_bar * beat, 0.1)
        put(at, root / 2, beat * 0.8, 0.2 if first else 0.1)
        for part in range(division):
            put(at + part * beat / division, 5_000, 0.03, 0.12)
    return out


def test_fast_syncopated_song_is_not_counted_in_beats_and_a_half() -> None:
    """快歌的重音常按三、三、二个八分音符排，一拍半处也很像；拍距仍应是一拍。"""
    beat, eighths = 60 / 187, 187 * 24 // 30
    out = np.zeros(int((eighths * beat / 2 + 1) * SAMPLE_RATE), np.float32)
    rng = np.random.default_rng(3)
    for index in range(eighths):
        start, place = int((0.25 + index * beat / 2) * SAMPLE_RATE), index % 16
        t = np.arange(int(0.12 * SAMPLE_RATE)) / SAMPLE_RATE
        accent = 0.6 if place in (0, 3, 6, 9, 12, 14) else 0.0
        snare = 0.25 if place % 4 == 2 else 0.05
        out[start:start + t.size] += (accent * np.sin(2 * np.pi * 60 * t) * np.exp(-t * 30)
                                      + snare * rng.standard_normal(t.size) * np.exp(-t * 40)).astype(np.float32)
    beats = analyze_samples(out, SAMPLE_RATE, VisualizerAnalysisParams()).beats
    assert np.median(np.diff(beats[:, 0])) == pytest.approx(beat, abs=0.015)


@pytest.mark.parametrize(("meter", "per_bar", "beat", "division", "expected"), [
    ("auto", 4, 0.5, 2, 4), ("auto", 3, 0.5, 2, 3), ("3/4", 3, 1 / 3, 2, 3), ("2/4", 2, 0.5, 2, 2), ("6/8", 2, 0.9, 3, 2),
])
def test_bars_follow_the_meter(meter, per_bar, beat, division, expected) -> None:
    song = _song(per_bar, beat, bars=int(24 / (per_bar * beat)), division=division)
    beats = analyze_samples(song, SAMPLE_RATE, VisualizerAnalysisParams(meter=meter)).beats
    assert np.median(np.diff(beats[:, 0])) == pytest.approx(beat, abs=0.02)
    bars = np.nonzero(beats[:, 2])[0]
    assert set(np.diff(bars)) == {expected}
    into = (beats[bars, 0] - 0.25) / (per_bar * beat)
    assert np.abs(into - np.rint(into)).max() < 0.08  # 强拍落在真正的小节首拍


def test_bars_stay_in_step_across_a_pause() -> None:
    song = _song(4, 0.5, bars=14)
    song[int(10.2 * SAMPLE_RATE):int(13.7 * SAMPLE_RATE)] = 0.0  # 停七拍，不是整数小节
    beats = analyze_samples(song, SAMPLE_RATE, VisualizerAnalysisParams(meter="4/4")).beats
    assert np.diff(beats[:, 0]).max() > 2.0
    into = (beats[beats[:, 2] > 0, 0] - 0.25) / 2.0
    assert np.abs(into - np.rint(into)).max() < 0.08


def test_section_energy_separates_quiet_and_loud_passages() -> None:
    signal = np.concatenate([_sine(220, 8.0, 0.05), _sine(220, 8.0, 0.8)])
    energy = analyze_samples(signal, SAMPLE_RATE, VisualizerAnalysisParams()).energy
    assert energy[4 * ANALYSIS_RATE] == 0.0 and energy[12 * ANALYSIS_RATE] == 1.0


def test_level_integral_is_monotonic_double_precision() -> None:
    features = analyze_samples(_sine(220, 2.0), SAMPLE_RATE, VisualizerAnalysisParams())
    assert features.level_integral.dtype == np.float64
    assert np.all(np.diff(features.level_integral) >= 0)
    assert features.level_integral[-1] == pytest.approx(features.level.astype(np.float64).sum() / ANALYSIS_RATE)


def test_waveform_tracks_signal_sign() -> None:
    features = analyze_samples(np.full(SAMPLE_RATE, 0.25, np.float32), SAMPLE_RATE, VisualizerAnalysisParams())
    middle = features.waveform[features.frame_count // 2]
    assert np.all(middle > 0.99)


def test_smoothing_rises_faster_than_it_falls() -> None:
    step = np.r_[np.zeros(10), np.ones(30), np.zeros(30)].astype(np.float32)
    smoothed = smooth_attack_release(step, attack_ms=10, release_ms=200, rate=ANALYSIS_RATE)
    assert smoothed[12] > 0.5
    assert smoothed[45] > 0.5
    unsmoothed = smooth_attack_release(step, attack_ms=0, release_ms=0, rate=ANALYSIS_RATE)
    np.testing.assert_array_equal(unsmoothed, step)


def test_analysis_is_deterministic() -> None:
    signal = _kicks([0.3, 0.9], 1.2) + _sine(700, 1.2, 0.2)
    first = encode_features(analyze_samples(signal, SAMPLE_RATE, VisualizerAnalysisParams()))
    second = encode_features(analyze_samples(signal.copy(), SAMPLE_RATE, VisualizerAnalysisParams()))
    assert first == second


# --------------------------------------------------------------------------- 特征文件


def test_feature_file_round_trip(tmp_path: Path) -> None:
    params = VisualizerAnalysisParams(band_count=32)
    features = analyze_samples(_kicks([0.5, 1.0, 1.5], 2.2) + _sine(1500, 2.2, 0.3), SAMPLE_RATE, params)
    assert len(features.beats) >= 3
    data = encode_features(features)
    restored = decode_features(data, params)
    assert restored.frame_count == features.frame_count
    np.testing.assert_allclose(restored.bands, features.bands, atol=1 / 65535)
    np.testing.assert_allclose(restored.pulse, features.pulse, atol=1 / 65535)
    np.testing.assert_allclose(restored.waveform, features.waveform, atol=1 / 32767)
    np.testing.assert_array_equal(restored.level_integral, features.level_integral)
    assert restored.spectrum_rate == features.spectrum_rate
    np.testing.assert_allclose(restored.spectrum_hz, features.spectrum_hz)
    np.testing.assert_allclose(restored.spectrum_peaks, features.spectrum_peaks)
    np.testing.assert_allclose(restored.spectrum, features.spectrum, atol=1 / 65535)
    assert restored.snap_rate == features.snap_rate
    np.testing.assert_allclose(restored.snap_hz, features.snap_hz)
    np.testing.assert_allclose(restored.snap_peaks, features.snap_peaks)
    np.testing.assert_allclose(restored.snap, features.snap, atol=1 / 65535)
    np.testing.assert_allclose(restored.amplitude, features.amplitude, atol=1 / 65535)
    np.testing.assert_allclose(restored.energy, features.energy, atol=1 / 65535)
    np.testing.assert_array_equal(restored.beats, features.beats)
    path = tmp_path / "a.lkvz"
    path.write_bytes(data)
    header = read_feature_header(path)
    assert header["frame_count"] == features.frame_count
    assert header["band_count"] == 32
    assert header["rate"] == ANALYSIS_RATE


def test_feature_file_rejects_corruption() -> None:
    data = encode_features(analyze_samples(_sine(300, 0.2), SAMPLE_RATE, VisualizerAnalysisParams()))
    with pytest.raises(FeatureFileError):
        decode_features(data[:-1])
    with pytest.raises(FeatureFileError):
        decode_features(b"XXXX" + data[4:])
    with pytest.raises(FeatureFileError):
        decode_features(data[:8])
    with pytest.raises(FeatureFileError):
        decode_features(data + b"\0" * 12)


# --------------------------------------------------------------------------- 缓存


class _CountingDecoder:
    def __init__(self, samples: np.ndarray) -> None:
        self.samples = samples
        self.calls = 0

    def __call__(self, path: Path, sample_rate: int) -> np.ndarray:
        assert sample_rate == SAMPLE_RATE
        self.calls += 1
        return self.samples


def test_cache_hits_by_content_and_invalidates_on_change(tmp_path: Path) -> None:
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"first")
    moved = tmp_path / "copy" / "renamed.flac"
    moved.parent.mkdir()
    moved.write_bytes(b"first")
    decoder = _CountingDecoder(_sine(440, 0.3))
    cache = tmp_path / "cache"
    params = VisualizerAnalysisParams()

    first = load_or_analyze(audio, params, decoder=decoder, cache_dir=cache)
    assert decoder.calls == 1
    assert first.sha256 == file_sha256(first.path)
    assert first.band_count == params.band_count
    assert load_or_analyze(moved, params, decoder=decoder, cache_dir=cache) == first
    assert decoder.calls == 1

    load_or_analyze(audio, VisualizerAnalysisParams(band_count=32), decoder=decoder, cache_dir=cache)
    assert decoder.calls == 2
    audio.write_bytes(b"second")
    load_or_analyze(audio, params, decoder=decoder, cache_dir=cache)
    assert decoder.calls == 3


def test_cache_regenerates_corrupt_file(tmp_path: Path) -> None:
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"x")
    decoder = _CountingDecoder(_sine(440, 0.3))
    first = load_or_analyze(audio, VisualizerAnalysisParams(), decoder=decoder, cache_dir=tmp_path)
    first.path.write_bytes(b"broken")
    again = load_or_analyze(audio, VisualizerAnalysisParams(), decoder=decoder, cache_dir=tmp_path)
    assert decoder.calls == 2
    assert again.sha256 == first.sha256
    assert not list(tmp_path.glob("*.tmp"))


def test_cache_accepts_the_same_file_written_by_another_process(tmp_path: Path, monkeypatch) -> None:
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"x")
    decoder = _CountingDecoder(_sine(440, 0.3))

    def replace_loses_the_race(source, target) -> None:
        Path(target).write_bytes(Path(source).read_bytes())
        raise PermissionError(5, "in use")

    monkeypatch.setattr(os, "replace", replace_loses_the_race)
    found = load_or_analyze(audio, VisualizerAnalysisParams(), decoder=decoder, cache_dir=tmp_path)
    assert found.sha256 == file_sha256(found.path)
    assert not list(tmp_path.glob("*.tmp"))


def _aged_feature_file(directory: Path, name: str, days: float, size: int = 100, suffix: str = ".lkvz") -> Path:
    path = directory / f"{name * 64}{suffix}"
    path.write_bytes(b"\0" * size)
    used = time.time() - days * 86_400
    os.utime(path, (used, used))
    return path


def test_cache_prune_removes_the_longest_unused_first(tmp_path: Path) -> None:
    oldest, older, old = (_aged_feature_file(tmp_path, name, days) for name, days in (("a", 9), ("b", 5), ("c", 3)))
    prune_cache(tmp_path, max_bytes=300)
    assert oldest.exists() and older.exists() and old.exists()
    prune_cache(tmp_path, max_bytes=250)
    assert not oldest.exists() and older.exists() and old.exists()


def test_cache_prune_keeps_recent_files_and_everything_it_did_not_write(tmp_path: Path) -> None:
    recent = _aged_feature_file(tmp_path, "a", 0.5)
    stale = _aged_feature_file(tmp_path, "b", 2)
    abandoned = _aged_feature_file(tmp_path, "c", 2, suffix="xyz.tmp")
    writing = _aged_feature_file(tmp_path, "d", 0, suffix="xyz.tmp")
    foreign = [tmp_path / "preview-sample-v1.txt", tmp_path / "mine.lkvz"]
    for path in foreign:
        path.write_bytes(b"\0" * 100)
        os.utime(path, (0, 0))
    prune_cache(tmp_path, max_bytes=0)
    assert not stale.exists() and not abandoned.exists()
    assert recent.exists() and writing.exists() and all(path.exists() for path in foreign)


def test_cache_prune_removes_abandoned_temporaries_below_the_limit(tmp_path: Path) -> None:
    kept = _aged_feature_file(tmp_path, "a", 9)
    abandoned = _aged_feature_file(tmp_path, "b", 2, suffix="xyz.tmp")
    prune_cache(tmp_path)
    assert kept.exists() and not abandoned.exists()


def test_new_analysis_prunes_but_spares_files_of_open_projects(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(visualizer_cache.prune_cache, "__kwdefaults__", {"max_bytes": 0, "keep_seconds": 86_400})
    decoder = _CountingDecoder(_sine(440, 0.3))
    song = tmp_path / "song.wav"
    song.write_bytes(b"open project")
    cache = tmp_path / "cache"
    opened = load_or_analyze(song, VisualizerAnalysisParams(), decoder=decoder, cache_dir=cache)
    os.utime(opened.path, (0, 0))
    unused = _aged_feature_file(cache, "a", 40)
    song.write_bytes(b"another song")
    added = load_or_analyze(song, VisualizerAnalysisParams(), decoder=decoder, cache_dir=cache)
    assert opened.path.exists() and added.path.exists() and not unused.exists()


def test_cache_hit_counts_as_use(tmp_path: Path) -> None:
    song = tmp_path / "song.wav"
    song.write_bytes(b"x")
    decoder = _CountingDecoder(_sine(440, 0.3))
    first = load_or_analyze(song, VisualizerAnalysisParams(), decoder=decoder, cache_dir=tmp_path)
    os.utime(first.path, (0, 0))
    assert load_or_analyze(song, VisualizerAnalysisParams(), decoder=decoder, cache_dir=tmp_path) == first
    assert decoder.calls == 1 and time.time() - first.path.stat().st_mtime < 60


def test_cache_prune_never_breaks_the_analysis(tmp_path: Path, monkeypatch) -> None:
    locked = _aged_feature_file(tmp_path, "a", 9)
    removable = _aged_feature_file(tmp_path, "b", 5)
    unlink = Path.unlink

    def refuse(self, *args, **kwargs) -> None:
        if self == locked:
            raise PermissionError(5, "in use")
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)
    prune_cache(tmp_path, max_bytes=0)
    assert locked.exists() and not removable.exists()
    prune_cache(tmp_path / "missing", max_bytes=0)


def test_cache_reports_missing_or_silent_audio(tmp_path: Path) -> None:
    with pytest.raises(ProcessingError):
        load_or_analyze(tmp_path / "missing.wav", VisualizerAnalysisParams(),
                        decoder=_CountingDecoder(_sine(1, 0.1)), cache_dir=tmp_path)
    audio = tmp_path / "empty.wav"
    audio.write_bytes(b"y")
    with pytest.raises(ProcessingError):
        load_or_analyze(audio, VisualizerAnalysisParams(),
                        decoder=_CountingDecoder(np.zeros(0, np.float32)), cache_dir=tmp_path)


def test_cache_key_depends_on_every_analysis_param() -> None:
    base = VisualizerAnalysisParams()
    keys = {
        feature_cache_key("abc", params)
        for params in (
            base,
            VisualizerAnalysisParams(band_count=65),
            VisualizerAnalysisParams(min_freq_hz=41),
            VisualizerAnalysisParams(max_freq_hz=15_000),
            VisualizerAnalysisParams(attack_ms=16),
            VisualizerAnalysisParams(release_ms=181),
            VisualizerAnalysisParams(meter="3/4"),
        )
    }
    assert len(keys) == 7
    assert feature_cache_key("abd", base) not in keys


def test_decode_command_reads_first_audio_stream_as_mono_float() -> None:
    command = decode_command("ffmpeg", Path("clip.mp4"), SAMPLE_RATE)
    assert command[command.index("-map") + 1] == "0:a:0"
    assert command[command.index("-ac") + 1] == "1"
    assert command[command.index("-ar") + 1] == str(SAMPLE_RATE)
    assert command[command.index("-f") + 1] == "f32le"


# --------------------------------------------------------------------------- P2：场景描述与导出


def _feature_file(tmp_path: Path, seconds: float = 3.0, config: AudioVisualizerConfig | None = None
                  ) -> "VisualizerFeatureFile":
    """一段 3 秒的合成音频：1 秒静音后接带鼓点的正弦。"""
    rate = 48_000
    t = np.arange(int(seconds * rate)) / rate
    samples = np.where(t >= 1.0, 0.5 * np.sin(2 * np.pi * 220 * t), 0.0)
    for kick in (1.5, 2.0, 2.5):
        window = (t >= kick) & (t < kick + 0.08)
        samples[window] += 0.9 * np.sin(2 * np.pi * 55 * (t[window] - kick)) * np.exp(-(t[window] - kick) * 40)
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"synthetic")
    return load_or_analyze(audio, (config or AudioVisualizerConfig()).analysis_params(),
                           decoder=lambda _path, _sr: samples.astype(np.float32),
                           cache_dir=tmp_path / "cache")


def _scene(tmp_path: Path, **config) -> VisualizerScene:
    settings = dict(enabled=True) | config
    features = _feature_file(tmp_path, config=AudioVisualizerConfig(**settings))
    return VisualizerScene(AudioVisualizerConfig(**settings).normalized(), features, start_ms=0,
                           end_ms=features.duration_ms)


def test_scene_ir_describes_preset_window_and_feature_file(tmp_path) -> None:
    scene = _scene(tmp_path, variant="linear_bands", color_scheme="gold", show_background=False, intensity=1.5)
    ir = scene.to_ir()
    assert ir["schema"] == 1
    assert (ir["preset"], ir["variant"], ir["color_scheme"]) == ("neon_ring", "linear_bands", "gold")
    assert ir["show_background"] is False and ir["intensity"] == 1.5
    assert (ir["start_ms"], ir["end_ms"]) == (0, scene.features.duration_ms)
    feature = ir["features"]
    assert Path(feature["path"]) == scene.features.path and len(feature["sha256"]) == 64
    assert (feature["frames"], feature["bands"], feature["rate"]) == (
        scene.features.frame_count, scene.features.band_count, scene.features.rate)


def test_prepared_window_follows_pre_roll_and_ends_with_the_audio(tmp_path) -> None:
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"synthetic")
    samples = np.zeros(48_000 * 2, dtype=np.float32)
    samples[::100] = 0.5
    config = AudioVisualizerConfig(enabled=True)

    def prepare(**window):
        return prepare_visualizer_scene(config, audio, decoder=lambda _p, _sr: samples, cache_dir=tmp_path, **window)

    scene = prepare(start_ms=3_000)
    assert (scene.start_ms, scene.end_ms) == (3_000, 5_000)
    assert prepare(start_ms=3_000, end_ms=4_000).end_ms == 4_000
    assert prepare(start_ms=0, end_ms=60_000).end_ms == 2_000
    assert prepare_visualizer_scene(AudioVisualizerConfig(enabled=False), audio, start_ms=0) is None


def test_unimplemented_presets_and_missing_audio_are_refused(tmp_path, monkeypatch) -> None:
    from krok_helper.subtitle_render.engine.visualizer import scene

    monkeypatch.setattr(scene, "IMPLEMENTED_PRESETS", IMPLEMENTED_PRESETS - {"audio_tunnel"})
    with pytest.raises(ProcessingError, match="还没有实现"):
        prepare_visualizer_scene(AudioVisualizerConfig(enabled=True, preset="audio_tunnel"), tmp_path / "a.wav",
                                 start_ms=0, decoder=lambda _p, _sr: np.zeros(10, dtype=np.float32))
    with pytest.raises(ProcessingError, match="需要音频"):
        prepare_visualizer_scene(AudioVisualizerConfig(enabled=True), None, start_ms=0,
                                 decoder=lambda _p, _sr: np.zeros(10, dtype=np.float32))


def test_visualizer_prefers_independent_audio_over_a_video_background(tmp_path) -> None:
    video, song = tmp_path / "bg.mp4", tmp_path / "song.wav"
    assert visualizer_audio_path(BackgroundSource(kind="video", path=str(video)), video, None) == video
    assert visualizer_audio_path(BackgroundSource(kind="video", path=str(video)), video, song) == song
    assert visualizer_audio_path(BackgroundSource(kind="solid"), None, song) == song
    assert visualizer_audio_path(BackgroundSource(kind="image", path="a.png"), None, song) == song
    assert visualizer_audio_path(BackgroundSource(kind="solid"), None, None) is None


def test_skia_ir_carries_the_visualizer_under_the_subtitles(monkeypatch) -> None:
    from krok_helper.subtitle_render.engine.render import skia_ir

    monkeypatch.setattr(skia_ir, "_build_skia_render_ir", lambda *_a, **_k: {"track": {}, "skia_layout": {}})
    built = skia_ir.build_skia_render_ir(None, None, measure=None, resolve_font=None,
                                         audio_visualizer={"schema": 1, "preset": "neon_ring"})
    assert built["audio_visualizer"] == {"schema": 1, "preset": "neon_ring"}
    plain = skia_ir.build_skia_render_ir(None, None, measure=None, resolve_font=None)
    assert "audio_visualizer" not in plain


def _export_inputs(tmp_path: Path, **changes) -> ExportJobInputs:
    values = dict(
        track=None, style=Style(), background_video_path=None,
        background_source=BackgroundSource(kind="solid", color="#000000"), audio_path=tmp_path / "song.wav",
        output_directory=str(tmp_path), output_name="viz", default_output_name="viz", extra_tracks=(),
        width=1920, height=1080, fps=60, duration_ms=5_000, include_audio=True, encoder_mode="cpu", crf=18,
        preset="medium", codec="h264", gpu_export_enabled=True,
    )
    return ExportJobInputs(**(values | changes))


def test_export_without_subtitles_needs_an_enabled_visualizer(tmp_path, monkeypatch) -> None:
    from krok_helper.subtitle_render.engine.visualizer import scene

    monkeypatch.setattr(scene, "IMPLEMENTED_PRESETS", IMPLEMENTED_PRESETS - {"hud_radar"})
    (tmp_path / "song.wav").write_bytes(b"audio")
    with pytest.raises(ProcessingError, match="请先加载字幕文件"):
        ExportJobController.build(_export_inputs(tmp_path))
    with pytest.raises(ProcessingError, match="请先加载字幕文件"):
        ExportJobController.build(_export_inputs(tmp_path, audio_visualizer=AudioVisualizerConfig(enabled=False)))
    with pytest.raises(ProcessingError, match="还没有实现"):
        ExportJobController.build(
            _export_inputs(tmp_path, audio_visualizer=AudioVisualizerConfig(enabled=True, preset="hud_radar")))
    job = ExportJobController.build(
        _export_inputs(tmp_path, audio_visualizer=AudioVisualizerConfig(enabled=True))).job
    assert job.track.lines == [] and job.audio_visualizer.enabled
    validate_render_job(job)
    with pytest.raises(ProcessingError, match="有效的字幕文件"):
        validate_render_job(replace(job, audio_visualizer=None))


@pytest.mark.parametrize("roll", [False, True])
def test_layer_windows_match_in_preview_worker_and_export_job(tmp_path, monkeypatch, roll):
    from types import SimpleNamespace
    from krok_helper import ffmpeg
    from krok_helper.subtitle_render.domain.audio_visualizer import MODE_ELEMENTS
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement, VisualizerElements
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming
    from krok_helper.subtitle_render.engine.renderer import _prepare_visualizer_ir
    from krok_helper.subtitle_render.engine.visualizer import scene
    from krok_helper.subtitle_render.frontend.main_window import _AudioVisualizerPrepareWorker

    features = SimpleNamespace(duration_ms=7000, rate=60, path=tmp_path / "cache", sha256="0" * 64,
                               frame_count=420, band_count=24)
    monkeypatch.setattr(scene, "load_or_analyze", lambda *args, **kwargs: features)
    monkeypatch.setattr(ffmpeg, "find_tool", lambda *_: "ffmpeg")
    (tmp_path / "song.wav").write_bytes(b"audio")
    picture = ImageElement(path=str(tmp_path / "removed.png"), enabled=False)
    parts = VisualizerElements().insert(picture).with_timing(
        "progress", LayerTiming(show_mode="tail", duration_ms=800))
    config = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS, elements=parts)
    job = ExportJobController.build(_export_inputs(tmp_path, audio_visualizer=config)).job
    plan = SimpleNamespace(active=roll, pre_ms=500, main_end_ms=4500)
    start, end = (500, 4500) if roll else (0, 5000)
    worker = _AudioVisualizerPrepareWorker(1, config=config, audio_path=job.audio_path, start_ms=start, end_ms=end)
    results = []
    worker.done.connect(lambda *args: results.append(args))
    worker.run()
    exported = _prepare_visualizer_ir(job, "ffmpeg", 5000, plan, lambda _: None)
    assert results == [(1, exported, None)]
    progress, spectrum = exported["elements"]["layers"]
    assert progress["windows"][0]["start_ms"] == end - 800
    assert spectrum["windows"][0]["start_ms"] == start
    enabled = parts.with_part(picture.key, replace(picture, enabled=True))
    with pytest.raises(ProcessingError, match="removed.png"):
        scene.prepare_visualizer_scene(replace(config, elements=enabled), job.audio_path, start_ms=start)


def test_disabled_visualizer_is_not_sent_with_the_export(tmp_path) -> None:
    lines = [TimingLine(chars=[TimingChar(text="a", start_ms=100)], end_ms=900)]
    job = ExportJobController.build(_export_inputs(
        tmp_path, track=TimingTrack(lines=lines), audio_visualizer=AudioVisualizerConfig(enabled=False))).job
    assert job.audio_visualizer is None


# --------------------------------------------------------------------------- P2：真 sidecar 绘制


@pytest.fixture
def binary(monkeypatch):
    path = os.environ.get("KROK_TEST_SKIA_SIDECAR")
    if not path:
        pytest.skip("Set KROK_TEST_SKIA_SIDECAR to the Skia sidecar executable")
    assert Path(path).is_file()
    monkeypatch.setenv("KROK_SUBTITLE_SKIA_RENDERER", path)
    return path


def _render(binary, ir, times, target="raster"):
    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess, SkiaSelection
    from test_subtitle_skia_protocol import collect

    QApplication.instance() or QApplication([])
    selection = SkiaSelection(target, "none", os.environ.get("KROK_SUBTITLE_SKIA_REQUIRE_HARDWARE", "1") != "0")
    with SkiaRendererProcess(binary, selection=selection) as process:
        process.configure(TimingTrack(), Style(), width=480, height=270, fps=60, duration_ms=4_000,
                          audio_visualizer=ir)
        frames, _ = collect(process, list(times))
    return frames


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_sidecar_draws_the_visualizer_only_inside_its_window(binary, tmp_path, target) -> None:
    scene = _scene(tmp_path)
    ir = dict(scene.to_ir(), start_ms=500, end_ms=3_400)
    before, inside, loud, after = _render(binary, ir, [100, 900, 2_600, 3_600], target)
    assert not before[..., 3].any() and not after[..., 3].any()
    # 预设背景铺满整个画面；有声段的频谱比静音段更亮。
    assert inside[..., 3].min() == 255 and loud[..., 3].min() == 255
    assert loud[..., :3].astype(int).sum() > inside[..., :3].astype(int).sum()


IMPLEMENTED_SHAPES = [(preset, variant) for preset in sorted(IMPLEMENTED_PRESETS) for variant in variants_for(preset)]


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), IMPLEMENTED_SHAPES)
def test_sidecar_draws_every_shape_over_a_transparent_layer(binary, tmp_path, preset, variant) -> None:
    ir = _scene(tmp_path, preset=preset, variant=variant, show_background=False).to_ir()
    frame = _render(binary, ir, [2_600])[0]
    alpha = frame[..., 3]
    # 预设背景会让整屏不透明；没有它时大片像素近乎透明（隧道的环会飞过四角，霓虹环底部有环境光）。
    assert (alpha < 16).mean() > 0.1 and alpha.max() > 200
    assert 0.002 < (alpha > 64).mean() < 0.5


@pytest.mark.real_skia
def test_sidecar_rejects_unknown_values_and_changed_feature_files(binary, tmp_path) -> None:
    from krok_helper.subtitle_render.native.sidecar import NativeRendererError
    from krok_helper.subtitle_render.native.skia_backend import SkiaSidecarOutdatedError

    ir = _scene(tmp_path).to_ir()
    with pytest.raises(SkiaSidecarOutdatedError):
        _render(binary, dict(ir, variant="spiral"), [900])
    changed = dict(ir, features=dict(ir["features"], sha256="0" * 64))
    with pytest.raises(NativeRendererError, match="特征文件"):
        _render(binary, changed, [900])


@pytest.mark.real_skia
@pytest.mark.parametrize("preset", sorted(IMPLEMENTED_PRESETS))
def test_sidecar_frames_depend_only_on_their_time(binary, tmp_path, preset) -> None:
    """粒子与镜头都由时间和特征推出：先画后面的帧再回头画，结果相同。"""
    ir = _scene(tmp_path, preset=preset).to_ir()
    first, later, again = _render(binary, ir, [2_600, 1_200, 2_600])
    assert np.array_equal(first, again)
    assert not np.array_equal(first, later)


@pytest.mark.real_skia
def test_pulse_shape_stays_flat_where_nothing_sounds(binary, tmp_path) -> None:
    """单音只让自己所在的位置凸起，其余频段贴着圆环。"""
    audio = tmp_path / "tone.wav"
    audio.write_bytes(b"tone")
    config = AudioVisualizerConfig(enabled=True, variant="pulse", show_background=False, show_progress=False)
    features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: _sine(300.0, 4.0),
                               cache_dir=tmp_path / "cache")
    ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
    alpha = _render(binary, ir, [3_000])[0][..., 3]
    rows, columns = np.mgrid[0:270, 0:480]
    radius, angle = np.hypot(rows - 135, columns - 240), np.degrees(np.arctan2(rows - 135, columns - 240))
    outside = (radius > 78) & (radius < 105)  # 圆环半径约 67，尖峰最高到 120 左右
    # 50–1900 Hz 从正上方按音高排到正下方：300 Hz 恰好在左右两侧的正中。
    sounding = outside & (np.minimum(np.abs(angle), 180 - np.abs(angle)) < 5)
    silent = outside & (np.minimum(np.abs(angle), 180 - np.abs(angle)) > 25)
    assert alpha[sounding].max() > 200
    assert (alpha[silent] > 120).mean() < 0.01


PULSE_SHAPES = [(preset, "pulse") for preset in
                ("led_equalizer", "neon_ring", "audio_tunnel", "particle_halo", "dot_wave", "hud_radar", "bar_ring")]
PULSE_SHAPES += [("star_clock", "default"), ("star_clock", "brass")]


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), PULSE_SHAPES)
def test_pulse_shapes_show_a_single_note_in_its_own_place(binary, tmp_path, preset, variant) -> None:
    """换一个音，亮起的位置跟着换；整幅画面大部分保持安静。"""
    frames = []
    for hz in (120.0, 1_500.0):
        audio = tmp_path / f"{hz:.0f}.wav"
        audio.write_bytes(str(hz).encode())  # 缓存按内容区分
        config = AudioVisualizerConfig(enabled=True, preset=preset, variant=variant, show_background=False,
                                       show_progress=False)
        features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr, hz=hz: _sine(hz, 4.0),
                                   cache_dir=tmp_path / "cache")
        ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
        frame = _render(binary, ir, [3_000])[0].astype(int)
        frames.append(frame[..., :3].max(axis=2) * frame[..., 3] // 255)  # 颜色未乘透明度
    low, high = frames
    assert ((low - high) > 60).sum() > 40  # 低音独有的亮处
    assert ((high - low) > 60).sum() > 40  # 高音独有的亮处
    assert (np.abs(low - high) > 60).mean() < 0.25


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), PULSE_SHAPES)
def test_pulse_shapes_depend_only_on_their_time(binary, tmp_path, preset, variant) -> None:
    ir = _scene(tmp_path, preset=preset, variant=variant).to_ir()
    first, later, again = _render(binary, ir, [2_600, 1_200, 2_600])
    assert np.array_equal(first, again)
    assert not np.array_equal(first, later)


@pytest.mark.real_skia
def test_bar_ring_raises_one_column_per_note_and_circles_it(binary, tmp_path) -> None:
    """单音只升起一根光柱；换音换一根，镜头绕行时光柱随之移动，其余的都贴着水面。"""
    def tallest(hz: float) -> list[tuple[int, int]]:
        audio = tmp_path / f"{hz:.0f}.wav"
        audio.write_bytes(str(hz).encode())
        config = AudioVisualizerConfig(enabled=True, preset="bar_ring", show_background=False, show_progress=False,
                                       show_decor=False)
        features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: _sine(hz, 4.0),
                                   cache_dir=tmp_path / "cache")
        ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
        spots = []
        for frame in _render(binary, ir, [1_000, 3_000]):
            lit = (frame[..., 3] > 200) & (frame[..., 1] > 205)  # 高柱偏青，矮柱是深蓝
            rows, columns = np.where(lit)
            assert rows.size > 30 and np.ptp(columns) < 70  # 只有一处
            spots.append((int(columns.mean()), int(rows.mean())))
        return spots

    low, high = tallest(200.0), tallest(700.0)
    assert np.hypot(low[0][0] - high[0][0], low[0][1] - high[0][1]) > 40
    for early, late in (low, high):
        assert np.hypot(early[0] - late[0], early[1] - late[1]) > 8


def test_scene_ir_splits_the_beat_only_in_six_eight(tmp_path) -> None:
    radar = dict(preset="hud_radar", variant="pulse")
    assert _scene(tmp_path, **radar, meter="6/8").to_ir()["beat_division"] == 3
    assert "beat_division" not in _scene(tmp_path, **radar, meter="3/4").to_ir()
    assert "beat_division" not in _scene(tmp_path, preset="hud_radar", meter="6/8").to_ir()
    assert _scene(tmp_path, preset="audio_tunnel", variant="on_beat", meter="6/8").to_ir()["beat_division"] == 3
    assert _scene(tmp_path, preset="star_clock", meter="6/8").config.analysis_params().meter == "6/8"


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), [("audio_tunnel", "on_beat"), ("audio_tunnel", "pulse"),
                                                 ("star_clock", "default"), ("star_clock", "brass")])
def test_picture_is_divided_as_the_song_is_counted(binary, tmp_path, preset, variant) -> None:
    """同样的鼓点按不同拍号数，隧道与钟表的画面就不同；默认的圆环隧道不看拍号。"""
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"meter")
    samples = _song(4, 0.5, bars=5)
    frames = {}
    for shape in ((preset, variant), ("audio_tunnel", "default")):
        for meter in ("4/4", "3/4", "2/4"):
            config = AudioVisualizerConfig(enabled=True, preset=shape[0], variant=shape[1], meter=meter,
                                           show_progress=False)
            features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: samples,
                                       cache_dir=tmp_path / "cache")
            ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
            frames[shape, meter] = _render(binary, ir, [3_400])[0].astype(int)
    for first, second in (("4/4", "3/4"), ("3/4", "2/4"), ("4/4", "2/4")):
        assert (np.abs(frames[(preset, variant), first] - frames[(preset, variant), second]).max(axis=2) > 60).sum() > 150
        assert np.array_equal(frames[("audio_tunnel", "default"), first], frames[("audio_tunnel", "default"), second])


@pytest.mark.real_skia
def test_tunnel_on_the_beat_flares_and_depends_only_on_its_time(binary, tmp_path) -> None:
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"beat")
    config = AudioVisualizerConfig(enabled=True, preset="audio_tunnel", variant="on_beat", meter="4/4",
                                   show_progress=False)
    features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: _song(4, 0.5, bars=5),
                               cache_dir=tmp_path / "cache")
    ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
    before, on, again = _render(binary, ir, [2_210, 2_310, 2_210])  # 第二小节首拍在 2.25 秒
    assert np.array_equal(before, again)
    middle = np.s_[60:210, 160:320]
    assert on[middle][..., :3].mean() > 1.1 * before[middle][..., :3].mean()


@pytest.mark.real_skia
def test_hexagon_tunnel_leaves_no_hole_in_its_corners(binary, tmp_path) -> None:
    """CPU 渲染按粗描边圈定柔光的范围，转角处曾漏掉支点上的那一个像素。"""
    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess, SkiaSelection
    from test_subtitle_skia_protocol import collect

    QApplication.instance() or QApplication([])
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"corner")
    config = AudioVisualizerConfig(enabled=True, preset="audio_tunnel", variant="hexagon", meter="4/4",
                                   show_background=False, show_progress=False)
    features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: _song(4, 0.5, bars=5),
                               cache_dir=tmp_path / "cache")
    ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
    with SkiaRendererProcess(binary, selection=SkiaSelection("raster", "none", True)) as process:
        process.configure(TimingTrack(), Style(), width=1920, height=1080, fps=60, duration_ms=8_000,
                          audio_visualizer=ir)
        frame = collect(process, [3_400])[0][0]
    shown = (frame[..., :3].astype(int) * frame[..., 3:]).sum(axis=2) // 255
    around = np.stack([shown[:-2, 1:-1], shown[2:, 1:-1], shown[1:-1, :-2], shown[1:-1, 2:]])
    assert (around.min(axis=0) - shown[1:-1, 1:-1]).max() < 60


@pytest.mark.real_skia
@pytest.mark.parametrize("variant", variants_for("audio_tunnel"))
def test_tunnel_looks_the_same_on_gpu_and_cpu(binary, tmp_path, variant) -> None:
    """隧道的柔光由着色器计算，不同显卡接口（Vulkan、Metal）都要画出与 CPU 相同的画面。"""
    ir = _scene(tmp_path, preset="audio_tunnel", variant=variant).to_ir()
    for gpu, cpu in zip(_render(binary, ir, [900, 2_600], "gpu"), _render(binary, ir, [900, 2_600])):
        assert cpu[..., :3].max() > 150
        # 按 10×10 的小块取平均：细线边缘的抗锯齿本来就各有差别，柔光缺一块或亮度不对仍会露出来。
        blocks = (gpu.astype(int) - cpu).reshape(27, 10, 48, 10, 4).mean(axis=(1, 3))
        assert np.abs(blocks).max() < 20 and np.abs(blocks).mean() < 1


@pytest.mark.real_skia
def test_tunnel_on_the_beat_draws_without_any_beats(binary, tmp_path) -> None:
    audio = tmp_path / "quiet.wav"
    audio.write_bytes(b"quiet")
    config = AudioVisualizerConfig(enabled=True, preset="audio_tunnel", variant="on_beat")
    features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: np.zeros(4 * SAMPLE_RATE, np.float32),
                               cache_dir=tmp_path / "cache")
    ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
    assert _render(binary, ir, [2_000])[0][..., :3].max() > 60


@pytest.mark.real_skia
@pytest.mark.parametrize(("meter", "steps"), [("4/4", 4), ("3/4", 3), ("2/4", 2), ("6/8", 6)])
def test_radar_hand_goes_round_once_a_bar(binary, tmp_path, meter, steps) -> None:
    """指针每一步停在圆盘的等分线上，走完一小节正好回到正上方。"""
    division = 3 if meter == "6/8" else 1
    per_bar, beat = steps // division, 0.9 if division == 3 else 0.5
    audio = tmp_path / "song.wav"
    audio.write_bytes(meter.encode())
    config = AudioVisualizerConfig(enabled=True, preset="hud_radar", variant="pulse", meter=meter, show_progress=False)
    samples = _song(per_bar, beat, bars=int(9 / (per_bar * beat)), division=3 if division == 3 else 2)
    features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: samples,
                               cache_dir=tmp_path / "cache")
    ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
    first = 0.25 + per_bar * beat  # 第二小节首拍（已在 4 秒的画面时长之内）
    times = [int(1000 * (first + (k + 0.85) * beat / division)) for k in range(steps)]
    y, x = np.mgrid[0:270, 0:480]
    radius, turn = np.hypot(x - 240, y - 127.4), (np.degrees(np.arctan2(y - 127.4, x - 240)) + 90) % 360
    for k, frame in enumerate(_render(binary, ir, times)):
        # 圆心与边缘之间，最亮的方向就是指针。
        ring = (radius > 38) & (radius < 43)
        light = np.bincount((np.rint(turn[ring] / 6).astype(int)) % 60, frame[..., :3][ring].astype(float).mean(axis=1), 60)
        light /= np.bincount((np.rint(turn[ring] / 6).astype(int)) % 60, minlength=60)
        away = (int(np.argmax(light)) * 6 - k * 360 / steps + 180) % 360 - 180
        assert abs(away) <= 8, (meter, k, away)


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), PULSE_SHAPES)
def test_pulse_shape_flares_on_the_beat(binary, tmp_path, preset, variant) -> None:
    from krok_helper.subtitle_render.engine.visualizer.feature_file import decode_features as decode

    scene = _scene(tmp_path, preset=preset, variant=variant)
    ir = scene.to_ir()
    beats = decode(Path(ir["features"]["path"]).read_bytes()).beats
    assert len(beats) >= 2
    beat = int(ir["start_ms"] + 1000 * beats[len(beats) // 2, 0])
    before, on = _render(binary, ir, [beat - 40, beat + 40])
    # 点阵的亮度主要是频谱本身，节拍看底色。
    brightness = np.median if preset == "dot_wave" else np.mean
    assert brightness(on[..., :3]) > 1.03 * brightness(before[..., :3])


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), [("neon_ring", "dot_ring"), ("neon_ring", "led_mirror"),
                                                 ("dot_wave", "vortex"), ("neon_ring", "swirl"), ("twin_wave", "pulse"), ("particle_halo", "circular_bands"),
                                                 ("hud_radar", "hexagon"), ("audio_tunnel", "sweep")])
def test_sidecar_refuses_a_shape_from_another_preset(binary, tmp_path, preset, variant) -> None:
    from krok_helper.subtitle_render.native.sidecar import NativeRendererError

    ir = _scene(tmp_path).to_ir()
    with pytest.raises(NativeRendererError, match="形态与预设不符"):
        _render(binary, dict(ir, preset=preset, variant=variant), [900])


def test_every_preset_shape_and_scheme_has_a_translated_label() -> None:
    import json

    from krok_helper.subtitle_render.domain.audio_visualizer import VISUALIZER_COLOR_SCHEMES
    from krok_helper.subtitle_render.frontend.properties.pages.audio_visualizer import (
        METER_LABELS,
        PRESET_LABELS,
        SCHEME_LABELS,
        variant_label,
    )

    catalog = json.loads(Path("krok_helper/assets/i18n/render_properties.json").read_text(encoding="utf-8"))
    table = catalog["RenderProperties"]
    labels = [PRESET_LABELS[preset] for preset in VISUALIZER_PRESETS]
    labels += [variant_label(preset, variant) for preset in VISUALIZER_PRESETS for variant in variants_for(preset)]
    labels += [SCHEME_LABELS[scheme] for scheme in VISUALIZER_COLOR_SCHEMES] + [*METER_LABELS.values(), "拍号"]
    for label in labels:
        assert label in table and all(table[label]), label
    for preset in IMPLEMENTED_PRESETS:
        shown = [variant_label(preset, variant) for variant in variants_for(preset)]
        assert len(set(shown)) == len(shown) and "默认形态" not in shown, preset


def test_dot_wave_offers_rays_and_dot_columns() -> None:
    assert variants_for(VISUALIZER_PRESET_DOT_WAVE) == ("default", "dot_ring", "swirl", "pulse")
    config = AudioVisualizerConfig(preset=VISUALIZER_PRESET_DOT_WAVE, variant="linear_bands").normalized()
    assert config.variant == "default"


# ----------------------------------------------------------------- P4: progress, cover, thumbnails, panel


def test_progress_and_cover_round_trip_and_normalize() -> None:
    config = AudioVisualizerConfig(enabled=True, show_progress=False, cover_image="  C:/art/cover.png  ")
    normalized = config.normalized()
    assert normalized.show_progress is False and normalized.cover_image == "C:/art/cover.png"
    assert audio_visualizer_from_dict(audio_visualizer_to_dict(normalized)) == normalized
    defaults = audio_visualizer_from_dict({"enabled": True})
    assert defaults.show_progress is True and defaults.cover_image == ""


def test_cover_image_is_a_portable_project_resource(tmp_path) -> None:
    from krok_helper.subtitle_render.project.resource_paths import resolve_resource_paths

    project = tmp_path / "song" / "song.yurika"
    project.parent.mkdir()
    (project.parent / "art").mkdir()
    (project.parent / "art" / "cover.png").write_bytes(b"png")
    data = {"audio_visualizer": {"enabled": True, "cover_image": "art/cover.png"}}
    resolved = resolve_resource_paths(data, project)
    assert Path(resolved["audio_visualizer"]["cover_image"]) == (project.parent / "art" / "cover.png").resolve()


def test_scene_ir_carries_progress_and_cover(tmp_path) -> None:
    plain = _scene(tmp_path).to_ir()
    assert plain["show_progress"] is True and "cover_image" not in plain
    cover = tmp_path / "cover.png"
    off = _scene(tmp_path, show_progress=False, cover_image=str(cover)).to_ir()
    assert off["show_progress"] is False and off["cover_image"] == str(cover)


def test_missing_cover_image_is_reported_before_rendering(tmp_path) -> None:
    features_audio = tmp_path / "song.wav"
    features_audio.write_bytes(b"synthetic")
    config = AudioVisualizerConfig(enabled=True, cover_image=str(tmp_path / "missing.png"))
    with pytest.raises(ProcessingError, match="封面图片不存在"):
        prepare_visualizer_scene(config, features_audio, start_ms=0, ffmpeg_path="ffmpeg",
                                 decoder=lambda _path, _sr: np.zeros(48_000, np.float32),
                                 cache_dir=tmp_path / "cache")


def test_preview_sample_is_deterministic_music_and_cached(tmp_path) -> None:
    from krok_helper.subtitle_render.engine.visualizer.preview_sample import (
        SAMPLE_SECONDS,
        preview_features,
        synth_sample,
    )

    samples = synth_sample(SAMPLE_RATE)
    assert samples.size == int(SAMPLE_SECONDS * SAMPLE_RATE)
    assert np.array_equal(samples, synth_sample(SAMPLE_RATE))
    assert 0.5 < np.abs(samples).max() <= 0.9 + 1e-6
    first = preview_features(cache_dir=tmp_path)
    again = preview_features(cache_dir=tmp_path)
    assert first.path == again.path and first.sha256 == again.sha256
    features = decode_features(Path(first.path).read_bytes())
    assert features.beat.any()


def _cover_png(tmp_path: Path) -> Path:
    from PyQt6.QtGui import QColor, QGuiApplication, QImage

    QGuiApplication.instance() or QGuiApplication([])
    image = QImage(300, 200, QImage.Format.Format_ARGB32)
    image.fill(QColor("#20c040"))
    path = tmp_path / "cover.png"
    assert image.save(str(path))
    return path


@pytest.mark.real_skia
@pytest.mark.parametrize("preset", sorted(IMPLEMENTED_PRESETS))
def test_sidecar_draws_the_cover_at_the_centre(binary, tmp_path, preset) -> None:
    cover = _cover_png(tmp_path)
    variant = "default"
    plain = _render(binary, _scene(tmp_path, preset=preset, variant=variant).to_ir(), [2_600])[0]
    with_cover = _render(binary, _scene(tmp_path, preset=preset, variant=variant, cover_image=str(cover)).to_ir(),
                         [2_600])[0]
    # Wherever the presets put the cover, the pixels it changed are its green (BGRA order).
    changed = np.abs(with_cover[..., :3].astype(int) - plain[..., :3].astype(int)).max(axis=2) > 30
    assert changed.sum() > 400
    region = with_cover[changed][:, :3].astype(int)
    assert region[:, 1].mean() > region[:, 0].mean() + 30 and region[:, 1].mean() > region[:, 2].mean() + 30


@pytest.mark.real_skia
@pytest.mark.parametrize("preset", sorted(IMPLEMENTED_PRESETS))
def test_sidecar_progress_advances_with_time(binary, tmp_path, preset) -> None:
    on = _scene(tmp_path, preset=preset).to_ir()
    off = dict(on, show_progress=False)
    with_progress = _render(binary, on, [2_600])[0]
    without = _render(binary, off, [2_600])[0]
    assert not np.array_equal(with_progress, without)


@pytest.mark.real_skia
def test_sidecar_reports_an_unreadable_cover(binary, tmp_path) -> None:
    from krok_helper.subtitle_render.native.sidecar import NativeRendererError

    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    ir = dict(_scene(tmp_path).to_ir(), cover_image=str(broken))
    with pytest.raises(NativeRendererError, match="封面图片"):
        _render(binary, ir, [900])


@pytest.mark.real_skia
@pytest.mark.parametrize("preset", sorted(IMPLEMENTED_PRESETS))
def test_preset_thumbnail_loops_through_the_sample(binary, tmp_path, preset) -> None:
    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.engine.visualizer.preview_sample import preview_features
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import visualizer_clip
    from krok_helper.subtitle_render.native.skia_thumbnails import SkiaThumbnailRenderer

    QApplication.instance() or QApplication([])
    config = AudioVisualizerConfig(preset=preset)
    clip = visualizer_clip(config, preview_features(config, cache_dir=tmp_path))
    renderer = SkiaThumbnailRenderer()
    try:
        loop = renderer.render(clip)
    finally:
        renderer.close()
    assert len(loop.images) == len(clip.times_ms)
    first, middle = loop.frame_at(clip.times_ms[0]), loop.frame_at(clip.times_ms[len(clip.times_ms) // 2])
    assert not first.isNull() and first != middle


@pytest.fixture
def editor(qapp):
    from PyQt6.QtCore import pyqtSignal
    from PyQt6.QtWidgets import QVBoxLayout, QWidget

    from krok_helper.subtitle_render.frontend.properties.pages.audio_visualizer import AudioVisualizerEditor

    class Host(QWidget):
        audioVisualizerChanged = pyqtSignal(object)
        audioVisualizerCoverBrowseRequested = pyqtSignal()

    host = Host()
    emitted: list = []
    host.audioVisualizerChanged.connect(emitted.append)
    result = AudioVisualizerEditor(host)
    QVBoxLayout(host).addWidget(result.section)
    yield host, result, emitted
    host.close()
    host.deleteLater()


def test_editor_shows_a_config_without_reporting_it(editor) -> None:
    _host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True, preset="dot_wave", variant="dot_ring", intensity=1.5,
                                        show_progress=False))
    assert not emitted
    assert ed._enabled.isChecked() and ed._variant_combo.currentData() == "dot_ring"
    assert ed._intensity_spin.value() == 150 and not ed._progress_check.isChecked()
    assert ed._cards["dot_wave"]._selected and not ed._cards["neon_ring"]._selected


def test_editor_edits_are_reported_whole(editor) -> None:
    _host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True))
    ed._cards["dot_wave"].chosen.emit("dot_wave")
    assert emitted[-1].preset == "dot_wave" and emitted[-1].variant == "default"
    ed._variant_combo.setCurrentIndex(ed._variant_combo.findData("dot_ring"))
    assert emitted[-1].variant == "dot_ring"
    ed._scheme_combo.setCurrentIndex(ed._scheme_combo.findData("gold"))
    ed._background_check.setChecked(False)
    assert emitted[-1] == AudioVisualizerConfig(enabled=True, preset="dot_wave", variant="dot_ring",
                                                color_scheme="gold", show_background=False).normalized()


def test_editor_offers_the_meter_only_where_it_counts(editor) -> None:
    _host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True, preset="hud_radar"))
    assert not ed._meter_combo.isEnabled()
    ed._variant_combo.setCurrentIndex(ed._variant_combo.findData("pulse"))
    assert ed._meter_combo.isEnabled() and ed._meter_combo.currentData() == "auto"
    ed._meter_combo.setCurrentIndex(ed._meter_combo.findData("3/4"))
    assert emitted[-1].meter == "3/4" and emitted[-1].variant == "pulse"
    ed._cards["dot_wave"].chosen.emit("dot_wave")
    assert emitted[-1].meter == "3/4" and not ed._meter_combo.isEnabled()  # 换预设不丢
    ed._cards["audio_tunnel"].chosen.emit("audio_tunnel")
    ed._variant_combo.setCurrentIndex(ed._variant_combo.findData("on_beat"))
    assert ed._meter_combo.isEnabled()
    ed._cards["dot_wave"].chosen.emit("dot_wave")
    ed._cards["star_clock"].chosen.emit("star_clock")
    assert ed._meter_combo.isEnabled()


def test_hidden_preset_peeks_out_and_is_picked_apart_from_the_cards(editor) -> None:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QEnterEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication

    host, ed, emitted = editor
    host.resize(700, 900)
    host.show()
    ed.set_config(AudioVisualizerConfig(enabled=True))
    QTest.qWait(50)
    pet = ed._pet
    assert set(ed._cards) == set(VISUALIZER_PRESETS) - HIDDEN_VISUALIZER_PRESETS and len(ed._cards) == 9

    def visible() -> int:
        return pet.visibleRegion().boundingRect().width()

    def arrives(there) -> bool:  # 机器忙时滑动会晚一些到位
        until = time.monotonic() + 5
        while not there() and time.monotonic() < until:
            QTest.qWait(20)
        return there()

    assert 15 < visible() < pet.SIZE // 2  # 平时只露一点
    pet._peek()  # 隔一阵子自己探一下头，再缩回去
    assert arrives(lambda: pet.shown == pytest.approx(pet.CURIOUS))
    assert arrives(lambda: pet.shown == pytest.approx(pet.RESTING))
    spot = QPointF(12, pet.SIZE / 2)
    QApplication.sendEvent(pet, QEnterEvent(spot, spot, QPointF(pet.mapToGlobal(spot))))
    assert arrives(lambda: visible() == pet.SIZE)  # 鼠标移上去整只出来
    QTest.mouseClick(pet, Qt.MouseButton.LeftButton, pos=QPoint(pet.SIZE // 2, pet.SIZE // 2))
    assert emitted[-1].preset == "beat_cookie" and ed._meter_combo.isEnabled()
    assert not any(card._selected for card in ed._cards.values())
    QApplication.sendEvent(pet, QEvent(QEvent.Type.Leave))
    assert arrives(lambda: pet.shown == pytest.approx(pet.IN_USE))
    assert visible() > pet.SIZE * 0.7  # 用着它时不缩回去
    ed._cards["dot_wave"].chosen.emit("dot_wave")
    assert arrives(lambda: pet.shown == pytest.approx(pet.RESTING))
    assert visible() < pet.SIZE // 2
    ed.set_config(AudioVisualizerConfig(enabled=False))
    count = len(emitted)
    QTest.mouseClick(pet, Qt.MouseButton.LeftButton, pos=QPoint(20, pet.SIZE // 2))
    assert not pet.isEnabled() and len(emitted) == count


@pytest.mark.real_skia
def test_beat_cookie_is_pressed_in_on_the_beat_and_depends_only_on_its_time(binary, tmp_path) -> None:
    """白边圆饼在拍点上缩小，随后弹回；声音不断往下转，同一个时间总是同一幅画。"""
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"cookie")
    config = AudioVisualizerConfig(enabled=True, preset="beat_cookie", meter="4/4", show_progress=False,
                                   show_background=False, show_decor=False, intensity=0.1)
    features = load_or_analyze(audio, config.analysis_params(), decoder=lambda _path, _sr: _song(4, 0.5, bars=5),
                               cache_dir=tmp_path / "cache")
    ir = VisualizerScene(config.normalized(), features, start_ms=0, end_ms=features.duration_ms).to_ir()
    on, later, again = _render(binary, ir, [2_255, 2_650, 2_255])  # 第二小节首拍在 2.25 秒
    assert np.array_equal(on, again)

    def rim(frame) -> int:  # 从左边数到白边外沿的距离
        row = frame[135].astype(int)
        return int(np.argmax((row[:, 3] > 250) & (row[:, :3].min(axis=1) > 245)))

    assert 150 < rim(later) < rim(on) < 190


def _drag(widget, *moves, modifiers=None, release=True) -> None:
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QApplication

    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    start = QPointF(5, 5)
    steps = [(QEvent.Type.MouseButtonPress, 0, left, left)]
    steps += [(QEvent.Type.MouseMove, x, none, left) for x in moves]
    if release:
        steps.append((QEvent.Type.MouseButtonRelease, moves[-1] if moves else 0, left, none))
    for kind, x, button, held in steps:
        at = start + QPointF(x, 0)
        QApplication.sendEvent(widget, QMouseEvent(kind, at, widget.mapToGlobal(at), button, held,
                                                   modifiers or Qt.KeyboardModifier.NoModifier))


def test_editor_numbers_are_dragged_sideways(editor) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QLabel

    host, ed, emitted = editor
    host.show()
    ed.set_config(AudioVisualizerConfig(enabled=True))
    spin = ed._offset_x_spin
    _drag(spin.lineEdit(), 20, 60)
    assert spin.value() == 30 and emitted[-1].offset_x == 0.3
    _drag(spin.lineEdit(), -20, -40)
    assert spin.value() == 10
    caption = next(label for label in spin.parentWidget().findChildren(QLabel) if label.text() == "水平位置")
    _drag(caption, 20)
    assert spin.value() == 20 and emitted[-1].offset_x == 0.2
    _drag(caption, 20, modifiers=Qt.KeyboardModifier.ShiftModifier)
    assert spin.value() == 70
    _drag(caption, 2_000, 1_980)  # 到头之后往回拖立刻生效
    assert spin.value() == spin.maximum() - 10
    count = len(emitted)
    _drag(spin.lineEdit())  # 只点一下：选中数字等待输入
    assert len(emitted) == count and spin.lineEdit().selectedText()
    ed.set_config(AudioVisualizerConfig(enabled=False))
    _drag(spin.lineEdit(), 40)
    assert spin.value() == 0 and len(emitted) == count


def test_editor_reports_a_drag_at_a_steady_pace(editor) -> None:
    host, ed, emitted = editor
    host.show()
    ed.set_config(AudioVisualizerConfig(enabled=True))
    _drag(ed._offset_y_spin.lineEdit(), *range(4, 81), release=False)
    assert len(emitted) == 1 and ed._offset_y_spin.scrubbing  # 其余的等画面跟上
    ed._scrub_pause.timeout.emit()
    assert len(emitted) == 2 and emitted[-1].offset_y == 0.4
    ed._scrub_pause.timeout.emit()
    assert len(emitted) == 2
    ed._offset_y_spin._end_scrub()
    assert len(emitted) == 2 and ed._config.offset_y == 0.4 and not ed._scrub_pause.isActive()


def test_scrub_hint_follows_the_language(editor) -> None:
    import json

    from PyQt6.QtWidgets import QLabel

    from krok_helper.subtitle_render.frontend.properties.controls.inputs import SCRUB_HINT

    _host, ed, _emitted = editor
    for spin in ed._number_spins:
        assert spin.toolTip().endswith("\n" + SCRUB_HINT)
        assert any(label.toolTip() == SCRUB_HINT for label in spin.parentWidget().findChildren(QLabel))
    catalog = json.loads(Path("krok_helper/assets/i18n/render_properties.json").read_text(encoding="utf-8"))
    assert all(catalog["RenderProperties"][SCRUB_HINT])


def test_every_preset_is_implemented() -> None:
    assert IMPLEMENTED_PRESETS == frozenset(VISUALIZER_PRESETS)


def test_editor_only_offers_implemented_presets(monkeypatch) -> None:
    from PyQt6.QtCore import QPoint, Qt, pyqtSignal
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QVBoxLayout, QWidget

    from krok_helper.subtitle_render.engine.visualizer import scene
    from krok_helper.subtitle_render.frontend.properties.pages.audio_visualizer import AudioVisualizerEditor

    # A preset whose drawing is not built yet is shown but cannot be chosen.
    monkeypatch.setattr(scene, "IMPLEMENTED_PRESETS", IMPLEMENTED_PRESETS - {"audio_tunnel"})

    class Host(QWidget):
        audioVisualizerChanged = pyqtSignal(object)
        audioVisualizerCoverBrowseRequested = pyqtSignal()

    host = Host()
    emitted: list = []
    host.audioVisualizerChanged.connect(emitted.append)
    ed = AudioVisualizerEditor(host)
    QVBoxLayout(host).addWidget(ed.section)
    ed.set_config(AudioVisualizerConfig(enabled=True))
    host.show()
    for preset, card in ed._cards.items():
        assert card.available == (preset != "audio_tunnel")
    QTest.mouseClick(ed._cards["audio_tunnel"], Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert not emitted
    QTest.mouseClick(ed._cards["dot_wave"], Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert emitted[-1].preset == "dot_wave"
    host.close()
    host.deleteLater()


def test_editor_controls_follow_the_switch(editor) -> None:
    _host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=False))
    assert not ed._variant_combo.isEnabled()
    ed._enabled.setChecked(True)
    assert emitted[-1].enabled and ed._variant_combo.isEnabled()


def test_editor_gallery_fits_the_panel_width(editor) -> None:
    host, ed, _emitted = editor
    host.resize(700, 900)
    host.show()
    from PyQt6.QtWidgets import QApplication

    QApplication.processEvents()
    assert ed._gallery._columns == 3
    host.resize(380, 900)
    QApplication.processEvents()
    assert ed._gallery._columns == 2
    assert ed._gallery.height() >= 3 * next(iter(ed._cards.values())).height()
    _assert_cards_do_not_overlap(ed)


def _assert_cards_do_not_overlap(ed) -> None:
    cards = list(ed._cards.values())
    rects = [card.geometry() for card in cards]
    assert max(r.bottom() for r in rects) < ed._gallery.height()
    for i, a in enumerate(rects):
        if ed._gallery.isVisible():
            assert ed._gallery.rect().contains(a)
        for b in rects[i + 1:]:
            assert not a.intersects(b)


def test_editor_gallery_lays_cards_out_before_it_is_shown(editor) -> None:
    # A freshly built section, never resized, must already hold every card side by side.
    _host, ed, _emitted = editor
    _assert_cards_do_not_overlap(ed)
    card_height = next(iter(ed._cards.values())).height()
    assert ed._gallery.height() >= 2 * card_height


def test_editor_gallery_stays_apart_in_a_real_panel(qapp) -> None:
    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    panel = PropertyPanel()
    try:
        panel.resize(860, 1000)
        panel.show()
        panel.set_audio_visualizer_state(AudioVisualizerConfig(enabled=True, preset="hud_radar"))
        panel.setCurrentIndex(property_page_index("background"))
        panel._background_views.show_view("visualizer")
        for _ in range(5):
            QApplication.processEvents()
        ed = panel._visualizer_board.scene_editor
        assert ed._gallery.isVisible() and ed._gallery._columns >= 2
        _assert_cards_do_not_overlap(ed)
    finally:
        panel.close()
        panel.deleteLater()


def test_editor_follows_the_interface_language(editor, monkeypatch) -> None:
    from krok_helper import localization
    from krok_helper.localization import refresh_bound_text

    host, ed, _emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True))
    monkeypatch.setattr(localization, "_catalog", localization.load_catalog("en_US"))
    refresh_bound_text(host)
    assert ed._variant_combo.currentText() == "Ring spikes"
    assert ed._progress_check.text() == "Show playback progress"
    assert ed._variant_combo.currentData() == "default"


@pytest.mark.real_skia
@pytest.mark.parametrize("preset", sorted(IMPLEMENTED_PRESETS))
def test_sidecar_draws_from_the_fewest_analysis_bands(binary, tmp_path, preset) -> None:
    """Presets draw more columns/spokes than 8 bands; they must reuse bands, not read past them."""
    from krok_helper.subtitle_render.domain.audio_visualizer import BAND_COUNT_MIN

    ir = _scene(tmp_path, preset=preset, band_count=BAND_COUNT_MIN).to_ir()
    first, again, _other, later = _render(binary, ir, [2_600, 2_600, 1_200, 2_600])
    assert np.array_equal(first, again) and np.array_equal(first, later)
    assert first[..., 3].max() == 255


def test_preset_backdrop_only_replaces_a_solid_background(tmp_path) -> None:
    from krok_helper.subtitle_render.engine.visualizer.scene import config_for_background, has_media_background

    config = AudioVisualizerConfig(enabled=True, show_background=True)
    video = tmp_path / "v.mp4"
    from krok_helper.subtitle_render.domain.background import BackgroundMotion

    assert config_for_background(config, BackgroundSource(kind="solid"), None).show_background
    animated = BackgroundSource(motion=BackgroundMotion(scenery="hanami"))
    assert not config_for_background(config, animated, None).show_background
    assert config_for_background(config, None, None).show_background
    for source in (BackgroundSource(kind="video", path=str(video)), BackgroundSource(kind="image", path="a.png"),
                   BackgroundSource(kind="image_sequence", path="f_%04d.png")):
        assert has_media_background(source)
        assert not config_for_background(config, source, None).show_background
    assert not config_for_background(config, None, video).show_background
    off = AudioVisualizerConfig(enabled=True, show_background=False)
    assert config_for_background(off, BackgroundSource(kind="solid"), None) is off
    assert config_for_background(None, BackgroundSource(kind="solid"), None) is None


# --------------------------------------------------------------------------- 自定义颜色与位置


CUSTOM = AudioVisualizerConfig(enabled=True, preset="led_equalizer", color_scheme="custom",
                               custom_colors=("#FF8000", "#00FFCC", "#102030"), offset_x=-0.1, offset_y=0.255,
                               scale=0.8, show_decor=False)


def test_custom_colors_and_placement_round_trip() -> None:
    assert audio_visualizer_from_dict(audio_visualizer_to_dict(CUSTOM)) == CUSTOM.normalized()
    assert CUSTOM.analysis_params() == AudioVisualizerConfig(preset="led_equalizer").analysis_params()


def test_custom_colors_and_placement_tolerate_garbage() -> None:
    default = AudioVisualizerConfig()
    broken = audio_visualizer_from_dict({"custom_colors": ["#abcdef", "red", 7], "offset_x": "left",
                                         "offset_y": 9, "scale": 0, "show_decor": None})
    assert broken.custom_colors == ("#ABCDEF", *default.custom_colors[1:])
    assert (broken.offset_x, broken.offset_y, broken.scale, broken.show_decor) == (0.0, 1.0, 0.1, True)
    assert audio_visualizer_from_dict({"custom_colors": "#112233"}).custom_colors == default.custom_colors


def test_scene_ir_mentions_colors_and_placement_only_when_used(tmp_path) -> None:
    fields = {"custom_colors", "offset_x", "offset_y", "scale", "show_decor"}
    assert not fields & set(_scene(tmp_path).to_ir())
    assert not fields & set(_scene(tmp_path, custom_colors=CUSTOM.custom_colors).to_ir())
    ir = _scene(tmp_path, **{key: getattr(CUSTOM, key) for key in (*fields, "color_scheme")}).to_ir()
    assert {key: ir[key] for key in fields} == {"custom_colors": ["#FF8000", "#00FFCC", "#102030"], "offset_x": -0.1,
                                                "offset_y": 0.255, "scale": 0.8, "show_decor": False}


def test_quick_placement_follows_the_shape_until_it_is_changed_by_hand() -> None:
    bars = AudioVisualizerConfig(preset="led_equalizer")
    strip = replace(bars, **strip_placement("led_equalizer", "default"))
    line = with_shape(strip, "neon_ring", "linear_bands")
    assert strip_placement("neon_ring", "linear_bands").items() <= vars(line).items()
    # 圆形没有细条：改用它自己的贴底部位置，强度与装饰恢复原样。
    ring = with_shape(strip, "neon_ring", "default")
    assert {**PLACEMENT_RESET, **edge_placement("neon_ring", "default", EDGE_BOTTOM)}.items() <= vars(ring).items()
    by_hand = replace(bars, offset_x=0.1, offset_y=-0.2)
    assert vars(with_shape(by_hand, "neon_ring", "default")).items() >= {"offset_x": 0.1, "offset_y": -0.2}.items()


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), IMPLEMENTED_SHAPES)
def test_sidecar_colors_every_shape_with_the_custom_colors(binary, tmp_path, preset, variant) -> None:
    def tint(colors):
        ir = _scene(tmp_path, preset=preset, variant=variant, color_scheme="custom", custom_colors=colors).to_ir()
        return _render(binary, ir, [2_600])[0][..., :3].astype(int).sum(axis=(0, 1))

    red = tint(("#FF2010", "#FF6040", "#300000"))
    blue = tint(("#1020FF", "#4060FF", "#000030"))
    assert red[0] > 1.3 * red[2] and blue[2] > 1.3 * blue[0]


def _middle(frame) -> tuple[float, float]:
    alpha = frame[..., 3].astype(float) ** 2  # 图案比四周的光晕重
    ys, xs = np.indices(alpha.shape)
    return float((alpha * xs).sum() / alpha.sum()), float((alpha * ys).sum() / alpha.sum())


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), IMPLEMENTED_SHAPES)
def test_sidecar_moves_and_resizes_every_shape(binary, tmp_path, preset, variant) -> None:
    def frame(**placement):
        ir = _scene(tmp_path, preset=preset, variant=variant, show_background=False, show_progress=False,
                    show_decor=False, **placement).to_ir()
        return _render(binary, ir, [2_600])[0]

    small = {"scale": 0.4}
    here = _middle(frame(**small))
    moved = _middle(frame(**small, offset_x=0.2, offset_y=-0.2))
    # 贯穿画面的线与满屏的点阵不随中心整体移动，只要求明显偏过去。
    least = 0.35 if preset in {"audio_tunnel", "dot_wave", "hud_radar", "neon_ring"} else 0.6
    assert moved[0] - here[0] > least * 0.2 * 480 and here[1] - moved[1] > least * 0.2 * 270
    full = frame()
    assert (frame(**small)[..., 3] > 128).sum() < 0.6 * (full[..., 3] > 128).sum()


@pytest.mark.real_skia
@pytest.mark.parametrize(("preset", "variant"), [shape for shape in IMPLEMENTED_SHAPES if strip_placement(*shape)])
def test_sidecar_keeps_a_strip_inside_the_black_bar(binary, tmp_path, preset, variant) -> None:
    ir = _scene(tmp_path, preset=preset, variant=variant, show_background=False,
                **strip_placement(preset, variant)).to_ir()
    solid = _render(binary, ir, [2_600])[0][..., 3] > 160
    bar = 270 * (1 - 16 / 9 / 2.39) / 2
    assert solid[int(270 - bar):].sum() > 200
    assert solid[: int(270 - bar)].sum() < 0.05 * solid.sum()


@pytest.mark.real_skia
def test_sidecar_background_fills_the_frame_wherever_the_shape_is(binary, tmp_path) -> None:
    for preset, variant in IMPLEMENTED_SHAPES:
        ir = _scene(tmp_path, preset=preset, variant=variant, scale=0.3, offset_x=0.4, offset_y=0.4).to_ir()
        assert _render(binary, ir, [2_600])[0][..., 3].min() == 255, (preset, variant)


@pytest.mark.real_skia
@pytest.mark.parametrize("broken", [{"custom_colors": ["#FF0000"]}, {"custom_colors": ["red", "#000000", "#000000"]},
                                    {"scale": 0}, {"offset_x": "left"}])
def test_sidecar_refuses_broken_colors_and_placement(binary, tmp_path, broken) -> None:
    from krok_helper.subtitle_render.native.sidecar import NativeRendererError

    ir = dict(_scene(tmp_path, color_scheme="custom").to_ir(), **broken)
    with pytest.raises(NativeRendererError):
        _render(binary, ir, [900])


def test_editor_offers_color_buttons_for_the_custom_scheme_only(editor) -> None:
    host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True))
    assert ed._custom_colors.isHidden()
    ed._scheme_combo.setCurrentIndex(ed._scheme_combo.findData("custom"))
    assert not ed._custom_colors.isHidden()
    # 透明度不保留；按钮显示的就是存下来的颜色。
    ed._color_buttons[0].colorEntered.emit("#80FF8000")
    assert emitted[-1].custom_colors[0] == "#FF8000" == ed._color_buttons[0].color.upper()
    assert emitted[-1].custom_colors[1:] == AudioVisualizerConfig().custom_colors[1:]
    picked: list = []
    host._begin_screen_color_pick = lambda button, apply: (picked.append(button), apply(QColor("#123456")))
    ed._color_buttons[2].screenPickRequested.emit()
    assert picked == [ed._color_buttons[2]] and emitted[-1].custom_colors[2] == "#123456"


def test_editor_places_the_spectrum(editor) -> None:
    _host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True, preset="led_equalizer"))
    ed._offset_x_spin.setValue(-12)
    ed._scale_spin.setValue(70)
    assert (emitted[-1].offset_x, emitted[-1].scale) == (-0.12, 0.7)
    ed._strip_button.click()
    assert strip_placement("led_equalizer", "default").items() <= vars(emitted[-1]).items()
    assert ed._intensity_spin.value() == 15 and not ed._decor_check.isChecked()
    ed._reset_place_button.click()
    assert PLACEMENT_RESET.items() <= vars(emitted[-1]).items()
    ed._cards["neon_ring"].chosen.emit("neon_ring")
    assert not ed._strip_button.isEnabled() and ed._bottom_button.isEnabled()
    ed._bottom_button.click()
    assert edge_placement("neon_ring", "default", EDGE_BOTTOM).items() <= vars(emitted[-1]).items()
    ed._cards["particle_halo"].chosen.emit("particle_halo")
    assert not ed._decor_check.isEnabled()


@pytest.mark.real_skia
def test_editor_draws_every_thumbnail_although_the_queue_is_shorter(binary, qapp, editor, monkeypatch) -> None:
    from krok_helper.subtitle_render.frontend.properties.controls import skia_thumbnail_clips, skia_thumbnail_service

    monkeypatch.setattr(skia_thumbnail_clips, "VISUALIZER_THUMB_TIMES", (1_000, 2_000))
    monkeypatch.setattr(skia_thumbnail_service.SkiaThumbnailService, "enabled", staticmethod(lambda: True))
    host, ed, _emitted = editor
    host.show()
    ed.set_config(AudioVisualizerConfig(enabled=True))
    ed.set_config(AudioVisualizerConfig(enabled=True, color_scheme="custom", custom_colors=("#118833",) * 3))
    assert len(ed._cards) > skia_thumbnail_service._MAX_PENDING
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and not all(card._skia.ready for card in ed._cards.values()):
        qapp.processEvents()
        time.sleep(0.01)
    assert [preset for preset, card in ed._cards.items() if not card._skia.ready] == []


# --------------------------------------------------------------------------- song information


SONG = dict(show_song_info=True, song_title="ただ君に晴れ", song_artist="Artist 01")


def _song_ir(tmp_path, config) -> dict:
    return _scene(tmp_path, **{field.name: getattr(config, field.name) for field in fields(config)}).to_ir()


def test_song_info_round_trips_and_ignores_garbage() -> None:
    config = AudioVisualizerConfig(
        enabled=True, song_title="A  b", song_artist="C", show_song_info=True, info_font="Arial", info_bold=True,
        info_offset_y=-0.3, info_scale=1.25, cover_placement="center",
    )
    assert audio_visualizer_from_dict(audio_visualizer_to_dict(config)) == replace(config, song_title="A b").normalized()
    broken = audio_visualizer_from_dict({
        "show_song_info": "yes", "song_title": 3, "song_artist": "two\nlines\t", "info_font": None,
        "info_offset_y": -9, "info_scale": "x", "cover_placement": "moon", "info_bold": 1,
    })
    assert not broken.show_song_info and not broken.info_bold and broken.cover_placement == "corner"
    assert (broken.song_title, broken.song_artist, broken.info_font) == ("", "two lines", "")
    assert broken.info_offset_y == -0.8 and broken.info_scale == 1.0


def test_song_info_is_described_only_when_shown(tmp_path) -> None:
    from krok_helper.subtitle_render.engine.visualizer.scene import song_info

    assert song_info(None) is None and song_info(AudioVisualizerConfig(enabled=True, song_title="x")) is None
    assert song_info(AudioVisualizerConfig(enabled=False, **SONG)) is None
    assert "song_info" not in _song_ir(tmp_path, AudioVisualizerConfig(enabled=True, song_title="x"))
    shown = _song_ir(tmp_path, AudioVisualizerConfig(enabled=True, cover_image="c.png", **SONG))["song_info"]
    assert shown["title"] == SONG["song_title"] and shown["cover"] is True
    centred = AudioVisualizerConfig(enabled=True, cover_image="c.png", cover_placement="center", **SONG)
    assert song_info(centred)["cover"] is False


def test_song_details_come_from_the_lyrics_once() -> None:
    from krok_helper.subtitle_render.domain.audio_visualizer import with_song_details

    off, on = AudioVisualizerConfig(enabled=True), AudioVisualizerConfig(enabled=True, show_song_info=True)
    filled = with_song_details(off, on, "Title", None)
    assert (filled.song_title, filled.song_artist) == ("Title", "")
    assert with_song_details(on, on, "Title", "Artist") == on  # cleared by hand: stays empty
    assert with_song_details(None, replace(on, song_title="Mine"), "Title", "Artist").song_artist == ""
    assert with_song_details(None, off, "Title", "Artist") == off


@pytest.fixture
def cover_file(tmp_path):
    from PyQt6.QtGui import QColor, QImage

    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(QColor("#00FF00"))
    path = tmp_path / "cover.png"
    assert image.save(str(path))
    return path


def _green(frame) -> np.ndarray:
    return (frame[..., 1] > 200) & (frame[..., 0] < 60) & (frame[..., 2] < 60) & (frame[..., 3] > 200)


@pytest.mark.parametrize("preset,variant", [(p, v) for p in VISUALIZER_PRESETS for v in ("default", "pulse")
                                            if v in variants_for(p)])
@pytest.mark.real_skia
def test_sidecar_draws_the_song_info_under_every_preset(binary, qapp, tmp_path, cover_file, preset, variant) -> None:
    config = AudioVisualizerConfig(enabled=True, preset=preset, variant=variant, show_background=False,
                                   intensity=0.1, cover_image=str(cover_file), **SONG)
    ir = _song_ir(tmp_path, config)
    end = ir["end_ms"]  # away from the fades at both ends
    early, late = _render(binary, ir, [end // 4, end * 3 // 4])
    # 480 x 270: the square cover stands 14.5 px from the left, 21 px above the bottom.
    corner = _green(late)[180:, :90]
    rows, columns = np.where(corner)
    assert 47 <= columns.max() - columns.min() <= 51 and 47 <= rows.max() - rows.min() <= 51
    assert 13 <= columns.min() <= 16 and 67 <= rows.max() <= 70
    # The line's white knob moves on with the song.
    knob = [int(np.argmax(frame[255, :, :3].min(axis=1))) for frame in (early, late)]
    assert knob[1] > knob[0] + 40
    # Words beside the cover, the time at the right.
    white = late[..., :3].min(axis=2) > 150  # letters this small are mostly soft edges
    assert white[234:252, 69:160].sum() > 60 and white[240:252, 430:468].sum() > 25


@pytest.mark.real_skia
def test_sidecar_leaves_the_cover_in_the_middle_when_asked(binary, qapp, tmp_path, cover_file) -> None:
    config = AudioVisualizerConfig(enabled=True, preset="neon_ring", show_background=False, show_progress=False,
                                   cover_image=str(cover_file), cover_placement="center", **SONG)
    frame = _render(binary, _song_ir(tmp_path, config), [1_000])[0]
    assert _green(frame)[135, 240] and not _green(frame)[200:, :80].any()
    white = frame[..., :3].min(axis=2) > 200
    assert white[234:252, 14:110].sum() > 60  # without a cover beside them the words start at the margin
    assert not white[240:252, 430:468].any()  # and the time goes with the progress line


@pytest.mark.real_skia
def test_sidecar_moves_and_resizes_the_song_info(binary, qapp, tmp_path, cover_file) -> None:
    config = AudioVisualizerConfig(enabled=True, preset="neon_ring", show_background=False, intensity=0.1,
                                   cover_image=str(cover_file), info_offset_y=-0.5, info_scale=0.5, **SONG)
    rows, columns = np.where(_green(_render(binary, _song_ir(tmp_path, config), [1_000])[0]))
    assert 23 <= rows.max() - rows.min() <= 26 and columns.min() == pytest.approx(14.5, abs=1.5)
    assert rows.max() < 135


@pytest.mark.real_skia
def test_sidecar_shows_song_info_in_any_script_and_length(binary, qapp, tmp_path) -> None:
    config = AudioVisualizerConfig(enabled=True, show_song_info=True, song_title="한국어 العربية 🎵 " + "長" * 180,
                                   song_artist="e\u0301 \U0001F600", show_background=False, info_font="No Such Font")
    frame = _render(binary, _song_ir(tmp_path, config), [1_000])[0]
    assert (frame[..., 3] > 0).any()


def test_editor_edits_the_song_info(editor) -> None:
    from PyQt6.QtTest import QTest

    _host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True))
    assert ed._info_box.isHidden()
    ed._info_check.setChecked(True)
    assert emitted[-1].show_song_info and not ed._info_box.isHidden()
    count = len(emitted)
    QTest.keyClicks(ed._title_edit, "My song ")
    assert len(emitted) == count  # not for every key
    ed._info_bold_check.setChecked(True)  # any other edit takes the typed words along
    assert emitted[-1].song_title == "My song" and emitted[-1].info_bold
    assert ed._title_edit.text() == "My song "
    QTest.keyClicks(ed._artist_edit, "Me")
    ed._artist_edit.editingFinished.emit()
    assert emitted[-1].song_artist == "Me" and len(emitted) == count + 2
    ed._cover_place_combo.setCurrentIndex(ed._cover_place_combo.findData("center"))
    ed._info_offset_spin.setValue(-20)
    assert emitted[-1].cover_placement == "center" and emitted[-1].info_offset_y == -0.2
    assert emitted[-1].info_font == "" and ed._info_font_combo.is_inherited()
    ed._info_font_combo.setCurrentIndex(1)
    assert emitted[-1].info_font == ed._info_font_combo.currentText()


def test_song_fonts_are_ready_for_a_worker_thread(qapp) -> None:
    """Preview and export compile the scene off the GUI thread, where no font may be looked up."""
    from concurrent.futures import ThreadPoolExecutor

    from krok_helper.subtitle_render.engine.visualizer.scene import song_info
    from krok_helper.subtitle_render.engine.visualizer.song_info import compile_song_info, iter_prepare_song_info
    from krok_helper.subtitle_render.native.skia_fonts import SkiaFontResolver

    style = Style(font_family="Yu Gothic", font_family_latin="Georgia")
    configs = [AudioVisualizerConfig(enabled=True, info_font=font, info_bold=bold, **SONG | {"song_artist": "한 a"})
               for font in ("", "Courier New") for bold in (False, True)]
    for info in map(song_info, configs):
        for _ in iter_prepare_song_info(info, style):
            pass
        resolver = SkiaFontResolver()
        with ThreadPoolExecutor(1) as pool:
            compiled = pool.submit(compile_song_info, info, style, resolver).result()
        assert [cell["text"] for cell in compiled["title"]] == list(SONG["song_title"])
        assert len(compiled["clock"]) == 11 and compiled["fonts"]
        assert all(run["size"] == 100 for run in compiled["runs"])
        assert not {"font_family", "bold"} & set(compiled)


# --------------------------------------------------------------------------- direction


def test_direction_round_trips_and_reaches_the_scene_only_when_used(tmp_path) -> None:
    turned = AudioVisualizerConfig(rotation=-37.0, mirror=True, flip=True)
    assert audio_visualizer_from_dict(audio_visualizer_to_dict(turned)) == turned.normalized()
    broken = audio_visualizer_from_dict({"rotation": "left", "mirror": "yes", "flip": 1})
    assert (broken.rotation, broken.mirror, broken.flip) == (0.0, False, False)
    assert audio_visualizer_from_dict({"rotation": 999}).rotation == 180.0
    assert not {"rotation", "mirror", "flip"} & set(_scene(tmp_path).to_ir())
    ir = _scene(tmp_path, rotation=-37.0, mirror=True, flip=True).to_ir()
    assert (ir["rotation"], ir["mirror"], ir["flip"]) == (-37.0, True, True)


@pytest.mark.parametrize("aspect", [16 / 9, 9 / 16, 1.0])
def test_edge_placement_follows_the_shape(aspect) -> None:
    for edge in PLACEMENT_EDGES:
        for old in IMPLEMENTED_SHAPES:
            placed = replace(AudioVisualizerConfig(preset=old[0], variant=old[1]),
                             **edge_placement(*old, edge, aspect)).normalized()
            for new in IMPLEMENTED_SHAPES[::3]:
                followed = vars(with_shape(placed, *new, aspect))
                expected = {**PLACEMENT_RESET, **edge_placement(*new, edge, aspect)}
                assert expected.items() <= followed.items(), (edge, old, new)
    # A direction of one's own is kept.
    own = AudioVisualizerConfig(preset="led_equalizer", rotation=30.0, mirror=True)
    kept = with_shape(own, "neon_ring", "default")
    assert (kept.rotation, kept.mirror) == (30.0, True)


@pytest.mark.real_skia
@pytest.mark.parametrize("preset,variant", [("led_equalizer", "default"), ("led_equalizer", "fine_lines"),
                                            ("led_equalizer", "mountain"), ("led_equalizer", "pulse"),
                                            ("led_equalizer", "particle_stream"), ("neon_ring", "linear_bands"),
                                            ("twin_wave", "default")])
def test_sidecar_stands_the_spectrum_on_each_edge(binary, tmp_path, preset, variant) -> None:
    def light(**place) -> np.ndarray:
        ir = _scene(tmp_path, preset=preset, variant=variant, show_background=False, show_decor=False,
                    show_progress=False, **place).to_ir()
        return _render(binary, ir, [2_050])[0][..., :3].max(axis=2).astype(float)

    for edge in PLACEMENT_EDGES:
        drawn = light(**edge_placement(preset, variant, edge))
        across = drawn.sum(axis=1 if edge in ("top", "bottom") else 0)
        along = drawn.sum(axis=0 if edge in ("top", "bottom") else 1)
        if edge in ("bottom", "right"):
            across = across[::-1]
        middle = (across * np.arange(across.size)).sum() / across.sum() / across.size
        assert middle < 0.45, edge
        # From one end of the edge to the other.
        assert (along[: along.size // 8].max() > 0) and (along[-along.size // 8:].max() > 0), edge


@pytest.mark.real_skia
def test_sidecar_mirrors_and_turns_the_same_picture(binary, tmp_path) -> None:
    def draw(**place) -> np.ndarray:
        ir = _scene(tmp_path, preset="led_equalizer", variant="fine_lines", show_background=False, show_decor=False,
                    show_progress=False, **place).to_ir()
        return _render(binary, ir, [2_050])[0].astype(float)

    lift = -0.23  # the base line on the middle of the picture, which is where it turns
    plain, both = draw(offset_y=lift), draw(offset_y=lift, mirror=True, flip=True)
    assert abs(draw(offset_y=lift, mirror=True)[:, ::-1] - plain).mean() < 1.0
    assert abs(draw(offset_y=lift, flip=True)[::-1] - plain).mean() < 1.0
    assert abs(draw(offset_y=lift, rotation=180.0) - both).mean() < 1.0
    assert abs(both - plain).mean() > 5.0


@pytest.mark.real_skia
@pytest.mark.parametrize("preset,variant", [shape for shape in IMPLEMENTED_SHAPES
                                            if shape[0] != "neon_ring" or not shape[1].startswith("linear")])
def test_sidecar_keeps_the_cover_upright(binary, qapp, tmp_path, preset, variant) -> None:
    from PyQt6.QtGui import QColor, QImage, QPainter

    image = QImage(80, 80, QImage.Format.Format_RGB32)
    painter = QPainter(image)
    for x, y, color in ((0, 0, "#FF0000"), (40, 0, "#00FF00"), (0, 40, "#0000FF"), (40, 40, "#FFFFFF")):
        painter.fillRect(x, y, 40, 40, QColor(color))
    painter.end()
    path = tmp_path / "quarters.png"
    assert image.save(str(path))

    def count(frame) -> dict[str, tuple[float, float]]:
        red, green, blue = (frame[..., channel].astype(int) for channel in range(3))
        found = {"red": (red > 170) & (green < 90) & (blue < 90), "green": (green > 170) & (red < 90) & (blue < 90),
                 "blue": (blue > 170) & (green < 90) & (red < 90)}
        return {name: tuple(np.argwhere(mask).mean(axis=0)) for name, mask in found.items() if mask.sum() > 20}

    where = count(_render(binary, _scene(
        tmp_path, preset=preset, variant=variant, cover_image=str(path), show_background=False, show_decor=False,
        show_progress=False, intensity=0.1, color_scheme="custom", custom_colors=("#808080", "#808080", "#000000"),
        rotation=90.0, mirror=True, scale=0.6).to_ir(), [900])[0])
    assert set(where) == {"red", "green", "blue"}
    assert where["green"][1] > where["red"][1] + 3 and abs(where["green"][0] - where["red"][0]) < 3
    assert where["blue"][0] > where["red"][0] + 3 and abs(where["blue"][1] - where["red"][1]) < 3


@pytest.mark.real_skia
@pytest.mark.parametrize("preset,variant", IMPLEMENTED_SHAPES)
def test_sidecar_ground_covers_the_frame_when_turned(binary, tmp_path, preset, variant) -> None:
    ir = _scene(tmp_path, preset=preset, variant=variant, rotation=52.0, flip=True, offset_x=0.2).to_ir()
    assert _render(binary, ir, [2_050])[0][..., 3].min() == 255


@pytest.mark.real_skia
def test_sidecar_refuses_a_broken_rotation(binary, tmp_path) -> None:
    from krok_helper.subtitle_render.native.sidecar import NativeRendererError

    with pytest.raises(NativeRendererError):
        _render(binary, dict(_scene(tmp_path).to_ir(), rotation="left"), [900])


def test_editor_turns_the_spectrum(editor) -> None:
    host, ed, emitted = editor
    ed.set_config(AudioVisualizerConfig(enabled=True, preset="led_equalizer"))
    ed._rotation_spin.setValue(-30)
    ed._mirror_check.setChecked(True)
    ed._flip_check.setChecked(True)
    assert (emitted[-1].rotation, emitted[-1].mirror, emitted[-1].flip) == (-30.0, True, True)
    ed._reset_place_button.click()
    assert PLACEMENT_RESET.items() <= vars(emitted[-1]).items()
    assert ed._rotation_spin.value() == 0 and not ed._mirror_check.isChecked() and not ed._flip_check.isChecked()
    host.screen_size = lambda: (1080, 1920, 60)
    for edge, button in ed._edge_buttons.items():
        button.click()
        assert edge_placement("led_equalizer", "default", edge, 1080 / 1920).items() <= vars(emitted[-1]).items()
    ed._cards["neon_ring"].chosen.emit("neon_ring")
    assert edge_placement("neon_ring", "default", "right", 1080 / 1920).items() <= vars(emitted[-1]).items()
    assert emitted[-1].rotation == 0.0
