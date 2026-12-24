"""播放器场景是四个元件的一次摆放。工程只存摆好的元件，之后仍能单独编辑。"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

from .visualizer_elements import SPECTRUM_STYLES, VisualizerElements, cover_aspect

DEFAULT_PLAYER = "sleeve"
PLAYER_SCENES = (DEFAULT_PLAYER, "orbit", "tape", "postcard", "skyline", "mini")


def _cover(shape, x, y, height, aspect):
    return dict(enabled=True, shape=shape, x=x, y=y, height=height, width=height * cover_aspect(shape) / aspect)


def _layout(scene: str, aspect: float):
    """以画面上方约三分之二为播放器区域，下方留给歌词。"""
    narrow = aspect < 1.3
    align = "center"
    clock = "total"
    controls = scene == "sleeve"
    if scene in ("sleeve", "tape"):
        tape = scene == "tape"
        shape = "cassette" if tape else "sleeve"
        marker, style = ("diamond", "segment") if tape else ("dot", "thin")
        if narrow:
            h = min(.295, .78 * aspect / cover_aspect(shape))
            cover = _cover(shape, .5, .21, h, aspect)
            x, width = .5, .78
            name, size, wave, amplitude, line = ((.435, .104, .555, .085, .637) if tape else
                                                 (.42, .104, .52, .077, .588))
        else:
            h = min(.402 if tape else .43, .36 * aspect / cover_aspect(shape))
            cover = _cover(shape, .71 if tape else .29, .37, h, aspect)
            x, width = (.30 if tape else .70), .41
            align = "right" if tape else "left"
            name, size, wave, amplitude, line = ((.245, .146, .415, .134, .536) if tape else
                                                 (.233, .146, .374, .123, .47))
    elif scene == "orbit":
        marker, style = "star", "ring"
        diameter = min(.446, .85 * aspect)
        cover = _cover("vinyl", .5, .272, diameter * .572, aspect)
        x, width = .5, .78 if narrow else .43
        name, size, wave, amplitude, line = .55, .10, .272, diameter, .645
    elif scene == "postcard":
        marker, style = "flower", "dot"
        cover = _cover("print", .5, .225, min(.355, .78 * aspect), aspect)
        x, width = .5, .81 if narrow else .54
        name, size, wave, amplitude, line = .47, .098, .566, .073, .63
        clock = "none"
    elif scene == "skyline":
        marker, style = "bar", "area"
        cover = dict(enabled=False)
        x, width = .5, .86 if narrow else .74
        name, size, wave, amplitude, line = .22, .148, .432, .18, .573
    elif scene == "mini":
        marker, style, clock, align = "dot", "thick", "none", "left"
        h = min(.157, .23 * aspect)
        w = h / aspect
        cover = _cover("vinyl", .042 + w / 2, .055 + h / 2, h, aspect)
        width = .59 if narrow else .22
        x = .064 + w + width / 2
        name, size, wave, amplitude, line = .055 + h * .21, h * .42, .055 + h * .68, h * .32, .055 + h * .965
    else:
        raise ValueError(scene)

    spectrum = dict(SPECTRUM_STYLES[style], enabled=True, x=x, y=wave, height=amplitude,
                    width=amplitude / aspect if style == "ring" else width, rotation=0.0, paint="along")
    title = dict(enabled=True, x=x, y=name, width=width, height=size, align=align)
    clock_height = min(.03 if narrow and controls else .041, aspect * .052)
    height = clock_height if clock == "total" else size * .22
    progress = dict(enabled=True, x=x, y=line + height if controls else line, width=width,
                    height=height * 3 if controls else height, controls=controls,
                    marker=marker, time=clock, thickness=.28)
    return dict(cover=cover, title=title, spectrum=spectrum, progress=progress)


def player_elements(scene: str = DEFAULT_PLAYER, aspect: float = 16 / 9,
                    base: VisualizerElements = VisualizerElements()) -> VisualizerElements:
    """只替换场景定义的字段。保留角色和逐字分配、手选颜色、音频反应、透明度等。"""
    layout = _layout(scene, max(.01, aspect))
    parts = {key: replace(getattr(base, key), **values) for key, values in layout.items()}
    return replace(base, **parts).normalized()


@lru_cache(maxsize=8)
def _signatures(aspect):
    # 用保存时相同的精度比对。拖动、撤销和重开工程后不需要另存或同步一个场景编号。
    for_scene = {}
    for scene in PLAYER_SCENES:
        preset = player_elements(scene, aspect)
        for_scene[scene] = tuple((key, field, getattr(getattr(preset, key), field))
                                 for key, values in _layout(scene, aspect).items() for field in values)
    return for_scene


def player_scene_of(elements: VisualizerElements, aspect: float) -> str:
    for scene, values in _signatures(max(.01, aspect)).items():
        if all(getattr(getattr(elements, key), field) == value for key, field, value in values):
            return scene
    return ""


__all__ = ["DEFAULT_PLAYER", "PLAYER_SCENES", "player_elements", "player_scene_of"]
