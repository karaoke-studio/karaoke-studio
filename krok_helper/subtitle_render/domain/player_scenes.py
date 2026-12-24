"""播放器场景是四个元件的一次摆放。工程只存摆好的元件，之后仍能单独编辑。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache

from .visualizer_elements import SPECTRUM_STYLES, VisualizerElements, cover_aspect

DEFAULT_PLAYER = "sleeve"


@dataclass(frozen=True)
class PlayerTheme:
    spectrum: tuple[str, str]
    progress: tuple[str, str]
    text: str
    font: str
    latin: str
    glow: float = 0.
    minimum: float = .04

    def apply(self, config):
        """Apply the colour and type once, never when reflowing a user's edited layout."""
        from .models import KaraokeColorState, PaintFill, Style
        from .player_title import title_appearance

        style = Style(font_family=self.font, font_family_latin=self.latin, font_size_px=58, latin_font_size_px=49,
                      font_weight=600, latin_font_weight=500, letter_spacing_px=3, stroke_width_px=0,
                      latin_stroke_width_px=0, stroke2_enabled=False, decoration_kind="none", decoration_kind_before="none")
        look = title_appearance(style, KaraokeColorState(text=PaintFill(color=self.text)))
        parts = config.elements
        parts = replace(parts, follow_background=False,
                        spectrum=replace(parts.spectrum, color_a=self.spectrum[0], color_b=self.spectrum[1],
                                         glow=self.glow, minimum=self.minimum),
                        progress=replace(parts.progress, color_played=self.progress[0], color_rest=self.progress[1]),
                        title=replace(parts.title, scheme_name=None, scene_style=look))
        return replace(config, elements=parts, info_font=self.latin, info_bold=False)


PLAYER_THEMES = {
    "reel": PlayerTheme(("#F7B05C", "#FC7854"), ("#FFB760", "#F0DBBA"),
                        "#FFF2D8", "Yu Mincho", "Georgia", glow=.14),
    "radio": PlayerTheme(("#91FFD1", "#FFE287"), ("#FED893", "#FEEDD7"),
                         "#FFE9BD", "Yu Mincho", "Georgia", glow=.33, minimum=.08),
    "pocket": PlayerTheme(("#B9DEFF", "#41B9FF"), ("#59BDFF", "#C8DCFF"),
                          "#F4F9FF", "Yu Gothic", "Trebuchet MS", minimum=.085),
    "arcade": PlayerTheme(("#67FFF4", "#FF83C6"), ("#FF83B9", "#A4E9FA"),
                          "#FAE7FF", "Meiryo", "Consolas", glow=.18, minimum=.10),
    "film": PlayerTheme(("#F4D6A8", "#EA9572"), ("#FFBC91", "#E0DADE"),
                        "#FFF1E6", "Yu Mincho", "Georgia", minimum=.075),
    "fan": PlayerTheme(("#FAACA8", "#FFD18C"), ("#F9918D", "#FCE1B7"),
                       "#FFE4CD", "Yu Mincho", "Georgia", glow=.12, minimum=.07),
    "disc": PlayerTheme(("#8EE9FB", "#DFACFF"), ("#9DE6FF", "#E5DCF8"),
                        "#F4F2FF", "Yu Gothic", "Arial", glow=.26),
    "echo": PlayerTheme(("#54FFBF", "#77C7FF"), ("#69F5C6", "#A6DCFF"),
                        "#E0FFF7", "Yu Gothic", "Trebuchet MS", glow=.42, minimum=.10),
    "trace": PlayerTheme(("#FF73A9", "#A47CFF"), ("#FF72AC", "#D8D1FF"),
                         "#FFF0FA", "Yu Gothic", "Arial", glow=.48, minimum=.025),
}

PLAYER_GROUPS = {
    "classic": (DEFAULT_PLAYER, "orbit", "tape", "postcard", "skyline", "mini"),
    "device": ("reel", "radio", "pocket", "arcade"),
    "art": ("film", "fan", "disc", "echo", "trace"),
}
PLAYER_SCENES = tuple(scene for group in PLAYER_GROUPS.values() for scene in group)
# 不再展示仅换了配色的三套旧场景，仍识别它们的布局，方便旧工程和已保存场景切换画幅。
_LEGACY_PLAYERS = {"hanami": "sleeve", "fireflies": "tape", "snow": "orbit"}


def _cover(shape, x, y, height, aspect):
    return dict(enabled=True, shape=shape, x=x, y=y, height=height, width=height * cover_aspect(shape) / aspect)


def _studio_layout(scene: str, aspect: float):
    narrow = aspect < 1.3

    def wave(style, x, y, width, height, **options):
        spectrum = dict(SPECTRUM_STYLES[style], enabled=True, x=x, y=y, width=width,
                        height=height, rotation=0., paint="along")
        spectrum.update(options)
        return spectrum

    def label(x, y, width, height, align="center"):
        return dict(enabled=True, x=x, y=y, width=width, height=height, align=align)

    def bar(marker, x, y, width, clock="total"):
        return dict(enabled=True, x=x, y=y, width=width, height=.022 if clock == "none" else min(.041, aspect * .052),
                    marker=marker, time=clock, thickness=.32, controls=False)

    if scene == "reel":
        if narrow:
            cover = _cover(scene, .5, .22, min(.32, .77 * aspect / 1.3), aspect)
            title = label(.5, .45, .8, .095)
            spectrum = wave("segment", .5, .557, .78, .08, count=42, bass="center", paint="tall")
        else:
            cover = _cover(scene, .285, .326, min(.455, .37 * aspect / 1.3), aspect)
            title = label(.70, .226, .39, .155, "left")
            spectrum = wave("segment", .70, .417, .39, .166, count=44, paint="tall")
        progress = bar("bar", .5, .635 if narrow else .605, .8)
    elif scene in ("radio", "arcade"):
        # 机身原画高 400。让可单独编辑的频谱落在调谐窗或掌机屏幕内。
        h = min(.38 if scene == "radio" else .40, .86 * aspect / cover_aspect(scene))
        unit = h / 400
        if scene == "radio":
            cover = _cover(scene, .5, .375, h, aspect)
            title = label(.5, .302 - h / 2, .82 if narrow else .56, .115)
            spectrum = wave("thin", .5 + 166 * unit / aspect, .375 - 74 * unit,
                            350 * unit / aspect, 98 * unit, count=46, thickness=.68)
            progress = bar("diamond", .5, .43 + h / 2, cover["width"])
        else:
            cover = _cover(scene, .5, .274, h, aspect)
            spectrum = wave("segment", .5, .274 + 54 * unit, 416 * unit / aspect,
                            83 * unit, count=38, bass="center")
            title = label(.5, .355 + h / 2, .8 if narrow else .5, .102)
            progress = bar("heart", .5, .443 + h / 2, .74 if narrow else .41, "none")
    elif scene == "pocket":
        h = min(.47, .32 * aspect / cover_aspect(scene))
        cover = _cover(scene, .77 if narrow else .74, .335, h, aspect)
        title = label(.275 if narrow else .3, .303, .40, .105 if narrow else .16, "right")
        spectrum = wave("thin", .54, .335, min(.5, .435 / aspect), min(.108, .10 * aspect),
                        rotation=90., count=57, thickness=.67)
        progress = bar("dot", .275 if narrow else .3, .424, .40, "none" if narrow else "remaining")
    elif scene == "film":
        h = min(.335, .84 * aspect / cover_aspect(scene))
        cover = _cover(scene, .5, .268, h, aspect)
        spectrum = wave("dot", .5, .326 + h / 2, cover["width"], .074, count=86)
        if narrow:
            title = label(.5, .434 + h / 2, .84, .092)
            progress = bar("diamond", .5, .498 + h / 2, .78, "none")
        else:
            title = label(.305, .59, .39, .10, "left")
            progress = bar("diamond", .706, .59, .37)
    elif scene == "fan":
        r = min(.395, .44 * aspect)
        cover = _cover(scene, .5, .447 - .29 * r, .58 * r, aspect)
        spectrum = wave("arch", .5, .447 - r / 2, 2 * r / aspect, r, count=81, thickness=.36)
        title = label(.5, .535, .8 if narrow else .56, .115)
        progress = bar("flower", .5, .63, .72 if narrow else .425)
    elif scene == "disc":
        d = min(.499, .455 * aspect)
        cover = _cover(scene, .727, .342, .57 * d, aspect)
        spectrum = wave("ring", .727, .342, d / aspect, d, shape="line", count=88, thickness=.62)
        title = label(.267, .293, .39, .113 if narrow else .174, "left")
        progress = bar("star", .267, .427, .39, "none" if narrow else "total")
    elif scene == "echo":
        d = min(.605, .899 * aspect)
        cover = dict(enabled=False)
        spectrum = wave("ring", .5, .339, d / aspect, d, shape="dot", count=106, thickness=.72)
        title = label(.5, .339 - .047 * d, .53 * d / aspect, .19 * d)
        progress = bar("dot", .5, .339 + .106 * d, .39 * d / aspect, "none")
    elif scene == "trace":
        cover = dict(enabled=False)
        spectrum = wave("line", .5, .435, .86, .232, count=112, thickness=.62)
        title = label(.5 if narrow else .293, .202, .83 if narrow else .445, .166, "center" if narrow else "left")
        progress = (bar("bar", .5, .591, .78) if narrow else bar("bar", .739, .203, .38, "remaining"))
    else:
        raise ValueError(scene)
    return dict(cover=cover, title=title, spectrum=spectrum, progress=progress)


def _layout(scene: str, aspect: float):
    """以画面上方约三分之二为播放器区域，下方留给歌词。"""
    narrow = aspect < 1.3
    if scene in PLAYER_THEMES:
        return _studio_layout(scene, aspect)
    if scene in _LEGACY_PLAYERS:
        base = _LEGACY_PLAYERS[scene]
        parts = _layout(base, aspect)
        cover, title = parts["cover"], parts["title"]
        wave, line = parts["spectrum"], parts["progress"]
        if scene == "hanami":
            wave.update(count=132, thickness=.53)
            line.update(marker="flower", controls=False, thickness=.31, height=min(.04, aspect * .052))
            if narrow:
                cover.update(_cover("sleeve", .5, .214, min(.252, .72 * aspect / cover_aspect("sleeve")), aspect))
                line.update(y=.61)
            else:
                cover.update(_cover("sleeve", .269, .425, min(.46, .405 * aspect / cover_aspect("sleeve")), aspect))
                wave.update(y=.489, width=.37, height=.118)
                line.update(y=.584, width=.382)
                title.update(x=.695, y=.332, width=.362, height=.143, align="center")
        elif scene == "fireflies":
            wave.update(shape="pill", count=58, thickness=.73)
            line.update(thickness=.36)
            if not narrow:
                wave.update(y=.435)
                line.update(y=.54)
                cover.update(y=.391)
                title.update(y=.26, height=.157)
        else:
            # Reserve the lower third for the two karaoke rows.
            cover.update(y=.286)
            wave.update(count=148, y=.286)
            line.update(y=.658, width=.78 if narrow else .39, thickness=.26)
            title.update(y=.57, height=.108)
        return parts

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
    for scene in (*PLAYER_SCENES, *_LEGACY_PLAYERS):
        preset = player_elements(scene, aspect)
        for_scene[scene] = tuple((key, field, getattr(getattr(preset, key), field))
                                 for key, values in _layout(scene, aspect).items() for field in values)
    return for_scene


def player_scene_of(elements: VisualizerElements, aspect: float) -> str:
    for scene, values in _signatures(max(.01, aspect)).items():
        if all(getattr(getattr(elements, key), field) == value for key, field, value in values):
            return scene
    return ""


__all__ = ["DEFAULT_PLAYER", "PLAYER_GROUPS", "PLAYER_SCENES", "PLAYER_THEMES", "player_elements", "player_scene_of"]
