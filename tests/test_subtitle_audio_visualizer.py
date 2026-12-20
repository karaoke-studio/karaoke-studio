"""音频可视化 P1：领域模型、工程保存、特征分析、特征文件与缓存。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from krok_helper.errors import ProcessingError
from krok_helper.subtitle_render.domain.audio_visualizer import (
    DEFAULT_VISUALIZER_PRESET,
    VISUALIZER_PRESETS,
    AudioVisualizerConfig,
    VisualizerAnalysisParams,
    audio_visualizer_from_dict,
    audio_visualizer_to_dict,
)
from krok_helper.subtitle_render.engine.visualizer import analysis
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
)
from krok_helper.subtitle_render.engine.visualizer.feature_file import (
    FeatureFileError,
    decode_features,
    encode_features,
    read_feature_header,
)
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
    assert len(VISUALIZER_PRESETS) == 6
    for preset in VISUALIZER_PRESETS:
        config = AudioVisualizerConfig(enabled=True, preset=preset, color_scheme="fire", band_count=96,
                                       min_freq_hz=60, max_freq_hz=12_000, attack_ms=5, release_ms=300)
        assert audio_visualizer_from_dict(audio_visualizer_to_dict(config)) == config


def test_config_from_dict_tolerates_garbage() -> None:
    assert audio_visualizer_from_dict(None) == AudioVisualizerConfig()
    restored = audio_visualizer_from_dict({"enabled": "yes", "band_count": "abc", "preset": 3})
    assert restored.enabled is False
    assert restored.band_count == AudioVisualizerConfig().band_count
    assert restored.preset == DEFAULT_VISUALIZER_PRESET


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


def test_silence_stays_dark() -> None:
    features = analyze_samples(np.zeros(SAMPLE_RATE, np.float32), SAMPLE_RATE, VisualizerAnalysisParams())
    assert float(features.bands.max()) == 0.0
    assert float(features.level.max()) == 0.0
    assert float(features.beat.max()) == 0.0
    assert float(np.abs(features.waveform).max()) == 0.0


def test_beats_are_detected_on_kicks() -> None:
    times = [0.5, 1.0, 1.5, 2.0, 2.5]
    features = analyze_samples(_kicks(times, 3.0), SAMPLE_RATE, VisualizerAnalysisParams())
    detected = np.nonzero(features.beat > 0)[0] / ANALYSIS_RATE
    assert len(detected) == len(times)
    assert np.all(np.abs(detected - np.array(times)) < 0.05)
    first = int(round(times[0] * ANALYSIS_RATE))
    assert features.pulse[first + 6] < features.pulse[first]
    assert features.low[first + 2] > features.low[first - 12]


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
    features = analyze_samples(_kicks([0.2], 0.6) + _sine(1500, 0.6, 0.3), SAMPLE_RATE, params)
    data = encode_features(features)
    restored = decode_features(data, params)
    assert restored.frame_count == features.frame_count
    np.testing.assert_allclose(restored.bands, features.bands, atol=1 / 65535)
    np.testing.assert_allclose(restored.pulse, features.pulse, atol=1 / 65535)
    np.testing.assert_allclose(restored.waveform, features.waveform, atol=1 / 32767)
    np.testing.assert_array_equal(restored.level_integral, features.level_integral)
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
        )
    }
    assert len(keys) == 6
    assert feature_cache_key("abd", base) not in keys


def test_decode_command_reads_first_audio_stream_as_mono_float() -> None:
    command = decode_command("ffmpeg", Path("clip.mp4"), SAMPLE_RATE)
    assert command[command.index("-map") + 1] == "0:a:0"
    assert command[command.index("-ac") + 1] == "1"
    assert command[command.index("-ar") + 1] == str(SAMPLE_RATE)
    assert command[command.index("-f") + 1] == "f32le"
