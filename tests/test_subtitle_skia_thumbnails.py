"""Property-panel thumbnails rendered with Skia Raster."""
from dataclasses import replace
from typing import get_args
import threading
import time

import pytest
from PyQt6.QtGui import QImage, QPainter

from test_subtitle_skia_protocol import application, binary  # noqa: F401 - fixtures
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import PostFilterEntry, SwordAnimation
from krok_helper.subtitle_render.frontend.properties.controls import skia_thumbnail_service as service_module
from krok_helper.subtitle_render.frontend.properties.controls.preview_samples import (
    ANIMATION_PREVIEW_SING_CHARS, sample_lyric_track,
)
from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import (
    animation_clip, animation_loop,
)
from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_service import (
    SkiaThumbnailService, SkiaThumbnailSlot,
)
from krok_helper.subtitle_render.native.sidecar import NativeRendererError
from krok_helper.subtitle_render.native.skia_backend import SkiaSelection
from krok_helper.subtitle_render.native.skia_thumbnails import SkiaThumbnailRenderer, crop_loop, thumbnail_style

# Thumbnail/export tests drive the real Skia sidecar (default tests swap in a null renderer).
pytestmark = pytest.mark.real_skia

SIZE = (368, 122)


def _wait(application, condition, timeout=20.0):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.005)
    application.processEvents()
    assert condition()


def _ink(image: QImage) -> int:
    """Total coverage: the sum of alpha over the frame."""
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    return sum(image.constBits().asstring(image.sizeInBytes())[3::4])


def test_sample_track_keeps_the_preview_rhythm_and_readings():
    track = sample_lyric_track(1000, display_start_ms=400, display_end_ms=9000)
    line = track.lines[0]
    assert [c.text for c in line.chars] == [spec.char for spec in ANIMATION_PREVIEW_SING_CHARS]
    assert line.chars[0].start_ms == 1000 and line.chars[4].start_ms == 1000 + 2607
    assert (line.display_start_override_ms, line.display_end_override_ms) == (400, 9000)
    kokoro = next(ruby for ruby in track.rubies if ruby.kanji == "心")
    assert kokoro.reading_parts == ["こ", "こ", "ろ"]
    assert kokoro.reading_part_ms == [232, 460]
    assert (kokoro.target_char_start, kokoro.target_char_end) == (4, 5)


@pytest.mark.parametrize("direction", ["entry", "exit"])
def test_animation_clip_puts_the_effect_in_the_preview_window(direction):
    loop = animation_loop(direction, 2200)
    style = Style(font_size_px=92, section_edge_anim_enabled=True, section_head_anim="fade", section_tail_anim="fade")
    clip = animation_clip(style, loop, "eclipse", SIZE)
    assert not clip.style.section_edge_anim_enabled
    assert style.section_edge_anim_enabled
    line = clip.track.lines[0]
    start, end = (loop.time_at(phase) for phase in loop.active_phases)
    if direction == "entry":
        assert line.display_start_override_ms == start
        assert (clip.style.entry_anim, clip.style.entry_lead_ms, clip.style.exit_anim) == ("eclipse", end - start, "none")
        # The line sings only after the loop, so the hold stays steady.
        assert line.chars[0].start_ms > max(clip.times_ms)
    else:
        assert line.display_end_override_ms == end
        assert (clip.style.exit_anim, clip.style.exit_fade_ms, clip.style.entry_anim) == ("eclipse", end - start, "none")
        assert line.end_ms < min(clip.times_ms)
    # The canvas scales so the user's font draws at the mock's size.
    assert clip.logical_size == (1472, 488) and clip.pixel_size == SIZE
    first, last = (loop.base_ms + round(phase * loop.cycle_ms) for phase in loop.visible_phases)
    assert (min(clip.times_ms), max(clip.times_ms)) == (first, last)


def test_thumbnail_style_keeps_the_look_and_centers_one_line():
    style = Style(vertical=True, dual_line_layout=True, line_offsets_x=[30, -30], stroke_width_px=7,
                  viewport_rotation_deg=12, lit_enabled=True, timing_offset_ms=1500)
    neutral = thumbnail_style(style, entry_anim="fade")
    assert (neutral.vertical, neutral.dual_line_layout, neutral.line_offsets_x) == (False, False, [])
    assert (neutral.viewport_rotation_deg, neutral.lit_enabled, neutral.entry_anim) == (0, False, "fade")
    assert (neutral.title_overlays, neutral.layouts, neutral.timing_offset_ms) == ([], [], 0)
    assert neutral.stroke_width_px == 7 and neutral.font_family == style.font_family


class _FakeRenderer:
    def __init__(self, fail=None):
        self.rendered, self.fail, self.closed = [], fail, False

    def render(self, clip):
        self.rendered.append(clip)
        if self.fail is not None:
            raise self.fail
        image = QImage(4, 2, QImage.Format.Format_RGBA8888)
        image.fill(0)
        return crop_loop({t: QImage(image) for t in clip.times_ms}, (4, 2))

    def close(self):
        self.closed = True


class _Clip:
    audio_visualizer = None

    def __init__(self, times=(0, 10, 20)):
        track = sample_lyric_track(0)
        self.track, self.style, self.times_ms = track, Style(), times


@pytest.fixture
def fonts(monkeypatch):
    prepared = []

    def steps(track, style, extras):
        prepared.append(style.font_family)
        yield

    monkeypatch.setattr("krok_helper.subtitle_render.native.skia_font_preparation.iter_prepare_skia_fallbacks", steps)
    monkeypatch.setattr(SkiaThumbnailService, "enabled", staticmethod(lambda: True))
    return prepared


def test_service_prepares_fonts_once_then_renders_off_the_gui_thread(application, fonts):
    renderer = _FakeRenderer()
    service = SkiaThumbnailService(renderer_factory=lambda: renderer)
    try:
        service.request("a", _Clip())
        _wait(application, lambda: service.frames("a") is not None)
        service.request("b", _Clip((5,)))
        _wait(application, lambda: service.frames("b") is not None)
        assert fonts == [Style().font_family]
        assert service.frames("a").times == (0, 10, 20)
        # Cached clips are not rendered again.
        service.request("a", _Clip())
        application.processEvents()
        assert len(renderer.rendered) == 2
    finally:
        service.shutdown()
    assert renderer.closed


def test_rehover_during_render_shares_one_loop_and_one_cache_charge(application, fonts):
    started, release = threading.Event(), threading.Event()

    class SlowRenderer(_FakeRenderer):
        def render(self, clip):
            started.set()
            assert release.wait(10)
            return super().render(clip)

    renderer = SlowRenderer()
    service = SkiaThumbnailService(renderer_factory=lambda: renderer)
    try:
        clip = _Clip()
        service.request("hover", clip)
        _wait(application, started.is_set)
        service.request("hover", clip)
        service._advance_fonts()
        release.set()
        _wait(application, lambda: service.frames("hover") is not None)
    finally:
        release.set()
        service.shutdown()
    assert renderer.rendered == [clip]
    assert service._frame_bytes == service.frames("hover").nbytes


def test_dropped_request_stops_loading_and_can_be_requested_again(application, fonts):
    from PyQt6.QtWidgets import QWidget

    service = SkiaThumbnailService(renderer_factory=_FakeRenderer)
    widget = QWidget()
    slot = SkiaThumbnailSlot(widget, service)
    try:
        slot.show("first", _Clip)
        assert slot.loading
        for key in range(service_module._MAX_PENDING):
            service.request(key, _Clip())
        assert not slot.loading and not slot.ready
        slot.show("first", _Clip)
        _wait(application, lambda: slot.ready)
        assert not slot.loading
    finally:
        service.shutdown()
        widget.deleteLater()


def test_slot_repaints_on_ready_and_falls_back_when_skia_cannot_draw(application, fonts):
    from PyQt6.QtWidgets import QWidget

    from krok_helper.subtitle_render.native.skia_backend import SkiaSceneUnsupportedError

    service = SkiaThumbnailService(renderer_factory=lambda: _FakeRenderer(fail=SkiaSceneUnsupportedError("x")))
    widget = QWidget()
    slot = SkiaThumbnailSlot(widget, service)
    try:
        slot.show("k", _Clip)
        assert slot.active and not slot.ready
        _wait(application, lambda: service.failure("k") is not None)
        # The canvas stays empty from now on.
        assert not slot.active and slot.frame(0) is None

        good = SkiaThumbnailService(renderer_factory=_FakeRenderer)
        ready = SkiaThumbnailSlot(widget, good)
        ready.show("k", _Clip)
        _wait(application, lambda: ready.ready)
        assert ready.active and ready.frame(15) is good.frames("k").images[1]
        assert ready.frame(-5) is good.frames("k").images[0]
        good.shutdown()
    finally:
        service.shutdown()
        widget.deleteLater()


def test_slot_stays_inactive_without_a_skia_sidecar(application, monkeypatch):
    from PyQt6.QtWidgets import QWidget

    monkeypatch.setattr(SkiaThumbnailService, "enabled", staticmethod(lambda: False))
    service = SkiaThumbnailService(renderer_factory=_FakeRenderer)
    widget = QWidget()
    slot = SkiaThumbnailSlot(widget, service)
    slot.show("k", lambda: pytest.fail("clip built without Skia"))
    assert not slot.active
    service.shutdown()
    widget.deleteLater()


@pytest.fixture
def skia_service(binary, application, monkeypatch):
    service = SkiaThumbnailService()
    monkeypatch.setattr(service_module, "_SERVICE", service)
    try:
        yield service
    finally:
        service.shutdown()


def _render(clip):
    from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks

    for _step in iter_prepare_skia_fallbacks(clip.track, clip.style, ()):
        pass
    renderer = SkiaThumbnailRenderer()
    try:
        return renderer.render(clip)
    finally:
        renderer.close()


@pytest.mark.parametrize("direction", ["entry", "exit"])
def test_scramble_thumbnail_shuffles_then_holds_the_sample_lyric(binary, application, direction):
    loop = animation_loop(direction, 2100)
    frames = _render(animation_clip(Style(), loop, "text_scramble", SIZE))
    first, last = loop.active_phases
    def at(progress):
        phase = first + (last - first) * (progress if direction == "entry" else 1 - progress)
        return frames.frame_at(loop.time_at(phase))

    assert _ink(at(.08)) > 0 and at(.08) != at(.20)
    assert at(.45) != at(.85)
    assert at(1.) == frames.frame_at(loop.time_at(.84 if direction == "entry" else .10))


@pytest.mark.parametrize("direction", ["entry", "exit"])
def test_animation_clip_draws_the_line_appearing_and_leaving(binary, application, direction):
    loop = animation_loop(direction, 1800)
    clip = animation_clip(Style(), loop, "fade", SIZE)
    frames = _render(clip)
    assert frames.pixel_size == SIZE

    def ink(phase):
        return _ink(frames.frame_at(loop.time_at(phase)))

    if direction == "entry":
        assert ink(0.07) < ink(0.4) < ink(0.62)
        assert ink(0.62) == ink(0.85)
    else:
        assert ink(0.1) == ink(0.24) > ink(0.6) > ink(0.78)


@pytest.mark.parametrize("kind", get_args(SwordAnimation))
def test_sword_thumbnail_plays_through_to_transparency(binary, application, kind):
    loop = animation_loop("exit", 2000)
    frames = _render(animation_clip(Style(), loop, kind, SIZE))
    full, first, second, end = (frames.frame_at(loop.time_at(p)) for p in (0.12, 0.36, 0.52, 0.79))
    assert _ink(full) > 0 and _ink(first) > 0 and _ink(second) > 0
    assert full != first and first != second and _ink(end) == 0


@pytest.mark.parametrize("gpu", [False, True])
def test_a_batch_of_frames_matches_frames_drawn_one_by_one(binary, application, gpu):
    """一批多帧分给几个线程或显卡画，每一帧都和单独画的一样。"""
    from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks

    clip = animation_clip(Style(), animation_loop("entry", 1800), "fade", SIZE)
    for _step in iter_prepare_skia_fallbacks(clip.track, clip.style, ()):
        pass
    renderer = SkiaThumbnailRenderer(selection=SkiaSelection("gpu" if gpu else "raster", "none", gpu))
    try:
        try:
            renderer.start()
        except (OSError, NativeRendererError) as error:
            if not gpu:
                raise
            pytest.skip(f"没有可用的显卡：{error}")
        renderer.open(clip)
        times = sorted(set(clip.times_ms))[:6]
        batch = renderer.frames_at(times)
        assert list(sorted(batch)) == times and len({_ink(image) for image in batch.values()}) > 1
        assert all(renderer.frames_at([t])[t] == image for t, image in batch.items())
    finally:
        renderer.close()


def test_animation_canvas_shows_skia_frames_with_the_project_style(skia_service, application):
    from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import AnimationPreviewCanvas

    red = replace(Style(), font_size_px=80)
    skia_service.set_style_provider(lambda: red)
    canvas = AnimationPreviewCanvas("entry", "fade")
    canvas.set_animation("entry", "char_fade")
    assert canvas._skia.active
    _wait(application, lambda: canvas._skia.ready)
    canvas.set_phase(0.7)
    frame = canvas._skia.frame(canvas._skia_loop.time_at(0.7))
    assert _ink(frame) > 200 * 255
    # The same hover again reuses the rendered loop.
    entry = skia_service.frames(canvas._skia.key)
    canvas.set_animation("entry", "char_fade")
    assert canvas._skia.ready and skia_service.frames(canvas._skia.key) is entry
    canvas.deleteLater()


def test_singing_overrides_turn_on_the_demonstrated_effect():
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from krok_helper.subtitle_render.engine.style.style_semantics import effective_karaoke_colors
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import (
        SINGING_CATEGORIES, singing_overrides,
    )

    style = Style()
    assert singing_overrides(style, "reverse_karaoke_anim", "utopia") == ({"reverse_karaoke_anim": "utopia"}, True)
    assert singing_overrides(style, "scanline_shape", "flame")[0] == {"scanline_enabled": True, "scanline_shape": "flame"}
    assert singing_overrides(style, "post_filter", "bloom")[0] == {
        "post_filter_enabled": True, "post_filters": (PostFilterEntry("bloom"),)}
    # 样片只演示悬停的滤镜，并沿用工程里第一个滤镜的参数。
    stacked = replace(style, post_filters=(PostFilterEntry("wave", strength_pct=70), PostFilterEntry("bloom")))
    assert singing_overrides(stacked, "post_filter", "glitch")[0]["post_filters"] == (
        PostFilterEntry("glitch", strength_pct=70),)
    assert singing_overrides(stacked, "post_filter", "bloom")[0]["post_filters"] == (PostFilterEntry("bloom"),)
    # Without a material fill the sung text shows the material.
    colors = singing_overrides(style, "material", "satin")[0]["karaoke_colors"]
    assert (colors.after.text.mode, colors.after.text.material_kind) == ("material", "satin")
    assert colors.before.text.mode != "material"
    # An edited material fill keeps its layer and only changes kind.
    base = effective_karaoke_colors(style)
    edited = replace(base, before=replace(base.before, stroke=PaintFill(mode="material", material_kind="chrome")))
    colors = singing_overrides(replace(style, karaoke_colors=edited), "material", "satin")[0]["karaoke_colors"]
    assert colors.before.stroke.material_kind == "satin" and colors.after.text.mode != "material"
    for category in SINGING_CATEGORIES:
        singing_overrides(style, category, "none")


@pytest.mark.parametrize("category", ["karaoke_anim", "reverse_karaoke_anim"])
@pytest.mark.parametrize("key", ["none", "pudding_sing"])
def test_singing_clip_wipes_the_sample_lyric(binary, application, category, key):
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import (
        sing_time_at, singing_clip,
    )

    colors = replace(Style(), karaoke_colors=None)
    loop = _render(singing_clip(colors, category, key, SIZE))

    def sung(phase):
        """Pixels already in the after color (the default after text is reddish)."""
        image = loop.frame_at(sing_time_at(phase)).convertToFormat(QImage.Format.Format_RGBA8888)
        data = image.constBits().asstring(image.sizeInBytes())
        return sum(1 for i in range(0, len(data), 4) if data[i + 3] > 200 and data[i] > 180 and data[i + 1] < 140)

    assert sung(0.02) == 0 < sung(0.3) < sung(0.6) < sung(0.99)


def test_singing_canvas_shows_skia_frames_and_reports_status(skia_service, application):
    from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import SingingEffectPreviewCanvas

    statuses = []
    canvas = SingingEffectPreviewCanvas("karaoke_anim", "none", on_status_change=lambda *s: statuses.append(s))
    assert canvas._skia.key is None
    canvas.set_effect("sing_fx", "heart", style=Style())
    _wait(application, lambda: canvas._skia.ready)
    canvas.set_phase(0.5)
    canvas.grab()
    assert statuses and canvas._skia.frame(0) is not None
    # Categories the singing clip does not demonstrate keep the mock.
    canvas.set_effect("lit_style", "circle", style=Style())
    assert canvas._skia.key is None
    canvas.deleteLater()


def test_lit_canvas_counts_down_with_skia_lamps(skia_service, application):
    from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import LitIndicatorPreviewCanvas
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import lit_time_at

    canvas = LitIndicatorPreviewCanvas("lit_style", "circle")
    canvas.set_effect("lit_style", "square", style=Style())
    assert canvas._skia.active and not canvas._skia.ready
    _wait(application, lambda: canvas._skia.ready)
    # Lamps go out one by one, so coverage falls through the countdown.
    ink = [_ink(canvas._skia.frame(lit_time_at(phase))) for phase in (0.05, 0.3, 0.5, 0.7)]
    assert ink[0] > ink[1] > ink[2] > ink[3]
    canvas.grab()
    canvas.deleteLater()


def test_zoom_pulse_canvas_draws_the_lyric_stage_with_skia(skia_service, application):
    from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import (
        ZoomPulseCurvePreviewCanvas,
    )

    canvas = ZoomPulseCurvePreviewCanvas(3, 150)
    canvas.set_curve(3, peak_pct=150, style=Style())
    _wait(application, lambda: canvas._skia.ready)
    loop = skia_service.frames(canvas._skia.key)
    assert canvas._skia.key[:3] == ("zoom_pulse", 3, 150)
    # The stage above the curve chart is the only area Skia renders.
    assert loop.pixel_size[1] < canvas.height() * max(canvas.devicePixelRatioF(), 1.0)
    canvas.set_phase(0.4)
    canvas.grab()
    canvas.deleteLater()


@pytest.mark.parametrize("script", ["japanese", "latin"])
def test_font_sample_clip_is_one_half_sung_cell_with_its_reading(script):
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import (
        FONT_SAMPLE_TEXT, FONT_SAMPLE_TIME_MS, font_sample_clip,
    )

    source = Style(font_size_px=80, karaoke_anim="utopia", sing_fx="heart", entry_fx="sparkle",
                   exit_fx="ripple", scanline_enabled=True, scanline_effect="sparkle",
                   line_band_enabled=True, line_band_image="preset:stars", decoration_kind="both")
    clip = font_sample_clip(source, script, 3.0)
    assert not clip.style.line_band_enabled and source.line_band_enabled
    assert not clip.style.scanline_enabled and clip.style.scanline_effect == "none"
    assert clip.style.entry_fx == clip.style.exit_fx == "none"
    assert clip.style.decoration_kind == "both"
    assert clip.style.karaoke_colors == source.karaoke_colors
    assert clip.style.stroke_width_px == source.stroke_width_px
    text, reading = FONT_SAMPLE_TEXT[script]
    line = clip.track.lines[0]
    assert [c.text for c in line.chars] == [text]
    assert line.chars[0].start_ms < FONT_SAMPLE_TIME_MS < line.end_ms
    assert FONT_SAMPLE_TIME_MS * 2 == line.chars[0].start_ms + line.end_ms
    assert [(r.kanji, r.reading_parts) for r in clip.track.rubies] == [(text, [reading])]
    assert (clip.style.karaoke_anim, clip.style.sing_fx, clip.times_ms) == ("none", "none", (FONT_SAMPLE_TIME_MS,))


def test_font_sample_canvas_shows_the_skia_sample(skia_service, application):
    from krok_helper.subtitle_render.frontend.properties.controls.font_preview import _FontSampleCanvas

    canvas = _FontSampleCanvas()
    canvas.request_sample(Style(), "japanese")
    assert canvas._skia.active and canvas._rendering
    _wait(application, lambda: canvas._skia.ready)
    assert not canvas._rendering
    image = canvas._skia.frame(0)
    # Cropped to the ink of 人 plus ひと at three pixels per project pixel.
    assert image.height() > image.width() > 3 * 40
    canvas.grab()
    canvas.deleteLater()


def test_font_sample_stays_empty_when_skia_cannot_draw(application, fonts):
    from krok_helper.subtitle_render.frontend.properties.controls.font_preview import _FontSampleCanvas
    from krok_helper.subtitle_render.native.skia_backend import SkiaSceneUnsupportedError

    service = SkiaThumbnailService(renderer_factory=lambda: _FakeRenderer(fail=SkiaSceneUnsupportedError("x")))
    canvas = _FontSampleCanvas()
    canvas._skia._service = service
    try:
        canvas.request_sample(Style(), "japanese")
        assert canvas._rendering
        _wait(application, lambda: not canvas._skia.active)
        assert not canvas._rendering and canvas._skia.frame(0) is None
    finally:
        service.shutdown()
        canvas.deleteLater()


def _band_style(**overrides):
    return Style(font_size_px=60, line_band_enabled=True, line_band_image="preset:plain_round",
                 line_band_tint="#2E7DFF", line_band_tint_strength_pct=100, **overrides)


def test_line_band_clip_draws_the_band_around_the_sample_lyric(binary, application):
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import (
        LINE_BAND_TIME_MS, line_band_clip,
    )

    plain = _render(line_band_clip(replace(_band_style(), line_band_enabled=False)))
    banded = _render(line_band_clip(_band_style()))
    image = banded.frame_at(LINE_BAND_TIME_MS)
    # Cropped to the band, which is wider and taller than the bare lyric.
    lyric = plain.frame_at(LINE_BAND_TIME_MS)
    assert image.width() > lyric.width() and image.height() > lyric.height()
    # The tinted band is blue above the readings, where no glyph covers it.
    top = image.pixelColor(image.width() // 2, 8)
    assert top.alpha() > 100 and top.blue() > top.red() + 40


def test_line_band_thumbnail_keeps_enlarged_asymmetric_band_in_frame(binary, application):
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_clips import line_band_clip

    style = _band_style(line_band_pad_left_px=200, line_band_pad_right_px=10,
                        line_band_offset_y_px=-40, line_band_pad_top_px=90, line_band_pad_bottom_px=5)
    widths = []
    for pct in (100, 300):
        clip = line_band_clip(replace(style, line_band_scale_pct=pct))
        loop = _render(clip)
        x, y = loop.origin
        frame = loop.images[0]
        assert 0 < x and x + frame.width() < loop.pixel_size[0]
        assert 0 < y and y + frame.height() < loop.pixel_size[1]
        widths.append(frame.width() / clip.dpr)
    assert widths[1] == pytest.approx(widths[0] * 3, rel=0.02)


def test_line_band_preview_shows_skia_and_a_placeholder_while_pending(skia_service, application):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QLabel

    from krok_helper.subtitle_render.frontend.properties import band_preview_dialog

    label = QLabel()
    label.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    label.resize(500, 120)
    label.show()
    driver = band_preview_dialog.LineBandRealPreview(label)
    legacy = []
    original = band_preview_dialog.band_placeholder_pixmap
    band_preview_dialog.band_placeholder_pixmap = lambda *a, **k: legacy.append(a) or original(*a, **k)
    try:
        driver.set_style(_band_style())
        assert legacy  # shown while the Skia frame is pending
        _wait(application, lambda: driver._skia.ready)
        pixmap = label.pixmap()
        assert pixmap.width() <= 420 * pixmap.devicePixelRatio() and pixmap.height() > 40
        label.resize(260, 120)
        application.processEvents()
        assert label.pixmap().deviceIndependentSize().width() <= label.width()
        assert label.pixmap().width() < pixmap.width()
        count = len(legacy)
        driver.set_style(replace(_band_style(), line_band_enabled=False))
        assert len(legacy) == count + 1 and not driver._skia.active
    finally:
        band_preview_dialog.band_placeholder_pixmap = original
        label.deleteLater()


@pytest.mark.parametrize("vertical", [False, True])
def test_layout_editor_uses_rendered_row_boxes_and_free_offsets(binary, application, vertical):
    from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingLine, TimingChar
    from krok_helper.subtitle_render.frontend.properties.layout_preview import page_clip

    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar(c, 1000 + row * 2000 + i * 300) for i, c in enumerate(text)],
                   end_ms=2500 + row * 2000)
        for row, text in enumerate(("AB", "CD"))
    ])
    style = Style(font_size_px=38, vertical=vertical, smart_horizontal="none", line_y_margin_px=50)
    layout = style.default_layout
    sample = page_clip(track, (0, 1), style, layout, (640, 480))
    before = _render(sample)
    assert len(before.rows) == 2
    assert _ink(before.images[0]) > 0
    moved = replace(layout, line_offsets_y=[-18, 7])
    after = _render(page_clip(track, (0, 1), style, moved, (640, 480)))
    for old, new, dy in zip(before.rows, after.rows, moved.line_offsets_y, strict=True):
        assert new.rect[0] == old.rect[0]
        assert new.rect[1] == pytest.approx(old.rect[1] + dy)
    if not vertical:
        assert after.origin[1] == before.origin[1] - 18
        assert after.images[0].height() == before.images[0].height() + 25
    assert track.lines[0].display_start_override_ms is None


def test_page_rows_are_cut_apart_with_their_readings(binary, application):
    """Dragging one row uses its own layer, which must match the page exactly."""
    from krok_helper.subtitle_render.domain.timing import RubyAnnotation, TimingChar, TimingLine, TimingTrack
    from krok_helper.subtitle_render.frontend.properties.layout_preview import page_clip

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar(c, 1000 + row * 2000 + i * 300) for i, c in enumerate("日々重")],
                          end_ms=2500 + row * 2000) for row in range(2)],
        rubies=[RubyAnnotation(kanji="日", reading="ひ", pos_start_ms=1000, pos_end_ms=1300)],
    )
    # Overlapping rows with a wide outline share pixels.
    style = Style(font_size_px=60, stroke_width_px=12, smart_horizontal="none", line_gap_px=-20, line_y_margin_px=60)
    clip = page_clip(track, (0, 1), style, style.default_layout, (640, 480))
    assert clip.split_rows
    lines = [replace(line, display_start_override_ms=0) for line in clip.track.lines]
    whole = _render(replace(clip, track=replace(clip.track, lines=lines), times_ms=(0,), split_rows=False))
    page = _render(clip)
    assert page.images == whole.images and page.origin == whole.origin
    assert [replace(row, layer=None) for row in page.rows] == list(whole.rows)

    first, second = sorted(page.rows, key=lambda row: row.line)
    assert first.layer.ink[1] < first.rect[1] - 5  # The reading sits above the row box.
    (x, y, w, h), = first.readings
    assert second.readings == ()
    assert first.rect[0] - 5 < x < x + w < first.rect[0] + first.rect[2] / 2
    assert first.layer.ink[1] <= y < y + h <= first.rect[1] + 1
    assert first.layer.ink[1] + first.layer.ink[3] > second.layer.ink[1]
    stacked = QImage(page.images[0].size(), QImage.Format.Format_ARGB32_Premultiplied)
    stacked.fill(0)
    painter = QPainter(stacked)
    for row in (second, first):
        painter.drawImage(row.layer.origin[0] - page.origin[0], row.layer.origin[1] - page.origin[1], row.layer.image)
    painter.end()
    assert stacked == page.images[0]

    # A song that starts singing at once cannot stagger its rows.
    track.lines[0].chars[0].start_ms = 0
    early = page_clip(track, (0, 1), style, style.default_layout, (640, 480))
    assert not early.split_rows and early.times_ms == (0,)


def test_vertical_page_places_readings_beside_their_characters(binary, application):
    from krok_helper.subtitle_render.domain.timing import RubyAnnotation, TimingChar, TimingLine, TimingTrack
    from krok_helper.subtitle_render.frontend.properties.layout_preview import page_clip

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar(c, 1000 + i * 300) for i, c in enumerate("重日々")], end_ms=2500)],
        rubies=[RubyAnnotation(kanji="日", reading="ひ", pos_start_ms=1300, pos_end_ms=1600)],
    )
    style = Style(font_size_px=60, vertical=True, smart_horizontal="none", line_y_margin_px=60,
                  line_alignments=["left"])
    page = _render(page_clip(track, (0,), style, style.default_layout, (640, 480)))
    row, = page.rows
    (x, y, w, h), = row.readings
    step = row.rect[3] / 3
    assert x >= row.rect[0] + row.rect[2] and (y, h) == pytest.approx((row.rect[1] + step, step))
    # Something is drawn there, and nothing beside the character before it.
    picture, origin = page.images[0], page.origin

    def ink(top):
        # Clear of the outlines around the characters.
        return _ink(picture.copy(round(x - origin[0]) + 14, round(top - origin[1]) + 10, round(w) - 20, round(h) - 20))

    assert ink(y) > 0 == ink(y - step)


def test_layout_editor_single_line_shows_smart_center_shift(binary, application):
    from krok_helper.subtitle_render.frontend.properties.layout_preview import page_clip

    style = Style(font_size_px=32, line_alignments=["left"], line_y_margin_px=50,
                  horizontal_margin_px=21, smart_horizontal="equal_margins")
    track = sample_lyric_track(1000)
    loop = _render(page_clip(track, (0,), style, style.default_layout, (1280, 720)))
    row, = loop.rows
    assert row.rect[0] + row.rect[2] / 2 == pytest.approx(640)
    assert row.shift == pytest.approx(row.rect[0] - 21)
    assert _ink(loop.images[0]) > 0
