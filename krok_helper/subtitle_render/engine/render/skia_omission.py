"""Leave out what Skia cannot draw instead of rejecting the whole scene.

Skia is the only subtitle renderer, so there is nothing to fall back to. A
project Skia rejects keeps its lyrics: the kind of element the rejection names
is left out, the scene is built again, and the caller tells the user what was
omitted. A rejection that names nothing known walks a ladder from the least to
the most visible loss (AGENTS.md §0 rule 5).
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Callable, TypeVar

from krok_helper.messages import SourceMessage

_log = logging.getLogger(__name__)

# 2026-12-05 retirement stage 3: Skia no longer falls back to the old renderers, so
# anything it cannot draw is left out instead. Tests that assert the strict
# rejection keep it off through tests/conftest.py.
OMIT_UNSUPPORTED_BY_DEFAULT = True

MAX_EXTRA_TRACKS = 15
MAX_ROW_GRID = 32
# Mirrors kMaxSide in native image_fill_cache.cpp: larger images are not decoded.
MAX_IMAGE_SIDE = 8192
MAX_IMAGE_BYTES = 256 << 20

T = TypeVar("T")


@dataclass(frozen=True)
class SceneInputs:
    track: object
    style: object
    extras: tuple = ()


def _map_lines(track, convert):
    return replace(track, lines=[convert(line) for line in track.lines])


def _map_tracks(inputs: SceneInputs, convert) -> tuple:
    return convert(inputs.track), tuple(convert(track) for track in inputs.extras)


def _with_tracks(inputs: SceneInputs, convert, style) -> SceneInputs:
    track, extras = _map_tracks(inputs, convert)
    return SceneInputs(track, style, extras)


def _override(line, **changes):
    current = line.animation_override
    if current is None:
        return line
    return replace(line, animation_override=replace(current, **changes))


def _drop_particles(inputs: SceneInputs) -> SceneInputs:
    def line(item):
        current = item.animation_override
        if current is not None and current.sing_fx not in ("inherit", "none"):
            return _override(item, sing_fx="none")
        return item
    style = replace(inputs.style, sing_fx="none", scanline_effect="none")
    return _with_tracks(inputs, lambda track: _map_lines(track, line), style)


def _drop_post_filters(inputs: SceneInputs) -> SceneInputs:
    style = replace(inputs.style, post_filter_enabled=False)
    return _with_tracks(inputs, lambda track: _map_lines(
        track, lambda item: replace(item, post_filter_override=None)), style)


def _drop_signals(inputs: SceneInputs) -> SceneInputs:
    style = replace(inputs.style, lit_enabled=False, volume_enabled=False)
    return _with_tracks(inputs, lambda track: _map_lines(
        track, lambda item: replace(item, lit_head_override=None, volume_head_override=None)), style)


def _drop_line_band(inputs: SceneInputs) -> SceneInputs:
    return replace(inputs, style=replace(inputs.style, line_band_enabled=False))


def _drop_scanline(inputs: SceneInputs) -> SceneInputs:
    def karaoke(kind):
        return {"scanline": "none", "utopia_scanline": "utopia"}.get(kind, kind)

    def line(item):
        current = item.animation_override
        if current is None:
            return item
        return _override(item, karaoke_anim=karaoke(current.karaoke_anim),
                         scanline_enabled=False if current.scanline_enabled else current.scanline_enabled)
    style = replace(inputs.style, scanline_enabled=False, scanline_effect="none",
                    karaoke_anim=karaoke(inputs.style.karaoke_anim))
    return _with_tracks(inputs, lambda track: _map_lines(track, line), style)


def _drop_guides(inputs: SceneInputs) -> SceneInputs:
    def line(item):
        chars = [replace(char, vector_glyph=None) if char.vector_glyph is not None else char for char in item.chars]
        return replace(item, guide_symbol=None, inline_guide_symbols={}, chars=chars)
    return _with_tracks(inputs, lambda track: _map_lines(track, line), inputs.style)


def _drop_titles(inputs: SceneInputs) -> SceneInputs:
    return replace(inputs, style=replace(inputs.style, title_overlays=[]))


def _drop_extra_tracks(inputs: SceneInputs) -> SceneInputs:
    return replace(inputs, extras=())


def _drop_ruby(inputs: SceneInputs) -> SceneInputs:
    style = replace(inputs.style, lower_ruby_enabled=False)
    return _with_tracks(inputs, lambda track: replace(track, rubies=[]), style)


_ANIMATION_KEYS = ("entry_anim", "exit_anim", "karaoke_anim", "reverse_karaoke_anim")


def _drop_animations(inputs: SceneInputs) -> SceneInputs:
    def track(item):
        timing = getattr(item, "display_timing", None)
        overrides = dict(getattr(timing, "overrides", None) or {})
        if any(key in overrides for key in _ANIMATION_KEYS):
            for key in _ANIMATION_KEYS:
                if key in overrides:
                    overrides[key] = "none"
            item = replace(item, display_timing=replace(timing, overrides=overrides))
        return _map_lines(item, lambda line: replace(line, animation_override=None))
    style = replace(inputs.style, entry_anim="none", exit_anim="none", karaoke_anim="none",
                    reverse_karaoke_anim="none", section_edge_anim_enabled=False)
    return _with_tracks(inputs, track, style)


def _drop_direction(inputs: SceneInputs) -> SceneInputs:
    return replace(inputs, style=replace(inputs.style, vertical=False, right_to_left=False))


def _trim_row_grid(inputs: SceneInputs) -> SceneInputs:
    alignments = list(inputs.style.line_alignments)
    return replace(inputs, style=replace(inputs.style, line_alignments=alignments[:MAX_ROW_GRID]))


@dataclass(frozen=True)
class _Step:
    key: str
    label: str
    apply: Callable[[SceneInputs], SceneInputs]


# Ladder order: least visible loss first. Lyrics text is never left out.
STEPS = (
    _Step("particles", "唱字粒子与扫字线粒子", _drop_particles),
    _Step("post_filter", "后期滤镜", _drop_post_filters),
    _Step("signals", "指示灯与音量柱", _drop_signals),
    _Step("line_band", "行背景带", _drop_line_band),
    _Step("scanline", "扫字线", _drop_scanline),
    _Step("guides", "导唱符", _drop_guides),
    _Step("titles", "标题", _drop_titles),
    _Step("extras", "附加轨道", _drop_extra_tracks),
    _Step("row_grid", "超出 32 行的行网格", _trim_row_grid),
    _Step("ruby", "注音与罗马音", _drop_ruby),
    _Step("animations", "入场、退场与唱字动画", _drop_animations),
    _Step("direction", "竖排与右至左排列", _drop_direction),
)
_BY_KEY = {step.key: step for step in STEPS}

# A rejection names what it rejects. Earlier keywords win: a vertical reading
# rejection drops the readings and keeps the vertical layout.
_ROUTES = (
    ("注音", "ruby"), ("读音", "ruby"), ("罗马音", "ruby"),
    ("标题", "titles"),
    ("附加轨道", "extras"),
    ("导唱符", "guides"),
    ("指示灯", "signals"), ("音量柱", "signals"),
    ("背景带", "line_band"), ("五线谱", "line_band"),
    ("滤镜", "post_filter"),
    ("粒子", "particles"),
    ("扫字线", "scanline"),
    ("行网格", "row_grid"),
    ("竖排", "direction"), ("右至左", "direction"),
    ("入场", "animations"), ("退场", "animations"), ("动画", "animations"),
    ("变换", "animations"), ("翻转", "animations"), ("整字放大", "animations"),
)


# Rejections of the lyric text itself (glyphs, fonts, shaping). Lyrics are never
# left out, so walking the ladder for these would only rebuild the scene twelve
# times and fail anyway.
_TEXT_REJECTIONS = ("矢量轮廓", "字形", "字体", "塑形", "码位", "字素", "glyph", "font")


def omission_notice(label: str) -> SourceMessage:
    return SourceMessage("Skia 暂不支持，已省略：{item}", item=SourceMessage(label))


def lit_image_notice(style) -> SourceMessage | None:
    """Say why an image signal will be drawn as a circle, or None when it will not.

    The sidecar decodes the image with the same Qt image plugins as this
    process and silently draws a circle when it cannot, so check up front.
    """
    if (not getattr(style, "lit_enabled", False) or getattr(style, "lit_style", "") != "image"
            or getattr(style, "vertical", False)):
        return None
    path = (getattr(style, "lit_image_path", "") or "").strip()
    if not path:
        return SourceMessage("指示灯形状为图片，但没有选择图片，已画成圆形")
    if not os.path.isfile(path):
        return SourceMessage("指示灯图片不存在，已画成圆形：{path}", path=path)
    from PyQt6.QtGui import QImageReader

    reader = QImageReader(path)
    if not reader.canRead():
        return SourceMessage("指示灯图片无法读取（格式不受支持或文件已损坏），已画成圆形：{path}", path=path)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > MAX_IMAGE_SIDE:
        return SourceMessage("指示灯图片超过 {limit} 像素，已画成圆形：{path}", limit=MAX_IMAGE_SIDE, path=path)
    return None


@lru_cache(maxsize=256)
def _decoration_issue(signature: tuple[str, int, int]) -> SourceMessage | None:
    """Validate each file revision once, without keeping decoded frames in Python."""
    from PyQt6.QtGui import QImageReader
    from ..guide.metrics import GUIDE_ANIM_MAX_FRAMES

    path = signature[0]
    reader = QImageReader(path)
    reader.setAutoTransform(False)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > MAX_IMAGE_SIDE:
        return SourceMessage("装饰图片「{path}」的宽或高超过 {limit} 像素", path=path, limit=MAX_IMAGE_SIDE)
    # Match the first loop decoded by SkiaImageFillCache. A valid header alone
    # cannot distinguish a truncated image from an intact one.
    count = min(GUIDE_ANIM_MAX_FRAMES, max(1, reader.imageCount()))
    if size.isValid() and size.width() * size.height() * count * 4 > MAX_IMAGE_BYTES:
        return SourceMessage("装饰图片「{path}」解码后超过 256 MiB", path=path)
    for _ in range(count):
        frame = reader.read()
        if not size.isValid() and max(frame.width(), frame.height()) > MAX_IMAGE_SIDE:
            return SourceMessage("装饰图片「{path}」的宽或高超过 {limit} 像素", path=path, limit=MAX_IMAGE_SIDE)
        if frame.isNull() or (count > 1 and frame.size() != size):
            return SourceMessage("无法读取装饰图片「{path}」，文件已损坏或格式不受支持", path=path)
    return None


def role_image_issue(path: str) -> SourceMessage | None:
    """Shared validation for the decoration picker and Skia scene inputs."""
    from .image_resource import image_file_signature

    signature = image_file_signature(path) if os.path.isfile(path) else None
    if signature is None:
        return SourceMessage("找不到装饰图片「{path}」", path=path)
    return _decoration_issue(signature)


def _prepare_decorations(inputs: SceneInputs, notices: list[SourceMessage]) -> SceneInputs:
    """Only active decorations can affect layout. Skip broken paths before measuring."""
    from ..layout.layout_context import layout_pass
    from ..layout.line.style import style_for_line
    from ...domain.models import style_for_track
    from ..guide.semantics import render_line_with_guide_symbols
    from ..role_effects import role_runs, with_decoration_context

    style = inputs.style
    tracks = (inputs.track, *inputs.extras)
    if not (style.image_path or any(s.role_effects and s.role_effects.image_path
                                    for s in style.custom_style_schemes.values())
            or any(line.animation_override and line.animation_override.image_path
                   for track in tracks for line in track.lines)):
        return inputs
    def active_images(track):
        look = style_for_track(style, track)
        for line in with_decoration_context(track, look).lines:
            for run in role_runs(render_line_with_guide_symbols(line), style_for_line(look, line)):
                if run.effect.image_path:
                    yield run.effect.image_path

    with layout_pass():
        paths = dict.fromkeys(path for track in tracks for path in active_images(track))
    missing = set()
    for path in paths:
        if (issue := role_image_issue(path)) is not None:
            missing.add(path)
            notices.append(SourceMessage("已省略装饰图片。{reason}", reason=issue))
    if not missing:
        return inputs

    # Explicitly clear the image instead of reverting to an inherited one.
    schemes = dict(style.custom_style_schemes)
    for name, scheme in schemes.items():
        fx = scheme.role_effects
        if fx and fx.image_path in missing:
            schemes[name] = replace(scheme, role_effects=replace(fx, image_path=""))
    style = replace(style, custom_style_schemes=schemes,
                    image_path="" if style.image_path in missing else style.image_path)

    def line_image(line):
        if line.animation_override and line.animation_override.image_path in missing:
            return _override(line, image_path="")
        return line

    return _with_tracks(inputs, lambda track: _map_lines(track, line_image), style)


def omission_summary(notices) -> SourceMessage | str:
    """One message for everything a configure left out; empty when nothing was."""
    return SourceMessage.join_parts("{left}；{right}", notices)


@dataclass
class OmissionState:
    inputs: SceneInputs
    applied: list[str] = field(default_factory=list)
    notices: list[SourceMessage] = field(default_factory=list)

    @classmethod
    def start(cls, inputs: SceneInputs) -> "OmissionState":
        state = cls(inputs)
        if len(inputs.extras) > MAX_EXTRA_TRACKS:
            dropped = len(inputs.extras) - MAX_EXTRA_TRACKS
            state.inputs = replace(inputs, extras=tuple(inputs.extras[:MAX_EXTRA_TRACKS]))
            state.notices.append(SourceMessage(
                "Skia 最多绘制 {limit} 条附加轨道，已省略其余 {count} 条", limit=MAX_EXTRA_TRACKS, count=dropped))
        if (notice := lit_image_notice(inputs.style)) is not None:
            state.notices.append(notice)
        state.inputs = _prepare_decorations(state.inputs, state.notices)
        return state

    def _try(self, key: str) -> bool:
        if key in self.applied:
            return False
        step = _BY_KEY[key]
        changed = step.apply(self.inputs)
        self.applied.append(key)
        if changed == self.inputs:
            return False
        self.inputs = changed
        self.notices.append(omission_notice(step.label))
        return True

    def advance(self, reason: str) -> bool:
        """Leave out one more kind of element; False once nothing is left to omit."""
        for keyword, key in _ROUTES:
            if keyword in reason and self._try(key):
                return True
        if any(marker in reason for marker in _TEXT_REJECTIONS):
            return False
        return any(self._try(step.key) for step in STEPS)


def run_with_omission(inputs: SceneInputs, attempt: Callable[[SceneInputs], T],
                      is_rejection: Callable[[BaseException], bool]) -> tuple[T, tuple[SourceMessage, ...]]:
    """Run ``attempt``, leaving out one kind of element after each scene rejection."""
    state = OmissionState.start(inputs)
    while True:
        try:
            return attempt(state.inputs), tuple(state.notices)
        except Exception as exc:
            if not is_rejection(exc) or not state.advance(str(exc)):
                raise
            _log.warning("Skia 拒绝场景，省略 %s 后重试: err=%s", state.applied[-1], exc)
