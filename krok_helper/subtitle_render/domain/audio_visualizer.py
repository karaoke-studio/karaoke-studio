"""音频可视化图层的领域模型。

可视化图层画在字幕下方、背景上方，由预先分析好的音频特征逐帧驱动。有两种用法：
整屏动画（各预设对应一种原生画面，由 Skia sidecar 按枚举绘制），以及可以自由摆放
的元件（见 ``visualizer_elements``）。Python 只负责参数与音频分析。

本模块只描述「用户选了什么」；音频特征的计算与缓存在
``engine/visualizer``，不在这里读文件或调用 ffmpeg。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from math import ceil, isfinite
from typing import Any, Optional

from krok_helper.subtitle_render.domain.player_scenes import player_elements
from krok_helper.subtitle_render.domain.visualizer_elements import (
    VisualizerElements,
    elements_from_dict,
    elements_to_dict,
)

# --------------------------------------------------------------------------- 用法

MODE_SCENE = "scene"
"""整屏动画：由 ``preset`` 决定的一整幅画面。"""
MODE_ELEMENTS = "elements"
"""可以自由摆放的频谱、进度条、封面和歌名歌手。"""
VISUALIZER_MODES = (MODE_ELEMENTS, MODE_SCENE)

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

VISUALIZER_PRESET_BAR_RING = "bar_ring"
"""水面光柱：黑色水面上围成一圈的发光方柱，镜头缓缓绕行（参考独立程序 Music Visualizer V2）。"""

VISUALIZER_PRESET_STAR_CLOCK = "star_clock"
"""时空钟表：没有刻度的怀表，黑暗里的机芯随节拍被照亮一部分。"""

VISUALIZER_PRESET_BEAT_COOKIE = "beat_cookie"
"""节拍圆饼（彩蛋）：白边圆饼随拍子一缩一弹，四周的频谱边转边落（致敬 osu! 主界面）。"""

VISUALIZER_PRESETS: tuple[str, ...] = (
    VISUALIZER_PRESET_LED_EQUALIZER,
    VISUALIZER_PRESET_NEON_RING,
    VISUALIZER_PRESET_AUDIO_TUNNEL,
    VISUALIZER_PRESET_PARTICLE_HALO,
    VISUALIZER_PRESET_DOT_WAVE,
    VISUALIZER_PRESET_HUD_RADAR,
    VISUALIZER_PRESET_TWIN_WAVE,
    VISUALIZER_PRESET_BAR_RING,
    VISUALIZER_PRESET_STAR_CLOCK,
    VISUALIZER_PRESET_BEAT_COOKIE,
)
HIDDEN_VISUALIZER_PRESETS = frozenset({VISUALIZER_PRESET_BEAT_COOKIE})
"""不与其他预设并排列出、另有入口的彩蛋。"""
DEFAULT_VISUALIZER_PRESET = VISUALIZER_PRESET_NEON_RING

# --------------------------------------------------------------------------- 配色与形态

COLOR_SCHEME_DEFAULT = "default"
"""预设自带的配色（霓虹环形频谱为冰蓝）。"""

COLOR_SCHEME_CUSTOM = "custom"
"""用户自选的三个颜色，见 ``AudioVisualizerConfig.custom_colors``。"""

VISUALIZER_COLOR_SCHEMES: tuple[str, ...] = (
    COLOR_SCHEME_DEFAULT,
    "gold",
    "emerald",
    "ruby",
    "violet",
    "rose",
    COLOR_SCHEME_CUSTOM,
)
DEFAULT_COLOR_SCHEME = COLOR_SCHEME_DEFAULT

DEFAULT_CUSTOM_COLORS = ("#3AA8FF", "#FF5FA8", "#0B1430")
"""自定义配色的主色、辅色、背景色；其余深浅由渲染程序从这三色推出。"""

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
        "on_beat",  # 圆环隧道，圆环按节拍出发，每拍一道亮环
        "pulse",  # 每个音点亮隧道壁上的一格，随节拍冲向镜头，拍点按拍号轮流点亮一格
    ),
    VISUALIZER_PRESET_HUD_RADAR: (
        VARIANT_DEFAULT,  # 仪表盘
        "sweep",
        "pulse",  # 实时频谱围着圆盘，指针每小节转一圈、一拍一跳
    ),
    VISUALIZER_PRESET_TWIN_WAVE: (VARIANT_DEFAULT,),
    VISUALIZER_PRESET_BAR_RING: (
        VARIANT_DEFAULT,  # 单圈蓝色方柱
        "pulse",  # 内外两圈，每拍一道水波扫过，镜头随拍推进
    ),
    VISUALIZER_PRESET_STAR_CLOCK: (  # 指针每小节一圈，每拍照亮机芯的一部分
        VARIANT_DEFAULT,  # 单色霓虹几何体机芯
        "brass",  # 金属机芯
    ),
    VISUALIZER_PRESET_BEAT_COOKIE: (VARIANT_DEFAULT,),
}
"""各预设可选的形态；未列出的预设只有默认形态。"""

INTENSITY_MIN = 0.1
INTENSITY_MAX = 3.0
DEFAULT_INTENSITY = 1.0
"""频谱高度的倍率。"""

OFFSET_LIMIT = 1.0
"""位置最多移动一整个画面宽（高）。"""
SCALE_MIN = 0.1
SCALE_MAX = 3.0
ROTATION_LIMIT = 180.0
"""旋转角度，顺时针为正。"""


INFO_OFFSET_MIN = -0.8
INFO_OFFSET_MAX = 0.05
INFO_SCALE_MIN = 0.5
INFO_SCALE_MAX = 2.0
SONG_TEXT_LIMIT = 200
COVER_CORNER = "corner"
COVER_CENTER = "center"
COVER_PLACEMENTS = (COVER_CORNER, COVER_CENTER)
"""开启歌曲信息栏时封面放哪里；没有信息栏时封面总在图案中央。"""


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


def _hex_colors(value: object) -> tuple[str, str, str]:
    given = list(value) if isinstance(value, (list, tuple)) else []
    colors = []
    for index, fallback in enumerate(DEFAULT_CUSTOM_COLORS):
        text = given[index] if index < len(given) else None
        valid = isinstance(text, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", text)
        colors.append(text.upper() if valid else fallback)
    return colors[0], colors[1], colors[2]


def _one_line(value: object) -> str:
    """一行可显示的文字：换行、制表符等并成空格。"""
    if not isinstance(value, str):
        return ""
    printable = "".join(char if char >= " " and not "\x7f" <= char <= "\x9f" else " " for char in value)
    return " ".join(printable.split())[:SONG_TEXT_LIMIT].strip()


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


ELEMENT_ANALYSIS = VisualizerAnalysisParams(
    band_count=128, min_freq_hz=20.0, max_freq_hz=16_000.0, attack_ms=0, release_ms=0)
"""摆放元件共用的分析：频段取满、不做平滑，取哪一段、回落多慢由绘制时决定，
所以拖动这些设置不必重新分析整首歌。"""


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
    custom_colors: tuple[str, str, str] = DEFAULT_CUSTOM_COLORS
    """主色、辅色、背景色（``#RRGGBB``），只在配色为 ``custom`` 时使用。"""
    offset_x: float = 0.0
    """频谱向右移动画面宽的多少（负数向左）；预设背景不动。"""
    offset_y: float = 0.0
    """频谱向下移动画面高的多少（负数向上）。"""
    scale: float = 1.0
    """频谱大小的倍率，绕自身中心（立柱绕底边）缩放。"""
    rotation: float = 0.0
    """频谱顺时针转多少度，绕自身中心（立柱绕底边）；封面始终保持正立。"""
    mirror: bool = False
    """频谱左右镜像（低音换到另一侧）。"""
    flip: bool = False
    """频谱上下翻转（立柱朝下）。"""
    show_decor: bool = True
    """绘制频谱四周的漂浮方块、碎片、尘埃等装饰。"""
    show_background: bool = True
    """绘制预设自带的背景；关闭时可视化叠在工程背景上。"""
    intensity: float = DEFAULT_INTENSITY
    show_progress: bool = True
    """显示播放进度（各预设自带样式）。"""
    cover_image: str = ""
    """封面图片路径；空串表示不显示。"""
    show_song_info: bool = False
    """画面下方的歌曲信息栏：封面、歌手、歌名、已播放时间与进度线。"""
    song_title: str = ""
    song_artist: str = ""
    info_font: str = ""
    """信息栏文字的字体；空串表示用歌词的字体。"""
    info_bold: bool = False
    info_offset_y: float = 0.0
    """信息栏向下移动画面高的多少（负数向上）。"""
    info_scale: float = 1.0
    cover_placement: str = COVER_CORNER
    meter: str = METER_AUTO
    """拍号，见 :data:`VISUALIZER_METERS`；决定哪一拍是小节的强拍。"""
    band_count: int = DEFAULT_BAND_COUNT
    min_freq_hz: float = DEFAULT_MIN_FREQ_HZ
    max_freq_hz: float = DEFAULT_MAX_FREQ_HZ
    attack_ms: int = DEFAULT_ATTACK_MS
    release_ms: int = DEFAULT_RELEASE_MS
    mode: str = MODE_SCENE
    """没有这个字段的旧工程是整屏动画；新开启的可视化从 :func:`new_visualizer_config` 开始。"""
    elements: VisualizerElements = VisualizerElements()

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
            custom_colors=_hex_colors(self.custom_colors),
            offset_x=_clamp_float(self.offset_x, -OFFSET_LIMIT, OFFSET_LIMIT, 0.0),
            offset_y=_clamp_float(self.offset_y, -OFFSET_LIMIT, OFFSET_LIMIT, 0.0),
            scale=_clamp_float(self.scale, SCALE_MIN, SCALE_MAX, 1.0),
            rotation=_clamp_float(self.rotation, -ROTATION_LIMIT, ROTATION_LIMIT, 0.0),
            mirror=self.mirror is True,
            flip=self.flip is True,
            show_decor=self.show_decor is not False,
            show_background=self.show_background is not False,
            intensity=_clamp_float(self.intensity, INTENSITY_MIN, INTENSITY_MAX, DEFAULT_INTENSITY),
            show_progress=self.show_progress is not False,
            cover_image=self.cover_image.strip() if isinstance(self.cover_image, str) else "",
            show_song_info=self.show_song_info is True,
            song_title=_one_line(self.song_title),
            song_artist=_one_line(self.song_artist),
            info_font=_one_line(self.info_font),
            info_bold=self.info_bold is True,
            info_offset_y=_clamp_float(self.info_offset_y, INFO_OFFSET_MIN, INFO_OFFSET_MAX, 0.0),
            info_scale=_clamp_float(self.info_scale, INFO_SCALE_MIN, INFO_SCALE_MAX, 1.0),
            cover_placement=self.cover_placement if self.cover_placement in COVER_PLACEMENTS else COVER_CORNER,
            meter=self.meter if self.meter in VISUALIZER_METERS else METER_AUTO,
            band_count=_clamp_int(self.band_count, BAND_COUNT_MIN, BAND_COUNT_MAX, DEFAULT_BAND_COUNT),
            min_freq_hz=min_freq,
            max_freq_hz=max_freq,
            attack_ms=_clamp_int(self.attack_ms, 0, SMOOTHING_MS_MAX, DEFAULT_ATTACK_MS),
            release_ms=_clamp_int(self.release_ms, 0, SMOOTHING_MS_MAX, DEFAULT_RELEASE_MS),
            mode=self.mode if self.mode in VISUALIZER_MODES else MODE_SCENE,
            elements=(self.elements if isinstance(self.elements, VisualizerElements) else VisualizerElements())
            .normalized(),
        )

    def analysis_params(self) -> VisualizerAnalysisParams:
        normalized = self.normalized()
        if normalized.mode == MODE_ELEMENTS:
            return ELEMENT_ANALYSIS
        return VisualizerAnalysisParams(
            band_count=normalized.band_count,
            min_freq_hz=normalized.min_freq_hz,
            max_freq_hz=normalized.max_freq_hz,
            attack_ms=normalized.attack_ms,
            release_ms=normalized.release_ms,
            # 其他形态不画小节：换拍号不必重新分析。
            meter=normalized.meter if follows_meter(normalized.preset, normalized.variant) else METER_AUTO,
        )


def new_visualizer_config(aspect: float = 16 / 9) -> AudioVisualizerConfig:
    """工程里还没有可视化设置时的起点。"""
    return AudioVisualizerConfig(mode=MODE_ELEMENTS, elements=player_elements(aspect=aspect))


def audio_visualizer_to_dict(config: AudioVisualizerConfig) -> dict[str, Any]:
    normalized = config.normalized()
    return {
        "enabled": normalized.enabled,
        "mode": normalized.mode,
        "elements": elements_to_dict(normalized.elements),
        "preset": normalized.preset,
        "color_scheme": normalized.color_scheme,
        "variant": normalized.variant,
        "custom_colors": list(normalized.custom_colors),
        "offset_x": normalized.offset_x,
        "offset_y": normalized.offset_y,
        "scale": normalized.scale,
        "rotation": normalized.rotation,
        "mirror": normalized.mirror,
        "flip": normalized.flip,
        "show_decor": normalized.show_decor,
        "show_background": normalized.show_background,
        "intensity": normalized.intensity,
        "show_progress": normalized.show_progress,
        "cover_image": normalized.cover_image,
        "show_song_info": normalized.show_song_info,
        "song_title": normalized.song_title,
        "song_artist": normalized.song_artist,
        "info_font": normalized.info_font,
        "info_bold": normalized.info_bold,
        "info_offset_y": normalized.info_offset_y,
        "info_scale": normalized.info_scale,
        "cover_placement": normalized.cover_placement,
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
        custom_colors=payload.get("custom_colors", defaults.custom_colors),  # type: ignore[arg-type]
        offset_x=payload.get("offset_x", defaults.offset_x),  # type: ignore[arg-type]
        offset_y=payload.get("offset_y", defaults.offset_y),  # type: ignore[arg-type]
        scale=payload.get("scale", defaults.scale),  # type: ignore[arg-type]
        rotation=payload.get("rotation", defaults.rotation),  # type: ignore[arg-type]
        mirror=payload.get("mirror") is True,
        flip=payload.get("flip") is True,
        show_decor=payload.get("show_decor") is not False,
        show_background=payload.get("show_background") is not False,
        intensity=payload.get("intensity", defaults.intensity),  # type: ignore[arg-type]
        show_progress=payload.get("show_progress") is not False,
        cover_image=str(payload.get("cover_image") or ""),
        show_song_info=payload.get("show_song_info") is True,
        song_title=payload.get("song_title", defaults.song_title),  # type: ignore[arg-type]
        song_artist=payload.get("song_artist", defaults.song_artist),  # type: ignore[arg-type]
        info_font=payload.get("info_font", defaults.info_font),  # type: ignore[arg-type]
        info_bold=payload.get("info_bold") is True,
        info_offset_y=payload.get("info_offset_y", defaults.info_offset_y),  # type: ignore[arg-type]
        info_scale=payload.get("info_scale", defaults.info_scale),  # type: ignore[arg-type]
        cover_placement=payload.get("cover_placement", defaults.cover_placement),  # type: ignore[arg-type]
        meter=str(payload.get("meter") or defaults.meter),
        band_count=payload.get("band_count", defaults.band_count),  # type: ignore[arg-type]
        min_freq_hz=payload.get("min_freq_hz", defaults.min_freq_hz),  # type: ignore[arg-type]
        max_freq_hz=payload.get("max_freq_hz", defaults.max_freq_hz),  # type: ignore[arg-type]
        attack_ms=payload.get("attack_ms", defaults.attack_ms),  # type: ignore[arg-type]
        release_ms=payload.get("release_ms", defaults.release_ms),  # type: ignore[arg-type]
        mode=str(payload.get("mode") or defaults.mode),
        elements=elements_from_dict(payload.get("elements")),
    ).normalized()


# --------------------------------------------------------------------------- 快捷位置

_STANDING = frozenset({
    (VISUALIZER_PRESET_LED_EQUALIZER, VARIANT_DEFAULT),
    (VISUALIZER_PRESET_LED_EQUALIZER, "fine_lines"),
    (VISUALIZER_PRESET_LED_EQUALIZER, "mountain"),
})
"""从底边往上长的频谱。"""
_LEVEL = frozenset({
    (VISUALIZER_PRESET_LED_EQUALIZER, "particle_stream"),
    (VISUALIZER_PRESET_NEON_RING, "linear_spikes"),
    (VISUALIZER_PRESET_NEON_RING, "linear_bands"),
    (VISUALIZER_PRESET_TWIN_WAVE, VARIANT_DEFAULT),
})
"""以一条横线为中轴、上下都有的频谱。"""

_STRIP_INTENSITY = {
    (VISUALIZER_PRESET_LED_EQUALIZER, VARIANT_DEFAULT): 0.15,
    (VISUALIZER_PRESET_LED_EQUALIZER, "fine_lines"): 0.11,
    (VISUALIZER_PRESET_LED_EQUALIZER, "mountain"): 0.12,
    (VISUALIZER_PRESET_LED_EQUALIZER, "particle_stream"): 0.11,
}
"""压成细条时的强度：让响的段落也基本留在黑边之内；未列出的为 0.25。"""

PLACEMENT_RESET: dict[str, Any] = {
    "offset_x": 0.0, "offset_y": 0.0, "scale": 1.0, "rotation": 0.0, "mirror": False, "flip": False,
    "intensity": DEFAULT_INTENSITY, "show_decor": True,
}

EDGE_BOTTOM, EDGE_TOP, EDGE_LEFT, EDGE_RIGHT = PLACEMENT_EDGES = ("bottom", "top", "left", "right")
_WIDESCREEN = 16 / 9


def edge_placement(preset: str, variant: str, edge: str, aspect: float = _WIDESCREEN) -> dict[str, Any]:
    """把频谱贴到画面的一条边。

    立柱从那条边往画面里长，横线类与它平行；放到两侧时转 90 度并缩到正好与画面一样高。
    圆形不转，缩小后靠过去。``aspect`` 是画面的宽高比。
    """
    shape = (preset, variant)
    side = edge in (EDGE_LEFT, EDGE_RIGHT)
    towards = -1.0 if edge in (EDGE_LEFT, EDGE_TOP) else 1.0
    ridge = shape == (VISUALIZER_PRESET_LED_EQUALIZER, "pulse")
    if not (ridge or shape in _STANDING | _LEVEL):  # 圆形：圆心离边 0.26 个画面高
        if side:
            return {"offset_x": round(towards * (0.5 - 0.26 / aspect), 2), "offset_y": 0.0, "scale": 0.5}
        return {"offset_x": 0.0, "offset_y": towards * 0.24, "scale": 0.5}
    standing = ridge or shape in _STANDING
    foot = 0.83 if ridge else 0.73 if standing else 0.5  # 自身的底边或中轴在画面高的哪里
    if side:
        margin = 0.02 / aspect if standing else 0.23 / aspect**2
        return {
            "offset_x": round(towards * (0.5 - margin), 2),
            "offset_y": round(0.5 - foot, 2),
            "scale": min(ceil(100 / aspect) / 100, SCALE_MAX),
            "rotation": -90.0 * towards,
            "flip": False,
        }
    margin = 0.02 if standing else 0.23
    target = margin if edge == EDGE_TOP else 1.0 - margin
    return {
        "offset_x": 0.0,
        "offset_y": round(target - foot, 2),
        "scale": 1.0,
        "rotation": 0.0,
        "flip": standing and edge == EDGE_TOP,
    }


def strip_placement(preset: str, variant: str) -> Optional[dict[str, Any]]:
    """压成贴着画面下沿的一条，约占画面高的 13%，能放进 2.39:1 影片的黑边；圆形等没有这种排法。"""
    shape = (preset, variant)
    if shape not in _STANDING | _LEVEL:
        return None
    return {
        "offset_x": 0.0,
        "offset_y": 0.25 if shape in _STANDING else 0.435,
        "scale": 1.0,
        "rotation": 0.0,
        "flip": False,
        "intensity": _STRIP_INTENSITY.get(shape, 0.25),
        "show_decor": False,
    }


def follows_meter(preset: str, variant: str) -> bool:
    """这种形态按小节和拍子作画，拍号对它有意义。"""
    return preset in {VISUALIZER_PRESET_STAR_CLOCK, VISUALIZER_PRESET_BEAT_COOKIE} or variant in {"pulse", "on_beat"}


def has_decor(preset: str, variant: str) -> bool:
    """这种形态有没有可以关掉的漂浮装饰（隧道与粒子光环的粒子就是频谱本身）。"""
    return variant == "pulse" or preset not in {VISUALIZER_PRESET_AUDIO_TUNNEL, VISUALIZER_PRESET_PARTICLE_HALO}


def shows_song_text(config: Optional[AudioVisualizerConfig]) -> bool:
    """画面上有没有歌名和歌手的位置。"""
    if config is None:
        return False
    if config.mode == MODE_ELEMENTS:
        return config.enabled and config.elements.title.enabled
    return config.show_song_info


def with_edited_song(previous: AudioVisualizerConfig, updated: AudioVisualizerConfig) -> AudioVisualizerConfig:
    """歌名和歌手分别对位，改写一行不会把逐字角色带到另一行。"""
    part = updated.elements.title
    if not part.char_role_labels or (previous.song_title, previous.song_artist) == (updated.song_title, updated.song_artist):
        return updated
    from .models import migrate_title_char_role_labels

    labels = list(part.char_role_labels)
    rows = tuple(
        tuple(migrate_title_char_role_labels(getattr(previous, field), labels[row:row + 1], getattr(updated, field))[0])
        for row, field in enumerate(("song_title", "song_artist")))
    return replace(updated, elements=replace(updated.elements, title=replace(part, char_role_labels=rows)))


def remap_song_roles(config: AudioVisualizerConfig, mapping: dict[str, str | None]) -> AudioVisualizerConfig:
    """角色改名或删除时，整段与逐字引用和歌词、标题一同更新。"""
    part = config.elements.title
    labels = tuple(tuple(mapping.get(name, name) for name in row) for row in part.char_role_labels)
    title = replace(part, scheme_name=mapping.get(part.scheme_name, part.scheme_name), char_role_labels=labels)
    return replace(config, elements=replace(config.elements, title=title)) if title != part else config


def with_song_details(
    previous: Optional[AudioVisualizerConfig], config: AudioVisualizerConfig, title: object, artist: object
) -> AudioVisualizerConfig:
    """歌名歌手刚显示出来、两项都还空着时，填入字幕文件里记的歌名和歌手。"""
    if shows_song_text(previous) or not shows_song_text(config) or config.song_title or config.song_artist:
        return config
    return replace(config, song_title=title or "", song_artist=artist or "").normalized()


def with_shape(
    config: AudioVisualizerConfig, preset: str, variant: str, aspect: float = _WIDESCREEN
) -> AudioVisualizerConfig:
    """换形态；原来用的是快捷位置时，换成新形态自己的那一套数值。"""
    config = config.normalized()

    def follows(values: Optional[dict[str, Any]]) -> bool:
        return values is not None and all(getattr(config, key) == value for key, value in values.items())

    changes: dict[str, Any] = {}
    old_strip = strip_placement(config.preset, config.variant)
    if follows(old_strip):
        new = strip_placement(preset, variant) or edge_placement(preset, variant, EDGE_BOTTOM, aspect)
        changes = {**{key: PLACEMENT_RESET[key] for key in old_strip or ()}, **new}
    else:
        for edge in PLACEMENT_EDGES:
            old = edge_placement(config.preset, config.variant, edge, aspect)
            if follows(old):
                changes = {**{key: PLACEMENT_RESET[key] for key in old},
                           **edge_placement(preset, variant, edge, aspect)}
                break
    return replace(config, preset=preset, variant=variant, **changes).normalized()


__all__ = [
    "PLACEMENT_RESET",
    "PLACEMENT_EDGES",
    "edge_placement",
    "strip_placement",
    "follows_meter",
    "has_decor",
    "with_shape",
    "with_song_details",
    "with_edited_song",
    "remap_song_roles",
    "AudioVisualizerConfig",
    "ELEMENT_ANALYSIS",
    "MODE_ELEMENTS",
    "MODE_SCENE",
    "VISUALIZER_MODES",
    "VisualizerAnalysisParams",
    "new_visualizer_config",
    "shows_song_text",
    "VISUALIZER_PRESETS",
    "HIDDEN_VISUALIZER_PRESETS",
    "VISUALIZER_PRESET_LED_EQUALIZER",
    "VISUALIZER_PRESET_NEON_RING",
    "VISUALIZER_PRESET_AUDIO_TUNNEL",
    "VISUALIZER_PRESET_PARTICLE_HALO",
    "VISUALIZER_PRESET_DOT_WAVE",
    "VISUALIZER_PRESET_HUD_RADAR",
    "DEFAULT_VISUALIZER_PRESET",
    "VISUALIZER_COLOR_SCHEMES",
    "COLOR_SCHEME_CUSTOM",
    "DEFAULT_CUSTOM_COLORS",
    "COVER_CENTER",
    "COVER_CORNER",
    "COVER_PLACEMENTS",
    "VISUALIZER_VARIANTS",
    "VISUALIZER_METERS",
    "METER_AUTO",
    "variants_for",
    "audio_visualizer_to_dict",
    "audio_visualizer_from_dict",
]
