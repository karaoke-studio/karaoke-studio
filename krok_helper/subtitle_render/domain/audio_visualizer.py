"""音频可视化图层的领域模型。

可视化图层画在字幕下方、背景上方，由预先分析好的音频特征逐帧驱动。六个预设
各自对应一种原生画面（与入退场动画一样由 Skia sidecar 按枚举绘制），Python
只负责参数与音频分析。

本模块只描述「用户选了什么」；音频特征的计算与缓存在
``engine/visualizer``，不在这里读文件或调用 ffmpeg。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any


# --------------------------------------------------------------------------- 预设

VISUALIZER_PRESET_LED_EQUALIZER = "led_equalizer"
"""LED 点阵均衡器：方格拼成的条形均衡器、峰值点、时间轴。"""

VISUALIZER_PRESET_NEON_RING = "neon_ring"
"""霓虹环形频谱：以频谱为半径的发光多边形光环与飞散碎片。"""

VISUALIZER_PRESET_AUDIO_TUNNEL = "audio_tunnel"
"""音浪隧道：随频段跳动、由近及远流动的多边形环。"""

VISUALIZER_PRESET_PARTICLE_HALO = "particle_halo"
"""粒子光环：中心徽章四周随低频喷射的多层粒子。"""

VISUALIZER_PRESET_DOT_WAVE = "dot_wave"
"""圆点波形：中心圆盘、频谱圆点环与贯穿画面的水平波形线。"""

VISUALIZER_PRESET_HUD_RADAR = "hud_radar"
"""科幻 HUD 雷达：多层高低频圆环、刻度与随重拍扩散的雷达波。"""

VISUALIZER_PRESETS: tuple[str, ...] = (
    VISUALIZER_PRESET_LED_EQUALIZER,
    VISUALIZER_PRESET_NEON_RING,
    VISUALIZER_PRESET_AUDIO_TUNNEL,
    VISUALIZER_PRESET_PARTICLE_HALO,
    VISUALIZER_PRESET_DOT_WAVE,
    VISUALIZER_PRESET_HUD_RADAR,
)
DEFAULT_VISUALIZER_PRESET = VISUALIZER_PRESET_NEON_RING

DEFAULT_COLOR_SCHEME = "default"


# --------------------------------------------------------------------------- 分析参数范围

BAND_COUNT_MIN = 8
BAND_COUNT_MAX = 256
DEFAULT_BAND_COUNT = 64

FREQ_MIN_HZ = 20.0
FREQ_MAX_HZ = 22_000.0
DEFAULT_MIN_FREQ_HZ = 40.0
DEFAULT_MAX_FREQ_HZ = 16_000.0
MIN_FREQ_RATIO = 2.0
"""最高频率至少是最低频率的这么多倍（一个倍频程），避免频段退化。"""

SMOOTHING_MS_MAX = 2_000
DEFAULT_ATTACK_MS = 15
DEFAULT_RELEASE_MS = 180


def _clamp_int(value: object, low: int, high: int, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(round(float(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    return min(max(number, low), high)


def _clamp_float(value: object, low: float, high: float, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if not isfinite(number):
        return default
    return min(max(number, low), high)


@dataclass(frozen=True)
class VisualizerAnalysisParams:
    """决定音频特征内容的全部参数；改动任一项都会使缓存失效。"""

    band_count: int = DEFAULT_BAND_COUNT
    min_freq_hz: float = DEFAULT_MIN_FREQ_HZ
    max_freq_hz: float = DEFAULT_MAX_FREQ_HZ
    attack_ms: int = DEFAULT_ATTACK_MS
    release_ms: int = DEFAULT_RELEASE_MS

    def identity(self) -> dict[str, Any]:
        """稳定的、可 JSON 序列化的参数身份（参与缓存键）。"""
        return {
            "band_count": self.band_count,
            "min_freq_hz": round(self.min_freq_hz, 3),
            "max_freq_hz": round(self.max_freq_hz, 3),
            "attack_ms": self.attack_ms,
            "release_ms": self.release_ms,
        }


@dataclass(frozen=True)
class AudioVisualizerConfig:
    """工程级音频可视化设置（写入 ``.yurika`` 的 ``audio_visualizer`` 键）。

    ``preset`` 与 ``color_scheme`` 是稳定业务键，界面显示文字另行翻译。
    频段与平滑参数决定分析结果；画面参数随后续阶段按预设增加。
    """

    enabled: bool = False
    preset: str = DEFAULT_VISUALIZER_PRESET
    color_scheme: str = DEFAULT_COLOR_SCHEME
    band_count: int = DEFAULT_BAND_COUNT
    min_freq_hz: float = DEFAULT_MIN_FREQ_HZ
    max_freq_hz: float = DEFAULT_MAX_FREQ_HZ
    attack_ms: int = DEFAULT_ATTACK_MS
    release_ms: int = DEFAULT_RELEASE_MS

    def normalized(self) -> "AudioVisualizerConfig":
        preset = self.preset if self.preset in VISUALIZER_PRESETS else DEFAULT_VISUALIZER_PRESET
        scheme = str(self.color_scheme).strip() if isinstance(self.color_scheme, str) else ""
        min_freq = _clamp_float(
            self.min_freq_hz, FREQ_MIN_HZ, FREQ_MAX_HZ / MIN_FREQ_RATIO, DEFAULT_MIN_FREQ_HZ
        )
        max_freq = _clamp_float(self.max_freq_hz, FREQ_MIN_HZ, FREQ_MAX_HZ, DEFAULT_MAX_FREQ_HZ)
        max_freq = max(max_freq, min_freq * MIN_FREQ_RATIO)
        return AudioVisualizerConfig(
            enabled=bool(self.enabled),
            preset=preset,
            color_scheme=scheme or DEFAULT_COLOR_SCHEME,
            band_count=_clamp_int(self.band_count, BAND_COUNT_MIN, BAND_COUNT_MAX, DEFAULT_BAND_COUNT),
            min_freq_hz=min_freq,
            max_freq_hz=max_freq,
            attack_ms=_clamp_int(self.attack_ms, 0, SMOOTHING_MS_MAX, DEFAULT_ATTACK_MS),
            release_ms=_clamp_int(self.release_ms, 0, SMOOTHING_MS_MAX, DEFAULT_RELEASE_MS),
        )

    def analysis_params(self) -> VisualizerAnalysisParams:
        normalized = self.normalized()
        return VisualizerAnalysisParams(
            band_count=normalized.band_count,
            min_freq_hz=normalized.min_freq_hz,
            max_freq_hz=normalized.max_freq_hz,
            attack_ms=normalized.attack_ms,
            release_ms=normalized.release_ms,
        )


def audio_visualizer_to_dict(config: AudioVisualizerConfig) -> dict[str, Any]:
    normalized = config.normalized()
    return {
        "enabled": normalized.enabled,
        "preset": normalized.preset,
        "color_scheme": normalized.color_scheme,
        "band_count": normalized.band_count,
        "min_freq_hz": normalized.min_freq_hz,
        "max_freq_hz": normalized.max_freq_hz,
        "attack_ms": normalized.attack_ms,
        "release_ms": normalized.release_ms,
    }


def audio_visualizer_from_dict(payload: object) -> AudioVisualizerConfig:
    """容错解析；缺失或非法字段回落默认值，未知预设回落默认预设。"""
    if not isinstance(payload, dict):
        return AudioVisualizerConfig()
    defaults = AudioVisualizerConfig()
    return AudioVisualizerConfig(
        enabled=payload.get("enabled") is True,
        preset=str(payload.get("preset") or defaults.preset),
        color_scheme=str(payload.get("color_scheme") or defaults.color_scheme),
        band_count=payload.get("band_count", defaults.band_count),  # type: ignore[arg-type]
        min_freq_hz=payload.get("min_freq_hz", defaults.min_freq_hz),  # type: ignore[arg-type]
        max_freq_hz=payload.get("max_freq_hz", defaults.max_freq_hz),  # type: ignore[arg-type]
        attack_ms=payload.get("attack_ms", defaults.attack_ms),  # type: ignore[arg-type]
        release_ms=payload.get("release_ms", defaults.release_ms),  # type: ignore[arg-type]
    ).normalized()


__all__ = [
    "AudioVisualizerConfig",
    "VisualizerAnalysisParams",
    "VISUALIZER_PRESETS",
    "VISUALIZER_PRESET_LED_EQUALIZER",
    "VISUALIZER_PRESET_NEON_RING",
    "VISUALIZER_PRESET_AUDIO_TUNNEL",
    "VISUALIZER_PRESET_PARTICLE_HALO",
    "VISUALIZER_PRESET_DOT_WAVE",
    "VISUALIZER_PRESET_HUD_RADAR",
    "DEFAULT_VISUALIZER_PRESET",
    "audio_visualizer_to_dict",
    "audio_visualizer_from_dict",
]
