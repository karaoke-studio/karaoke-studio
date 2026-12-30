"""把音频可视化设置与分析好的特征文件组装成 Skia 场景描述。

Skia sidecar 在字幕之下按预设枚举绘制可视化；这里决定用哪段音频、何时显示、
特征文件在哪，并生成随场景 IR 发给 sidecar 的 ``audio_visualizer`` 对象。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable, Optional

from krok_helper.errors import ProcessingError
from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.domain.audio_visualizer import (
    COLOR_SCHEME_CUSTOM,
    COVER_CORNER,
    MODE_ELEMENTS,
    VISUALIZER_PRESETS,
    AudioVisualizerConfig,
    follows_meter,
)
from krok_helper.subtitle_render.domain.visualizer_elements import (
    DEFAULT_ORDER, VISUALIZER_ELEMENTS, ImageElement, elements_to_dict,
)
from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.engine.visualizer.cache import (
    VisualizerFeatureFile,
    ffmpeg_decoder,
    load_or_analyze,
)

IMPLEMENTED_PRESETS = frozenset(VISUALIZER_PRESETS)
"""sidecar 已能绘制的预设；新增预设在 native 绘制完成前不放进这里。"""

IR_SCHEMA = 1
ELEMENTS_PRESET = "elements"
"""场景描述里代替预设名：画 ``elements`` 列出的元件。"""


def with_background_motion(scene: dict | None, source: BackgroundSource | None, *,
                           start_ms: int = 0, end_ms: int = 86_400_000) -> dict | None:
    """Attach the media effect to the bottom Skia layer, even without audio or lyrics."""
    motion = source.active_motion if source is not None else None
    if motion is None:
        return scene
    base = scene if scene is not None else {
        "schema": IR_SCHEMA, "preset": ELEMENTS_PRESET, "elements": {}, "start_ms": 0, "end_ms": 0,
    }
    return {**base, "background_motion": {
        "kind": motion.kind, "density": motion.density / 100, "speed": motion.speed / 100,
        "scenery": motion.scenery, "landscape": motion.scenery != "none",
        "start_ms": start_ms, "end_ms": end_ms,
    }}


@dataclass(frozen=True)
class VisualizerScene:
    """一次预览或导出所用的可视化：设置、特征文件与显示区间（展示时间轴毫秒）。"""

    config: AudioVisualizerConfig
    features: VisualizerFeatureFile
    start_ms: int
    """音频第 0 毫秒落在展示时间轴上的位置（前黑时为前黑长度）。"""
    end_ms: int
    """可视化停止显示的展示时刻（不含）。"""

    def to_ir(self) -> dict[str, Any]:
        config = self.config.normalized()
        window: dict[str, Any] = {
            "schema": IR_SCHEMA,
            "start_ms": int(self.start_ms),
            "end_ms": int(self.end_ms),
            "features": {
                "path": str(self.features.path),
                "sha256": self.features.sha256,
                "frames": self.features.frame_count,
                "bands": self.features.band_count,
                "rate": self.features.rate,
            },
        }
        if config.mode == MODE_ELEMENTS:
            return {**window, **_elements_ir(config, self.start_ms, self.end_ms)}
        ir = {
            **window,
            "preset": config.preset,
            "variant": config.variant,
            "color_scheme": config.color_scheme,
            "show_background": config.show_background,
            "intensity": round(float(config.intensity), 4),
            "show_progress": config.show_progress,
        }
        if config.meter == "6/8" and follows_meter(config.preset, config.variant):
            ir["beat_division"] = 3  # 一拍是附点四分音符，内含三个八分音符
        if config.color_scheme == COLOR_SCHEME_CUSTOM:
            ir["custom_colors"] = list(config.custom_colors)
        for key, neutral in (("offset_x", 0.0), ("offset_y", 0.0), ("scale", 1.0), ("rotation", 0.0)):
            value = round(float(getattr(config, key)), 4)
            if value != neutral:
                ir[key] = value
        for key in ("mirror", "flip"):
            if getattr(config, key):
                ir[key] = True
        if not config.show_decor:
            ir["show_decor"] = False
        if config.cover_image:
            ir["cover_image"] = config.cover_image
        if info := song_info(config):
            ir["song_info"] = info
        return ir


def _layer_windows(timing, start: int, end: int) -> list[dict[str, int]]:
    """Resolve relative head/tail and custom intervals once, against the audio span."""
    from ...domain.timing import TimingTrack
    from ..style.title_semantics import title_show_specs

    duration = end - start
    if duration <= 0:
        return []
    if timing.show_mode == "whole":
        return [dict(start_ms=start, end_ms=end, fade_in_ms=timing.fade_in_ms, fade_out_ms=timing.fade_out_ms)]
    specs = title_show_specs(timing.as_title(), TimingTrack(), duration_ms=duration)
    return [dict(start_ms=start + begin, end_ms=min(end, start + finish), fade_in_ms=fade_in, fade_out_ms=fade_out)
            for begin, finish, fade_in, fade_out in specs if begin < min(duration, finish)]


def _elements_ir(config: AudioVisualizerConfig, start: int, end: int) -> dict[str, Any]:
    """只列出打开的元件；关闭的不占用绘制，也不会因为缺封面而报错。"""
    saved = elements_to_dict(config.elements)
    shown = {name: {key: value for key, value in saved[name].items() if key != "enabled"}
             for name in VISUALIZER_ELEMENTS if name != "title" and saved[name]["enabled"]}
    ir: dict[str, Any] = {"preset": ELEMENTS_PRESET, "elements": shown}
    if config.cover_image and "cover" in shown:
        ir["cover_image"] = config.cover_image
    if info := song_info(config):
        ir["song_info"] = info
    parts = config.elements
    if parts.order != DEFAULT_ORDER or parts.timings:
        layers = []
        for key in reversed(parts.order):
            part = parts.part(key)
            if not part.enabled:
                continue
            layer = {"kind": key, "windows": _layer_windows(parts.timing(key), start, end)}
            if isinstance(part, ImageElement):
                layer.update({k: v for k, v in asdict(part).items() if k not in ("key", "enabled", "lock_aspect")})
                layer["kind"] = "image"
            elif key == "title":
                if not info or "role_title" not in info:
                    continue
                # This flag is also part of the incremental compiler's title signature.
                info["role_title"]["visualizer_layer"] = True
            layers.append(layer)
        if layers:
            shown["layers"] = layers
    return ir


def uses_cover(config: AudioVisualizerConfig) -> bool:
    return bool(config.cover_image) and (config.mode != MODE_ELEMENTS or config.elements.cover.enabled)


def song_info(config: Optional[AudioVisualizerConfig]) -> Optional[dict[str, Any]]:
    """歌曲信息栏的描述；字体在编译场景时才换成字体文件（见 ``song_info.py``）。

    摆放元件时，歌名和歌手走标题管线，时间数字仍由进度条绘制。
    """
    if config is None or not config.enabled:
        return None
    config = config.normalized()
    if config.mode == MODE_ELEMENTS:
        title, progress = config.elements.title, config.elements.progress
        clock = progress.enabled and progress.time != "none"
        words = title.enabled and (config.song_title or config.song_artist)
        if not words and not clock:
            return None
        return {
            **({"role_title": elements_to_dict(config.elements)["title"]} if words else {}),
            "title": config.song_title if words else "",
            "artist": config.song_artist if words else "",
            "font_family": config.info_font,
            "bold": config.info_bold,
            "cover": False,
        }
    if not config.show_song_info:
        return None
    return {
        "title": config.song_title,
        "artist": config.song_artist,
        "font_family": config.info_font,
        "bold": config.info_bold,
        "cover": bool(config.cover_image) and config.cover_placement == COVER_CORNER,
        "offset_y": round(float(config.info_offset_y), 4),
        "scale": round(float(config.info_scale), 4),
    }


def visualizer_audio_path(
    background_source: Optional[BackgroundSource],
    background_video_path: Optional[Path],
    audio_path: Optional[Path],
) -> Optional[Path]:
    """可视化跟随的音频：独立音频优先，否则视频背景用内嵌音轨。"""
    if audio_path is not None:
        return audio_path
    if background_source is not None and background_source.kind == "video":
        return background_video_path or (Path(background_source.path) if background_source.path else None)
    return background_video_path if background_source is None else None


def has_media_background(
    background_source: Optional[BackgroundSource],
    background_video_path: Optional[Path] = None,
) -> bool:
    """工程背景是视频、图片或图片序列（而不是纯色）。"""
    if background_source is None:
        return background_video_path is not None
    return background_source.kind in {"video", "image", "image_sequence"} and bool(background_source.path)


def config_for_background(
    config: Optional[AudioVisualizerConfig],
    background_source: Optional[BackgroundSource],
    background_video_path: Optional[Path] = None,
) -> Optional[AudioVisualizerConfig]:
    """预设底图只代替没有动效的纯色背景，以免遮住用户选择的素材和动效。"""
    if config is None or not config.show_background or config.mode == MODE_ELEMENTS:
        return config
    has_motion = background_source is not None and background_source.active_motion is not None
    if not has_motion and not has_media_background(background_source, background_video_path):
        return config
    return replace(config, show_background=False)


def require_supported_preset(config: AudioVisualizerConfig) -> None:
    config = config.normalized()
    if config.mode != MODE_ELEMENTS and config.preset not in IMPLEMENTED_PRESETS:
        raise ProcessingError(SourceMessage("这个音频可视化预设还没有实现，请先选择其他预设。"))


def prepare_visualizer_scene(
    config: Optional[AudioVisualizerConfig],
    audio_path: Optional[Path],
    *,
    start_ms: int,
    end_ms: Optional[int] = None,
    ffmpeg_path: Optional[Path] = None,
    decoder: Optional[Callable[[Path, int], Any]] = None,
    cache_dir: Optional[Path] = None,
) -> Optional[VisualizerScene]:
    """分析（或读取缓存）并返回场景；未启用可视化时返回 ``None``。

    显示区间从 ``start_ms`` 起到音频结束；``end_ms`` 给出时取两者较早者。
    """
    if config is None or not config.enabled:
        return None
    config = config.normalized()
    require_supported_preset(config)
    if audio_path is None:
        raise ProcessingError(SourceMessage("音频可视化需要音频：请使用带音轨的视频背景，或加载独立音频。"))
    if uses_cover(config) and not Path(config.cover_image).is_file():
        raise ProcessingError(SourceMessage("音频可视化的封面图片不存在：{path}", path=config.cover_image))
    if config.mode == MODE_ELEMENTS:
        for image in config.elements.images:
            if image.enabled and not Path(image.path).is_file():
                raise ProcessingError(SourceMessage("可视化图层图片不存在：{path}", path=image.path))
    if decoder is None:
        if ffmpeg_path is None:
            from krok_helper.ffmpeg import find_tool

            ffmpeg_path = find_tool("ffmpeg.exe", None)
        decoder = ffmpeg_decoder(ffmpeg_path)
    features = load_or_analyze(Path(audio_path), config.analysis_params(), decoder=decoder, cache_dir=cache_dir)
    start = max(int(start_ms), 0)
    end = start + max(int(features.duration_ms), 0)
    if end_ms is not None:
        end = min(end, int(end_ms))
    end = max(end, start)
    return VisualizerScene(config=config, features=features, start_ms=start, end_ms=end)


__all__ = [
    "ELEMENTS_PRESET",
    "IMPLEMENTED_PRESETS",
    "VisualizerScene",
    "config_for_background",
    "has_media_background",
    "prepare_visualizer_scene",
    "require_supported_preset",
    "song_info",
    "visualizer_audio_path",
]
