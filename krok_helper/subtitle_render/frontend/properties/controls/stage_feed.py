"""特效舞台的取帧：把当前全部特效叠在一行歌词上，边播边渲染。

和悬停小样不同，舞台要跟着设置连续变化：每次改动只重新编译一次场景，然后从播放
位置往后一小批一小批地取帧，先到的先画。渲染走与预览、导出相同的 Skia 场景编译和
软件光栅，独占一个后台线程和一个 sidecar，不和悬停小样互相等待。
"""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass, field, replace
import logging
import math
import threading
import time
from typing import Callable, Hashable, Optional

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QImage

from krok_helper.subtitle_render.domain.role_effects import role_effects_for_solo
from krok_helper.subtitle_render.engine.layout.display.signal import signal_lead_in_ms
from krok_helper.subtitle_render.engine.layout.line.style import entry_animation_ms, exit_animation_ms
from krok_helper.subtitle_render.frontend.preview.preview_options import gpu_preview_enabled
from krok_helper.subtitle_render.native.skia_thumbnails import ThumbnailClip, ThumbnailRow, crop_loop, thumbnail_style
from .stage_lyrics import StageLyric

_log = logging.getLogger(__name__)

FRAME_STEP_MS = 33
_CHUNK_FRAMES = 8
_FRAME_BUDGET_BYTES = 96 * 1024 * 1024
_AHEAD_FRAMES = 60
_READY_FRAMES = 6
"""开始播放前至少攒的帧数，避免一开始就断。"""
_READY_MARGIN = 1.3
"""每帧耗时有起伏，按平均值多留三成。"""
_PREFETCH_COST_MS = 12.0
"""每帧不超过这个耗时，才在空闲时把循环段以外的部分也画好。"""
_RECENT_SCENES = 8
_RECENT_BUDGET_BYTES = 160 * 1024 * 1024
_IDLE_CLOSE_S = 30.0
"""舞台看不到以后，渲染进程再留多久。"""
_FONT_STEP_BUDGET_S = 0.008

# 单看一个特效时，其余特效各自回到「没有」。
_EFFECT_OFF = {
    "entry": {"entry_anim": "none", "entry_fx": "none"},
    "exit": {"exit_anim": "none", "exit_fx": "none"},
    "volume": {"volume_enabled": False},
    "lit": {"lit_enabled": False},
    "sing": {"karaoke_anim": "none", "wipe_feather_px": 0, "wave_pct": 0, "wipe_shine_pct": 0,
             "sing_fx": "none", "sing_fx_extra": (), "karaoke_stroke_flash": False},
    "image": {"image_path": ""},
    "scanline": {"scanline_enabled": False},
    "post_filter": {"post_filter_enabled": False},
    "line_band": {"line_band_enabled": False},
}


@dataclass(frozen=True)
class StageTimeline:
    """歌词的五个分界点（毫秒）：入场、开唱前、演唱、退场依次相接。

    ``position`` 用与演出轨相同的阶段坐标：0 是入场开头，2.5 是演唱正中。
    """

    bounds: tuple[int, int, int, int, int]

    def position(self, ms: float) -> float:
        index = min(max(bisect_right(self.bounds, ms) - 1, 0), 3)
        start, end = self.bounds[index:index + 2]
        return index + min(max((ms - start) / max(end - start, 1), 0.0), 1.0)

    def time_at(self, position: float) -> float:
        index = min(max(int(position), 0), 3)
        start, end = self.bounds[index:index + 2]
        return start + (end - start) * min(max(position - index, 0.0), 1.0)

    def span(self, effect: str) -> tuple[float, float]:
        """只循环一个特效时播放的时间段，前后各留一点静止画面。"""
        start, ready, sing, done, end = self.bounds
        if effect == "entry":
            return start, min(ready + 500, sing)
        if effect in ("volume", "lit"):
            return start, sing + 900
        if effect in ("sing", "scanline"):
            return max(sing - 300, start), min(done + 300, end)
        if effect == "exit":
            return done - 400, end
        return start, end


@dataclass(frozen=True)
class StageScene:
    clip: ThumbnailClip
    timeline: StageTimeline
    lyric: StageLyric
    width: int
    """按正常字号显示时的画布宽度；歌词更长时画布要比它宽。"""
    font_size: float

    def widened_to(self, width: int) -> "StageScene":
        """换一个画布宽度，在舞台上占的宽度不变，字相应变小或变大。"""
        clip = self.clip
        pixels = clip.logical_size[0] * clip.dpr
        return replace(self, clip=replace(clip, logical_size=(width, clip.logical_size[1]), dpr=pixels / width))

    def fitted_to(self, rows) -> "StageScene":
        """按量出来的行宽放宽画布，一整行都看得到；宽度合适时原样返回。"""
        if not rows:
            return self
        # 音量柱和指示灯在歌词左边，不算在行宽里。
        style = self.clip.style
        side = self.font_size * (2 if style.volume_enabled or style.lit_enabled else 1)
        width = max(math.ceil(rows[0].rect[2] + side * 2), self.width)
        now = self.clip.logical_size[0]
        return self if abs(width - now) <= now * .02 else self.widened_to(width)

    def lyric_bounds(self, row: ThumbnailRow) -> tuple[float, float]:
        """正文、上下注音和指示灯在原始帧里的纵向范围。用排版结果，避免逐帧跟随动画移动。"""
        _, y, _, height = row.rect
        top, bottom = y, y + height
        if row.readings:
            # 有些布局已在正文框外留了注音空间，另一些布局的注音直接画在框外。
            top -= row.extra
            padding = self.font_size / 8  # 注音框是字形边界，另外给描边和光晕留空间。
            for _, start, _, size in row.readings:
                top = min(top, start - padding)
                bottom = max(bottom, start + size + padding)
        style = self.clip.style
        if style.lit_enabled and style.lit_style != "volume":
            base = y + style.lit_offset_y
            top, bottom = min(top, base - style.lit_size), max(bottom, base)
        return top * self.clip.dpr, bottom * self.clip.dpr


def stage_scene(
    lyric: StageLyric, pixel_width: int, font_px: float, *, output_height: int, solo: str = "", canvas_width: int = 0,
) -> StageScene:
    """一行歌词加当前特效。画布高度取成片高度，按成片高度换算的特效才和导出一样大。

    ``canvas_width`` 是同一行上次放宽后的宽度，已知时不必再量一遍。
    """
    style = lyric.style
    overrides = {
        "lit_enabled": style.lit_enabled, "volume_enabled": style.volume_enabled,
        "lower_ruby_enabled": style.lower_ruby_enabled and not style.vertical,
        "right_to_left": style.right_to_left and not style.vertical,
    }
    if solo:
        for key, off in _EFFECT_OFF.items():
            if key != solo:
                overrides.update(off)
        schemes = dict(style.custom_style_schemes)
        for name in {char.role_label for char in lyric.line.chars}:
            scheme = schemes.get(name)
            if scheme and (fx := scheme.role_effects) is not None:
                only = role_effects_for_solo(fx, solo)
                schemes[name] = replace(scheme, role_effects=only)
        overrides["custom_style_schemes"] = schemes
    look = thumbnail_style(style, **overrides)

    entry = entry_animation_ms(look, lyric.line)
    fade = exit_animation_ms(look, lyric.line)
    shown = 1000
    ready = shown + max(entry, 300)
    countdown = signal_lead_in_ms(look, volume_duration_override_ms=lyric.line.volume_duration_override_ms)
    sing = max(ready + 400, shown + min(countdown, 6000))
    done = sing + lyric.duration_ms
    gone = done + 300 + fade
    # 退场粒子会比文字多留一会儿，再空一小段才回到开头。
    timeline = StageTimeline((shown - 100, ready, sing, done, gone + 500))
    size = max(lyric.font_size_px(), 1.0)
    width = max(round(pixel_width * size / font_px), 1)
    logical = max(width, canvas_width), max(int(output_height), 1)
    clip = ThumbnailClip(
        track=lyric.placed(sing, shown_ms=shown, gone_ms=gone), style=look, logical_size=logical,
        dpr=pixel_width / logical[0], times_ms=tuple(range(timeline.bounds[0], timeline.bounds[-1], FRAME_STEP_MS)),
        duration_ms=gone + 1500, measure_rows=True)
    return StageScene(clip, timeline, lyric, width, size)


@dataclass
class StageFrames:
    """一个场景已经画好的帧，各自裁到有内容的范围。渲染线程写入，界面线程只读。"""

    revision: int
    scene: StageScene
    images: dict[int, tuple[QImage, tuple[int, int]]] = field(default_factory=dict)
    nbytes: int = 0
    cost_ms: float = 0.0
    """画一帧平均要多久。"""
    capped: bool = False
    """内存放不下整段，只留着快要播的部分。"""
    lyric_bounds: tuple[float, float] | None = None

    def frame(self, ms: float):
        times = self.scene.clip.times_ms
        return self.images.get(times[max(bisect_right(times, ms) - 1, 0)])

    def order(self, ms: float, span: tuple[float, float]) -> list[int]:
        """接下来要播放的先后顺序：播到这一段的末尾，再从这一段的开头接上。"""
        times = self.scene.clip.times_ms
        now = max(bisect_right(times, ms) - 1, 0)
        first = max(bisect_right(times, span[0]) - 1, 0)
        last = max(bisect_right(times, span[1]), first + 1)
        if now >= last:
            last = len(times)
        return [*times[now:last], *times[first:min(now, last)]]

    def readiness(self, ms: float, span: tuple[float, float]) -> float:
        """从这里开始播放的准备程度；到 1.0 时，播放途中剩下的帧都来得及画好。"""
        order = self.order(ms, span)
        missing = [index for index, t in enumerate(order) if t not in self.images]
        ahead = missing[0] if missing else len(order)
        if not missing or (self.capped and ahead >= _AHEAD_FRAMES):
            return 1.0
        # 播到最后一个缺的帧之前，还能一边播一边画出这么多帧；其余的要先画好。
        catch_up = int(missing[-1] * FRAME_STEP_MS / (max(self.cost_ms, 1.0) * _READY_MARGIN))
        drawn = len(order) - len(missing)
        needed = max(len(order) - catch_up, 1)
        return min(ahead / min(_READY_FRAMES, len(order)), drawn / needed, 1.0)

    def ready_ranges(self) -> list[tuple[float, float]]:
        """已经画好的时间段。"""
        times = self.scene.clip.times_ms
        ranges: list[tuple[float, float]] = []
        for index, t in enumerate(times):
            if t not in self.images:
                continue
            end = times[index + 1] if index + 1 < len(times) else t + FRAME_STEP_MS
            if ranges and ranges[-1][1] == t:
                ranges[-1] = ranges[-1][0], end
            else:
                ranges.append((t, end))
        return ranges


class StageFeed(QObject):
    """只画最新的场景；播放位置和循环范围随时可以改。"""

    framesReady = pyqtSignal(object)
    failed = pyqtSignal(int)
    _fontsMissing = pyqtSignal(int)

    def __init__(self, renderer_factory: Optional[Callable] = None) -> None:
        super().__init__()
        self._renderer_factory = renderer_factory
        self._condition = threading.Condition()
        self._frames: Optional[StageFrames] = None
        self._position = 0.0
        self._focus = ""
        self._active = False
        self._closed = False
        self._broken = -1
        self._gpu = renderer_factory is None and gpu_preview_enabled()
        self._gpu_failed = False
        self._raster_revision = -1  # 这个场景显卡画不出来，正在换软件渲染再试
        self._warmed = False
        self._thread: Optional[threading.Thread] = None

        self._revision = 0
        self._scene: Optional[StageScene] = None
        self._key: Optional[Hashable] = None
        self._recent: OrderedDict[Hashable, StageFrames] = OrderedDict()
        self._font_steps = None
        self._font_key = None
        self._ready_fonts: set = set()
        self._retried = -1
        self._font_timer = QTimer(self)
        self._font_timer.setInterval(0)
        self._font_timer.timeout.connect(self._advance_fonts)
        self._fontsMissing.connect(self._retry_fonts)

    # ------------------------------------------------------------------ 界面线程

    def show(self, scene: StageScene, key: Optional[Hashable] = None) -> int:
        """换成新的场景，返回它的编号。旧帧由调用方继续显示到新帧到达为止。

        ``key`` 相同就是同样的画面，最近画过的直接拿来用。
        """
        self._revision += 1
        self._scene = scene
        self._key = key
        self._font_timer.start()
        return self._revision

    def seek(self, position: float, focus: str) -> None:
        with self._condition:
            self._position, self._focus = position, focus
            self._condition.notify_all()

    def set_active(self, active: bool) -> None:
        with self._condition:
            self._active = active
            if active and not self._closed:
                self._ensure_thread()
            self._condition.notify_all()

    def set_gpu_enabled(self, enabled: bool) -> None:
        """跟随「使用 GPU 渲染字幕预览」；重新打开时，之前失败过的显卡也再试一次。"""
        with self._condition:
            self._gpu, self._gpu_failed = enabled and self._renderer_factory is None, False
            self._condition.notify_all()

    def _ensure_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="EffectStageWorker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """让渲染线程自己收尾，不等它。"""
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def close(self) -> None:
        self._font_timer.stop()
        self.stop()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=3.0)

    def _advance_fonts(self) -> None:
        """字体查找只能在界面线程做，分成小步，不卡住拖动。"""
        from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks
        from .skia_thumbnail_service import SkiaThumbnailService

        deadline = time.monotonic() + _FONT_STEP_BUDGET_S
        while time.monotonic() < deadline:
            if self._font_steps is None:
                clip = self._scene.clip
                self._font_key = SkiaThumbnailService._font_key(clip)
                if self._font_key in self._ready_fonts:
                    self._font_timer.stop()
                    self._submit()
                    return
                self._font_steps = iter_prepare_skia_fallbacks(clip.track, clip.style, ())
            try:
                next(self._font_steps)
                continue
            except StopIteration:
                pass
            except Exception:  # noqa: BLE001 - 缺字体由渲染端报告
                _log.warning("特效舞台字体准备失败", exc_info=True)
            self._font_steps = None
            if len(self._ready_fonts) > 64:
                self._ready_fonts.clear()
            self._ready_fonts.add(self._font_key)

    def _submit(self) -> None:
        frames = self._recent.pop(self._key, None) if self._key is not None else None
        with self._condition:
            if self._closed:
                return
            if frames is None:
                frames = StageFrames(self._revision, self._scene)
            frames.revision = self._revision
            self._frames = frames
            self._broken = -1
            self._ensure_thread()
            self._condition.notify_all()
        if self._key is not None:
            self._recent[self._key] = frames
            while len(self._recent) > 1 and (
                    len(self._recent) > _RECENT_SCENES
                    or sum(kept.nbytes for kept in self._recent.values()) > _RECENT_BUDGET_BYTES):
                self._recent.popitem(last=False)
        if frames.images:
            self.framesReady.emit(frames)

    def _retry_fonts(self, revision: int) -> None:
        """准备之后字体库又变了：重新准备一次，再不行就报失败。"""
        if revision != self._revision:
            return
        if self._retried == revision:
            self.failed.emit(revision)
            return
        self._retried = revision
        self._ready_fonts.clear()
        self._font_timer.start()

    # ------------------------------------------------------------------ 渲染线程

    def _next_times(self) -> list[int]:
        frames = self._frames
        if frames is None or not self._active or frames.revision == self._broken:
            return []
        timeline = frames.scene.timeline
        now = timeline.time_at(self._position)
        order = frames.order(now, timeline.span(self._focus))
        if frames.nbytes >= _FRAME_BUDGET_BYTES:
            order = order[:_AHEAD_FRAMES]  # 放不下整段时只保证马上要播的
        missing = [t for t in order if t not in frames.images]
        if not missing and frames.cost_ms <= _PREFETCH_COST_MS and frames.nbytes < _FRAME_BUDGET_BYTES * .8:
            # 这一段画完了，趁空把其余部分也画好，切换特效时马上就能播。
            missing = [t for t in frames.order(now, timeline.span("")) if t not in frames.images]
        return missing[:_CHUNK_FRAMES]

    def _wants_gpu(self) -> bool:
        frames = self._frames
        return self._gpu and not self._gpu_failed and (frames is None or frames.revision != self._raster_revision)

    def _wait(self, renderer, gpu: bool) -> str:
        """等到有事可做：``draw`` 画下一批，``start`` 先把渲染进程开好，``close`` 可以关掉它。"""
        idle_since = time.monotonic()
        with self._condition:
            while not self._closed:
                if renderer is not None and gpu != self._wants_gpu():
                    return "close"
                if self._next_times():
                    return "draw"
                if renderer is None and self._active and not self._warmed:
                    return "start"
                if self._active:
                    idle_since = time.monotonic()  # 看得到舞台时随时可能改设置，不关
                elif renderer is not None and time.monotonic() - idle_since > _IDLE_CLOSE_S:
                    return "close"
                self._condition.wait(timeout=1.0)
        return "stop"

    def _make_renderer(self, gpu: bool):
        if self._renderer_factory is not None:
            return self._renderer_factory()
        from krok_helper.subtitle_render.native.skia_backend import SkiaSelection
        from krok_helper.subtitle_render.native.skia_thumbnails import SkiaThumbnailRenderer

        return SkiaThumbnailRenderer(selection=SkiaSelection.from_environment(gpu_enabled=gpu))

    def _run(self) -> None:
        renderer, opened, gpu = None, -1, False
        try:
            while True:
                work = self._wait(renderer, gpu)
                if work == "stop":
                    return
                if work == "close":
                    renderer.close()
                    renderer, opened, self._warmed = None, -1, False
                    continue
                with self._condition:
                    frames, times = self._frames, self._next_times()
                    if renderer is None:
                        gpu = self._wants_gpu()
                try:
                    if renderer is None:
                        self._warmed = True
                        renderer = self._make_renderer(gpu)
                        renderer.start()
                    if not times:
                        continue
                    if opened != frames.revision:
                        revision = frames.revision
                        rows = renderer.open(frames.scene.clip)
                        fitted = frames.scene.fitted_to(rows)
                        if fitted is not frames.scene:
                            rows = renderer.open(fitted.clip)
                            frames.scene = fitted
                        frames.lyric_bounds = fitted.lyric_bounds(rows[0]) if rows else None
                        opened = revision
                        with self._condition:  # 编译期间还在播放，从现在的位置开始画
                            times = self._next_times() if self._frames is frames else times
                        if not times:
                            continue
                    started = time.perf_counter()
                    images = renderer.frames_at(sorted(times))
                    cost = (time.perf_counter() - started) * 1000 / len(times)
                    # 各段快慢不同，越新的越能说明接下来要多久。
                    frames.cost_ms = (frames.cost_ms + cost) / 2 if frames.images else cost
                except Exception as exc:  # noqa: BLE001 - 失败后换一个新进程
                    if renderer is not None:
                        renderer.close()
                    renderer, opened = None, -1
                    if times:
                        self._recover(frames, exc, gpu)
                    else:
                        _log.warning("特效舞台的渲染进程没能提前启动", exc_info=True)  # 真正要画时再试一次
                    continue
                if frames.revision == self._raster_revision:
                    self._gpu_failed = True  # 同一个场景软件渲染能画，问题出在显卡上
                self._store(frames, images)
        finally:
            if renderer is not None:
                renderer.close()

    def _recover(self, frames: StageFrames, exc: Exception, gpu: bool) -> None:
        """显卡画不出来时改用软件渲染再试一次，还不行才报失败。"""
        from krok_helper.subtitle_render.native.skia_fonts import SkiaFontNotPreparedError

        if gpu and not isinstance(exc, SkiaFontNotPreparedError):
            _log.warning("特效舞台无法用 GPU 渲染，改用 CPU: %s", exc)
            self._raster_revision = frames.revision
        else:
            self._report(frames, exc)

    def _report(self, frames: StageFrames, exc: Exception) -> None:
        from krok_helper.subtitle_render.native.skia_fonts import SkiaFontNotPreparedError

        with self._condition:
            self._broken = frames.revision  # 同一个场景不再反复重试
            if self._closed:
                return
        if isinstance(exc, SkiaFontNotPreparedError):
            self._fontsMissing.emit(frames.revision)
            return
        _log.warning("特效舞台无法渲染: %s", exc)
        self.failed.emit(frames.revision)

    def _store(self, frames: StageFrames, images: dict[int, QImage]) -> None:
        for ms, image in images.items():
            loop = crop_loop({ms: image}, (image.width(), image.height()))
            frames.images[ms] = loop.images[0], loop.origin
            frames.nbytes += loop.images[0].sizeInBytes()
        if frames.nbytes > _FRAME_BUDGET_BYTES:
            frames.capped = True
            with self._condition:
                timeline = frames.scene.timeline
                order = frames.order(timeline.time_at(self._position), timeline.span(self._focus))
            soon = {t: index for index, t in enumerate(order)}
            for ms in sorted(frames.images, key=lambda t: soon.get(t, len(order)), reverse=True):
                if frames.nbytes <= _FRAME_BUDGET_BYTES:
                    break
                frames.nbytes -= frames.images.pop(ms)[0].sizeInBytes()
        if not self._closed:
            self.framesReady.emit(frames)


__all__ = ["StageFeed", "StageFrames", "StageScene", "StageTimeline", "stage_scene"]
