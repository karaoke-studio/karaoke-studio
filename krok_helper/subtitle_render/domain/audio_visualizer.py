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
"""光束频谱（模板 1）：六种频谱样式（分段立柱、细线、山峰、粒子光带、环形细线、环形分段），配放射光束、漂浮方块与中心标志。"""

VISUALIZER_PRESET_NEON_RING = "neon_ring"
"""霓虹环形频谱：以频谱为半径的发光多边形光环与飞散碎片。"""

VISUALIZER_PRESET_AUDIO_TUNNEL = "audio_tunnel"
"""音浪隧道：从中心飞向镜头的一圈圈光弧，弧长取它离开中心那一刻的响度。"""

VISUALIZER_PRESET_PARTICLE_HALO = "particle_halo"
"""粒子光环：中心徽章四周随低频喷射的多层粒子。"""

VISUALIZER_PRESET_DOT_WAVE = "dot_wave"
"""圆点波形：绕圆一周的频谱细柱、轮廓线与圆点，配贯穿画面的水平波形线。"""

VISUALIZER_PRESET_HUD_RADAR = "hud_radar"
"""科幻 HUD 雷达：多层各自转动的频谱圆环、向外扩散的细波纹与飞散光楔。"""

VISUALIZER_PRESET_TWIN_WAVE = "twin_wave"
"""双线声波：上下镜像的两条白色频谱细线，带拖影与低频缩放（参考 TouchDesigner 工程）。"""

VISUALIZER_PRESETS: tuple[str, ...] = (
    VISUALIZER_PRESET_LED_EQUALIZER,
    VISUALIZER_PRESET_NEON_RING,
    VISUALIZER_PRESET_AUDIO_TUNNEL,
    VISUALIZER_PRESET_PARTICLE_HALO,
    VISUALIZER_PRESET_DOT_WAVE,
    VISUALIZER_PRESET_HUD_RADAR,
    VISUALIZER_PRESET_TWIN_WAVE,
)
DEFAULT_VISUALIZER_PRESET = VISUALIZER_PRESET_NEON_RING

# --------------------------------------------------------------------------- 配色与形态

COLOR_SCHEME_DEFAULT = "default"
"""预设自带的配色（霓虹环形频谱为冰蓝）。"""

VISUALIZER_COLOR_SCHEMES: tuple[str, ...] = (
    COLOR_SCHEME_DEFAULT,
    "gold",
    "emerald",
    "ruby",
    "violet",
    "rose",
)
DEFAULT_COLOR_SCHEME = COLOR_SCHEME_DEFAULT

VARIANT_DEFAULT = "default"
"""各预设的默认形态。"""

VISUALIZER_VARIANTS: dict[str, tuple[str, ...]] = {
    VISUALIZER_PRESET_NEON_RING: (
        VARIANT_DEFAULT,  # 环形尖峰
        "circular_bands",
        "linear_spikes",
        "linear_bands",
        "pulse",  # 多棱晶环，随节拍收缩、迸发并抛出冲击波
    ),
    VISUALIZER_PRESET_DOT_WAVE: (
        VARIANT_DEFAULT,  # 向内的细柱、白色轮廓线与波形线
        "dot_ring",
        "swirl",  # 频谱折线扭成旋涡状光弧，外侧是向外的细柱与一圈刻度
        "pulse",  # 满屏点阵，频谱把圆点撑大，每拍一圈涟漪扫过
    ),
    VISUALIZER_PRESET_LED_EQUALIZER: (
        VARIANT_DEFAULT,  # 分段立柱
        "fine_lines",
        "mountain",
        "particle_stream",
        "radial_lines",
        "radial_segments",
        "pulse",  # 频谱逐行向远处推成山脊，每拍一道亮线
    ),
    VISUALIZER_PRESET_PARTICLE_HALO: (
        VARIANT_DEFAULT,  # 向外喷射
        "vortex",
        "pulse",  # 正在响的音从各自的位置喷出星尘
    ),
    VISUALIZER_PRESET_AUDIO_TUNNEL: (
        VARIANT_DEFAULT,  # 圆环隧道
        "hexagon",
        "pulse",  # 每个音点亮隧道壁上的一格，随节拍冲向镜头
    ),
    VISUALIZER_PRESET_HUD_RADAR: (
        VARIANT_DEFAULT,  # 仪表盘
        "sweep",
        "pulse",  # 实时频谱围着圆盘，指针每小节转一圈、一拍一跳
    ),
    VISUALIZER_PRESET_TWIN_WAVE: (VARIANT_DEFAULT,),
}
"""各预设可选的形态；未列出的预设只有默认形态。"""

INTENSITY_MIN = 0.25
INTENSITY_MAX = 3.0
DEFAULT_INTENSITY = 1.0
"""频谱高度的倍率。"""


METER_AUTO = "auto"
VISUALIZER_METERS = (METER_AUTO, "4/4", "3/4", "2/4", "6/8")
"""拍号；自动只区分四拍与三拍一小节。只有律动形态（``pulse``）画小节。"""


def variants_for(preset: str) -> tuple[str, ...]:
    return VISUALIZER_VARIANTS.get(preset, (VARIANT_DEFAULT,))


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
    meter: str = METER_AUTO

    def identity(self) -> dict[str, Any]:
        """稳定的、可 JSON 序列化的参数身份（参与缓存键）。"""
        return {
            "band_count": self.band_count,
            "min_freq_hz": round(self.min_freq_hz, 3),
            "max_freq_hz": round(self.max_freq_hz, 3),
            "attack_ms": self.attack_ms,
            "release_ms": self.release_ms,
            "meter": self.meter,
        }


@dataclass(frozen=True)
class AudioVisualizerConfig:
    """工程级音频可视化设置（写入 ``.yurika`` 的 ``audio_visualizer`` 键）。

    ``preset``、``variant`` 与 ``color_scheme`` 是稳定业务键，界面显示文字另行翻译。
    频段与平滑参数决定分析结果；其余是画面参数。
    """

    enabled: bool = False
    preset: str = DEFAULT_VISUALIZER_PRESET
    color_scheme: str = DEFAULT_COLOR_SCHEME
    variant: str = VARIANT_DEFAULT
    show_background: bool = True
    """绘制预设自带的背景；关闭时可视化叠在工程背景上。"""
    intensity: float = DEFAULT_INTENSITY
    show_progress: bool = True
    """显示播放进度（各预设自带样式）。"""
    cover_image: str = ""
    """中心封面图片路径；空串表示不显示。"""
    meter: str = METER_AUTO
    """拍号，见 :data:`VISUALIZER_METERS`；决定哪一拍是小节的强拍。"""
    band_count: int = DEFAULT_BAND_COUNT
    min_freq_hz: float = DEFAULT_MIN_FREQ_HZ
    max_freq_hz: float = DEFAULT_MAX_FREQ_HZ
    attack_ms: int = DEFAULT_ATTACK_MS
    release_ms: int = DEFAULT_RELEASE_MS

    def normalized(self) -> "AudioVisualizerConfig":
        preset = self.preset if self.preset in VISUALIZER_PRESETS else DEFAULT_VISUALIZER_PRESET
        scheme = self.color_scheme.strip() if isinstance(self.color_scheme, str) else ""
        if scheme not in VISUALIZER_COLOR_SCHEMES:
            scheme = DEFAULT_COLOR_SCHEME
        variant = self.variant if self.variant in variants_for(preset) else VARIANT_DEFAULT
        min_freq = _clamp_float(
            self.min_freq_hz, FREQ_MIN_HZ, FREQ_MAX_HZ / MIN_FREQ_RATIO, DEFAULT_MIN_FREQ_HZ
        )
        max_freq = _clamp_float(self.max_freq_hz, FREQ_MIN_HZ, FREQ_MAX_HZ, DEFAULT_MAX_FREQ_HZ)
        max_freq = max(max_freq, min_freq * MIN_FREQ_RATIO)
        return AudioVisualizerConfig(
            enabled=bool(self.enabled),
            preset=preset,
            color_scheme=scheme,
            variant=variant,
            show_background=self.show_background is not False,
            intensity=_clamp_float(self.intensity, INTENSITY_MIN, INTENSITY_MAX, DEFAULT_INTENSITY),
            show_progress=self.show_progress is not False,
            cover_image=self.cover_image.strip() if isinstance(self.cover_image, str) else "",
            meter=self.meter if self.meter in VISUALIZER_METERS else METER_AUTO,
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
            # 其他形态不画小节：换拍号不必重新分析。
            meter=normalized.meter if normalized.variant == "pulse" else METER_AUTO,
        )


def audio_visualizer_to_dict(config: AudioVisualizerConfig) -> dict[str, Any]:
    normalized = config.normalized()
    return {
        "enabled": normalized.enabled,
        "preset": normalized.preset,
        "color_scheme": normalized.color_scheme,
        "variant": normalized.variant,
        "show_background": normalized.show_background,
        "intensity": normalized.intensity,
        "show_progress": normalized.show_progress,
        "cover_image": normalized.cover_image,
        "meter": normalized.meter,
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
        variant=str(payload.get("variant") or defaults.variant),
        show_background=payload.get("show_background") is not False,
        intensity=payload.get("intensity", defaults.intensity),  # type: ignore[arg-type]
        show_progress=payload.get("show_progress") is not False,
        cover_image=str(payload.get("cover_image") or ""),
        meter=str(payload.get("meter") or defaults.meter),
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
    "VISUALIZER_COLOR_SCHEMES",
    "VISUALIZER_VARIANTS",
    "VISUALIZER_METERS",
    "METER_AUTO",
    "variants_for",
    "audio_visualizer_to_dict",
    "audio_visualizer_from_dict",
]
