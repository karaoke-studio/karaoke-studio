"""可以自由摆放的可视化元件：频谱、进度条、封面、歌名歌手和图片。

整屏动画（``audio_visualizer`` 里的预设）自带构图；这里的元件各有自己的位置和大小，
画在工程背景上，不带底图。位置与大小都是占画面宽、高的比例，换分辨率不必重排。

歌名歌手使用标题的角色样式。封面图片、歌名、歌手和时间字体存在 ``AudioVisualizerConfig`` 上，两种方式共用。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields, replace
from math import isfinite
from typing import Any, Callable, Mapping, TypeVar
from uuid import uuid4

from .visualizer_timing import LayerTiming

_WIDESCREEN = 16 / 9
MIN_FREQ_RATIO = 2.0

ELEMENT_SPECTRUM = "spectrum"
ELEMENT_PROGRESS = "progress"
ELEMENT_COVER = "cover"
ELEMENT_TITLE = "title"
VISUALIZER_ELEMENTS = (ELEMENT_SPECTRUM, ELEMENT_PROGRESS, ELEMENT_COVER, ELEMENT_TITLE)
DEFAULT_ORDER = (ELEMENT_TITLE, ELEMENT_SPECTRUM, ELEMENT_PROGRESS, ELEMENT_COVER)
"""从上到下。旧工程的歌名由标题管线叠在其余三个元件上方。"""

SPECTRUM_SHAPES = ("pill", "bar", "segment", "dot", "line", "area")
SPECTRUM_LAYOUTS = ("line", "arch", "ring")
SPECTRUM_DIRECTIONS = ("both", "out", "in")
"""直线时 ``out`` 向上、``in`` 向下；拱形和圆环时向外、向内。"""
SPECTRUM_BASS = ("center", "left", "right")
SPECTRUM_PAINTS = ("solid", "along", "tall")
PROGRESS_MARKERS = ("flower", "dot", "diamond", "bar", "heart", "star", "none")
PROGRESS_TIMES = ("total", "remaining", "none")
_PLAYER_ASPECTS = {
    "sleeve": 1.46, "vinyl": 1., "cassette": 1.58, "print": .9,
    "reel": 1.3, "radio": 2.12, "pocket": .64, "arcade": 2.15,
    "film": 3.24, "fan": 2., "disc": 1.,
}
PLAYER_COVERS = tuple(_PLAYER_ASPECTS)
SPINNING_COVERS = ("circle", "sleeve", "vinyl", "cassette", "reel", "disc")
COVER_SHAPES = ("circle", "rounded", "square", *PLAYER_COVERS)
TITLE_ALIGNS = ("left", "center", "right")


def cover_aspect(shape: str) -> float:
    """原生画面里封面物件的宽高比，包括露出来的唱片和相纸。"""
    return _PLAYER_ASPECTS.get(shape, 1.0)


# --------------------------------------------------------------------------- 字段

def _number(default: float, low: float, high: float) -> Any:
    return field(default=default, metadata={"range": (low, high)})


def _choice(default: str, options: tuple[str, ...]) -> Any:
    return field(default=default, metadata={"options": options})


def _color(default: str) -> Any:
    return field(default=default, metadata={"color": True})


def _clean(spec: Any, value: object) -> Any:
    default = spec.default
    if spec.name in ("key", "path"):
        return value if isinstance(value, str) and "\0" not in value else ""
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if "options" in spec.metadata:
        return value if value in spec.metadata["options"] else default
    if "color" in spec.metadata:
        valid = isinstance(value, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", value)
        return value.upper() if valid else default
    if spec.name == "scene_style":
        return value if isinstance(value, dict) else None
    if spec.name == "scheme_name":
        return value.strip() or None if isinstance(value, str) else None
    if spec.name == "char_role_labels":
        if not isinstance(value, (list, tuple)):
            return ()
        return tuple(tuple((v.strip() or None) if isinstance(v, str) else None for v in row[:200])
                     if isinstance(row, (list, tuple)) else () for row in value[:2])
    low, high = spec.metadata["range"]
    if isinstance(value, bool):
        return default
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if not isfinite(number):
        return default
    number = min(max(number, low), high)
    return int(round(number)) if isinstance(default, int) else round(number, 5)


_T = TypeVar("_T")


def _read(kind: type[_T], get: Callable[[str], object]) -> _T:
    return kind(**{spec.name: _clean(spec, get(spec.name)) for spec in fields(kind)})  # type: ignore[arg-type]


def number_range(kind: type, name: str) -> tuple[float, float]:
    """界面控件的取值范围，与保存时的限制是同一份。"""
    return next(spec.metadata["range"] for spec in fields(kind) if spec.name == name)


# --------------------------------------------------------------------------- 元件

@dataclass(frozen=True)
class SpectrumElement:
    enabled: bool = True
    x: float = _number(0.5, 0.0, 1.0)
    """中心在画面宽的哪里。"""
    y: float = _number(0.5, 0.0, 1.0)
    width: float = _number(0.4, 0.02, 1.5)
    height: float = _number(0.12, 0.01, 1.5)
    rotation: float = _number(0.0, -180.0, 180.0)
    """顺时针转多少度，绕自身中心。"""
    shape: str = _choice("pill", SPECTRUM_SHAPES)
    layout: str = _choice("line", SPECTRUM_LAYOUTS)
    direction: str = _choice("both", SPECTRUM_DIRECTIONS)
    count: int = _number(96, 8, 240)
    thickness: float = _number(0.5, 0.05, 1.0)
    """柱子占一格的多少；曲线则是线的粗细。"""
    taper: float = _number(0.6, 0.0, 1.0)
    """越靠两端压得越低；圆环没有两端，不起作用。"""
    gain: float = _number(1.0, 0.2, 3.0)
    minimum: float = _number(0.04, 0.0, 0.5)
    """没有声音时留下的高度。"""
    bass: str = _choice("center", SPECTRUM_BASS)
    low_hz: float = _number(40.0, 20.0, 8000.0)
    high_hz: float = _number(12000.0, 40.0, 16000.0)
    smoothing: float = _number(0.5, 0.0, 1.0)
    """回落得多慢。"""
    paint: str = _choice("along", SPECTRUM_PAINTS)
    color_a: str = _color("#B8324F")
    color_b: str = _color("#5A4A86")
    opacity: float = _number(1.0, 0.05, 1.0)
    glow: float = _number(0.0, 0.0, 1.0)
    outline: float = _number(0.0, 0.0, 1.0)
    outline_color: str = _color("#FFFFFF")


@dataclass(frozen=True)
class ProgressElement:
    enabled: bool = True
    x: float = _number(0.5, 0.0, 1.0)
    y: float = _number(0.62, 0.0, 1.0)
    width: float = _number(0.4, 0.05, 1.5)
    height: float = _number(0.05, 0.01, 0.5)
    marker: str = _choice("flower", PROGRESS_MARKERS)
    time: str = _choice("total", PROGRESS_TIMES)
    thickness: float = _number(0.3, 0.05, 1.0)
    color_played: str = _color("#B8324F")
    color_rest: str = _color("#5B4A66")
    """时间文字与未播放部分的颜色。"""
    opacity: float = _number(1.0, 0.05, 1.0)
    controls: bool = False
    """进度条下方的播放图标，整组一起移动和缩放。"""


@dataclass(frozen=True)
class CoverElement:
    enabled: bool = False
    x: float = _number(0.2, 0.0, 1.0)
    y: float = _number(0.42, 0.0, 1.0)
    width: float = _number(0.225, 0.02, 1.5)
    height: float = _number(0.4, 0.02, 1.5)
    shape: str = _choice("circle", COVER_SHAPES)
    spin: bool = True
    """圆形封面、唱片或磁带卷轴随播放转动。"""
    border: float = _number(0.0, 0.0, 1.0)
    border_color: str = _color("#FFFFFF")
    opacity: float = _number(1.0, 0.05, 1.0)
    brightness: float = _number(1.0, 0.0, 2.0)
    shadow_strength: float = _number(0.0, 0.0, 1.0)
    shadow_blur: int = _number(25, 0, 100)
    shadow_offset: int = _number(8, 0, 100)
    """投影模糊半径和向下偏移量以封面高度 400 为基准，随封面等比缩放。"""


@dataclass(frozen=True)
class TitleElement:
    enabled: bool = True
    x: float = _number(0.5, 0.0, 1.0)
    y: float = _number(0.35, 0.0, 1.0)
    width: float = _number(0.4, 0.05, 1.5)
    height: float = _number(0.14, 0.02, 0.8)
    align: str = _choice("center", TITLE_ALIGNS)
    scheme_name: str | None = None
    char_role_labels: tuple[tuple[str | None, ...], ...] = ()
    """第一行是歌名，第二行是歌手。None 继承整段样式，行号不随另一行清空而变。"""
    opacity: float = _number(1.0, 0.05, 1.0)
    scene_style: dict | None = field(default=None, hash=False, kw_only=True)
    """A portable look used only when the scene's role and project role differ."""


@dataclass(frozen=True)
class ImageElement:
    key: str = field(default_factory=lambda: "image_" + uuid4().hex)
    path: str = ""
    enabled: bool = True
    x: float = _number(.5, 0., 1.)
    y: float = _number(.5, 0., 1.)
    width: float = _number(.25, .001, 4.)
    height: float = _number(.25, .001, 4.)
    rotation: float = _number(0., -180., 180.)
    lock_aspect: bool = True
    opacity: float = _number(1., 0., 1.)
    brightness: float = _number(1., 0., 2.)
    shadow_strength: float = _number(0., 0., 1.)
    shadow_blur: int = _number(25, 0, 100)
    shadow_offset: int = _number(8, 0, 100)

    def copied(self) -> ImageElement:
        return replace(self, key="image_" + uuid4().hex)


@dataclass(frozen=True)
class VisualizerElements:
    spectrum: SpectrumElement = SpectrumElement()
    progress: ProgressElement = ProgressElement()
    cover: CoverElement = CoverElement()
    title: TitleElement = TitleElement()
    follow_background: bool = True
    """颜色由背景推出；用户自己选过颜色后关闭。"""
    images: tuple[ImageElement, ...] = ()
    order: tuple[str, ...] = DEFAULT_ORDER
    timings: tuple[tuple[str, LayerTiming], ...] = ()

    def part(self, key: str):
        if key in VISUALIZER_ELEMENTS:
            return getattr(self, key)
        return next(image for image in self.images if image.key == key)

    def with_part(self, key: str, part) -> VisualizerElements:
        if key in VISUALIZER_ELEMENTS:
            return replace(self, **{key: part})
        return replace(self, images=tuple(part if p.key == key else p for p in self.images))

    def timing(self, key: str) -> LayerTiming:
        return dict(self.timings).get(key, LayerTiming.default(key))

    def with_timing(self, key: str, timing: LayerTiming) -> VisualizerElements:
        saved = dict(self.timings)
        if timing == LayerTiming.default(key):
            saved.pop(key, None)
        else:
            saved[key] = timing
        return replace(self, timings=tuple(sorted(saved.items())))

    def insert(self, image: ImageElement, index: int = 0) -> VisualizerElements:
        order = self.order[:index] + (image.key,) + self.order[index:]
        return replace(self, images=(*self.images, image), order=order)

    def remove_image(self, key: str) -> VisualizerElements:
        return replace(self, images=tuple(p for p in self.images if p.key != key),
                       order=tuple(k for k in self.order if k != key),
                       timings=tuple(pair for pair in self.timings if pair[0] != key))

    def normalized(self) -> "VisualizerElements":
        parts = {}
        for name in VISUALIZER_ELEMENTS:
            part = getattr(self, name)
            kind = type(_DEFAULTS[name])
            parts[name] = _read(kind, lambda key, part=part: getattr(part, key, None))
        spectrum = parts[ELEMENT_SPECTRUM]
        parts[ELEMENT_SPECTRUM] = replace(
            spectrum, high_hz=max(spectrum.high_hz, spectrum.low_hz * MIN_FREQ_RATIO))
        images = {}
        for image in self.images:
            part = _read(ImageElement, lambda k: getattr(image, k, None))
            if re.fullmatch(r"image_[a-zA-Z0-9_-]{1,64}", part.key) and part.path:
                images.setdefault(part.key, part)
        keys = (*DEFAULT_ORDER, *images)
        order = tuple(dict.fromkeys(key for key in (*self.order, *keys) if isinstance(key, str) and key in keys))
        timings = tuple(sorted((k, v) for k, v in dict(self.timings).items()
                               if k in keys and v != LayerTiming.default(k)))
        return VisualizerElements(**parts, follow_background=self.follow_background is not False,
                                  images=tuple(images.values()), order=order, timings=timings)


_DEFAULTS: dict[str, Any] = {
    ELEMENT_SPECTRUM: SpectrumElement(),
    ELEMENT_PROGRESS: ProgressElement(),
    ELEMENT_COVER: CoverElement(),
    ELEMENT_TITLE: TitleElement(),
}


def elements_to_dict(elements: VisualizerElements) -> dict[str, Any]:
    elements = elements.normalized()
    data = {name: asdict(elements.part(name)) for name in VISUALIZER_ELEMENTS}
    data["follow_background"] = elements.follow_background
    if elements.images:
        data["images"] = [asdict(image) for image in elements.images]
    if elements.order != DEFAULT_ORDER:
        data["order"] = list(elements.order)
    if elements.timings:
        data["timings"] = {key: timing.to_dict() for key, timing in elements.timings}
    if data["title"]["scene_style"] is None:
        del data["title"]["scene_style"]
    return data


def elements_from_dict(payload: object) -> VisualizerElements:
    """容错解析；缺失或非法字段回落默认值。"""
    if not isinstance(payload, Mapping):
        return VisualizerElements()
    parts = {}
    for name, default in _DEFAULTS.items():
        part = payload.get(name)
        parts[name] = _read(type(default), part.get if isinstance(part, Mapping) else lambda _key: None)
    if parts[ELEMENT_TITLE].scene_style is not None:
        from .player_title import clean_player_title

        title = parts[ELEMENT_TITLE]
        parts[ELEMENT_TITLE] = replace(title, scene_style=clean_player_title(title.scene_style))
    images, order, timings = (payload.get(key) for key in ("images", "order", "timings"))
    if isinstance(images, (list, tuple)):
        parts["images"] = tuple(_read(ImageElement, row.get) for row in images if isinstance(row, Mapping))
    if isinstance(order, (list, tuple)):
        parts["order"] = tuple(order)
    if isinstance(timings, Mapping):
        parts["timings"] = tuple((k, LayerTiming.read(v)) for k, v in timings.items() if isinstance(v, Mapping))
    return VisualizerElements(**parts, follow_background=payload.get("follow_background") is not False).normalized()


# --------------------------------------------------------------------------- 样式

PLACEMENT_FIELDS = ("x", "y", "width", "height", "rotation")
COLOR_FIELDS = ("color_a", "color_b", "outline_color")
STYLE_FIELDS = tuple(spec.name for spec in fields(SpectrumElement)
                     if spec.name not in (*PLACEMENT_FIELDS, "enabled"))
"""一个样式包含的内容：除了放在哪里、开没开，其余都算。"""

SPECTRUM_STYLES: dict[str, dict[str, Any]] = {
    "thin": dict(shape="pill", layout="line", count=96, thickness=0.5, direction="both", bass="center", taper=0.6),
    "thick": dict(shape="pill", layout="line", count=28, thickness=0.62, direction="out", bass="left", taper=0.0),
    "segment": dict(shape="segment", layout="line", count=32, thickness=0.78, direction="out", bass="left", taper=0.0),
    "dot": dict(shape="dot", layout="line", count=52, thickness=0.58, direction="both", bass="center", taper=0.5),
    "line": dict(shape="line", layout="line", count=56, thickness=0.4, direction="both", bass="center", taper=0.8),
    "area": dict(shape="area", layout="line", count=56, thickness=0.4, direction="out", bass="center", taper=0.8),
    "arch": dict(shape="pill", layout="arch", count=72, thickness=0.5, direction="out", bass="center", taper=0.4),
    "ring": dict(shape="pill", layout="ring", count=120, thickness=0.5, direction="out", bass="center", taper=0.0),
}
"""内置样式只规定形状，颜色、声音反应等保持用户现在的设置。"""


def spectrum_style_of(spectrum: SpectrumElement) -> str:
    """当前频谱正好是哪个内置样式；都不是时为空串。"""
    for key, values in SPECTRUM_STYLES.items():
        if all(getattr(spectrum, name) == value for name, value in values.items()):
            return key
    return ""


def with_spectrum_style(
    spectrum: SpectrumElement, values: Mapping[str, Any], *, colors: bool = True, aspect: float = _WIDESCREEN
) -> SpectrumElement:
    """套用样式；位置不动，排法变了才换成适合新排法的大小。"""
    wanted = {name: values[name] for name in STYLE_FIELDS
              if name in values and (colors or name not in COLOR_FIELDS)}
    changed = replace(spectrum, **wanted)
    changed = _read(SpectrumElement, lambda key: getattr(changed, key))
    return changed if changed.layout == spectrum.layout else fitted(changed, aspect)


def fitted(spectrum: SpectrumElement, aspect: float = _WIDESCREEN) -> SpectrumElement:
    """这种排法的合适大小，中心不动；圆环与拱形在任何画面比例下都不会被压扁。"""
    if spectrum.layout == "line":
        return replace(spectrum, width=0.4, height=0.12)
    height = 0.36 if spectrum.layout == "ring" else 0.27
    width = height / aspect * (1.0 if spectrum.layout == "ring" else 2.0)
    if width > 0.9:
        width, height = 0.9, height * 0.9 / width
    return _read(SpectrumElement, lambda key: {"width": width, "height": height}.get(key, getattr(spectrum, key)))


FREQUENCY_RANGES: dict[str, tuple[float, float]] = {
    "all": (40.0, 12000.0),
    "bass": (30.0, 250.0),
    "voice": (200.0, 4000.0),
}


def frequency_range_of(spectrum: SpectrumElement) -> str:
    """常用频段的键；自己填的频率为 ``custom``。"""
    return next((key for key, value in FREQUENCY_RANGES.items()
                 if value == (spectrum.low_hz, spectrum.high_hz)), "custom")


__all__ = [
    "DEFAULT_ORDER",
    "ImageElement",
    "COLOR_FIELDS",
    "COVER_SHAPES",
    "CoverElement",
    "ELEMENT_COVER",
    "ELEMENT_PROGRESS",
    "ELEMENT_SPECTRUM",
    "ELEMENT_TITLE",
    "FREQUENCY_RANGES",
    "PLAYER_COVERS", "SPINNING_COVERS",
    "PROGRESS_MARKERS",
    "PROGRESS_TIMES",
    "ProgressElement",
    "SPECTRUM_BASS",
    "SPECTRUM_DIRECTIONS",
    "SPECTRUM_LAYOUTS",
    "SPECTRUM_PAINTS",
    "SPECTRUM_SHAPES",
    "SPECTRUM_STYLES",
    "STYLE_FIELDS",
    "SpectrumElement",
    "TITLE_ALIGNS",
    "TitleElement",
    "VISUALIZER_ELEMENTS",
    "VisualizerElements",
    "cover_aspect",
    "elements_from_dict",
    "elements_to_dict",
    "fitted",
    "frequency_range_of",
    "number_range",
    "spectrum_style_of",
    "with_spectrum_style",
]
