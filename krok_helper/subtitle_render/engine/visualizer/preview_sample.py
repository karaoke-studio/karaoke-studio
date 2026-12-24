"""属性面板缩略图用的示例音乐特征。

缩略图不依赖用户的音频：这里合成一段 4 秒、120 BPM 的循环（底鼓、贝斯、和弦、
踩镲与上扫），分析后缓存为普通的特征文件，与成片走同一套 sidecar 绘制。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from krok_helper.subtitle_render.domain.audio_visualizer import AudioVisualizerConfig
from krok_helper.subtitle_render.engine.visualizer.cache import (
    VisualizerFeatureFile,
    default_cache_dir,
    load_or_analyze,
)

SAMPLE_SECONDS = 4.0
SAMPLE_VERSION = 1
_SAMPLE_NAME = f"preview-sample-v{SAMPLE_VERSION}.txt"


def synth_sample(sample_rate: int, seconds: float = SAMPLE_SECONDS) -> np.ndarray:
    """确定性的示例音乐（单声道 float32，-1–1）。"""
    t = np.arange(int(seconds * sample_rate), dtype=np.float64) / sample_rate
    beat = 0.5  # 120 BPM
    phase = np.mod(t, beat)
    kick = np.sin(2 * np.pi * (45 + 90 * np.exp(-phase * 30)) * phase) * np.exp(-phase * 9)
    bar = np.floor(t / 2.0)
    root = np.where(np.mod(bar, 2) == 0, 55.0, 65.41)
    bass = 0.35 * np.sign(np.sin(2 * np.pi * root * t)) * (0.6 + 0.4 * np.exp(-phase * 4))
    chord = sum(np.sin(2 * np.pi * root * ratio * 4 * t) for ratio in (1.0, 1.26, 1.5)) / 3
    off = np.mod(t + beat / 2, beat)
    rng = np.random.default_rng(7)
    hat = rng.standard_normal(t.size) * np.exp(-off * 60) * 0.25
    sweep = 0.15 * np.sin(2 * np.pi * (300 + 2500 * (t / seconds) ** 2) * t)
    mix = 0.55 * kick + bass * 0.5 + 0.18 * chord + hat + sweep
    return (mix / np.max(np.abs(mix)) * 0.9).astype(np.float32)


def preview_features(
    config: Optional[AudioVisualizerConfig] = None, cache_dir: Optional[Path] = None
) -> VisualizerFeatureFile:
    """示例音乐的特征文件（按分析参数缓存）。"""
    directory = Path(cache_dir) if cache_dir is not None else default_cache_dir()
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / _SAMPLE_NAME
    if not marker.is_file():
        # The cache keys on the source file's digest; this marker stands in for the synthetic audio.
        marker.write_text(f"Lin-K visualizer preview sample v{SAMPLE_VERSION}\n", encoding="utf-8")
    params = (config or AudioVisualizerConfig()).analysis_params()
    return load_or_analyze(marker, params, decoder=lambda _path, rate: synth_sample(rate), cache_dir=directory)


__all__ = ["SAMPLE_SECONDS", "preview_features", "synth_sample"]
