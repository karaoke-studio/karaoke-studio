"""音频可视化特征的二进制文件格式（Python 写，Skia sidecar 读）。

全部小端。布局::

    header  <4s H H I I I H H I f f>
            magic "LKVZ", 格式版本, 保留, 分析帧率, 采样率, 帧数,
            频段数, 波形点数, 时长毫秒, 最低频率, 最高频率
    f32[band_count + 1]            频段边界 Hz
    u16[frames * band_count]       频段强度（行优先，帧 × 频段）
    u16[frames] × 5                level, low, high, beat, pulse（依次）
    f64[frames]                    level_integral
    i16[frames * waveform_points]  波形
    u32 u32 u32                    低频谱帧率、帧数、频点数（格式 2 起）
    f32[bins]                      低频谱各频点 Hz
    f32[bins]                      低频谱各频点的高分位幅度
    u16[spectrum_frames * bins]    低频谱线性幅度（行优先，帧 × 频点）
    （以上低频谱段再重复一次，内容为快速谱；格式 3 起）
    u16[frames]                    线性振幅 amplitude（格式 3 起）
    u16[frames]                    段落能量 energy（格式 4 起）
    u32                            节拍网格的拍数（格式 4 起）
    f32[beats * 3]                 每拍的时刻（秒）、力度、是否小节首拍

强度量化为 ``round(x * 65535)``，波形为 ``round(x * 32767)``。``level_integral``
保留双精度。新增内容只能追加在末尾并递增 :data:`FORMAT_VERSION`。
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

from krok_helper.subtitle_render.domain.audio_visualizer import VisualizerAnalysisParams
from krok_helper.subtitle_render.engine.visualizer.analysis import VisualizerFeatures

MAGIC = b"LKVZ"
FORMAT_VERSION = 4
_HEADER = struct.Struct("<4sHHIIIHHIff")
_SPECTRUM_HEADER = struct.Struct("<III")
_COUNT = struct.Struct("<I")
_UNIT_SCALE = 65535.0
_WAVE_SCALE = 32767.0
_ENERGY_FIELDS = ("level", "low", "high", "beat", "pulse")
_SPECTRA = ("spectrum", "snap")


class FeatureFileError(ValueError):
    """特征文件损坏、截断或版本不符。"""


def _quantize_unit(values: np.ndarray) -> np.ndarray:
    return np.rint(np.clip(values, 0.0, 1.0) * _UNIT_SCALE).astype("<u2")


def encode_features(features: VisualizerFeatures) -> bytes:
    frames, bands = features.frame_count, features.band_count
    points = int(features.waveform.shape[1])
    header = _HEADER.pack(
        MAGIC,
        FORMAT_VERSION,
        0,
        features.rate,
        features.sample_rate,
        frames,
        bands,
        points,
        max(int(features.duration_ms), 0),
        float(features.params.min_freq_hz),
        float(features.params.max_freq_hz),
    )
    parts = [
        header,
        np.asarray(features.band_edges_hz, dtype="<f4").tobytes(),
        _quantize_unit(features.bands).tobytes(),
    ]
    parts.extend(_quantize_unit(getattr(features, name)).tobytes() for name in _ENERGY_FIELDS)
    parts.append(np.asarray(features.level_integral, dtype="<f8").tobytes())
    parts.append(np.rint(np.clip(features.waveform, -1.0, 1.0) * _WAVE_SCALE).astype("<i2").tobytes())
    for name in _SPECTRA:
        values = getattr(features, name)
        parts.append(_SPECTRUM_HEADER.pack(getattr(features, f"{name}_rate"), *values.shape))
        parts.append(np.asarray(getattr(features, f"{name}_hz"), dtype="<f4").tobytes())
        parts.append(np.asarray(getattr(features, f"{name}_peaks"), dtype="<f4").tobytes())
        parts.append(_quantize_unit(values).tobytes())
    parts.append(_quantize_unit(features.amplitude).tobytes())
    parts.append(_quantize_unit(features.energy).tobytes())
    parts.append(_COUNT.pack(len(features.beats)))
    parts.append(np.asarray(features.beats, dtype="<f4").tobytes())
    return b"".join(parts)


def decode_features(data: bytes, params: VisualizerAnalysisParams | None = None) -> VisualizerFeatures:
    """解码特征文件；``params`` 缺省时按文件头恢复频段范围，平滑参数记为默认值。"""
    if len(data) < _HEADER.size:
        raise FeatureFileError("audio visualizer feature file is truncated")
    (magic, version, _reserved, rate, sample_rate, frames, bands, points, duration_ms,
     min_freq, max_freq) = _HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise FeatureFileError("not an audio visualizer feature file")
    if version != FORMAT_VERSION:
        raise FeatureFileError(f"unsupported audio visualizer feature version {version}")
    if rate <= 0 or sample_rate <= 0 or frames <= 0 or bands <= 0 or points <= 0:
        raise FeatureFileError("audio visualizer feature header is invalid")
    expected = (
        _HEADER.size
        + 4 * (bands + 1)
        + 2 * frames * bands
        + 2 * frames * len(_ENERGY_FIELDS)
        + 8 * frames
        + 2 * frames * points
    )
    for _name in _SPECTRA:
        if len(data) < expected + _SPECTRUM_HEADER.size:
            raise FeatureFileError("audio visualizer feature file size does not match its header")
        spectrum_rate, spectrum_frames, bins = _SPECTRUM_HEADER.unpack_from(data, expected)
        if spectrum_rate <= 0 or spectrum_frames <= 0 or bins <= 1:
            raise FeatureFileError("audio visualizer spectrum header is invalid")
        expected += _SPECTRUM_HEADER.size + 8 * bins + 2 * spectrum_frames * bins
    expected += 2 * 2 * frames + _COUNT.size
    if len(data) < expected:
        raise FeatureFileError("audio visualizer feature file size does not match its header")
    (beat_total,) = _COUNT.unpack_from(data, expected - _COUNT.size)
    expected += 4 * 3 * beat_total
    if len(data) != expected:
        raise FeatureFileError("audio visualizer feature file size does not match its header")
    offset = _HEADER.size

    def take(dtype: str, count: int) -> np.ndarray:
        nonlocal offset
        array = np.frombuffer(data, dtype=dtype, count=count, offset=offset)
        offset += array.nbytes
        return array

    edges = take("<f4", bands + 1).astype(np.float64)
    band_values = take("<u2", frames * bands).reshape(frames, bands).astype(np.float32) / _UNIT_SCALE
    energies = {
        name: take("<u2", frames).astype(np.float32) / _UNIT_SCALE for name in _ENERGY_FIELDS
    }
    integral = take("<f8", frames).astype(np.float64)
    waveform = take("<i2", frames * points).reshape(frames, points).astype(np.float32) / _WAVE_SCALE
    spectra: dict[str, int | np.ndarray] = {}
    for name in _SPECTRA:
        spectrum_rate, spectrum_frames, bins = _SPECTRUM_HEADER.unpack_from(data, offset)
        offset += _SPECTRUM_HEADER.size
        spectra[f"{name}_rate"] = int(spectrum_rate)
        spectra[f"{name}_hz"] = take("<f4", bins).astype(np.float64)
        spectra[f"{name}_peaks"] = take("<f4", bins).astype(np.float32)
        values = take("<u2", spectrum_frames * bins).reshape(spectrum_frames, bins)
        spectra[name] = values.astype(np.float32) / _UNIT_SCALE
    spectra["amplitude"] = take("<u2", frames).astype(np.float32) / _UNIT_SCALE
    spectra["energy"] = take("<u2", frames).astype(np.float32) / _UNIT_SCALE
    offset += _COUNT.size
    spectra["beats"] = take("<f4", 3 * beat_total).reshape(beat_total, 3).astype(np.float32)
    if params is None:
        params = VisualizerAnalysisParams(
            band_count=int(bands), min_freq_hz=float(min_freq), max_freq_hz=float(max_freq)
        )
    return VisualizerFeatures(
        rate=int(rate),
        sample_rate=int(sample_rate),
        duration_ms=int(duration_ms),
        params=params,
        band_edges_hz=edges,
        bands=band_values,
        level_integral=integral,
        waveform=waveform,
        **spectra,
        **energies,
    )


def read_feature_header(path: Path) -> dict[str, int | float]:
    """只读文件头（供 IR 记录帧数与频段数，不必载入整份数据）。"""
    with open(path, "rb") as handle:
        raw = handle.read(_HEADER.size)
    if len(raw) < _HEADER.size:
        raise FeatureFileError("audio visualizer feature file is truncated")
    (magic, version, _reserved, rate, sample_rate, frames, bands, points, duration_ms,
     min_freq, max_freq) = _HEADER.unpack(raw)
    if magic != MAGIC or version != FORMAT_VERSION:
        raise FeatureFileError("not a supported audio visualizer feature file")
    return {
        "rate": rate,
        "sample_rate": sample_rate,
        "frame_count": frames,
        "band_count": bands,
        "waveform_points": points,
        "duration_ms": duration_ms,
        "min_freq_hz": min_freq,
        "max_freq_hz": max_freq,
    }


__all__ = [
    "FORMAT_VERSION",
    "FeatureFileError",
    "decode_features",
    "encode_features",
    "read_feature_header",
]
