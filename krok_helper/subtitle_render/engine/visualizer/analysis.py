"""音频可视化的逐帧特征分析（纯 numpy，不读文件、不调用 ffmpeg）。

特征按固定分析帧率 :data:`ANALYSIS_RATE` 采样，与导出帧率无关：第 ``k`` 帧描述
``k / ANALYSIS_RATE`` 秒处、以该时刻为中心的一个窗口。预览和导出都按毫秒时间在
相邻两帧之间插值，因此同一份结果同时服务 60/120fps 导出与任意位置的预览拖动。

AE 模板需要手动「将音频转换为关键帧」再读出 Audio Level Max；这里改为对整首歌
取高分位数作为参考电平，自动得到 0–1 的归一化强度。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, exp

import numpy as np

from krok_helper.subtitle_render.domain.audio_visualizer import METER_AUTO, VisualizerAnalysisParams

ANALYSIS_RATE = 120
"""分析帧率（帧/秒）。60 与 120fps 导出的每一帧都落在分析帧上或其间。"""

ANALYSIS_SAMPLE_RATE = 48_000
FFT_SIZE = 4096
WAVEFORM_POINTS = 64
WAVEFORM_SPAN_SECONDS = 1 / 30
"""每帧波形线覆盖的时长（以帧中心对称）。"""

SPECTRAL_TILT_DB_PER_OCTAVE = 3.0
"""以 1 kHz 为轴的频谱倾斜补偿，让高频条不至于总是贴底。"""
BAND_DYNAMIC_RANGE_DB = 40.0
ENERGY_DYNAMIC_RANGE_DB = 32.0
REFERENCE_PERCENTILE = 99.5
SILENCE_REFERENCE_DB = -80.0
"""参考电平下限：几乎无声的素材不会被放大成满屏噪声。"""
ABSOLUTE_FLOOR_DB = -100.0
"""绝对底噪：低于它的一律为 0（数字静音经倾斜补偿后也不会亮）。"""

SPECTRUM_RATE = 40
"""线性低频谱的帧率：窗口有数百毫秒长，40 帧/秒插值已足够平滑。"""
SPECTRUM_SPLIT_HZ = 400.0
SPECTRUM_LOW_WINDOW_SECONDS = 0.35
SPECTRUM_HIGH_WINDOW_SECONDS = 0.25
SPECTRUM_PEAK_PERCENTILE = 98.0

AMPLITUDE_WINDOW_SECONDS = 0.04
AMPLITUDE_PEAK_PERCENTILE = 99.8
SNAP_RATE = 50
SNAP_WINDOW_SECONDS = 0.1
"""快速谱：窗口只有 100 毫秒，单个音符起落分明，代价是相邻音高会连成一片。"""
SNAP_SPLIT_HZ = 2_000.0
SNAP_MAX_HZ = 7_000.0

LOW_ENERGY_HZ = (20.0, 150.0)
HIGH_ENERGY_HZ = (4_000.0, 16_000.0)

BEAT_MIN_INTERVAL_SECONDS = 0.12
BEAT_THRESHOLD_WINDOW_SECONDS = 0.5
BEAT_THRESHOLD_DB = 1.5
BEAT_PEAK_RADIUS = 3
BEAT_MIN_LEVEL = 0.35
"""起拍后短时间内低频强度至少要达到这个归一化值，底噪起伏不算拍。"""
BEAT_LEVEL_LOOKAHEAD_SECONDS = 0.06
PULSE_DECAY_SECONDS = 0.18

GRID_RATE = 100
"""节拍网格的分析帧率；10 毫秒的误差肉眼看不出。"""
GRID_FFT_SIZE = 1024
GRID_BANDS = 40
GRID_BPM_RANGE = (50.0, 240.0)
GRID_BPM_CENTER = 120.0
GRID_BPM_SPREAD_OCTAVES = 0.7
"""速度先验：同样吻合时偏向每分钟 120 拍附近，避免取到一半或两倍速度。"""
GRID_PLAIN_BPM_CENTER = 140.0
GRID_PLAIN_BPM_SPREAD_OCTAVES = 0.9
GRID_THIRDS_WEIGHT = 0.6
"""三分之二、三分之四处也重复，说明把一拍半当成了一拍：按这个比例扣分。"""
GRID_LOW_WEIGHT = 6.0
GRID_TIGHTNESS = 100.0
"""越大，拍距越贴近全曲速度；越小，越迁就单个音头。"""
GRID_MIN_STRENGTH = 0.3
GRID_SILENCE_LEVEL = 0.12
METER_BEATS = {"4/4": 4, "3/4": 3, "2/4": 2, "6/8": 2}
"""一小节的拍数；6/8 按两个附点四分音符算两拍。"""
COMPOUND_BPM_RANGE = (40.0, 140.0)
COMPOUND_BPM_CENTER = 75.0
TRIPLE_MIN_BEATS = 24
TRIPLE_MARGIN = 0.08
"""自动判为三拍子所需的优势；拿不准时按最常见的四拍。"""

ENERGY_WINDOW_SECONDS = 3.0
ENERGY_QUIET_RATIO = 0.3
"""段落能量：几秒内的平均振幅低于响段的这个比例时记为 0。"""

_CHUNK_FRAMES = 512
_EPSILON = 1e-12


@dataclass(frozen=True)
class VisualizerFeatures:
    """一首音频的全部可视化特征。

    强度类数组均为 float32、取值 0–1；``waveform`` 为 -1–1；``level_integral``
    是 ``level`` 按秒累积的 float64 单调曲线（粒子按它决定出生时间，必须保留
    双精度，否则长曲目末端相邻帧的增量会被舍入吞掉）。
    """

    rate: int
    sample_rate: int
    duration_ms: int
    params: VisualizerAnalysisParams
    band_edges_hz: np.ndarray
    bands: np.ndarray
    level: np.ndarray
    low: np.ndarray
    high: np.ndarray
    beat: np.ndarray
    pulse: np.ndarray
    level_integral: np.ndarray
    waveform: np.ndarray
    spectrum_rate: int
    spectrum_hz: np.ndarray
    """线性低频谱各频点的频率（Hz，递增）。"""
    spectrum_peaks: np.ndarray
    """各频点在整首歌里的高分位幅度，绘制端据此给所取频段定标。"""
    spectrum: np.ndarray
    """线性幅度谱（帧 × 频点，按 ``spectrum_rate``）；整首歌的最大值为 1。"""
    snap_rate: int
    snap_hz: np.ndarray
    snap_peaks: np.ndarray
    snap: np.ndarray
    """窗口只有 100 毫秒的线性幅度谱，含义同上，延伸到 7 kHz。"""
    amplitude: np.ndarray
    """40 毫秒窗的线性均方根振幅（按 ``rate``）；整首歌的高分位为 1，更响处截到 1。

    ``level`` 是对数响度，密集的混音里几乎总贴着上沿；这条曲线保留鼓点之间的落差。
    """

    beats: np.ndarray
    """节拍网格（拍 × 3）：时刻（秒，递增）、力度 0–1、是否小节首拍（0 或 1）。

    ``beat`` 只标出低频突跳，密集的混音里会漏拍；这里按全曲速度推出均匀的拍点，
    力度取该处音头的强弱，近乎无声处的拍点不收录。
    """
    energy: np.ndarray
    """段落能量（按 ``rate``）：数秒平均振幅相对整首响段的高低，主歌低、副歌高。"""

    @property
    def frame_count(self) -> int:
        return int(self.bands.shape[0])

    @property
    def band_count(self) -> int:
        return int(self.bands.shape[1])


def band_edges(params: VisualizerAnalysisParams) -> np.ndarray:
    """对数等分的频段边界（``band_count + 1`` 个，单位 Hz）。"""
    return np.geomspace(params.min_freq_hz, params.max_freq_hz, params.band_count + 1)


def frame_count_for(sample_count: int, sample_rate: int, rate: int = ANALYSIS_RATE) -> int:
    """覆盖整段音频所需的分析帧数（最后一帧落在末尾样本处或其后）。"""
    if sample_count <= 0:
        return 1
    return int(ceil((sample_count - 1) * rate / sample_rate)) + 1


def _band_weights(edges: np.ndarray, sample_rate: int) -> np.ndarray:
    """频段 × FFT bin 的平均权重矩阵；窄于 bin 间距的低频段在相邻 bin 间线性插值。"""
    bins = FFT_SIZE // 2 + 1
    freqs = np.arange(bins) * (sample_rate / FFT_SIZE)
    weights = np.zeros((len(edges) - 1, bins), dtype=np.float64)
    for index, (low, high) in enumerate(zip(edges[:-1], edges[1:])):
        members = np.nonzero((freqs >= low) & (freqs < high))[0]
        if members.size:
            weights[index, members] = 1.0 / members.size
            continue
        center = float(np.sqrt(low * high))
        position = center / (sample_rate / FFT_SIZE)
        left = min(int(np.floor(position)), bins - 1)
        right = min(left + 1, bins - 1)
        fraction = position - left
        weights[index, left] += 1.0 - fraction
        weights[index, right] += fraction
    return weights


def _range_weights(low: float, high: float, sample_rate: int) -> np.ndarray:
    bins = FFT_SIZE // 2 + 1
    freqs = np.arange(bins) * (sample_rate / FFT_SIZE)
    members = (freqs >= low) & (freqs < min(high, sample_rate / 2))
    weights = np.zeros(bins, dtype=np.float64)
    if members.any():
        weights[members] = 1.0 / int(members.sum())
    return weights


def _to_db(power: np.ndarray) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(power, _EPSILON))


def _normalize_db(values_db: np.ndarray, dynamic_range_db: float) -> np.ndarray:
    reference = max(float(np.percentile(values_db, REFERENCE_PERCENTILE)), SILENCE_REFERENCE_DB)
    floor = max(reference - dynamic_range_db, ABSOLUTE_FLOOR_DB)
    return np.clip((values_db - floor) / (reference - floor), 0.0, 1.0)


def _smoothing_coefficient(milliseconds: int, rate: int) -> float:
    if milliseconds <= 0:
        return 1.0
    return 1.0 - exp(-1000.0 / (milliseconds * rate))


def smooth_attack_release(values: np.ndarray, attack_ms: int, release_ms: int, rate: int) -> np.ndarray:
    """沿时间轴的非对称一阶平滑：上升用 attack，回落用 release（对应 AE 的 Pulsation Smooth）。"""
    attack = _smoothing_coefficient(attack_ms, rate)
    release = _smoothing_coefficient(release_ms, rate)
    if attack == 1.0 and release == 1.0:
        return values.copy()
    result = np.empty_like(values)
    state = values[0].copy() if values.ndim > 1 else values[0]
    for index in range(values.shape[0]):
        target = values[index]
        coefficient = np.where(target > state, attack, release)
        state = state + coefficient * (target - state)
        result[index] = state
    return result


def _frame_centers(frame_total: int, sample_rate: int, rate: int) -> np.ndarray:
    return np.rint(np.arange(frame_total) * (sample_rate / rate)).astype(np.int64)


def _spectral_frames(samples: np.ndarray, sample_rate: int, rate: int, frame_total: int):
    """逐块产出 (帧加窗功率谱, 帧 RMS 功率)；功率以满幅正弦为 0 dB。"""
    half = FFT_SIZE // 2
    # 末帧中心可能比最后一个样本晚不到一帧间隔，尾部多补这一段零。
    tail = half + int(ceil(sample_rate / rate))
    padded = np.concatenate([np.zeros(half, np.float32), samples, np.zeros(tail, np.float32)])
    window = np.hanning(FFT_SIZE).astype(np.float64)
    amplitude_scale = (window.sum() / 2.0) ** 2
    energy_scale = float((window ** 2).sum())
    centers = _frame_centers(frame_total, sample_rate, rate)
    offsets = np.arange(FFT_SIZE)
    for start in range(0, frame_total, _CHUNK_FRAMES):
        chunk = centers[start:start + _CHUNK_FRAMES]
        blocks = padded[chunk[:, None] + offsets[None, :]].astype(np.float64) * window
        spectrum = np.fft.rfft(blocks, axis=1)
        power = (spectrum.real ** 2 + spectrum.imag ** 2) / amplitude_scale
        rms_power = (blocks ** 2).sum(axis=1) / energy_scale
        yield power, rms_power


def _waveform(samples: np.ndarray, sample_rate: int, rate: int, frame_total: int) -> np.ndarray:
    """每帧以帧中心对称取一小段波形，按块保留绝对值最大的带符号样本。"""
    span = max(int(round(sample_rate * WAVEFORM_SPAN_SECONDS)), WAVEFORM_POINTS)
    block = max(span // WAVEFORM_POINTS, 1)
    span = block * WAVEFORM_POINTS
    tail = span + int(ceil(sample_rate / rate))
    padded = np.concatenate([np.zeros(span, np.float32), samples, np.zeros(tail, np.float32)])
    centers = _frame_centers(frame_total, sample_rate, rate) + span - span // 2
    offsets = np.arange(span)
    peak = float(np.percentile(np.abs(samples), 99.9)) if samples.size else 0.0
    scale = 1.0 / peak if peak > 1e-6 else 0.0
    result = np.empty((frame_total, WAVEFORM_POINTS), dtype=np.float32)
    for start in range(0, frame_total, _CHUNK_FRAMES):
        chunk = centers[start:start + _CHUNK_FRAMES]
        segments = padded[chunk[:, None] + offsets[None, :]].reshape(len(chunk), WAVEFORM_POINTS, block)
        pick = np.abs(segments).argmax(axis=2)
        values = np.take_along_axis(segments, pick[..., None], axis=2)[..., 0]
        result[start:start + len(chunk)] = np.clip(values * scale, -1.0, 1.0)
    return result


def spectrum_frequencies() -> np.ndarray:
    """线性低频谱的频点：400 Hz 以下每 3 Hz 一个，往上到 2 kHz 每 10 Hz 一个。"""
    return np.concatenate([np.arange(10.0, SPECTRUM_SPLIT_HZ, 3.0), np.arange(SPECTRUM_SPLIT_HZ, 2001.0, 10.0)])


def snap_frequencies() -> np.ndarray:
    """快速谱的频点：2 kHz 以下每 10 Hz 一个，往上到 7 kHz 每 50 Hz 一个。"""
    return np.concatenate([np.arange(20.0, SNAP_SPLIT_HZ, 10.0), np.arange(SNAP_SPLIT_HZ, SNAP_MAX_HZ + 1.0, 50.0)])


def _decimated(samples: np.ndarray, sample_rate: int, target: int) -> tuple[np.ndarray, float]:
    """低通后抽取到 ``target`` Hz 左右，减少每个分析窗口的样本数。"""
    factor = max(sample_rate // target, 1)
    if factor == 1 or samples.size == 0:
        return samples, float(sample_rate)
    half = 8 * factor
    taps = np.arange(-half, half + 1)
    kernel = (np.sinc(taps / factor) * np.hanning(taps.size)).astype(np.float32)
    kernel /= kernel.sum()
    count = -(-samples.size // factor)
    padded = np.concatenate([np.zeros(half, np.float32), samples, np.zeros(half + factor, np.float32)])
    windows = np.lib.stride_tricks.sliding_window_view(padded, taps.size)[::factor][:count]
    return windows @ kernel, sample_rate / factor


def _linear_spectrum(samples: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """返回 (频点, 各频点高分位幅度, 帧 × 频点的线性幅度谱)。

    AE 的 Audio Spectrum 画的就是这种谱：一小段低频按 Hz 等距铺开、幅度不取对数，
    窗口长数百毫秒，所以相邻音高各自成峰，峰与峰之间落回底部。
    """
    frequencies = spectrum_frequencies()
    low = frequencies < SPECTRUM_SPLIT_HZ
    windows = ((low, SPECTRUM_LOW_WINDOW_SECONDS), (~low, SPECTRUM_HIGH_WINDOW_SECONDS))
    return _spectrum(samples, sample_rate, frequencies, windows, SPECTRUM_RATE, 6_000)


def _snap_spectrum(samples: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """与 :func:`_linear_spectrum` 相同，窗口更短、频段更宽。"""
    frequencies = snap_frequencies()
    windows = ((np.ones(frequencies.size, dtype=bool), SNAP_WINDOW_SECONDS),)
    return _spectrum(samples, sample_rate, frequencies, windows, SNAP_RATE, 16_000)


def _spectrum(
    samples: np.ndarray,
    sample_rate: int,
    frequencies: np.ndarray,
    windows: tuple[tuple[np.ndarray, float], ...],
    frame_rate: int,
    target_rate: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mono, rate = _decimated(samples, sample_rate, target_rate)
    frames = frame_count_for(samples.size, sample_rate, frame_rate)
    result = np.empty((frames, frequencies.size), dtype=np.float32)
    for chosen, seconds in windows:
        size = max(int(round(seconds * rate)), 8)
        window = np.hanning(size + 2)[1:-1]
        phase = 2.0 * np.pi * np.outer(np.arange(size), frequencies[chosen]) / rate
        scale = (window / (window.sum() / 2.0))[:, None]
        real, imaginary = (np.cos(phase) * scale).astype(np.float32), (np.sin(phase) * scale).astype(np.float32)
        half = size // 2
        padded = np.concatenate([np.zeros(half, np.float32), mono, np.zeros(size + int(rate), np.float32)])
        starts = np.rint(np.arange(frames) * rate / frame_rate).astype(np.int64)
        offsets = np.arange(size)
        for start in range(0, frames, _CHUNK_FRAMES):
            blocks = padded[starts[start:start + _CHUNK_FRAMES, None] + offsets[None, :]]
            result[start:start + len(blocks), chosen] = np.hypot(blocks @ real, blocks @ imaginary)
    # 频点高于奈奎斯特频率的部分只会是镜像。
    result[:, frequencies >= rate / 2.0] = 0.0
    peak = float(result.max()) if result.size else 0.0
    if peak > 10.0 ** (SILENCE_REFERENCE_DB / 20.0):
        result /= peak
    else:
        result[:] = 0.0
    return frequencies, np.percentile(result, SPECTRUM_PEAK_PERCENTILE, axis=0).astype(np.float32), result


def _beats(low_db: np.ndarray, low_level: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """低频能量的正向跃变做起拍检测，返回 (起拍强度脉冲, 指数衰减包络)。

    ``low_level`` 是未平滑的归一化低频强度；跃变之后的短窗口内必须足够响，
    否则只是底噪起伏。
    """
    flux = np.maximum(np.diff(low_db, prepend=low_db[:1]), 0.0)
    lookahead = max(int(round(BEAT_LEVEL_LOOKAHEAD_SECONDS * rate)), 1)
    ahead = np.pad(low_level, (0, lookahead), mode="edge")
    loud = np.lib.stride_tricks.sliding_window_view(ahead, lookahead + 1).max(axis=1) >= BEAT_MIN_LEVEL
    radius = max(int(round(BEAT_THRESHOLD_WINDOW_SECONDS * rate)), 1)
    padded = np.pad(flux, radius, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * radius + 1)
    threshold = np.median(windows, axis=1) + BEAT_THRESHOLD_DB
    peak_padded = np.pad(flux, BEAT_PEAK_RADIUS, mode="constant", constant_values=-np.inf)
    local_max = np.lib.stride_tricks.sliding_window_view(peak_padded, 2 * BEAT_PEAK_RADIUS + 1).max(axis=1)
    candidates = np.nonzero((flux >= local_max) & (flux > threshold) & loud)[0]
    strength_reference = float(np.percentile(flux[candidates], 95)) if candidates.size else 1.0
    min_gap = max(int(round(BEAT_MIN_INTERVAL_SECONDS * rate)), 1)
    beat = np.zeros_like(flux, dtype=np.float32)
    last = -min_gap
    for index in candidates:
        if index - last < min_gap:
            continue
        beat[index] = min(float(flux[index]) / max(strength_reference, _EPSILON), 1.0)
        last = int(index)
    decay = exp(-1.0 / (PULSE_DECAY_SECONDS * rate))
    pulse = np.empty_like(beat)
    state = 0.0
    for index, value in enumerate(beat):
        state = max(float(value), state * decay)
        pulse[index] = state
    return beat, pulse


def _amplitude(mono: np.ndarray, sample_rate: int, rate: int, frame_total: int) -> np.ndarray:
    energy = np.concatenate(([0.0], np.cumsum(np.square(mono, dtype=np.float64))))
    centers = np.arange(frame_total) * sample_rate / rate
    half = AMPLITUDE_WINDOW_SECONDS * sample_rate / 2
    first = np.clip(np.rint(centers - half).astype(np.int64), 0, mono.size)
    last = np.clip(np.rint(centers + half).astype(np.int64), 0, mono.size)
    values = np.sqrt(np.maximum(energy[last] - energy[first], 0.0) / (2 * half))
    # 用高分位定标：个别瞬间的尖峰不该把整首歌压低。
    peak = float(np.percentile(values, AMPLITUDE_PEAK_PERCENTILE)) if values.size else 0.0
    return np.clip(values / peak if peak > 1e-6 else np.zeros_like(values), 0.0, 1.0).astype(np.float32)


def _onset_strength(mono: np.ndarray, sample_rate: int) -> np.ndarray:
    """各频段对数幅度的上升量之和（每秒 ``GRID_RATE`` 帧）：鼓点与换音处成峰。"""
    half = GRID_FFT_SIZE // 2
    frames = frame_count_for(mono.size, sample_rate, GRID_RATE)
    padded = np.concatenate([np.zeros(half, np.float32), mono, np.zeros(GRID_FFT_SIZE + sample_rate // GRID_RATE, np.float32)])
    window = np.hanning(GRID_FFT_SIZE).astype(np.float32)
    freqs = np.arange(half + 1) * (sample_rate / GRID_FFT_SIZE)
    edges = np.unique(np.searchsorted(freqs, np.geomspace(30.0, min(16_000.0, sample_rate / 2), GRID_BANDS + 1)))
    starts = _frame_centers(frames, sample_rate, GRID_RATE)
    offsets = np.arange(GRID_FFT_SIZE)
    levels = np.empty((frames, edges.size - 1), dtype=np.float32)
    for start in range(0, frames, _CHUNK_FRAMES):
        blocks = padded[starts[start:start + _CHUNK_FRAMES, None] + offsets[None, :]] * window
        totals = np.cumsum(np.abs(np.fft.rfft(blocks, axis=1)), axis=1)
        totals = np.concatenate([np.zeros((len(blocks), 1)), totals], axis=1)
        levels[start:start + len(blocks)] = (totals[:, edges[1:]] - totals[:, edges[:-1]]) / np.diff(edges)
    peak = float(np.percentile(levels, REFERENCE_PERCENTILE))
    if frames < 3 or peak <= 1e-3:
        return np.zeros(frames)
    decibels = 20.0 * np.log10(np.maximum(levels, 1e-3 * peak))
    flux = np.zeros(frames)
    # 底鼓和贝斯定拍，踩镲常在反拍上：低频段加重。
    weights = np.where(freqs[edges[:-1]] < LOW_ENERGY_HZ[1], GRID_LOW_WEIGHT, 1.0)
    flux[1:-1] = np.maximum(decibels[2:] - decibels[:-2], 0.0) @ (weights / weights.sum())
    flux = np.maximum(flux - np.convolve(flux, np.ones(GRID_RATE) / GRID_RATE, "same")[:frames], 0.0)
    kernel = np.exp(-0.5 * (np.arange(-8, 9) / 2.0) ** 2)
    smooth = np.convolve(flux, kernel, "same")[:frames]
    deviation = float(flux.std())
    return smooth / deviation if deviation > 1e-9 else np.zeros(frames)


def _plain_beat_period(onsets: np.ndarray) -> int:
    """一拍对半分的歌：一、二、四、八拍处都像，而三分之二、三分之四拍处不像的间隔。

    切分多的快歌里，一拍半处往往和一拍处一样像；真正的拍不会在它的三分之二处重复，一拍半会。
    """
    fastest, slowest = (60.0 * GRID_RATE / bpm for bpm in reversed(GRID_BPM_RANGE))
    lags = np.arange(fastest, slowest + 0.25, 0.25)  # 隔八拍再比，差半帧就会错开
    size = 1 << int(np.ceil(np.log2(onsets.size + 8 * slowest + 3)))
    spectrum = np.fft.rfft(onsets, size)
    correlation = np.fft.irfft(spectrum * np.conj(spectrum), size)
    nearby = np.maximum(np.maximum(correlation[:-2], correlation[1:-1]), correlation[2:])

    def likeness(times: float) -> np.ndarray:
        return nearby[np.rint(lags * times).astype(int) - 1]

    score = sum(likeness(times) for times in (1, 2, 4, 8)) / 4
    score = score - GRID_THIRDS_WEIGHT * (likeness(2 / 3) + likeness(4 / 3)) / 2
    octaves = np.log2(lags * GRID_PLAIN_BPM_CENTER / (60.0 * GRID_RATE))
    prior = np.exp(-0.5 * (octaves / GRID_PLAIN_BPM_SPREAD_OCTAVES) ** 2)
    return int(round(float(lags[int(np.argmax((score - score.min()) * prior))])))


def _beat_period(onsets: np.ndarray, meter: str) -> int:
    """全曲一拍的帧数：自相关在一拍、数拍处都高的间隔，按速度先验加权。"""
    if meter not in ("3/4", "6/8"):
        return _plain_beat_period(onsets)
    compound = meter == "6/8"
    bpm_range, center = (COMPOUND_BPM_RANGE, COMPOUND_BPM_CENTER) if compound else (GRID_BPM_RANGE, GRID_BPM_CENTER)
    slowest, fastest = (int(round(60.0 * GRID_RATE / bpm)) for bpm in bpm_range)
    lags = np.arange(fastest, slowest + 1)
    size = 1 << int(np.ceil(np.log2(onsets.size + 6 * slowest + 1)))
    spectrum = np.fft.rfft(onsets, size)
    correlation = np.fft.irfft(spectrum * np.conj(spectrum), size)
    near, far = (2, 4) if compound else (3, 6)
    comb = correlation[lags] + 0.5 * correlation[near * lags] + 0.25 * correlation[far * lags]
    if compound:
        # 一拍要能再分成三个八分音符，否则会把两个八分音符当成一拍。
        comb = comb + 0.5 * correlation[np.rint(lags / 3).astype(int)] + 0.5 * correlation[np.rint(2 * lags / 3).astype(int)]
    octaves = np.log2(lags * center / (60.0 * GRID_RATE))
    period = int(lags[int(np.argmax(comb * np.exp(-0.5 * (octaves / GRID_BPM_SPREAD_OCTAVES) ** 2)))])
    if meter == "3/4" and period >= 2 * fastest:
        # 快歌也可能两拍当一拍：那样隔一拍半（正好一小节）反而比隔一拍更像。
        window = np.arange(int(round(1.5 * period)) - 2, int(round(1.5 * period)) + 3)
        if correlation[window].max() > correlation[period]:
            period = int(round(window[int(np.argmax(correlation[window]))] / 3))
    if meter == "3/4" and period >= 3 * fastest:
        # 快速圆舞曲容易把整个小节当成一拍：三分之一处若也有清楚的重复，那才是拍。
        third = int(round(period / 3))
        window = np.arange(third - 2, third + 3)
        if correlation[window].max() > 0.3 * correlation[period]:
            period = int(window[int(np.argmax(correlation[window]))])
    return period


def _beats_per_bar(profiles: np.ndarray, strength: np.ndarray) -> int:
    """三拍还是四拍一小节：看相隔几拍的音色与力度最像。"""
    if len(profiles) < TRIPLE_MIN_BEATS:
        return 4
    # 只看拍与拍之间的差别；每段减去附近的平均，免得主副歌的差异盖过小节。
    kernel = np.ones(12) / 12
    features = np.column_stack([profiles, strength[:, None] * np.sqrt(profiles.shape[1])])
    spread = np.maximum(features.std(axis=0), 1e-6)
    features = features / spread
    local = np.apply_along_axis(lambda column: np.convolve(column, kernel, "same"), 0, features)
    features = (features - local)[6:-6]
    norms = np.maximum(np.linalg.norm(features, axis=1), 1e-6)
    features = features / norms[:, None]

    def likeness(lag: int) -> float:
        return float((features[lag:] * features[:-lag]).sum(axis=1).mean()) if len(features) > lag else 0.0

    triple = (likeness(3) + likeness(6) + likeness(9)) / 3
    quadruple = (likeness(2) + likeness(4) + likeness(8)) / 3
    return 3 if triple > max(quadruple, 0.0) + TRIPLE_MARGIN else 4


def _downbeat_phase(hits: np.ndarray, profiles: np.ndarray, heard: np.ndarray, per_bar: int) -> int:
    """小节首拍是哪一种相位：平均起音重，而且前后各一小节的音色差别大（和弦多在小节线上换）。"""
    totals = np.concatenate([np.zeros((1, profiles.shape[1])), np.cumsum(profiles, axis=0)])
    change = np.zeros(hits.size)
    if hits.size > 2 * per_bar:
        # 两边各取整小节，鼓点的花样在每种相位里都一样，互相抵消。
        after = totals[2 * per_bar:] - totals[per_bar:-per_bar]
        before = totals[per_bar:-per_bar] - totals[:-2 * per_bar]
        change[per_bar:hits.size - per_bar + 1] = np.linalg.norm(after - before, axis=1)
    phase = np.arange(hits.size) % per_bar

    def shares(values: np.ndarray) -> np.ndarray:
        means = np.array([values[heard & (phase == k)].mean() if (heard & (phase == k)).any() else 0.0
                          for k in range(per_bar)])
        return means / max(float(means.mean()), 1e-9)

    return int(np.argmax(shares(np.minimum(hits, 2.0)) + shares(change)))


def _beat_grid(
    mono: np.ndarray, sample_rate: int, level: np.ndarray, rate: int, bands: np.ndarray, meter: str = METER_AUTO
) -> np.ndarray:
    """动态规划求拍点：既落在音头上，相邻间隔又贴近全曲速度。"""
    onsets = _onset_strength(mono, sample_rate)
    empty = np.zeros((0, 3), dtype=np.float32)
    if onsets.size < GRID_RATE or not onsets.any():
        return empty
    period = _beat_period(onsets, meter)
    reach = np.arange(-2 * period, -(period // 2) + 1)
    penalty = -GRID_TIGHTNESS * np.log(-reach / period) ** 2
    score = onsets.copy()
    previous = np.full(onsets.size, -1)
    for index in range(2 * period, onsets.size):
        options = score[index + reach] + penalty
        best = int(np.argmax(options))
        score[index] = onsets[index] + options[best]
        previous[index] = index + reach[best]
    tail = max(onsets.size - 2 * period, 0)
    index = tail + int(np.argmax(score[tail:]))
    found = []
    while index >= 0:
        found.append(index)
        index = int(previous[index])
    frames = np.array(found[::-1])
    seconds = frames / GRID_RATE
    at = np.minimum(np.rint(seconds * rate).astype(np.int64), level.size - 1)
    heard = level[at] >= GRID_SILENCE_LEVEL
    if not heard.any():
        return empty
    hits = np.array([onsets[max(i - 3, 0):i + 4].max() for i in frames])
    reference = max(float(np.percentile(hits[heard], 80)), 1e-6)
    strength = np.clip(GRID_MIN_STRENGTH + (1.0 - GRID_MIN_STRENGTH) * hits / reference, 0.0, 1.0)
    # 每拍起音后的一小段：低音与和声在小节首拍换，军鼓在弱拍响。
    profiles = np.stack([bands[i:i + max(int(0.12 * rate), 1)].mean(axis=0) for i in at])
    per_bar = _beats_per_bar(profiles[heard], strength[heard]) if meter == METER_AUTO else METER_BEATS[meter]
    # 静音处的拍也要数，停顿之后才不会错位。
    bar = (np.arange(strength.size) - _downbeat_phase(hits / reference, profiles, heard, per_bar)) % per_bar == 0
    return np.stack([seconds, strength, bar], axis=1)[heard].astype(np.float32)


def _section_energy(amplitude: np.ndarray, rate: int) -> np.ndarray:
    width = max(int(ENERGY_WINDOW_SECONDS * rate), 1)
    totals = np.concatenate(([0.0], np.cumsum(amplitude, dtype=np.float64)))
    centers = np.arange(amplitude.size)
    first, last = np.maximum(centers - width // 2, 0), np.minimum(centers + width // 2 + 1, amplitude.size)
    mean = (totals[last] - totals[first]) / (last - first)
    loud = float(np.percentile(mean, 90))
    if loud <= 1e-6:
        return np.zeros(amplitude.size, dtype=np.float32)
    return np.clip((mean / loud - ENERGY_QUIET_RATIO) / (0.95 - ENERGY_QUIET_RATIO), 0.0, 1.0).astype(np.float32)


def analyze_samples(
    samples: np.ndarray,
    sample_rate: int,
    params: VisualizerAnalysisParams,
    *,
    rate: int = ANALYSIS_RATE,
) -> VisualizerFeatures:
    """分析单声道浮点样本（满幅 ±1），返回逐分析帧的全部特征。"""
    mono = np.asarray(samples, dtype=np.float32).reshape(-1)
    sample_rate = int(sample_rate)
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    frame_total = frame_count_for(mono.size, sample_rate, rate)
    edges = band_edges(params)
    weights = _band_weights(edges, sample_rate)
    low_weights = _range_weights(*LOW_ENERGY_HZ, sample_rate)
    high_weights = _range_weights(*HIGH_ENERGY_HZ, sample_rate)
    centers = np.sqrt(edges[:-1] * edges[1:])
    tilt = SPECTRAL_TILT_DB_PER_OCTAVE * np.log2(centers / 1000.0)

    band_db = np.empty((frame_total, params.band_count), dtype=np.float64)
    level_db = np.empty(frame_total, dtype=np.float64)
    low_db = np.empty(frame_total, dtype=np.float64)
    high_db = np.empty(frame_total, dtype=np.float64)
    cursor = 0
    for power, rms_power in _spectral_frames(mono, sample_rate, rate, frame_total):
        stop = cursor + power.shape[0]
        band_db[cursor:stop] = _to_db(power @ weights.T) + tilt
        level_db[cursor:stop] = _to_db(rms_power)
        low_db[cursor:stop] = _to_db(power @ low_weights)
        high_db[cursor:stop] = _to_db(power @ high_weights)
        cursor = stop

    attack, release = params.attack_ms, params.release_ms
    bands = smooth_attack_release(_normalize_db(band_db, BAND_DYNAMIC_RANGE_DB), attack, release, rate)
    level = smooth_attack_release(_normalize_db(level_db, ENERGY_DYNAMIC_RANGE_DB), attack, release, rate)
    low_level = _normalize_db(low_db, ENERGY_DYNAMIC_RANGE_DB)
    low = smooth_attack_release(low_level, attack, release, rate)
    high = smooth_attack_release(_normalize_db(high_db, ENERGY_DYNAMIC_RANGE_DB), attack, release, rate)
    beat, pulse = _beats(low_db, low_level, rate)
    level_integral = np.cumsum(level.astype(np.float64)) / rate
    duration_ms = int(round(mono.size * 1000 / sample_rate))
    spectrum_hz, spectrum_peaks, spectrum = _linear_spectrum(mono, sample_rate)
    snap_hz, snap_peaks, snap = _snap_spectrum(mono, sample_rate)
    amplitude = _amplitude(mono, sample_rate, rate, frame_total)
    return VisualizerFeatures(
        rate=rate,
        sample_rate=sample_rate,
        duration_ms=duration_ms,
        params=params,
        band_edges_hz=edges,
        bands=bands.astype(np.float32),
        level=level.astype(np.float32),
        low=low.astype(np.float32),
        high=high.astype(np.float32),
        beat=beat,
        pulse=pulse,
        level_integral=level_integral,
        waveform=_waveform(mono, sample_rate, rate, frame_total),
        spectrum_rate=SPECTRUM_RATE,
        spectrum_hz=spectrum_hz,
        spectrum_peaks=spectrum_peaks,
        spectrum=spectrum,
        snap_rate=SNAP_RATE,
        snap_hz=snap_hz,
        snap_peaks=snap_peaks,
        snap=snap,
        amplitude=amplitude,
        beats=_beat_grid(mono, sample_rate, level, rate, bands, params.meter),
        energy=_section_energy(amplitude, rate),
    )


__all__ = [
    "ANALYSIS_RATE",
    "ANALYSIS_SAMPLE_RATE",
    "FFT_SIZE",
    "WAVEFORM_POINTS",
    "VisualizerFeatures",
    "analyze_samples",
    "band_edges",
    "frame_count_for",
    "smooth_attack_release",
    "snap_frequencies",
    "spectrum_frequencies",
]
