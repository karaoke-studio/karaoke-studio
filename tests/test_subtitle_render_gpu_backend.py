from __future__ import annotations

import json
import os
import ctypes
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
import threading
import time
import uuid
from typing import get_args

from krok_helper.subtitle_render.domain.timing import EntryAnimation, ExitAnimation

import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtGui import QColor, QImage

from krok_helper.subtitle_render.native import backend as native_backend
from krok_helper.subtitle_render.native.backend import (
    NativeRendererError,
    NativeRendererProcess,
    SharedFrameRingReader,
    resolve_native_renderer_path,
)
from krok_helper.subtitle_render.native.protocol import gpu_unsupported_features
from krok_helper.subtitle_render.domain.models import (
    GuideSymbol,
    KaraokeColors,
    KaraokeColorState,
    LyricsLayout,
    PaintFill,
    RubyAnnotation,
    Style,
    SubtitleStyleScheme,
    TimingChar,
    TimingLine,
    TimingTrack,
    TITLE_SCHEME_NAME,
    TimingTrackMeta,
    TitleOverlay,
    TitleTimeWindow,
    TrackPage,
    TrackPagePlan,
    TrackSection,
    style_from_dict,
)
from krok_helper.subtitle_render.domain.timing import normalize_reversed_wipe_lines
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role
from krok_helper.subtitle_render.engine.text.font_weight import clear_font_weight_cache
from krok_helper.subtitle_render.n3.font_catalog import invalidate_n3_font_caches
from krok_helper.subtitle_render.n3.project_import import load_n3proj
from krok_helper.subtitle_render.sources.subtitles import load_nicokara_lrc


DARK_SPIRAL_N3PROJ = (
    Path.cwd().parent / "songs" / "Dark spiral journey" / "1.n3proj"
)
MEFISTO_N3PROJ = Path.cwd().parent / "songs" / "メフィスト" / "1.n3proj"
RUN_REAL_GPU_AB = os.environ.get("KROK_RUN_REAL_GPU_AB", "0") == "1"


def test_latin_stretch_is_supported_by_gpu_for_all_font_slots():
    track = TimingTrack(lines=[])
    assert "latin_font_stretch" not in gpu_unsupported_features(track, Style())
    assert "latin_font_stretch" not in gpu_unsupported_features(
        track, Style(latin_font_stretch_pct=80)
    )
    assert "latin_font_stretch" not in gpu_unsupported_features(
        track,
        Style(custom_style_schemes={
            "A": SubtitleStyleScheme(ruby_latin_font_stretch_pct=120)
        }),
    )
    assert "latin_font_stretch" not in gpu_unsupported_features(
        track, Style(title_overlays=[TitleOverlay(latin_font_stretch_pct=135)])
    )


#: Every family this module names, with the file DirectWrite resolves the same
#: way.  Qt's offscreen platform plugin does not enumerate system fonts, so a
#: family nobody registered silently falls back to whichever application font
#: happens to be loaded -- which made GPU/Painter comparisons depend on test
#: execution order.  Registering the whole set once keeps resolution stable.
_GPU_TEST_FONT_FILES = (
    "times.ttf",
    "meiryo.ttc",
    "arial.ttf",
    "comic.ttf",
    "msgothic.ttc",
    "seguisym.ttf",
)
_GPU_TEST_FONT_FAMILIES = (
    "Times New Roman",
    "Meiryo",
    "Arial",
    "Comic Sans MS",
    "MS Gothic",
    "Segoe UI Symbol",
)


@pytest.fixture(scope="module", autouse=True)
def _gpu_test_application_fonts():
    from PyQt6.QtGui import QFont, QFontDatabase, QFontInfo
    from PyQt6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    for font_file in _GPU_TEST_FONT_FILES:
        assert (
            QFontDatabase.addApplicationFont(rf"C:\Windows\Fonts\{font_file}") >= 0
        ), font_file
    # A silent fallback must fail here rather than produce a plausible-looking
    # frame that no longer matches what DirectWrite drew.
    for family in _GPU_TEST_FONT_FAMILIES:
        assert QFontInfo(QFont(family)).family() == family, family
    # EMBEDDING §8：SUG 的进程级字体缓存也必须看到应用字体的装卸，与 N3
    # 缓存一并失效，否则后续用例里 SUG 侧读到过期字体族快照。字重 face
    # 缓存同理显式清（invalidate_n3_font_caches 不再 import engine 侧——
    # font_weight 正向依赖 n3.font_catalog，反向清缓存会成环）。
    from strange_uta_game.frontend import font_cache as sug_font_cache

    invalidate_n3_font_caches()
    clear_font_weight_cache()
    sug_font_cache.invalidate()
    yield
    QFontDatabase.removeAllApplicationFonts()
    invalidate_n3_font_caches()
    clear_font_weight_cache()
    sug_font_cache.invalidate()


def test_shared_frame_reader_close_tolerates_deleted_qt_wrapper():
    class DeletedSharedMemory:
        def isAttached(self):
            raise RuntimeError("wrapped C/C++ object has been deleted")

    reader = SharedFrameRingReader("deleted-wrapper")
    reader._shared = DeletedSharedMemory()  # noqa: SLF001

    reader.close()
    reader.close()

    assert reader._shared is None  # noqa: SLF001


def test_shared_frame_reader_close_gives_up_on_blocked_detach():
    """detach 卡死（sidecar 持锁被强杀）时 close 必须超时返回而不是拖死导出。"""

    entered = threading.Event()
    release = threading.Event()

    class BlockedSharedMemory:
        def isAttached(self):
            return True

        def detach(self):
            entered.set()
            release.wait(30.0)

    reader = SharedFrameRingReader("blocked-detach")
    reader._shared = BlockedSharedMemory()  # noqa: SLF001

    started = time.perf_counter()
    reader.close(timeout_s=0.1)
    elapsed = time.perf_counter() - started

    try:
        assert elapsed < 5.0
        assert entered.wait(5.0)
        assert reader._shared is None  # noqa: SLF001
        # 放弃的映射由模块级列表钉住，否则 GC 析构 QSharedMemory 时会换个线程
        # 把同一个死等重演一遍。
        assert native_backend.abandoned_shared_memory_count() >= 1
    finally:
        release.set()

    deadline = time.monotonic() + 5.0
    while (
        native_backend.abandoned_shared_memory_count() > 0
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    assert native_backend.abandoned_shared_memory_count() == 0


@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
@pytest.mark.parametrize("animation", ["none", "utopia", "utopia_scanline"])
@pytest.mark.parametrize("alignment", ["auto", "center", "equal_space"])
def test_gpu_lower_ruby_matches_painter_position(monkeypatch, semantics, animation, alignment):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.ruby.lower import lower_style_snapshot

    line = TimingLine(chars=[TimingChar(ch, index * 400, explicit_start=True)
                             for index, ch in enumerate("殴るカッター")], end_ms=2400,
                      track_line_index=0)
    track = TimingTrack(lines=[line], rubies=[RubyAnnotation(
        "殴", "なぐ", reading_parts=["な", "ぐ"], reading_part_ms=[200],
        pos_start_ms=0, pos_end_ms=400, target_line_index=0,
        target_char_start=0, target_char_end=1,
    )])
    state = KaraokeColorState(text=PaintFill(color="#00FF00"))
    lower_state = KaraokeColorState(text=PaintFill(color="#0000FF"))
    style = _g1_style(layout_semantics=semantics, font_family="Meiryo",
        font_family_latin="Meiryo", ruby_font_family="Meiryo",
        ruby_font_size_px=22, stroke_width_px=0, stroke2_enabled=False,
        decoration_kind="none", ruby_colors_follow_main=False,
        ruby_karaoke_colors=KaraokeColors(before=state, after=state),
        ruby_stroke_width_px=0, ruby_stroke2_enabled=False, ruby_decoration_kind="none",
        lower_ruby_enabled=True, lower_ruby_follow_upper=False,
        lower_ruby_gap_px=8, dual_line_layout=False, title_overlays=[], karaoke_anim=animation,
        ruby_alignment=alignment)
    lower = replace(style, ruby_karaoke_colors=KaraokeColors(before=lower_state, after=lower_state))
    style = replace(style, lower_ruby_style=lower_style_snapshot(lower))
    with NativeRendererProcess(_renderer_path()) as renderer:
        _, frames = _render_g1_frames(renderer, style, (100, 350, 900), force_warp=True, track=track)
    for t_ms, payload in zip((100, 350, 900), frames):
        cpu = _render_painter_oracle(style, t_ms=t_ms, track=track)
        def blue_bounds(data):
            rgba = np.frombuffer(data, dtype=np.uint8).reshape(360, 640, 4)
            ys, xs = np.where((rgba[:, :, 2] > 150) & (rgba[:, :, 0] < 40)
                              & (rgba[:, :, 1] < 40) & (rgba[:, :, 3] > 100))
            assert len(xs) > 0
            return np.array([xs.min(), ys.min(), xs.max(), ys.max()])
        assert np.max(np.abs(blue_bounds(payload) - blue_bounds(cpu))) <= 4


@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
@pytest.mark.parametrize("upper_row", [None, 0, 1])
@pytest.mark.parametrize("animation", ["none", "utopia", "utopia_scanline"])
def test_gpu_lower_kana_rows_without_upper_ruby_match_painter(monkeypatch, semantics, upper_row, animation):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.ruby.lower import lower_style_snapshot
    texts = ["国" if index == upper_row else "かな" for index in range(2)]
    lines = [TimingLine(chars=[TimingChar(char, index * 1000 + cell * 400, explicit_start=True)
                               for cell, char in enumerate(text)], end_ms=(index + 1) * 1000,
                        track_line_index=index, display_start_override_ms=0,
                        display_end_override_ms=2000) for index, text in enumerate(texts)]
    rubies = [] if upper_row is None else [RubyAnnotation(
        "国", "に", pos_start_ms=upper_row * 1000, pos_end_ms=(upper_row + 1) * 1000,
        target_line_index=upper_row, target_char_start=0, target_char_end=1)]
    track = TimingTrack(lines=lines, rubies=rubies,
                        page_plan=TrackPagePlan([TrackSection([TrackPage(2)])]))
    def colors(color):
        state = KaraokeColorState(text=PaintFill(color=color))
        return KaraokeColors(before=state, after=state)
    style = _g1_style(layout_semantics=semantics, font_family="Meiryo",
        font_family_latin="Meiryo", ruby_font_family="Meiryo", font_size_px=50,
        ruby_font_size_px=22, stroke_width_px=0, stroke2_enabled=False, decoration_kind="none",
        ruby_stroke_width_px=0, ruby_stroke2_enabled=False, ruby_decoration_kind="none",
        ruby_colors_follow_main=False, karaoke_colors=colors("#FF0000"),
        ruby_karaoke_colors=colors("#00FF00"), lower_ruby_enabled=True,
        lower_ruby_follow_upper=False, line_gap_px=20, dual_line_layout=True,
        karaoke_anim=animation, title_overlays=[])
    style = replace(style, lower_ruby_style=lower_style_snapshot(
        replace(style, ruby_karaoke_colors=colors("#0000FF"))))
    with NativeRendererProcess(_renderer_path()) as renderer:
        _, frames = _render_g1_frames(renderer, style, (500,), force_warp=True, track=track)
    bounds = []
    for payload in (_render_painter_oracle(style, t_ms=500, track=track), frames[0]):
        rgba = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
        mask = ((rgba[:, :, 2] > 150) & (rgba[:, :, 0] < 40)
                & (rgba[:, :, 1] < 40) & (rgba[:, :, 3] > 100))
        rows = np.flatnonzero(mask.any(axis=1))
        breaks = np.flatnonzero(np.diff(rows) > 12)
        assert len(breaks) == 1, (upper_row, rows)
        bounds.append(rows[[0, breaks[0], breaks[0] + 1, -1]])
    assert np.max(np.abs(bounds[0] - bounds[1])) <= 3


@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
@pytest.mark.parametrize("position", ["top", "center", "bottom"])
def test_gpu_lower_ruby_two_row_zero_gap_matches_painter(monkeypatch, semantics, position):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.ruby.lower import lower_style_snapshot

    lines = [TimingLine(chars=[TimingChar("国", index * 1000)], end_ms=(index + 1) * 1000,
                        track_line_index=index, display_start_override_ms=0,
                        display_end_override_ms=2000) for index in range(2)]
    track = TimingTrack(lines=lines, rubies=[RubyAnnotation(
        "国", "に", pos_start_ms=index * 1000, pos_end_ms=(index + 1) * 1000,
        target_line_index=index, target_char_start=0, target_char_end=1,
    ) for index in range(2)], page_plan=TrackPagePlan([TrackSection([TrackPage(2)])]))
    def colors(color):
        state = KaraokeColorState(text=PaintFill(color=color))
        return KaraokeColors(before=state, after=state)
    style = _g1_style(layout_semantics=semantics, line_y_position=position,
        font_family="Meiryo", font_family_latin="Meiryo", ruby_font_family="Meiryo",
        ruby_font_family_latin="Comic Sans MS", ruby_font_follow_main=False,
        font_size_px=64, ruby_font_size_px=24, stroke_width_px=0, stroke2_enabled=False,
        decoration_kind="none", ruby_stroke_width_px=0, ruby_stroke2_enabled=False,
        ruby_decoration_kind="none", ruby_colors_follow_main=False,
        karaoke_colors=colors("#FF0000"), ruby_karaoke_colors=colors("#00FF00"),
        lower_ruby_enabled=True, lower_ruby_follow_upper=False, lower_ruby_gap_px=0,
        ruby_gap_px=0, line_gap_px=0, dual_line_layout=True, line_y_margin_px=10,
        line_alignments=["center", "center"], title_overlays=[])
    style = replace(style, lower_ruby_style=lower_style_snapshot(
        replace(style, ruby_karaoke_colors=colors("#0000FF"))))
    with NativeRendererProcess(_renderer_path()) as renderer:
        _, frames = _render_g1_frames(renderer, style, (500,), force_warp=True, track=track)
    cpu = _render_painter_oracle(style, t_ms=500, track=track)
    for channel in range(3):
        row_bounds = []
        for payload in (cpu, frames[0]):
            rgba = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
            mask = (rgba[:, :, channel] > 150) & (rgba[:, :, 3] > 100)
            for other in set(range(3)) - {channel}:
                mask &= rgba[:, :, other] < 40
            rows = np.flatnonzero(mask.any(axis=1))
            # The dot of Latin "i" is a separate ink island within one row.
            breaks = np.flatnonzero(np.diff(rows) > 8)
            assert len(breaks) == 1, (channel, rows)
            row_bounds.append(rows[[0, breaks[0], breaks[0] + 1, -1]])
        assert np.max(np.abs(row_bounds[0] - row_bounds[1])) <= 2


@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
def test_gpu_lower_dominant_reading_pushes_main_text(monkeypatch, semantics):
    """A kana-only line lets the generated reading drive the main text."""

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.ruby.lower import lower_style_snapshot

    line = TimingLine(chars=[TimingChar("し", index * 500) for index in range(3)],
                      end_ms=1500, track_line_index=0,
                      display_start_override_ms=0, display_end_override_ms=2000)
    track = TimingTrack(lines=[line])

    def colors(color):
        state = KaraokeColorState(text=PaintFill(color=color))
        return KaraokeColors(before=state, after=state)

    style = _g1_style(layout_semantics=semantics, font_family="Meiryo",
        font_family_latin="Meiryo", font_size_px=24, ruby_font_size_px=36,
        ruby_font_family="Meiryo", ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False, stroke_width_px=0, stroke2_enabled=False,
        decoration_kind="none", ruby_stroke_width_px=0, ruby_stroke2_enabled=False,
        ruby_decoration_kind="none", ruby_colors_follow_main=False,
        karaoke_colors=colors("#FF0000"), ruby_karaoke_colors=colors("#0000FF"),
        lower_ruby_enabled=True, lower_ruby_follow_upper=False,
        dual_line_layout=False, title_overlays=[], letter_spacing_px=0,
        ruby_interval_px=2, lower_ruby_interval_px=7,
        layout_reference_height=360, ruby_alignment="center")
    style = replace(style, lower_ruby_style=lower_style_snapshot(style))

    def main_bounds(payload):
        rgba = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
        ys, xs = np.where((rgba[:, :, 0] > 150) & (rgba[:, :, 2] < 40)
                          & (rgba[:, :, 3] > 100))
        assert len(xs) > 0
        return int(xs.max() - xs.min())

    with NativeRendererProcess(_renderer_path()) as renderer:
        _, plain = _render_g1_frames(renderer, replace(style, lower_ruby_enabled=False),
                                     (750,), force_warp=True, track=track)
        _, annotated = _render_g1_frames(renderer, style, (750,), force_warp=True,
                                         track=track)
    # The lower reading is wider than its 24px cells, so it must move the main
    # text (there is no authored upper layer to take the max instead).
    assert main_bounds(annotated[0]) > main_bounds(plain[0]) + 2


@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
def test_gpu_lower_does_not_add_to_upper_dominant_push(monkeypatch, semantics):
    """When the authored upper reading is wider, the lower layer adds nothing."""

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.ruby.lower import lower_style_snapshot

    line = TimingLine(chars=[TimingChar(char, index * 500) for index, char in enumerate("国し")],
                      end_ms=1000, track_line_index=0,
                      display_start_override_ms=0, display_end_override_ms=2000)
    upper = RubyAnnotation("国", "あ" * 40, pos_start_ms=0, pos_end_ms=500,
                           target_line_index=0, target_char_start=0, target_char_end=1)
    track = TimingTrack(lines=[line], rubies=[upper])

    def colors(color):
        state = KaraokeColorState(text=PaintFill(color=color))
        return KaraokeColors(before=state, after=state)

    style = _g1_style(layout_semantics=semantics, font_family="Meiryo",
        font_family_latin="Meiryo", font_size_px=24, ruby_font_size_px=20,
        ruby_font_family="Meiryo", ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False, stroke_width_px=0, stroke2_enabled=False,
        decoration_kind="none", ruby_stroke_width_px=0, ruby_stroke2_enabled=False,
        ruby_decoration_kind="none", ruby_colors_follow_main=False,
        karaoke_colors=colors("#FF0000"), ruby_karaoke_colors=colors("#0000FF"),
        lower_ruby_enabled=True, lower_ruby_follow_upper=False,
        dual_line_layout=False, title_overlays=[], letter_spacing_px=0,
        ruby_interval_px=2, lower_ruby_interval_px=7,
        layout_reference_height=360, ruby_alignment="center")
    style = replace(style, lower_ruby_style=lower_style_snapshot(style))

    def main_width(payload):
        rgba = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
        ys, xs = np.where((rgba[:, :, 0] > 150) & (rgba[:, :, 2] < 40)
                          & (rgba[:, :, 3] > 100))
        assert len(xs) > 0
        return int(xs.max() - xs.min())

    with NativeRendererProcess(_renderer_path()) as renderer:
        _, base = _render_g1_frames(renderer, style, (750,), force_warp=True,
                                    track=track)
        _, wider = _render_g1_frames(
            renderer, replace(style, lower_ruby_interval_px=50), (750,),
            force_warp=True, track=track,
        )
    # Both frames contain the same (dominant) authored upper layer; making the
    # lower requirement larger must not add a second push on top of it.  The
    # text advance width is unchanged (the lower slot may still centre the line
    # by adding half a slot at the line edge).
    assert abs(main_width(wider[0]) - main_width(base[0])) <= 2


def test_gpu_legacy_lower_overhang_keeps_main_aligned_with_painter(monkeypatch):
    """Legacy line placement must union the lower overhang, like line_total_width.

    A legacy page with a wide generated reading used to anchor the native line
    on the main glyphs only while the Painter anchored the main ∪ lower box,
    shifting the whole GPU line by the lower overhang.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.ruby.lower import lower_style_snapshot

    line = TimingLine(chars=[TimingChar("し", 0, explicit_start=True)],
                      end_ms=1000, track_line_index=0,
                      display_start_override_ms=0, display_end_override_ms=2000)
    upper = RubyAnnotation("し", "あ" * 10, pos_start_ms=0, pos_end_ms=500,
                           target_line_index=0, target_char_start=0, target_char_end=1)
    track = TimingTrack(lines=[line], rubies=[upper])

    def colors(color):
        state = KaraokeColorState(text=PaintFill(color=color))
        return KaraokeColors(before=state, after=state)

    style = _g1_style(layout_semantics="legacy", font_family="Meiryo",
        font_family_latin="Meiryo", font_size_px=24, ruby_font_size_px=24,
        ruby_font_family="Meiryo", ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False, stroke_width_px=0, stroke2_enabled=False,
        decoration_kind="none", ruby_colors_follow_main=False,
        karaoke_colors=colors("#FF0000"), ruby_karaoke_colors=colors("#0000FF"),
        lower_ruby_enabled=True, lower_ruby_follow_upper=False,
        lower_ruby_interval_px=100, dual_line_layout=False,
        line_horizontal_layout="per_row", row1_align="left", row1_offset_x=0,
        line_y_position="bottom", horizontal_margin_px=40, title_overlays=[],
        layout_reference_height=360, font_reference_height=360)
    style = replace(style, lower_ruby_style=lower_style_snapshot(style))

    def main_left(payload):
        rgba = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
        ys, xs = np.where((rgba[:, :, 0] > 150) & (rgba[:, :, 1] < 40)
                          & (rgba[:, :, 2] < 40) & (rgba[:, :, 3] > 100))
        assert len(xs) > 0
        return int(xs.min())

    with NativeRendererProcess(_renderer_path()) as renderer:
        _, plain = _render_g1_frames(renderer, replace(style, lower_ruby_enabled=False),
                                     (500,), force_warp=True, track=track)
        _, annotated = _render_g1_frames(renderer, style, (500,), force_warp=True,
                                         track=track)
    # The lower reading overhangs the single main cell on the left; left
    # anchoring must reserve that overhang and shift the main glyph right
    # instead of clipping the annotation off-canvas.
    assert main_left(annotated[0]) > main_left(plain[0]) + 5


@pytest.mark.parametrize("alignment,offset", [("left", 12), ("right", -12)])
@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
def test_gpu_line_width_can_anchor_the_outlined_upper_reading(alignment, offset, semantics):
    line = TimingLine(chars=[TimingChar("同", 0)], end_ms=1000, track_line_index=0)
    ruby = RubyAnnotation("同", "おんな", pos_start_ms=0, pos_end_ms=1000,
                          target_line_index=0, target_char_start=0, target_char_end=1)
    track = TimingTrack(lines=[line], rubies=[ruby])
    style = _g1_style(
        layout_semantics=semantics, font_family="Meiryo", ruby_font_family="Meiryo",
        font_size_px=54, ruby_font_size_px=36, layout_reference_height=360,
        line_horizontal_layout="per_row", row1_align=alignment, row1_offset_x=offset,
        line_y_position="center", dual_line_layout=False, decoration_kind="none",
        ruby_decoration_kind="none", ruby_stroke_width_px=6, ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=6, title_overlays=[],
    )
    with NativeRendererProcess(_renderer_path()) as renderer:
        def visible_edge(look):
            _, frames = _render_g1_frames(renderer, look, (500,), force_warp=True, track=track)
            rgba = np.frombuffer(frames[0], dtype=np.uint8).reshape(360, 640, 4)
            _, x = np.where(rgba[:, :, 3] > 64)
            return x.min() if alignment == "left" else 639 - x.max()

        original = visible_edge(style)
        assert visible_edge(replace(style, include_ruby_in_line_width=True)) == pytest.approx(12, abs=1)
        assert visible_edge(style) == original
        if semantics == "legacy":
            assert original == 0


def test_gpu_lower_ruby_follow_colors_survive_style_patch(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.render.render_ir import build_style_patch_ir

    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("か", 0), TimingChar("な", 500)],
                                        end_ms=1000, track_line_index=0)])
    def colors(color):
        state = KaraokeColorState(text=PaintFill(color=color))
        return KaraokeColors(before=state, after=state)
    style = _g1_style(font_family="Meiryo", font_family_latin="Meiryo",
        lower_ruby_enabled=True, ruby_font_size_px=24, dual_line_layout=False,
        ruby_colors_follow_main=False, ruby_karaoke_colors=colors("#00FF00"),
        ruby_stroke_width_px=0, ruby_stroke2_enabled=False, ruby_decoration_kind="none")
    changed = replace(style, ruby_karaoke_colors=colors("#0000FF"))
    with NativeRendererProcess(_renderer_path()) as renderer:
        _, initial = _render_g1_frames(renderer, style, (250,), force_warp=True,
                                      track=track, realization_enabled=False)
        renderer.configure_style_gpu(build_style_patch_ir(
            track, changed, width=640, height=360, fps=60), force_warp=True)
        event = renderer.render_gpu_frame(250, force_warp=True)
        reader = SharedFrameRingReader.from_event(event)
        reader.attach()
        try:
            image = reader.read_qimage(event).convertToFormat(QImage.Format.Format_RGBA8888)
            bits = image.constBits()
            bits.setsize(image.sizeInBytes())
            patched = bytes(bits)
        finally:
            reader.close()
        _, fresh = _render_g1_frames(renderer, changed, (250,), force_warp=True,
                                    track=track, realization_enabled=False)
    assert patched == fresh[0]
    assert initial[0] != patched


def _renderer_path() -> Path:
    path = resolve_native_renderer_path(root=Path.cwd())
    if path is None:
        pytest.skip("native subtitle renderer executable is not built")
    return path


def _pixel(slot, x: int, y: int) -> tuple[int, int, int, int]:
    offset = y * slot.stride + x * 4
    return tuple(slot.payload[offset : offset + 4])  # type: ignore[return-value]


def _g1_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("K", 0),
                    TimingChar("a", 500),
                    TimingChar("歌", 1000),
                ],
                end_ms=1500,
            )
        ]
    )


@pytest.mark.skipif(os.name != "nt", reason="DirectComposition preview is Windows-only")
@pytest.mark.parametrize("avatar_count", [0, 3])
def test_gpu_g6_direct_composition_child_window_has_zero_readback(
    qapp, monkeypatch, tmp_path, avatar_count
) -> None:
    if QApplication.platformName().lower() != "windows":
        pytest.skip("G6 native HWND smoke requires the Windows Qt platform plugin")
    renderer_path = _renderer_path()
    monkeypatch.setenv("KROK_SUBTITLE_NATIVE_RENDERER", str(renderer_path))
    track = _g1_track()
    style = Style(**_PARITY_BASELINE, font_size_px=48, line_lead_in_ms=0)
    if avatar_count:
        style = replace(style, line_y_position="center")
        avatar = QImage(24 * avatar_count, 24, QImage.Format.Format_RGBA8888)
        avatar.fill(QColor("#FF0000"))
        assert avatar.save(str(tmp_path / "avatar.png"))
        lrc = tmp_path / "avatars.lrc"
        lrc.write_text(
            "【A】[00:00:00]A[00:01:00]B[00:01:50]\n\n"
            "@Emoji=【A】,avatar.png,,Zoom=80%,NoDecor,MarginRight=-999,MarginBottom=-80.0\n",
            encoding="utf-8",
        )
        track = load_nicokara_lrc(lrc)
        assert track.lines[0].inline_guide_symbols[0].bitmap_margin_bottom_px == -80

    class RecordingWidget(QWidget):
        """记录鼠标事件的占位控件：验证 DComp 子窗口的输入转发。"""

        def __init__(self, parent: QWidget) -> None:
            super().__init__(parent)
            self.setMouseTracking(True)
            self.moves: list[tuple[int, int]] = []
            self.presses: list[tuple[int, int]] = []

        def mouseMoveEvent(self, event) -> None:  # noqa: N802
            self.moves.append((event.position().x(), event.position().y()))

        def mousePressEvent(self, event) -> None:  # noqa: N802
            self.presses.append((event.position().x(), event.position().y()))

    parent = QWidget()
    parent.resize(320, 180)
    recording = RecordingWidget(parent)
    recording.setGeometry(100, 60, 120, 60)  # 位于子窗口覆盖的视频区内
    parent.show()
    qapp.processEvents()
    parent_hwnd = int(parent.winId())
    result: dict[str, dict] = {}
    failures: list[BaseException] = []
    presented = threading.Event()
    release = threading.Event()

    def render() -> None:
        try:
            with NativeRendererProcess(response_timeout_s=15.0) as process:
                configured = process.configure_gpu(
                    track,
                    style,
                    width=320,
                    height=180,
                    fps=60,
                    force_warp=True,
                )
                event = process.present_gpu_frame(
                    500,
                    parent_hwnd=parent_hwnd,
                    x=0,
                    y=0,
                    width=320,
                    height=180,
                    force_warp=True,
                )
                # 空闲泵命令：暂停/无 present 时由 worker 心跳驱动，投递
                # 子窗口积压的鼠标转发消息。
                result["pumped"] = process.pump_native_preview(force_warp=True)
                # 视口裁剪后的真实形态：子窗口小于渲染纹理，从纹理的
                # (src_x, src_y) 起 1:1 拷贝窗口大小的区域（2026-10 G6
                # 定位返工的新几何契约）。
                sub_rect_event = process.present_gpu_frame(
                    600,
                    parent_hwnd=parent_hwnd,
                    x=16,
                    y=8,
                    width=288,
                    height=164,
                    src_x=16,
                    src_y=8,
                    force_warp=True,
                )
                result.update(configured=configured, event=event)
                result["sub_rect_event"] = sub_rect_event
                # 长时覆盖 HWND 被关闭、合成目标释放/重绑；进程始终存活。
                original_pid = process.process_id
                lifecycle_deadline = time.monotonic() + 12.0
                lifecycle_cycles = 0
                while time.monotonic() < lifecycle_deadline:
                    old_child = int(result["sub_rect_event"]["child_hwnd"])
                    ctypes.windll.user32.PostMessageW(old_child, 0x0010, 0, 0)  # WM_CLOSE
                    process.pump_native_preview(force_warp=True)
                    result["sub_rect_event"] = process.present_gpu_frame(
                        600, parent_hwnd=parent_hwnd, x=16, y=8,
                        width=288, height=164, src_x=16, src_y=8, force_warp=True,
                    )
                    assert process.process_id == original_pid
                    lifecycle_cycles += 1
                    time.sleep(0.02)
                result["event"] = result["sub_rect_event"]
                result["lifecycle_cycles"] = lifecycle_cycles
                presented.set()
                # 空闲心跳：真实链路里 worker 每 ~30ms 泵一次 sidecar 消息
                # 队列（pump_native_preview），暂停/无 present 时子窗口的
                # 鼠标转发消息靠它投递。这里模拟同样的心跳直到主线程放行。
                while not release.wait(timeout=0.03):
                    try:
                        process.pump_native_preview(force_warp=True)
                    except Exception:  # noqa: BLE001 - 心跳失败不影响断言
                        pass
                closed = process.close_gpu_preview(force_warp=True)
                result["closed"] = closed
        except BaseException as exc:  # pragma: no cover - surfaced on the GUI thread
            failures.append(exc)

    worker = threading.Thread(
        target=render, name="g6-native-preview-smoke", daemon=True
    )
    worker.start()
    deadline = time.monotonic() + 30.0
    while not presented.is_set() and worker.is_alive() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    assert presented.is_set()
    assert result["lifecycle_cycles"] > 1
    child_hwnd = int(result["event"]["child_hwnd"])
    user32 = ctypes.windll.user32
    assert user32.IsWindow(child_hwnd)
    assert user32.GetParent(child_hwnd) == parent_hwnd
    child_rect = ctypes.wintypes.RECT()
    assert user32.GetWindowRect(child_hwnd, ctypes.byref(child_rect))
    # 第二次 present 已把子窗口改到裁剪子矩形几何。
    assert child_rect.right - child_rect.left == 288
    assert child_rect.bottom - child_rect.top == 164

    # ---- 输入转发（2026-10 悬浮控件失效修复）----
    # 子窗口覆盖视频区且属于 sidecar 进程：HTTRANSPARENT 跨线程无效，
    # 鼠标消息必须由子窗口过程转发回父窗口，Qt 才能分发给底下（悬浮
    # 传输条/视频面板）的控件。用 SendMessage 直达子窗口过程模拟。
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    MK_LBUTTON = 0x0001
    # 子窗口在父客户区 (16,8) 起；RecordingWidget 中心 (160, 90) →
    # 子窗口客户坐标 (144, 82)。跨进程 SendMessage 需要目标线程泵消息
    # （worker 心跳驱动），从辅助线程发送并限时等待，主线程持续泵事件。
    send_done = threading.Event()

    def send_input() -> None:
        lp = (82 << 16) | 144
        user32.SendMessageW(child_hwnd, WM_MOUSEMOVE, 0, lp)
        user32.SendMessageW(child_hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
        send_done.set()

    sender = threading.Thread(target=send_input, daemon=True)
    sender.start()
    send_deadline = time.monotonic() + 5.0
    while not send_done.is_set() and time.monotonic() < send_deadline:
        qapp.processEvents()
        time.sleep(0.005)
    assert send_done.is_set(), "跨进程 SendMessage 应在心跳泵周期内送达"
    # 转发是 PostMessage：送进父窗口队列后要若干事件循环周期落定
    # （move/press 两条的到达时机略有先后），有界轮询等待。
    settle_deadline = time.monotonic() + 2.0
    while (
        not (recording.moves and recording.presses)
        and time.monotonic() < settle_deadline
    ):
        qapp.processEvents()
        time.sleep(0.02)
    assert recording.moves, "子窗口必须把 mouse move 转发给父窗口"
    assert recording.presses, "子窗口必须把点击转发给父窗口"
    assert result["pumped"]["event"] == "native_preview_pumped"
    release.set()
    while worker.is_alive() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    worker.join(timeout=1.0)
    parent.close()
    parent.deleteLater()
    qapp.processEvents()

    close_deadline = time.monotonic() + 10.0
    while worker.is_alive() and time.monotonic() < close_deadline:
        time.sleep(0.01)
    # sidecar 走「先应答 shutdown 再自行退出」的优雅关闭链路（防共享内存
    # 系统信号量死锁，见 backend._await_exit），合法耗时可达数秒——只要求
    # 在时限内退出，不做即时断言。
    assert not worker.is_alive(), "worker 应在优雅关闭时限内退出"
    assert failures == []
    assert result["configured"]["native_preview"] is True
    assert result["event"]["event"] == "gpu_frame_presented"
    assert result["event"]["transport"] == "direct_composition"
    assert result["event"]["readback_ms"] == 0.0
    assert float(result["event"]["present_ms"]) >= 0.0
    assert child_hwnd > 0
    assert result["sub_rect_event"]["event"] == "gpu_frame_presented"
    assert result["closed"]["event"] == "gpu_preview_closed"
    assert not user32.IsWindow(child_hwnd)


# GPU 与 Painter 逐像素比对的场景统一钉住这几项：动画（入场 / 退场 / 唱字 / 分页
# 同步）关掉，行距与上下边距沿用这些用例写就时的取值。默认值是产品口味、会随预设
# 调整，而这些用例校的是排版、填色与几何 —— 动画一开整帧会位移或整体半透明，行距
# 一改整块字幕上下平移，验的就不是被测行为了。要测动画的用例自己显式打开。
_PARITY_BASELINE = {
    "entry_anim": "none",
    "exit_anim": "none",
    "karaoke_anim": "inherit",
    "sync_entry": False,
    "sync_ending": False,
    "sync_each_page": False,
    "line_y_margin_px": 80,
    "line_gap_px": 90,
}


def _g1_style(**changes) -> Style:
    style = Style(
        **_PARITY_BASELINE,
        font_family="Arial",
        font_family_latin="Times New Roman",
        font_size_px=64,
        font_reference_height=360,
        base_color="#FFFFFF",
        fill_color="#FF2030",
        stroke_color="#101010",
        stroke_width_px=3,
        stroke2_enabled=True,
        stroke2_width_px=2,
        decoration_kind="shadow",
        shadow_color="#00FF40",
        line_y_position="center",
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
    )
    if "custom_style_schemes" not in changes:
        # 默认「标题」方案的 UD 教科书体不在 fixture 字体集里：offscreen
        # painter 只能替换渲染、而 sidecar 用系统真字体——两侧实际字体
        # 不同，CPU/GPU 边界对齐必然超差。统一钉到 fixture 注册的 Meiryo。
        schemes = dict(style.custom_style_schemes)
        if "标题" in schemes and schemes["标题"].font_family not in (
            "Meiryo",
            "Times New Roman",
            "Arial",
            "Comic Sans MS",
            "MS Gothic",
            "Segoe UI Symbol",
        ):
            schemes["标题"] = replace(
                schemes["标题"],
                font_family="Meiryo",
                font_family_latin="Meiryo",
            )
            style = replace(style, custom_style_schemes=schemes)
    return replace(style, **changes)


def _g3_ruby_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("漢", 0), TimingChar("字", 1_000)],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="漢字",
                reading="かんじ",
                reading_part_ms=[650, 1_300],
                pos_start_ms=0,
                pos_end_ms=2_000,
                reading_parts=["か", "", "んじ"],
            )
        ],
    )


def _g3_singer_track() -> TimingTrack:
    track = _g3_ruby_track()
    return replace(
        track,
        lines=[
            replace(track.lines[0], singer_id=1, singer_label="主唱")
        ],
    )


def _g3_inline_role_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 0, role_label="lead"),
                    TimingChar("B", 800, role_label="back"),
                    TimingChar("C", 1_600, role_label="back"),
                ],
                end_ms=2_400,
            )
        ]
    )


def _g3_ruby_anchor_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("♧", 0, role_label="decor"),
                    TimingChar("項", 500),
                ],
                end_ms=1_200,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="項",
                reading="こう",
                pos_start_ms=500,
                pos_end_ms=1_200,
                reading_parts=["こ", "う"],
                reading_part_ms=[350],
            )
        ],
    )


def _g3_role_ruby_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("項", 0, role_label="lead")],
                end_ms=1_200,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="項",
                reading="こう",
                pos_start_ms=0,
                pos_end_ms=1_200,
                reading_parts=["こ", "う"],
                reading_part_ms=[600],
            )
        ],
    )


def _g3_fill_track() -> TimingTrack:
    return TimingTrack(
        lines=[TimingLine(chars=[TimingChar("█", 0)], end_ms=1_000)]
    )


def _g4_spin_scene() -> tuple[TimingTrack, Style]:
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 500),
                    TimingChar("漢", 900),
                    TimingChar("字", 1_300),
                    TimingChar("B", 1_700),
                ],
                end_ms=2_100,
                display_start_override_ms=0,
                display_end_override_ms=3_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="漢字",
                reading="かんじ",
                reading_parts=["かん", "じ"],
                reading_part_ms=[1_100],
                pos_start_ms=900,
                pos_end_ms=1_700,
            )
        ],
    )
    ruby_state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF20E0"),
        stroke=PaintFill(mode="solid", color="#301030"),
        shadow=PaintFill(mode="solid", color="#FF20E0"),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=32,
        ruby_stroke_width_px=2,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=6,
        ruby_glow_after_radius_px=6,
        ruby_glow_concentration_level=1,
        ruby_karaoke_colors=KaraokeColors(before=ruby_state, after=ruby_state),
        stroke_width_px=3,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=1,
        dual_line_layout=False,
        line_horizontal_layout="center",
        entry_anim="spin_flip",
        entry_lead_ms=1_000,
        exit_anim="spin_flip",
        exit_fade_ms=1_000,
    )
    return track, style


def _g4_utopia_main_scene() -> tuple[TimingTrack, Style]:
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 1_200),
                    TimingChar("夢", 1_700),
                    TimingChar("想", 2_200),
                    TimingChar("B", 2_700),
                ],
                end_ms=3_200,
                display_start_override_ms=0,
                display_end_override_ms=4_400,
            )
        ]
    )
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#30D0FF"),
        stroke=PaintFill(mode="solid", color="#202040"),
    )
    return track, _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        stroke_width_px=3,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=1,
        dual_line_layout=False,
        line_horizontal_layout="center",
        karaoke_colors=KaraokeColors(before=state, after=state),
        entry_anim="utopia",
        exit_anim="utopia",
        line_tail_ms=1_000,
    )


def _g4_utopia_ruby_scene() -> tuple[TimingTrack, Style]:
    track, style = _g4_utopia_main_scene()
    track.rubies = [
        RubyAnnotation(
            kanji="夢想",
            reading="ゆめ",
            reading_parts=["ゆ", "め"],
            reading_part_ms=[2_200],
            pos_start_ms=1_700,
            pos_end_ms=2_700,
        )
    ]
    ruby_state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF30D0"),
        stroke=PaintFill(mode="solid", color="#301030"),
        shadow=PaintFill(mode="solid", color="#FF30D0"),
    )
    return track, replace(
        style,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=32,
        ruby_stroke_width_px=2,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=6,
        ruby_glow_after_radius_px=6,
        ruby_glow_concentration_level=1,
        ruby_karaoke_colors=KaraokeColors(before=ruby_state, after=ruby_state),
    )
def _alpha_count(payload: bytes) -> int:
    return sum(alpha > 0 for alpha in payload[3::4])


def _alpha_bounds(slot) -> tuple[int, int, int, int]:
    return _payload_alpha_bounds(slot.payload, slot.width, slot.height, slot.stride)


def _payload_alpha_bounds(
    payload: bytes,
    width: int = 640,
    height: int = 360,
    stride: int | None = None,
    alpha_min: int = 0,
) -> tuple[int, int, int, int]:
    stride = stride or width * 4
    xs: list[int] = []
    ys: list[int] = []
    for y in range(height):
        row = y * stride
        for x in range(width):
            if payload[row + x * 4 + 3] > alpha_min:
                xs.append(x)
                ys.append(y)
    assert xs and ys
    return min(xs), min(ys), max(xs), max(ys)


def _render_g1_frames(
    renderer: NativeRendererProcess,
    style: Style,
    timestamps_ms: tuple[int, ...],
    *,
    force_warp: bool,
    track: TimingTrack | None = None,
    width: int = 640,
    height: int = 360,
    extra_tracks: list[TimingTrack] | None = None,
    worker_count: int = 1,
    realization_enabled: bool = True,
    shared_resources: bool = False,
    wait_realizations: bool = False,
    dpr: float = 1.0,
) -> tuple[dict, list[bytes]]:
    configured = renderer.configure_gpu(
        track or _g1_track(),
        style,
        width=width,
        height=height,
        fps=60,
        dpr=dpr,
        force_warp=force_warp,
        extra_tracks=extra_tracks,
        worker_count=worker_count,
        realization_enabled=realization_enabled,
        shared_resources=shared_resources,
        wait_realizations=wait_realizations,
    )
    reader: SharedFrameRingReader | None = None
    frames: list[bytes] = []

    def render_frame(t_ms: int, frame_index: int) -> dict:
        """渲染一帧；``gpu_frame_dropped`` 是协议里的正常信号（槽位仍被上一帧
        占着），有界重发同一帧，不当致命错误——否则高负载下会随机红一条用例。
        """

        deadline = time.monotonic() + 10.0
        event = renderer.render_gpu_frame(
            t_ms, force_warp=force_warp, frame_index=frame_index,
        )
        while event.get("event") == "gpu_frame_dropped":
            assert time.monotonic() < deadline, event
            time.sleep(0.01)
            event = renderer.render_gpu_frame(
                t_ms, force_warp=force_warp, frame_index=frame_index,
            )
        return event

    try:
        for frame_index, t_ms in enumerate(timestamps_ms):
            event = render_frame(t_ms, frame_index)
            if wait_realizations:
                deadline = time.monotonic() + 10.0
                while not event.get("realization_path_ready", False):
                    assert time.monotonic() < deadline, event
                    time.sleep(0.01)
                    event = render_frame(t_ms, frame_index)
            if reader is None:
                reader = SharedFrameRingReader.from_event(event)
                reader.attach()
            image = reader.read_qimage(event).convertToFormat(QImage.Format.Format_RGBA8888)
            bits = image.constBits()
            bits.setsize(image.sizeInBytes())
            frames.append(bytes(bits))
    finally:
        if reader is not None:
            reader.close()
    return configured, frames


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_latin_stretch_changes_real_pixels_without_stretching_cjk() -> None:
    def track_for(text: str) -> TimingTrack:
        return TimingTrack(
            lines=[TimingLine(chars=[TimingChar(text, 0)], end_ms=1_000)]
        )

    def width_of(renderer: NativeRendererProcess, text: str, stretch: int) -> int:
        style = _g1_style(
            font_family="Meiryo",
            font_family_latin="Arial",
            font_size_px=80,
            latin_font_stretch_pct=stretch,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
        )
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track_for(text)
        )
        left, _, right, _ = _payload_alpha_bounds(frames[0])
        return right - left + 1

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        assert width_of(renderer, "W", 60) < width_of(renderer, "W", 100)
        assert width_of(renderer, "W", 100) < width_of(renderer, "W", 160)
        assert width_of(renderer, "한", 60) == width_of(renderer, "한", 160)
        assert width_of(renderer, "中", 60) == width_of(renderer, "中", 160)
        assert width_of(renderer, "!", 60) == width_of(renderer, "!", 160)
        assert width_of(renderer, "。", 60) == width_of(renderer, "。", 160)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_korean_and_chinese_follow_japanese_role_size() -> None:
    track = TimingTrack(
        lines=[TimingLine(
            chars=[TimingChar("한", 0, role_label="A"),
                   TimingChar("中", 1, role_label="A")],
            end_ms=1_000,
        )]
    )

    def bounds_for(
        renderer: NativeRendererProcess, japanese_size: int, latin_size: int
    ) -> tuple[int, int, int, int]:
        style = _g1_style(
            font_family="Meiryo",
            font_family_latin="Arial",
            font_size_px=48,
            latin_font_size_px=32,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
            custom_style_schemes={
                "A": SubtitleStyleScheme(
                    font_size_px=japanese_size,
                    latin_font_size_px=latin_size,
                )
            },
        )
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
        return _payload_alpha_bounds(frames[0])

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        small = bounds_for(renderer, 40, 30)
        latin_only = bounds_for(renderer, 40, 110)
        large = bounds_for(renderer, 100, 30)
    assert small == latin_only
    assert large[2] - large[0] > (small[2] - small[0]) * 1.8
    assert large[3] - large[1] > (small[3] - small[1]) * 1.8


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_ruby_latin_stretch_affects_ruby_without_changing_main_text() -> None:
    track = _g3_ruby_track()
    track.rubies[0] = replace(
        track.rubies[0],
        reading="WWW",
        reading_parts=["W", "", "WW"],
    )
    base = _g1_style(
        font_family="Meiryo",
        font_family_latin="Arial",
        ruby_font_family_latin="Arial",
        ruby_font_size_px=36,
        stroke_width_px=0,
        stroke2_enabled=False,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        decoration_kind="none",
        ruby_decoration_kind="none",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, narrow = _render_g1_frames(
            renderer, replace(base, ruby_latin_font_stretch_pct=60), (1_000,),
            force_warp=True, track=track,
        )
        _, wide = _render_g1_frames(
            renderer, replace(base, ruby_latin_font_stretch_pct=160), (1_000,),
            force_warp=True, track=track,
        )
    assert narrow[0] != wide[0]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_title_latin_stretch_changes_title_pixels() -> None:
    title = TitleOverlay(
        enabled=True,
        text_template="WWW",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=80,
        stroke_width_px=0,
        stroke2_width_px=0,
        decoration_kind="none",
        layout_index=None,
        show_mode="whole",
    )
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("尾", 3_000)], end_ms=4_000)]
    )

    def title_width(renderer: NativeRendererProcess, stretch: int) -> int:
        style = _g1_style(
            title_overlays=[title],
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(
                    font_family="Arial",
                    font_family_latin="Arial",
                    font_size_px=80,
                    latin_font_stretch_pct=stretch,
                    stroke_width_px=0,
                    stroke2_enabled=False,
                    decoration_kind="none",
                )
            },
        )
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
        left, _, right, _ = _payload_alpha_bounds(frames[0])
        return right - left + 1

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        assert title_width(renderer, 60) < title_width(renderer, 160)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_particle_image_follow_fill_uses_bitmap(tmp_path) -> None:
    """粒子「跟随字体·走字后」+ 角色方案图片填充：GPU 侧按位图剪影
    绘制（纯绿素材 → 绿色粒子），不是实色回退。"""
    bitmap = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
    bitmap.fill(QColor("#00CC44"))
    bitmap_path = tmp_path / "particle_fill.png"
    assert bitmap.save(str(bitmap_path))

    style = _g1_style(
        sing_fx="twinkle",
        karaoke_anim="utopia",
        fx_particle_size_em=0.8,
        fx_particle_count=16,
        fx_particle_color="#ABCDEF",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="decor",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(
                text=PaintFill(mode="image", image_path=str(bitmap_path))
            )
        ),
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _meta, frames = _render_g1_frames(
            renderer, style, (1100,), force_warp=True
        )
    payload = frames[0]
    green = 0
    for offset in range(0, len(payload), 4):
        r, g, b = payload[offset], payload[offset + 1], payload[offset + 2]
        if g > 120 and g > r + 40 and g > b + 40:
            green += 1
    assert green > 20, f"图片填充粒子应染上素材绿色，实测 {green}"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_volume_bar_role_image_fill_uses_bitmap(tmp_path) -> None:
    """音量柱「复用配色方案」role 档 + 方案图片填充：GPU 侧柱体按位图
    剪影绘制（方案不出现在行/字样式表里，configure 必须单独缓存其
    素材），不是实色回退。"""
    bitmap = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
    bitmap.fill(QColor("#00CC44"))
    bitmap_path = tmp_path / "volume_fill.png"
    assert bitmap.save(str(bitmap_path))

    image_state = KaraokeColorState(
        text=PaintFill(mode="image", image_path=str(bitmap_path))
    )
    scheme = SubtitleStyleScheme(
        font_size_px=64,
        karaoke_colors=KaraokeColors(
            before=image_state, after=image_state
        ),
    )
    style = _g1_style(
        volume_enabled=True,
        volume_appearance_mode="role",
        volume_role_name="R1",
        custom_style_schemes={"R1": scheme},
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _meta, frames = _render_g1_frames(
            renderer, style, (100,), force_warp=True
        )
    payload = frames[0]
    green = 0
    for offset in range(0, len(payload), 4):
        r, g, b = payload[offset], payload[offset + 1], payload[offset + 2]
        if g > 120 and g > r + 40 and g > b + 40:
            green += 1
    assert green > 50, f"role 档图片填充的柱体应染上素材绿色，实测 {green}"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_entry_sparkle_multi_role_image_follow(tmp_path) -> None:
    """GPU 侧入场星光（逐字符结构）：多角色行每字跟各自角色的图片填充
    ——红/绿两种素材同帧出现，不退首字符颜色或实色回退。方案「走字前」
    为近黑实色、入场时刻文字未走字，画面彩色只能来自跟随「走字后」
    图片的星光粒子。"""
    def png(name: str, color: str) -> str:
        image = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor(color))
        path = tmp_path / name
        assert image.save(str(path))
        return str(path)

    def scheme(path: str) -> SubtitleStyleScheme:
        state = KaraokeColorState(
            text=PaintFill(mode="image", image_path=path)
        )
        return SubtitleStyleScheme(
            karaoke_colors=KaraokeColors(
                before=KaraokeColorState(
                    text=PaintFill(mode="solid", color="#202020")
                ),
                after=state,
            )
        )

    style = _g1_style(
        entry_anim="sparkle",
        entry_lead_ms=600,
        anim_fx_color_mode="follow_after",
        anim_fx_color_layers="decor",
        custom_style_schemes={
            "主唱": scheme(png("red.png", "#FF0000")),
            "和声": scheme(png("green.png", "#00FF00")),
        },
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("K", 1_000, role_label="主唱"),
                    TimingChar("a", 1_500, role_label="和声"),
                ],
                end_ms=2_500,
            )
        ]
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _meta, frames = _render_g1_frames(
            renderer, style, (800,), force_warp=True, track=track
        )
    payload = frames[0]
    red = green = 0
    for offset in range(0, len(payload), 4):
        r, g, b = payload[offset], payload[offset + 1], payload[offset + 2]
        if r > 90 and r > g + 40 and r > b + 40:
            red += 1
        elif g > 90 and g > r + 40 and g > b + 20:
            green += 1
    assert red > 50 and green > 50, (
        f"多角色入场星光应分别染上红/绿素材，实测 r={red} g={green}"
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_title_guide_symbol_renders_before_image_only(tmp_path) -> None:
    """标题导唱符走 GPU 原生管线：永不走字 → 恒画「走字前」图片。"""
    def png(name: str, color: str) -> str:
        image = QImage(10, 10, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor(color))
        path = tmp_path / name
        assert image.save(str(path))
        return str(path)

    before = png("before.png", "#FF0000")
    after = png("after.png", "#00FF00")

    def red_green_count(payload: bytes) -> tuple[int, int]:
        red = green = 0
        for offset in range(0, len(payload), 4):
            r, g, b = payload[offset], payload[offset + 1], payload[offset + 2]
            if r > 200 and g < 60 and b < 60:
                red += 1
            elif g > 200 and r < 60 and b < 60:
                green += 1
        return red, green

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("尾", 3_000)], end_ms=4_000)]
    )

    def render(title: TitleOverlay) -> tuple[int, int]:
        style = _g1_style(title_overlays=[title])
        with NativeRendererProcess(
            _renderer_path(), response_timeout_s=60.0
        ) as renderer:
            _, frames = _render_g1_frames(
                renderer, style, (500,), force_warp=True, track=track
            )
        return red_green_count(frames[0])

    base = dict(
        enabled=True,
        text_template="あい",
        font_size_px=80,
        stroke_width_px=0,
        stroke2_width_px=0,
        decoration_kind="none",
        layout_index=None,
        show_mode="whole",
    )
    inline_symbol = GuideSymbol(
        kind="bitmap", bitmap_before_path=before, bitmap_after_path=after
    )
    prefix_symbol = GuideSymbol(
        kind="bitmap", bitmap_before_path=before, count=2
    )
    # 行内替换与行前导唱符都画出红图；走字后的绿图永不出现。
    assert render(TitleOverlay(
        inline_guide_symbols={(0, 0): inline_symbol}, **base
    ))[0] > 50
    assert render(TitleOverlay(
        guide_symbols={0: prefix_symbol}, **base
    ))[0] > 50
    red, green = render(TitleOverlay(
        inline_guide_symbols={(0, 0): inline_symbol}, **base
    ))
    assert green == 0
    # 无导唱符的对照帧里没有红 / 绿。
    assert render(TitleOverlay(**base)) == (0, 0)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("animation", ["none", "utopia"])
def test_gpu_shared_realizations_preserve_pixels(animation, monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        stroke_width_px=15,
        latin_stroke_width_px=15,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_radius_px=9,
        glow_before_radius_px=9,
        glow_after_radius_px=9,
        entry_anim=animation,
        exit_anim=animation,
        entry_lead_ms=500,
        exit_fade_ms=500,
    )
    timestamps = (0, 250, 750, 1_250, 1_500)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, baseline = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=False,
            worker_count=3,
            realization_enabled=False,
            shared_resources=False,
        )
        configured, shared = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=False,
            worker_count=3,
            realization_enabled=True,
            shared_resources=True,
        )

    assert configured["shared_resources"] is True
    assert configured["realization_enabled"] is True
    assert configured["realization_count"] > 0
    metrics = []
    for expected, actual in zip(baseline, shared):
        expected_rgba = np.frombuffer(expected, dtype=np.uint8).reshape(-1, 4)
        actual_rgba = np.frombuffer(actual, dtype=np.uint8).reshape(-1, 4)
        visible = (expected_rgba[:, 3] > 2) | (actual_rgba[:, 3] > 2)
        if not np.any(visible):
            metrics.append((0.0, 0.0, 1.0))
            continue
        delta = np.abs(
            expected_rgba[visible].astype(np.int16)
            - actual_rgba[visible].astype(np.int16)
        )
        expected_ink = expected_rgba[:, 3] > 2
        actual_ink = actual_rgba[:, 3] > 2
        union = np.count_nonzero(expected_ink | actual_ink)
        intersection = np.count_nonzero(expected_ink & actual_ink)
        metrics.append(
            (
                float(np.mean(delta)),
                float(np.percentile(delta, 99)),
                intersection / max(union, 1),
            )
        )
    assert max(mean for mean, _p99, _iou in metrics) <= 3.0
    assert min(iou for _mean, _p99, iou in metrics) >= 0.98


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    "direction_changes",
    [{}, {"right_to_left": True}, {"vertical": True}],
)
def test_gpu_shared_realizations_preserve_repeated_main_and_ruby_transforms(
    direction_changes,
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 0), TimingChar("歌", 1_000)],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="歌歌",
                reading="かか",
                reading_parts=["か", "か"],
                reading_part_ms=[1_000],
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        stroke_width_px=14,
        stroke2_enabled=False,
        decoration_kind="none",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=32,
        ruby_stroke_width_px=14,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="none",
        **direction_changes,
    )
    timestamps = (500, 1_000, 1_500)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        _, baseline = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=False,
            track=track,
            worker_count=3,
            realization_enabled=False,
            shared_resources=False,
        )
        configured, shared = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=False,
            track=track,
            worker_count=3,
            realization_enabled=True,
            shared_resources=True,
        )

    # This scene fits below the capacity threshold, so its two main and two
    # ruby instances retain the faster positioned fill/stroke realizations.
    assert configured["realization_prewarm_tasks"] == 8
    assert configured["realization_count"] == 8, {
        key: configured[key]
        for key in (
            "realization_prewarm_tasks",
            "realization_prewarm_skipped",
            "realization_prewarm_fill_tasks",
            "realization_prewarm_stroke_tasks",
            "realization_count",
        )
    }
    for expected, actual in zip(baseline, shared):
        expected_rgba = np.frombuffer(expected, dtype=np.uint8).reshape(-1, 4)
        actual_rgba = np.frombuffer(actual, dtype=np.uint8).reshape(-1, 4)
        visible = (expected_rgba[:, 3] > 2) | (actual_rgba[:, 3] > 2)
        delta = np.abs(
            expected_rgba[visible].astype(np.int16)
            - actual_rgba[visible].astype(np.int16)
        )
        expected_ink = expected_rgba[:, 3] > 2
        actual_ink = actual_rgba[:, 3] > 2
        union = np.count_nonzero(expected_ink | actual_ink)
        intersection = np.count_nonzero(expected_ink & actual_ink)
        assert float(np.mean(delta)) <= 3.0
        assert intersection / max(union, 1) >= 0.98


@pytest.mark.skipif(
    os.name != "nt" or not RUN_REAL_GPU_AB or not MEFISTO_N3PROJ.is_file(),
    reason="real Mephisto GPU A/B is opt-in",
)
@pytest.mark.parametrize("animation", ["none", "utopia"])
def test_gpu_shared_realizations_preserve_mefisto_pixels(animation, monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    imported = load_n3proj(MEFISTO_N3PROJ).project_data
    track = load_nicokara_lrc(Path(imported["subtitle_path"]))
    style = style_from_dict(imported["style"])

    def wide_scheme(scheme):
        return replace(scheme, stroke_width_px=15, latin_stroke_width_px=15)

    style = replace(
        style,
        stroke_width_px=15,
        latin_stroke_width_px=15,
        entry_anim=animation,
        exit_anim=animation,
        decoration_kind="glow",
        ruby_decoration_kind="glow",
        singer_style_overrides={
            key: wide_scheme(scheme)
            for key, scheme in style.singer_style_overrides.items()
        },
        custom_style_schemes={
            key: wide_scheme(scheme)
            for key, scheme in style.custom_style_schemes.items()
        },
    )
    timestamps = (29_000, 29_500, 30_000, 31_000, 32_000, 33_000)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=300.0) as renderer:
        _, baseline = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=False,
            width=1920,
            height=1080,
            track=track,
            worker_count=3,
            realization_enabled=False,
            shared_resources=False,
        )
        configured, shared = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=False,
            width=1920,
            height=1080,
            track=track,
            worker_count=3,
            realization_enabled=True,
            shared_resources=True,
        )

    assert configured["realization_count"] > 0
    for expected, actual in zip(baseline, shared):
        expected_rgba = np.frombuffer(expected, dtype=np.uint8).reshape(-1, 4)
        actual_rgba = np.frombuffer(actual, dtype=np.uint8).reshape(-1, 4)
        visible = (expected_rgba[:, 3] > 2) | (actual_rgba[:, 3] > 2)
        delta = np.abs(
            expected_rgba[visible].astype(np.int16)
            - actual_rgba[visible].astype(np.int16)
        )
        expected_ink = expected_rgba[:, 3] > 2
        actual_ink = actual_rgba[:, 3] > 2
        union = np.count_nonzero(expected_ink | actual_ink)
        intersection = np.count_nonzero(expected_ink & actual_ink)
        assert float(np.mean(delta)) <= 3.0
        assert intersection / max(union, 1) >= 0.98


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("force_warp", [True, False])
@pytest.mark.parametrize("vertical", [False, True])
@pytest.mark.parametrize("volume", [False, True])
def test_gpu_noise_matches_cpu_composite_of_same_cached_source(force_warp, vertical, volume):
    from PyQt6.QtGui import QPainter
    from krok_helper.subtitle_render.engine.render.effects.noise import paint_noise

    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("A", 2000), TimingChar("B", 2500)], end_ms=3000,
        display_start_override_ms=0, display_end_override_ms=4000,
    )], rubies=[RubyAnnotation(kanji="A", reading="a", pos_start_ms=2000, pos_end_ms=2500)])
    style = _g1_style(entry_anim="noise", exit_anim="noise", entry_lead_ms=600,
                      exit_fade_ms=600, karaoke_anim="none", vertical=vertical,
                      line_tail_ms=1000, volume_enabled=volume, lit_enabled=False,
                      volume_appearance_mode="auto", volume_duration_ms=2000)
    times = (150, 300, 450, 3550, 3700, 3850)
    levels = (16, 32, 48, 48, 32, 16)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, animated = _render_g1_frames(renderer, style, times, force_warp=force_warp, track=track)
        _, static = _render_g1_frames(renderer, replace(style, entry_anim="none", exit_anim="none"),
                                       times, force_warp=force_warp, track=track)
    for raw, source_raw, level in zip(animated, static, levels):
        source = QImage(source_raw, 640, 360, 640 * 4, QImage.Format.Format_RGBA8888).convertToFormat(
            QImage.Format.Format_ARGB32_Premultiplied)
        expected = QImage(source.size(), source.format())
        expected.fill(0)
        scratch = QImage(source.size(), source.format())
        painter = QPainter(expected)
        paint_noise(painter, source, scratch, level, 64, 1)
        painter.end()
        expected = expected.convertToFormat(QImage.Format.Format_RGBA8888)
        ptr = expected.constBits()
        ptr.setsize(expected.sizeInBytes())
        gpu = np.frombuffer(raw, np.uint8).reshape(360, 640, 4)
        cpu = np.frombuffer(bytes(ptr), np.uint8).reshape(360, 640, 4)
        # Premultiplication and unpremultiplication may round weak edges. The
        # coverage and streak locations must still agree across the image.
        delta = np.abs(gpu.astype(np.int16) - cpu.astype(np.int16))
        assert np.mean(delta[:, :, 3]) < 0.2
        assert np.mean((gpu[:, :, 3] > 20) != (cpu[:, :, 3] > 20)) < 0.002
        assert np.any(gpu[:, :, 3]), "noise must keep visible glyph pixels"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("force_warp", [False, True])
def test_noise_g5_bands_export_and_direct_render_keep_realization_cache(monkeypatch, force_warp):
    monkeypatch.setenv("KROK_GPU_REALIZATION_WARP", "1")
    monkeypatch.setenv("KROK_GPU_COUNTERS", "1")
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar(ch, 2000 + i * 200) for i, ch in enumerate("NOISE")],
        end_ms=3500, display_start_override_ms=0, display_end_override_ms=4500,
    )])
    style = _g1_style(entry_anim="noise", exit_anim="noise", entry_lead_ms=600,
                      exit_fade_ms=600, karaoke_anim="none", line_tail_ms=1000,
                      stroke_width_px=12, stroke2_width_px=4,
                      volume_enabled=False, lit_enabled=False)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        _render_g1_frames(renderer, style, (300,), force_warp=force_warp, track=track,
                          wait_realizations=not force_warp)

        def image_bytes(**kwargs):
            event = renderer.render_gpu_frame(300, force_warp=force_warp,
                shm_key=f"noise-{uuid.uuid4().hex}", **kwargs)
            with SharedFrameRingReader.from_event(event) as reader:
                image = reader.read_qimage(event).convertToFormat(QImage.Format.Format_RGBA8888)
                data = image.constBits()
                data.setsize(image.sizeInBytes())
                return bytes(data), event

        full, event = image_bytes()
        bands, band_event = image_bytes(readback_bands=True)
        assert full == bands, "G5 compact bands must keep every downward streak"
        assert band_event["payload_bytes"] < event["payload_bytes"]
        before = renderer.gpu_diagnostics(force_warp=force_warp)
        for i in range(12):
            # This is the same render-only core the disabled G6 presenter uses.
            direct = renderer.render_gpu_frame_direct(300, force_warp=force_warp, frame_index=i)
            assert direct["event"] == "gpu_frame_rendered_direct"
            if not force_warp:
                assert direct["realization_path_ready"]
        after = renderer.gpu_diagnostics(force_warp=force_warp)
        if not force_warp:
            assert after["realization_hit"] > before["realization_hit"]
        assert after["realization_miss"] == before["realization_miss"]
        assert after["glyph_geometry_cache_misses"] == before["glyph_geometry_cache_misses"]


def _render_painter_oracle(
    style: Style,
    *,
    t_ms: int = 750,
    track: TimingTrack | None = None,
    width: int = 640,
    height: int = 360,
    extra_tracks: list[TimingTrack] | None = None,
) -> bytes:
    from PyQt6.QtGui import QImage
    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.engine.painter import (
        clear_before_layer_cache,
        paint_frame,
    )

    app = QApplication.instance() or QApplication([])
    assert app is not None
    # Fonts come from the module-scoped _gpu_test_application_fonts fixture;
    # registering them per call made family resolution order dependent.
    image = QImage(width, height, QImage.Format.Format_RGBA8888)
    image.fill(0)
    clear_before_layer_cache()
    paint_frame(image, track or _g1_track(), t_ms, style, extra_tracks)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    return bytes(bits)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_and_painter_render_distinct_native_emoji_outlines(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Microsoft YaHei UI",
        font_size_px=112,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        line_tail_ms=1,
    )

    def track(text: str) -> TimingTrack:
        return TimingTrack(
            lines=[TimingLine(chars=[TimingChar(text, 0)], end_ms=1_000)]
        )

    gpu_frames: list[bytes] = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for text in ("❄️", "🔯"):
            _, frames = _render_g1_frames(
                renderer,
                style,
                (500,),
                force_warp=True,
                track=track(text),
            )
            gpu_frames.append(frames[0])

    painter_frames = [
        _render_painter_oracle(style, t_ms=500, track=track(text))
        for text in ("❄️", "🔯")
    ]
    assert all(_alpha_count(frame) > 0 for frame in gpu_frames + painter_frames)
    assert gpu_frames[0] != gpu_frames[1]
    assert painter_frames[0] != painter_frames[1]


@pytest.mark.skipif(os.name != "nt", reason="Native renderer is Windows-only")
def test_native_cpu_renders_distinct_native_emoji_outlines() -> None:
    style = _g1_style(
        font_family="Microsoft YaHei UI",
        font_size_px=112,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        line_tail_ms=1,
    )
    checksums: list[str] = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for text in ("❄️", "🔯"):
            track = TimingTrack(
                lines=[TimingLine(chars=[TimingChar(text, 0)], end_ms=1_000)]
            )
            renderer.configure(track, style, width=640, height=360, fps=60)
            checksums.append(renderer.render_frame_stats(500)["checksum"])

    assert checksums[0] != checksums[1]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_mixed_roles_restart_horizontal_gradient_on_each_role(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    gradient = PaintFill(
        mode="gradient_horizontal",
        color="#FF0000",
        gradient_stops=[(0, "#FF0000"), (100, "#0000FF")],
    )
    transparent = PaintFill(mode="solid", color="#00000000")
    state = KaraokeColorState(
        text=gradient,
        stroke=transparent,
        stroke2=transparent,
        shadow=transparent,
    )
    role = SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(before=state, after=state),
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("█", 0, role_label="A"),
                    TimingChar("█", 500, role_label="B"),
                ],
                end_ms=1_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Arial",
        font_family_latin="Arial",
        letter_spacing_px=50,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        custom_style_schemes={"A": role, "B": role},
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )

    pixels = np.frombuffer(frames[0], dtype=np.uint8).reshape(360, 640, 4)
    occupied = np.flatnonzero(np.any(pixels[:, :, 3] > 128, axis=0))
    gaps = np.flatnonzero(np.diff(occupied) > 1)
    assert gaps.size == 1
    groups = np.split(occupied, gaps + 1)
    means = []
    for columns in groups:
        region = pixels[:, columns, :]
        means.append(region[region[:, :, 3] > 128, :3].mean(axis=0))
    assert np.max(np.abs(means[0] - means[1])) < 12


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("angle_deg", [0, 90])
def test_gpu_legacy_fill_gradient_renders_gradient_not_solid(
    monkeypatch, angle_deg: int
) -> None:
    """Style 级 fill_gradient_*（无显式 karaoke_colors 矩阵）两后端都出渐变。

    回归：native 的 legacy 回退 refreshLegacyMainFills 原先只给纯色
    fill_color，旧工程 /「恢复默认」后不带矩阵的样式在 GPU 上已唱文字
    渲成单色（Painter 正常）。横向 (0°) 与纵向 (90°) 都要覆盖。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def gradient_style(enabled: bool) -> Style:
        return _g1_style(
            fill_color="#FF2030",
            fill_gradient_enabled=enabled,
            fill_gradient_start_color="#FF0000",
            fill_gradient_end_color="#0000FF",
            fill_gradient_angle_deg=angle_deg,
            karaoke_colors=None,
        )

    def ramp_pixels(payload: bytes) -> int:
        # 已唱渐变红→蓝的中段是紫红/紫（R 高、B 明显、G 低）；单色
        # #FF2030 的 B 通道只有 0x30=48，不会命中。
        return sum(
            payload[index] > 120
            and payload[index + 2] > 55
            and payload[index + 1] < 70
            and payload[index + 3] > 80
            for index in range(0, len(payload), 4)
        )

    style = gradient_style(True)
    assert style.karaoke_colors is None
    painter = _render_painter_oracle(style, t_ms=750)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(renderer, style, (750,), force_warp=True)
        _, solid_gpu = _render_g1_frames(
            renderer, gradient_style(False), (750,), force_warp=True
        )

    # 两侧渲染覆盖率本身有差异（AA/描边口径），断言「渐变中段颜色是否
    # 出现」这一特征，不做像素数对账。
    assert ramp_pixels(painter) > 150
    assert ramp_pixels(gpu[0]) > 40
    # 阴性对照：关掉渐变后，同样的样式不应再出现渐变中段颜色。
    assert ramp_pixels(solid_gpu[0]) == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("mode", ["gradient_horizontal", "gradient_vertical"])
@pytest.mark.parametrize("force_warp", [False, True])
@pytest.mark.parametrize("waypoints", [False, True])
def test_gpu_drawn_gradient_uses_baked_stops_in_cpu_gpu_and_cached_frames(monkeypatch, mode, force_warp, waypoints):
    from krok_helper.subtitle_render.domain.gradient_path import anchor_route, hue_route, replace_path_stops
    from krok_helper.subtitle_render.domain.paint import GradientPath
    from krok_helper.subtitle_render.domain.models import style_to_dict

    monkeypatch.delenv("KROK_GPU_RESOURCE_CACHE", raising=False)
    start, end = "#9383CA", "#F6E9BF"
    route = GradientPath(hue_route(start, end))
    if waypoints:
        route = anchor_route([start, "#FF8899", "#804080FF", end])
    fill = PaintFill(mode=mode, start_color=start, end_color=end,
                     gradient_stops=replace_path_stops([(0, start), (100, end)], route),
                     gradient_path=route)

    def style_for(paint):
        state = KaraokeColorState(text=paint)
        return _g1_style(karaoke_colors=KaraokeColors(before=state, after=state))

    style = style_for(fill)
    # Real project serialization, not a manually assembled native-only payload.
    restored = style_from_dict(json.loads(json.dumps(style_to_dict(style))))
    baked_only = style_for(replace(fill, gradient_path=None))
    assert _render_painter_oracle(restored) == _render_painter_oracle(baked_only)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(renderer, restored, (750, 750), force_warp=force_warp,
                                     wait_realizations=not force_warp)
        event = renderer.render_gpu_frame(750, force_warp=force_warp, readback_bands=True)
        with SharedFrameRingReader.from_event(event) as reader:
            image = reader.read_qimage(event).convertToFormat(QImage.Format.Format_RGBA8888)
            bits = image.constBits()
            bits.setsize(image.sizeInBytes())
            assert bytes(bits) == frames[0], "G5 compact readback must use the same gradient"
        before = renderer.gpu_diagnostics(force_warp=force_warp)
        # Export and preview share this render core; repeat it without readback.
        for i in range(4):
            renderer.render_gpu_frame_direct(750, force_warp=force_warp, frame_index=i)
        diagnostics = renderer.gpu_diagnostics(force_warp=force_warp)
        assert diagnostics["realization_miss"] == before["realization_miss"]
        if not force_warp:
            assert diagnostics["realization_hit"] > before["realization_hit"]
        _, baked = _render_g1_frames(renderer, baked_only, (750,), force_warp=force_warp,
                                    wait_realizations=not force_warp)
        long_route = GradientPath(hue_route(start, end, long=True))
        alternate = style_for(replace(fill, gradient_stops=replace_path_stops([(0, start), (100, end)], long_route),
                                      gradient_path=long_route))
        _, other = _render_g1_frames(renderer, alternate, (750,), force_warp=force_warp,
                                    wait_realizations=not force_warp)
    assert frames[0] == frames[1] == baked[0]
    assert frames[0] != other[0]
    assert diagnostics["brush_cache_hits"] > 0
    assert diagnostics["brush_cache_size"] <= diagnostics["brush_cache_capacity"]


@pytest.mark.parametrize("backend", ["gpu", "gpu_hardware", "painter"])
@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
@pytest.mark.parametrize("mode", ["gradient_vertical", "split_vertical"])
@pytest.mark.parametrize("variant", ["below", "above", "large_font"])
def test_bitmap_avatar_preserves_text_vertical_gradient_and_height(
    tmp_path, backend, semantics, mode, variant,
) -> None:
    image_path = tmp_path / "gradient_avatar.png"
    image = QImage(24, 24, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#00FF00"))
    assert image.save(str(image_path))
    gradient = PaintFill(
        mode=mode, start_color="#FF0000", end_color="#0000FF",
        gradient_stops=[(0, "#FF0000"), (100, "#0000FF")],
        split_top_color="#FF0000", split_bottom_color="#0000FF",
        split_stops=[(0, "#FF0000"), (50, "#0000FF"), (100, "#0000FF")],
    )
    state = KaraokeColorState(text=gradient)
    style = _g1_style(
        font_family_latin="Arial", font_size_px=72, layout_semantics=semantics,
        stroke_width_px=0, stroke2_enabled=False, decoration_kind="none",
        dual_line_layout=False, line_y_position="center",
        line_lead_in_ms=1000, line_tail_ms=1000,
        karaoke_colors=KaraokeColors(before=state, after=state),
        custom_style_schemes={"avatar": SubtitleStyleScheme(font_size_px=72)},
    )
    changed_style = replace(style, custom_style_schemes={
        "avatar": SubtitleStyleScheme(font_size_px=200, stroke_width_px=80),
    }) if variant == "large_font" else style

    def track(offset):
        symbol = GuideSymbol(
            kind="bitmap", bitmap_before_path=str(image_path),
            bitmap_after_path=str(image_path), bitmap_no_decor=True,
            bitmap_fix_size=True, bitmap_margin_bottom_px=offset,
        )
        return TimingTrack(lines=[TimingLine(chars=[
            TimingChar("\ufffc", 1000, vector_glyph=symbol, role_label="avatar"),
            TimingChar("H", 1000), TimingChar("H", 1500),
        ], end_ms=2000)])

    offset = {"below": -80, "above": 80, "large_font": 0}[variant]
    timestamps = (500, 2000)
    if backend.startswith("gpu"):
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            _, reference = _render_g1_frames(
                renderer, style, timestamps, force_warp=backend == "gpu", track=track(0),
            )
            _, changed = _render_g1_frames(
                renderer, changed_style, timestamps, force_warp=backend == "gpu", track=track(offset),
            )
    else:
        reference = [_render_painter_oracle(style, t_ms=t, track=track(0)) for t in timestamps]
        changed = [_render_painter_oracle(changed_style, t_ms=t, track=track(offset)) for t in timestamps]

    def text_rows(payload):
        pixels = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
        mask = ((pixels[:, :, 3] > 248) & (pixels[:, :, 1] < 8)
                & (pixels[:, :, 0].astype(int) + pixels[:, :, 2] > 200))
        rows = np.flatnonzero(mask.any(axis=1))
        assert len(rows) > 30
        red = [np.median(pixels[y, mask[y], 0].astype(float)) / 255 for y in rows]
        return rows, np.asarray(red)

    for expected, actual in zip(reference, changed):
        reference_rows, reference_red = text_rows(expected)
        actual_rows, actual_red = text_rows(actual)
        assert np.array_equal(actual_rows, reference_rows), (backend, semantics, variant)
        assert actual_red == pytest.approx(reference_red, abs=.01), (backend, semantics, variant)
        # Excluding an avatar from text height must not crop its real pixels.
        avatar_rows = []
        for payload in (expected, actual):
            pixels = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
            green = ((pixels[:, :, 1] > 240) & (pixels[:, :, 0] < 8)
                     & (pixels[:, :, 2] < 8) & (pixels[:, :, 3] > 248))
            assert green.sum() > 400
            avatar_rows.append(np.flatnonzero(green.any(axis=1)))
        if variant != "large_font":
            assert np.array_equal(avatar_rows[1], avatar_rows[0] - offset)


@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
@pytest.mark.parametrize("position", ["top", "center", "bottom"])
def test_cpu_gpu_role_row_grid_ignores_global_font(tmp_path, semantics, position):
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("H", 1000, role_label="title")], end_ms=2000,
                   layout_index=1, display_start_override_ms=0, display_end_override_ms=3000),
        TimingLine(chars=[TimingChar("H", 1000, role_label="title")], end_ms=2000,
                   layout_index=1, display_start_override_ms=0, display_end_override_ms=3000),
    ])
    white = KaraokeColors(before=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
                         after=KaraokeColorState(text=PaintFill(color="#FFFFFF")))
    style = _g1_style(font_family="Meiryo", font_family_latin="Meiryo",
        layout_semantics=semantics, decoration_kind="none", stroke2_enabled=False,
        layouts=[LyricsLayout(line_y_position=position, line_y_margin_px=50,
            line_gap_px=22, horizontal_margin_px=50, line_alignments=["left", "left"])],
        custom_style_schemes={"title": SubtitleStyleScheme(font_family="Meiryo",
            font_family_latin="Meiryo", font_size_px=36, stroke_width_px=0,
            stroke2_enabled=False, decoration_kind="none", ruby_font_size_px=18,
            karaoke_colors=white)})
    painter = []
    gpu = []
    native_cpu = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for size in (60, 200):
            current = replace(style, font_size_px=size, stroke_width_px=15)
            painter.append(_render_painter_oracle(current, t_ms=1500, track=track))
            _, frames = _render_g1_frames(renderer, current, (1500,), force_warp=True, track=track)
            gpu.append(frames[0])
            native_cpu.append(renderer.render_frame_stats(1500)["checksum"])
    assert painter[0] == painter[1]
    assert gpu[0] == gpu[1]
    assert native_cpu[0] == native_cpu[1]
    cpu_bounds = _payload_alpha_bounds(painter[0])
    gpu_bounds = _payload_alpha_bounds(gpu[0])
    assert all(abs(a-b) <= 2 for a, b in zip(cpu_bounds, gpu_bounds)), (cpu_bounds, gpu_bounds)


@pytest.mark.skipif(os.name != "nt", reason="G6 requires a Windows composition desktop")
@pytest.mark.parametrize("semantics", ["legacy", "n3_1074"])
@pytest.mark.parametrize("position", ["top", "center", "bottom"])
def test_g6_presented_role_rows_match_g5_pixels(qapp, semantics, position, tmp_path):
    """Capture the real DComp child, not another shared-memory render."""
    if QApplication.platformName().lower() != "windows":
        pytest.skip("run with QT_QPA_PLATFORM=windows for real G6 presentation")
    import queue
    from ctypes import wintypes
    from PIL import Image, ImageGrab
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("H", 1000, role_label="title")], end_ms=2000,
        layout_index=1, display_start_override_ms=0, display_end_override_ms=3000,
    ) for _ in range(2)])
    white = KaraokeColors(before=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
                         after=KaraokeColorState(text=PaintFill(color="#FFFFFF")))
    style = _g1_style(font_family="Meiryo", font_family_latin="Meiryo",
        layout_semantics=semantics, decoration_kind="none", stroke2_enabled=False,
        layouts=[LyricsLayout(line_y_position=position, line_y_margin_px=35,
            line_gap_px=22, horizontal_margin_px=50, line_alignments=["left", "left"])],
        custom_style_schemes={"title": SubtitleStyleScheme(font_family="Meiryo",
            font_family_latin="Meiryo", font_size_px=36, stroke_width_px=0,
            stroke2_enabled=False, decoration_kind="none", ruby_font_size_px=18,
            karaoke_colors=white)})
    parent = QWidget()
    parent.setStyleSheet("background: black;")
    parent.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    parent.resize(660, 380)
    parent.show()
    parent.raise_()
    parent.activateWindow()
    QTest.qWait(100)
    hwnd = int(parent.winId())
    ready = queue.Queue()
    captured = threading.Event()
    failures = []
    snapshots = []

    def render():
        try:
            with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
                for size in (60, 200):
                    current = replace(style, font_size_px=size, stroke_width_px=15)
                    _, g5 = _render_g1_frames(renderer, current, (1500,),
                                              force_warp=False, track=track,
                                              wait_realizations=True)
                    event = renderer.present_gpu_frame(1500, parent_hwnd=hwnd,
                        x=0, y=0, width=640, height=360, force_warp=False)
                    captured.clear()
                    ready.put((g5[0], event))
                    if not captured.wait(20):
                        raise TimeoutError("G6 screenshot was not captured")
                renderer.close_gpu_preview(force_warp=False)
        except BaseException as exc:
            failures.append(exc)

    worker = threading.Thread(target=render, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 45
        while len(snapshots) < 2 and time.monotonic() < deadline:
            QTest.qWait(15)
            if failures:
                raise failures[0]
            try:
                g5, event = ready.get_nowait()
            except queue.Empty:
                continue
            assert event["transport"] == "direct_composition"
            child = int(event["child_hwnd"])
            point = wintypes.POINT(0, 0)
            user32 = ctypes.windll.user32
            user32.ClientToScreen(wintypes.HWND(child), ctypes.byref(point))
            user32.WindowFromPoint.argtypes = [wintypes.POINT]
            user32.WindowFromPoint.restype = wintypes.HWND
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
            # Shared desktops can briefly show system overlays above a test
            # window. Capture only while the complete child is unobscured.
            visible_until = time.monotonic() + 15
            while time.monotonic() < visible_until:
                QTest.qWait(100)
                if all(user32.GetAncestor(user32.WindowFromPoint(
                    wintypes.POINT(point.x+x, point.y+y)), 2) == hwnd
                    for x in (5, 320, 635) for y in (5, 180, 355)):
                    break
            else:
                raise AssertionError("G6 test window stayed covered by another window")
            ctypes.windll.dwmapi.DwmFlush()
            actual = np.asarray(ImageGrab.grab(
                bbox=(point.x, point.y, point.x+640, point.y+360),
                include_layered_windows=True, all_screens=True,
            ).convert("RGB"))
            pixels = np.frombuffer(g5, dtype=np.uint8).reshape(360, 640, 4).astype(np.uint16)
            expected = ((pixels[:, :, :3] * pixels[:, :, 3:] + 127) // 255).astype(np.uint8)
            snapshots.append((expected, actual))
            captured.set()
        assert len(snapshots) == 2
    finally:
        captured.set()
        while worker.is_alive() and time.monotonic() < deadline:
            QTest.qWait(15)
        parent.close()
    assert not failures, failures
    for index, (expected, actual) in enumerate(snapshots):
        Image.fromarray(expected).save(tmp_path / f"g5-{index}.png")
        Image.fromarray(actual).save(tmp_path / f"g6-{index}.png")
    def bounds(rgb):
        y, x = np.nonzero(rgb.max(axis=2) > 32)
        return (int(x.min()), int(y.min()), int(x.max()), int(y.max())) if len(y) else None
    assert np.array_equal(snapshots[0][0], snapshots[1][0]), (
        [bounds(pair[0]) for pair in snapshots],
        int(np.abs(snapshots[0][0].astype(int)-snapshots[1][0].astype(int)).max()),
        str(tmp_path),
    )
    for expected, actual in snapshots:
        expected_mask = expected.max(axis=2) > 32
        actual_mask = actual.max(axis=2) > 32
        assert expected_mask.sum() > 100
        assert np.count_nonzero(expected_mask ^ actual_mask) <= 8
        assert np.abs(actual.astype(int) - expected.astype(int)).mean() < .1


@pytest.mark.parametrize("dpr", [1.0, 1.5])
@pytest.mark.parametrize("force_warp", [False, True])
def test_role_row_grid_isolates_secondary_source_at_render_scale(dpr, force_warp):
    red = KaraokeColors(before=KaraokeColorState(text=PaintFill(color="#FF0000")),
                        after=KaraokeColorState(text=PaintFill(color="#FF0000")))
    def line(role, start):
        return TimingLine(chars=[TimingChar("H", start, role_label=role)],
                          end_ms=start+1000, layout_index=1,
                          display_start_override_ms=start,
                          display_end_override_ms=start+1000)
    primary = TimingTrack(lines=[line("large", 5000), line("large", 5000)])
    secondary = TimingTrack(lines=[line("small", 1000), line("small", 1000)])
    style = _g1_style(font_family="Meiryo", font_family_latin="Meiryo",
        font_size_px=200, layout_semantics="n3_1074", stroke_width_px=0,
        stroke2_enabled=False, decoration_kind="none",
        layouts=[LyricsLayout(line_y_position="top", line_y_margin_px=35,
            line_gap_px=22, horizontal_margin_px=50, line_alignments=["left", "left"])],
        custom_style_schemes={
            role: SubtitleStyleScheme(font_family="Meiryo", font_family_latin="Meiryo",
                font_size_px=size, stroke_width_px=0, stroke2_enabled=False,
                decoration_kind="none", karaoke_colors=red)
            for role, size in [("small", 36), ("large", 100)]
        })
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, reference = _render_g1_frames(renderer, style, (1500,), track=secondary,
            force_warp=force_warp, dpr=dpr, wait_realizations=not force_warp)
        _, combined = _render_g1_frames(renderer, style, (1500,), track=primary,
            extra_tracks=[secondary], force_warp=force_warp, dpr=dpr,
            worker_count=2, wait_realizations=not force_warp)
    assert reference[0] == combined[0]
    assert _render_painter_oracle(style, t_ms=1500, track=secondary) == (
        _render_painter_oracle(style, t_ms=1500, track=primary, extra_tracks=[secondary]))


def test_gpu_horizontal_ruby_gradient_uses_main_line_bounds_by_default(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    transparent = PaintFill(color="#00000000")
    ruby_gradient = PaintFill(
        mode="gradient_horizontal",
        color="#FF0000",
        start_color="#FF0000",
        end_color="#0000FF",
        gradient_stops=[(0, "#FF0000"), (100, "#0000FF")],
    )
    invisible_state = KaraokeColorState(
        text=transparent,
        stroke=transparent,
        stroke2=transparent,
        shadow=transparent,
    )
    ruby_state = KaraokeColorState(
        text=ruby_gradient,
        stroke=transparent,
        stroke2=transparent,
        shadow=transparent,
    )
    line = TimingLine(
        chars=[
            TimingChar("A", 0),
            TimingChar("B", 500),
            TimingChar("C", 1000),
            TimingChar("D", 1500),
        ],
        end_ms=2000,
    )
    track = TimingTrack(
        lines=[line],
        rubies=[
            RubyAnnotation(
                kanji="A",
                reading="M",
                reading_part_ms=[0],
                pos_start_ms=0,
                pos_end_ms=500,
            ),
            RubyAnnotation(
                kanji="D",
                reading="M",
                reading_part_ms=[1500],
                pos_start_ms=1500,
                pos_end_ms=2000,
            ),
        ],
    )
    base_style = Style(
        **_PARITY_BASELINE,
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=40,
        ruby_gap_px=10,
        line_lead_in_ms=0,
        line_y_position="center",
        stroke_width_px=0,
        stroke2_width_px=0,
        decoration_kind="none",
        ruby_stroke_width_px=0,
        ruby_stroke2_width_px=0,
        ruby_decoration_kind="none",
        karaoke_colors=KaraokeColors(
            before=invisible_state,
            after=invisible_state,
        ),
        ruby_karaoke_colors=KaraokeColors(
            before=ruby_state,
            after=ruby_state,
        ),
    )

    def ruby_group_color_bias(frame: bytes) -> tuple[float, float]:
        pixels = memoryview(frame)
        width, height = 640, 360
        visible_columns: list[int] = []
        for x in range(width):
            if any(pixels[(y * width + x) * 4 + 3] for y in range(height)):
                visible_columns.append(x)
        assert visible_columns
        gaps = [
            (visible_columns[index - 1], visible_columns[index])
            for index in range(1, len(visible_columns))
            if visible_columns[index] - visible_columns[index - 1] > 1
        ]
        assert gaps
        split_x = max(gaps, key=lambda gap: gap[1] - gap[0])
        split = (split_x[0] + split_x[1]) // 2

        def bias(left: int, right: int) -> float:
            red = blue = alpha = 0
            for y in range(height):
                for x in range(left, right):
                    offset = (y * width + x) * 4
                    a = pixels[offset + 3]
                    red += pixels[offset] * a
                    blue += pixels[offset + 2] * a
                    alpha += a
            assert alpha > 0
            return (red - blue) / alpha

        return bias(0, split), bias(split, width)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=10.0) as renderer:
        _configured, shared_frames = _render_g1_frames(
            renderer,
            base_style,
            (2000,),
            force_warp=True,
            track=track,
        )
        _configured, local_frames = _render_g1_frames(
            renderer,
            replace(base_style, ruby_horizontal_gradient_with_main=False),
            (2000,),
            force_warp=True,
            track=track,
        )

    shared_left, shared_right = ruby_group_color_bias(shared_frames[0])
    local_left, local_right = ruby_group_color_bias(local_frames[0])
    assert shared_left > 40
    assert shared_right < -40
    assert abs(local_left - local_right) < 20


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_backend_reports_hardware_and_warp_adapters(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=10.0) as renderer:
        hardware = renderer.backend_info()
        warp = renderer.backend_info(force_warp=True)

    if not hardware.get("available"):
        pytest.skip(f"hardware Direct2D adapter is unavailable: {hardware.get('error')}")
    assert hardware["backend"] == "direct2d"
    assert hardware["hardware"] is True
    assert hardware["warp"] is False
    assert hardware["adapter"]
    assert hardware["feature_level"] in {"11_0", "11_1"}
    assert hardware["transparent_surface"] is True
    assert hardware["staging_readback"] is True
    assert hardware["glyphs"] is True

    assert warp["available"] is True
    assert warp["backend"] == "direct2d"
    assert warp["hardware"] is False
    assert warp["warp"] is True
    assert "Microsoft" in warp["adapter"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("force_warp", [False, True])
def test_gpu_probe_readback_is_straight_rgba_with_transparent_background(
    monkeypatch,
    force_warp: bool,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=10.0) as renderer:
        if not force_warp and not renderer.backend_info().get("available"):
            pytest.skip("hardware Direct2D adapter is unavailable")
        event = renderer.render_probe(
            width=64,
            height=48,
            force_warp=force_warp,
            draw_glyph=False,
            rgba=(51, 102, 204, 128),
        )
        with SharedFrameRingReader.from_event(event) as reader:
            slot = reader.read_frame(event)

    assert event["backend"] == "direct2d"
    assert event["warp"] is force_warp
    assert event["render_ms"] >= 0.0
    assert event["readback_ms"] >= 0.0
    assert slot.width == 64
    assert slot.height == 48
    assert slot.stride == 64 * 4
    assert slot.pixel_format == "rgba8888"
    assert _pixel(slot, 0, 0) == (0, 0, 0, 0)
    rectangle_pixel = _pixel(slot, 16, 24)
    assert all(abs(actual - expected) <= 1 for actual, expected in zip(rectangle_pixel, (51, 102, 204, 128)))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_probe_rejects_invalid_dimensions(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=10.0) as renderer:
        with pytest.raises(NativeRendererError, match="dimensions"):
            renderer.render_probe(width=0, height=48)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_preview_readback_copies_shared_slot_directly_to_qimage(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=10.0) as renderer:
        event = renderer.render_probe(
            width=64,
            height=48,
            force_warp=True,
            draw_glyph=False,
            rgba=(51, 102, 204, 128),
        )
        with SharedFrameRingReader.from_event(event) as reader:
            image = reader.read_qimage(event)

    assert image.size().width() == 64
    assert image.size().height() == 48
    assert image.pixelColor(0, 0).getRgb() == (0, 0, 0, 0)
    assert all(
        abs(actual - expected) <= 1
        for actual, expected in zip(image.pixelColor(16, 24).getRgb(), (51, 102, 204, 128))
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_preview_uses_native_premultiplied_bgra_without_checksum(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=10.0) as renderer:
        renderer.configure_gpu(
            _g1_track(),
            _g1_style(),
            width=320,
            height=180,
            fps=60,
            force_warp=True,
        )
        event = renderer.render_gpu_frame(
            750,
            force_warp=True,
            include_checksum=False,
        )
        with SharedFrameRingReader.from_event(event) as reader:
            image = reader.read_qimage(event)

    assert event["pixel_format"] == "bgra8888_premultiplied"
    assert "checksum" not in event
    assert image.format() == QImage.Format.Format_ARGB32_Premultiplied
    assert image.width() == 320
    assert image.height() == 180


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_probe_1000_frames_reuses_device_and_shared_ring(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    shm_key = f"krok_gpu_pytest_{os.getpid()}_{uuid.uuid4().hex}"
    checksums: set[str] = set()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=10.0) as renderer:
        info = renderer.backend_info(force_warp=True)
        assert info["available"] is True
        reader: SharedFrameRingReader | None = None
        try:
            for frame_index in range(1000):
                event = renderer.render_probe(
                    width=64,
                    height=48,
                    force_warp=True,
                    draw_glyph=True,
                    generation=7,
                    frame_index=frame_index,
                    shm_key=shm_key,
                )
                if reader is None:
                    reader = SharedFrameRingReader.from_event(event)
                    reader.attach()
                slot = reader.read_frame(event)
                assert slot.frame_index == frame_index
                checksums.add(str(event["checksum"]))
        finally:
            if reader is not None:
                reader.close()
    assert len(checksums) == 1


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_directwrite_wipe_progresses_monotonically(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            _g1_style(),
            (0, 750, 1499),
            force_warp=True,
        )

    assert configured["event"] == "gpu_configured"
    assert configured["backend"] == "direct2d"
    assert configured["line_count"] == 1
    red_counts = [
        sum(
            1
            for index in range(0, len(payload), 4)
            if payload[index] > 180
            and payload[index + 1] < 100
            and payload[index + 3] > 0
        )
        for payload in frames
    ]
    assert red_counts[0] < red_counts[1] < red_counts[2]
    assert len({_alpha_count(payload) for payload in frames}) == 1


def _wipe_front_column_alpha(
    payload: bytes, width: int, height: int
) -> list[int]:
    """Per-column peak alpha of a tightly packed RGBA8888 frame."""
    assert len(payload) == width * height * 4, (len(payload), width, height)
    return (
        np.frombuffer(payload, np.uint8)
        .reshape(height, width, 4)[:, :, 3]
        .max(axis=0)
        .tolist()
    )


def _solid_block_wipe_style(before: str, after: str) -> Style:
    return _g1_style(
        font_family="Segoe UI Symbol",
        font_family_latin="Segoe UI Symbol",
        font_size_px=120,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(color=before)),
            after=KaraokeColorState(text=PaintFill(color=after)),
        ),
    )


def _solid_block_wipe_track() -> TimingTrack:
    # U+25A0 in Segoe UI Symbol is a ~0.70 em filled square with side
    # bearings: its vertical sides and solid interior make any interior alpha
    # deficit the wipe front, never glyph antialiasing.
    return TimingTrack(
        lines=[TimingLine(chars=[TimingChar("\u25a0", 0)], end_ms=1_000)]
    )


def _interior_columns(columns: list[int], solid: int) -> list[int]:
    """Columns whose two-pixel-away neighbours are both solid ink.

    The solid block's own side bearings and antialiased edges are excluded;
    the wipe front is the only interior column that can lose coverage.
    """
    return [
        x
        for x in range(2, len(columns) - 2)
        if columns[x - 2] >= solid and columns[x + 2] >= solid
    ]


def _assert_two_state_partition(
    payload: bytes,
    width: int,
    height: int,
    before_rgb: tuple[int, int, int],
    after_rgb: tuple[int, int, int],
) -> None:
    """Every opaque pixel is exactly one wipe state; the runs meet at the front.

    This probes a *contrasting-colour* frame, so it also proves the sampled
    timestamp puts the front inside the solid ink rather than outside it.
    """

    frame = np.frombuffer(payload, np.uint8).reshape(height, width, 4)
    opaque_rows = (frame[:, :, 3] >= 250).sum(axis=1)
    row = int(opaque_rows.argmax())
    rgb = frame[row, :, :3].astype(np.int16)
    opaque = frame[row, :, 3] >= 250
    before = np.all(rgb == before_rgb, axis=1) & opaque
    after = np.all(rgb == after_rgb, axis=1) & opaque
    assert before.any() and after.any(), "both wipe states must be inside the ink"
    assert np.all(before | after | ~opaque), [
        (int(x), tuple(int(c) for c in rgb[x]))
        for x in range(width)
        if not (before[x] or after[x]) and opaque[x]
    ]
    before_x, after_x = np.flatnonzero(before), np.flatnonzero(after)
    assert before_x.max() + 1 == after_x.min() or after_x.max() + 1 == before_x.min(), (
        int(before_x.max()),
        int(after_x.min()),
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5])
def test_gpu_different_wipe_colours_split_at_one_column(
    monkeypatch, dpr: float
) -> None:
    """The aliased front split must assign each pixel to exactly one colour.

    This is the non-vacuity companion of the identical-colour test: it proves
    the 253 ms front really sits inside the solid ink, and it rejects both an
    antialiased clip (one blended column) and a 1 px overlap (both colours in
    the same column).
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _solid_block_wipe_style("#FF0000", "#0000FF")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (253,),
            force_warp=True,
            track=_solid_block_wipe_track(),
            dpr=dpr,
        )
    width, height = configured["width"], configured["height"]
    _assert_two_state_partition(frames[0], width, height, (255, 0, 0), (0, 0, 255))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("dpr", [1.0, 1.5])
@pytest.mark.parametrize("force_warp", [True, False])
def test_gpu_identical_wipe_colours_do_not_seam_at_the_front(
    monkeypatch, dpr: float, force_warp: bool
) -> None:
    """Same before/after colour must not draw a dark hairline at the wipe front.

    2026-11 user report: a role whose wipe colours are identical shows a dark
    line travelling with the front.  Both states were drawn through
    complementary *antialiased* half-plane clips, so the pixel straddling the
    front received ~50% coverage from each pass and composited to ~75% alpha;
    on a dark video that missing 25% reads as a black line.  The front split
    is now an aliased (physical-pixel) partition, the same rule as the CPU
    Painter and the scanline band.  The contrasting-colour test above proves
    the same timestamp puts the front inside the block.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _solid_block_wipe_style("#FFD166", "#FFD166")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (253,),
            force_warp=force_warp,
            track=_solid_block_wipe_track(),
            dpr=dpr,
        )
    columns = _wipe_front_column_alpha(
        frames[0], configured["width"], configured["height"]
    )
    interior = _interior_columns(columns, 250)
    assert interior, "the solid block must have an interior"
    assert min(columns[x] for x in interior) >= 250, (
        dpr,
        [(x, columns[x]) for x in interior if columns[x] < 250],
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_role_identical_wipe_colours_do_not_seam(monkeypatch) -> None:
    """The reported scene: one role's before/after wipe colours are identical.

    The line itself uses contrasting colours, so the role scheme is a real
    override and the role-specific brush path is exercised; only the clip is
    under test.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    role_colors = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#FFD166")),
        after=KaraokeColorState(text=PaintFill(color="#FFD166")),
    )
    style = _g1_style(
        font_family="Segoe UI Symbol",
        font_family_latin="Segoe UI Symbol",
        font_size_px=120,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(color="#FF0000")),
            after=KaraokeColorState(text=PaintFill(color="#0000FF")),
        ),
        custom_style_schemes={
            "lead": SubtitleStyleScheme(karaoke_colors=role_colors)
        },
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u25a0", 0, role_label="lead")],
                end_ms=1_000,
            )
        ]
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer, style, (253,), force_warp=True, track=track, dpr=1.5
        )
    columns = _wipe_front_column_alpha(
        frames[0], configured["width"], configured["height"]
    )
    interior = _interior_columns(columns, 250)
    assert interior, "the role glyph must have an interior"
    assert min(columns[x] for x in interior) >= 250, [
        (x, columns[x]) for x in interior if columns[x] < 250
    ]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_identical_wipe_colours_with_glow_are_progress_independent(
    monkeypatch,
) -> None:
    """Same colours mean the whole body + glow frame must not depend on the front.

    This is stronger than the alpha probe: it also covers the main glow source
    split.  The former AA clips left a 25% dip in the opaque body and in the
    blurred glow source at 253 ms, while the completed frame at 999 ms had
    none; the two frames must now be byte-identical.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Segoe UI Symbol",
        font_family_latin="Segoe UI Symbol",
        font_size_px=120,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=12,
        glow_after_radius_px=12,
        glow_concentration_level=1,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(color="#FFD166")),
            after=KaraokeColorState(text=PaintFill(color="#FFD166")),
        ),
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _configured, frames = _render_g1_frames(
            renderer,
            style,
            (253, 999),
            force_warp=True,
            track=_solid_block_wipe_track(),
            dpr=1.5,
        )
    wiping = np.frombuffer(frames[0], np.uint8)
    complete = np.frombuffer(frames[1], np.uint8)
    assert np.array_equal(wiping, complete), (
        int(np.abs(wiping.astype(np.int16) - complete.astype(np.int16)).max()),
        int((wiping != complete).sum()),
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("dpr", [1.0, 1.5])
def test_gpu_translucent_wipe_colours_are_partitioned_not_double_composited(
    monkeypatch, dpr: float
) -> None:
    """The aliased front split must paint each pixel exactly once.

    A 1 px overlap would composite a translucent colour twice (α², a bright
    hairline); a gap would lose coverage (dark hairline).  With an exact
    partition every solid column keeps the fill's own alpha.  Allow one LSB
    for premultiplied 8-bit rounding; the rejected outcomes are off by 7 or
    more.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _solid_block_wipe_style("#80FFFFFF", "#80FFFFFF")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (253,),
            force_warp=True,
            track=_solid_block_wipe_track(),
            dpr=dpr,
        )
    columns = _wipe_front_column_alpha(
        frames[0], configured["width"], configured["height"]
    )
    interior = _interior_columns(columns, 120)
    assert interior, "the solid block must have an interior"
    bad = [(x, columns[x]) for x in interior if abs(columns[x] - 128) > 1]
    assert not bad, (dpr, bad)


def _solid_ruby_wipe_track() -> TimingTrack:
    # The reading is the same solid square, so the ruby body split is visible
    # as an alpha/colour change with no glyph-internal antialiasing.
    return TimingTrack(
        lines=[TimingLine(chars=[TimingChar("漢", 0)], end_ms=2_000)],
        rubies=[
            RubyAnnotation(
                kanji="漢",
                reading="\u25a0",
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )


def _solid_ruby_wipe_style(before: str, after: str) -> Style:
    # The main text is fully transparent; only the ruby layer is measured.
    transparent = KaraokeColorState(text=PaintFill(color="#00FFFFFF"))
    return _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_y_position="center",
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        ruby_font_family="Segoe UI Symbol",
        ruby_font_family_latin="Segoe UI Symbol",
        ruby_font_follow_main=False,
        ruby_font_size_px=96,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="none",
        ruby_colors_follow_main=False,
        ruby_karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(color=before)),
            after=KaraokeColorState(text=PaintFill(color=after)),
        ),
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_ruby_identical_wipe_colours_do_not_seam(monkeypatch) -> None:
    """The ruby body split uses the same physical-pixel partition as the main text.

    The main-body test cannot see the ruby clip sites; this reads a solid ruby
    glyph and proves both the front is inside the ruby ink (contrast pass) and
    the identical-colour pass keeps full alpha on every interior column.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    timestamps = (1_001, 1_007, 1_027)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            _solid_ruby_wipe_style("#FFD166", "#FFD166"),
            timestamps,
            force_warp=True,
            track=_solid_ruby_wipe_track(),
            dpr=1.5,
        )
        _contrast_configured, contrast = _render_g1_frames(
            renderer,
            _solid_ruby_wipe_style("#FF0000", "#0000FF"),
            timestamps,
            force_warp=True,
            track=_solid_ruby_wipe_track(),
            dpr=1.5,
        )
    width, height = configured["width"], configured["height"]
    for t_ms, payload, contrast_payload in zip(
        timestamps, frames, contrast, strict=True
    ):
        _assert_two_state_partition(
            contrast_payload, width, height, (255, 0, 0), (0, 0, 255)
        )
        columns = _wipe_front_column_alpha(payload, width, height)
        interior = _interior_columns(columns, 250)
        assert interior, "the ruby glyph must have an interior"
        assert min(columns[x] for x in interior) >= 250, (
            t_ms,
            [(x, columns[x]) for x in interior if columns[x] < 250],
        )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_wiping_bitmap_guide_partitions_before_and_after_images(
    monkeypatch, tmp_path: Path
) -> None:
    """A wiping bitmap guide must not nest an antialiased line-level clip.

    The per-character phase path already applies the aliased physical-pixel
    partition; the inner before-image clip that the retired legacy stack
    needed must be skipped while Wiping.  Otherwise the before image keeps a
    half-covered front column (64 instead of 128 for a 50% image) and the
    same dark hairline returns on inline avatar/emoji guides.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    paths = []
    for name, color in (
        ("before", QColor(255, 0, 0, 128)),
        ("after", QColor(0, 0, 255, 128)),
    ):
        image = QImage(48, 48, QImage.Format.Format_RGBA8888)
        image.fill(color)
        path = tmp_path / f"{name}.png"
        assert image.save(str(path))
        paths.append(str(path))
    symbol = GuideSymbol(
        kind="bitmap",
        bitmap_no_decor=True,
        bitmap_before_path=paths[0],
        bitmap_after_path=paths[1],
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\uFFFC", 0, vector_glyph=symbol)],
                end_ms=2_000,
            )
        ]
    )
    transparent = KaraokeColorState(text=PaintFill(color="#00FFFFFF"))
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_lead_in_ms=0,
        line_tail_ms=0,
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (1_001, 1_007, 1_027),
            force_warp=True,
            track=track,
            dpr=1.5,
        )
    width, height = configured["width"], configured["height"]
    # Three timestamps land the front on different sub-pixel phases, so the
    # former half-covered column cannot slip through on an integer edge.
    for t_ms, payload in zip((1_001, 1_007, 1_027), frames):
        frame = np.frombuffer(payload, np.uint8).reshape(height, width, 4)
        alpha = frame[:, :, 3]
        peak = alpha.argmax(axis=0)
        columns = alpha[peak, np.arange(width)].astype(int)
        rgb = frame[peak, np.arange(width), :3].astype(np.int16)
        interior = _interior_columns(columns.tolist(), 120)
        assert interior, "the bitmap guide must have an interior"
        bad_alpha = [
            (x, int(columns[x]))
            for x in interior
            if abs(int(columns[x]) - 128) > 1
        ]
        assert not bad_alpha, (t_ms, bad_alpha)
        solid = np.abs(columns - 128) <= 1
        before = np.all(rgb == (255, 0, 0), axis=1) & solid
        after = np.all(rgb == (0, 0, 255), axis=1) & solid
        assert before.any() and after.any(), (t_ms, "both image states must be visible")
        assert np.all(before | after | ~solid), [
            (int(x), tuple(int(c) for c in rgb[x]))
            for x in range(width)
            if not (before[x] or after[x]) and solid[x]
        ]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_main_glow_splits_before_after_radii(monkeypatch) -> None:
    """走字前/走字后发光半径不同时，主发光各用各的半径，不再统一取最大值。

    对齐 Painter 经 karaoke_glow_states_differ 的拆层语义：全 before 帧只有
    小半径光晕、全 after 帧光晕明显更大；擦除中途左半（已唱）用 after 大
    半径、右半（未唱）用 before 小半径。半径相等时仍走合并单源（N3 语义），
    由其余 glow 用例覆盖。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("K", 600),
                    TimingChar("a", 1_100),
                    TimingChar("歌", 1_600),
                ],
                end_ms=2_000,
            )
        ]
    )
    style = _g1_style(
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=3,
        glow_after_radius_px=18,
        glow_concentration_level=0,
        line_lead_in_ms=1_000,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _configured, frames = _render_g1_frames(
            renderer,
            style,
            (100, 850, 1_700),
            force_warp=True,
            track=track,
        )
    before_bounds = _payload_alpha_bounds(frames[0], alpha_min=25)
    mid_bounds = _payload_alpha_bounds(frames[1], alpha_min=25)
    after_bounds = _payload_alpha_bounds(frames[2], alpha_min=25)
    # 旧实现（前后同取 max）两帧光晕一致；拆分后 after 半径 18 的墨水外扩
    # 明显大于 before 半径 3。
    assert (
        after_bounds[2] - after_bounds[0]
        - (before_bounds[2] - before_bounds[0])
        >= 20
    )
    assert (
        after_bounds[3] - after_bounds[1]
        - (before_bounds[3] - before_bounds[1])
        >= 20
    )
    # 中途帧：左缘来自已唱 K 的 after 大半径，右缘来自未唱 歌 的 before 小半径。
    assert abs(mid_bounds[0] - after_bounds[0]) <= 4
    assert abs(mid_bounds[2] - before_bounds[2]) <= 4


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_inline_glow_keeps_full_halo_outside_wiping_phase(monkeypatch) -> None:
    """行内混排行（角色标签 → inline 发光路径）的发光源裁切按字符相位执行。

    旧实现在整行未走完时一律用整行走字前沿裁发光源：上屏等待期该前沿停在
    line->bounds.left（纯墨水盒左缘），而首字 wipe-left 与发光描边环都在它
    左侧，首字走字前发光的左半圈亮核被切掉。分组主发光路径（无逐字样式）
    与 CPU Painter 都按相位不裁未唱字符。两条 GPU 路径共用同一 D2D 模糊，
    同帧逐列峰值 alpha 应一致；上屏等待 / 走字中途 / 走字完成三类帧都比对，
    中途帧同时守住 Wiping 相仍按本字前沿分侧。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def track(inline: bool) -> TimingTrack:
        label = "主" if inline else None
        return TimingTrack(
            lines=[
                TimingLine(
                    chars=[
                        TimingChar("歌", 600, role_label=label),
                        TimingChar("詞", 1_100, role_label=label),
                    ],
                    end_ms=1_500,
                )
            ]
        )

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        stroke_width_px=4,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=28,
        glow_after_radius_px=28,
        glow_concentration_level=0,
        line_lead_in_ms=1_000,
        line_tail_ms=500,
    )
    frames: dict[str, list[bytes]] = {}
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for name, source in (("inline", track(True)), ("grouped", track(False))):
            _configured, frames[name] = _render_g1_frames(
                renderer,
                style,
                (100, 850, 1_700),
                force_warp=True,
                track=source,
            )

    for index in range(3):
        inline_frame = frames["inline"][index]
        grouped_frame = frames["grouped"][index]
        assert _alpha_count(inline_frame) > 0
        assert _alpha_count(grouped_frame) > 0
        inline_alpha = np.frombuffer(inline_frame, dtype=np.uint8).reshape(
            360, 640, 4
        )[:, :, 3]
        grouped_alpha = np.frombuffer(grouped_frame, dtype=np.uint8).reshape(
            360, 640, 4
        )[:, :, 3]
        inline_cols = inline_alpha.max(axis=0)
        grouped_cols = grouped_alpha.max(axis=0)
        # 只比分组行确有墨的列。上屏等待 / 走字完成两帧要求逐列一致（旧实现
        # 首字左缘 (stroke+stroke2+radius)/2 宽的亮核被整行前沿裁掉，实测峰值
        # 差 ≥42）；走字中途帧两条路径存在 ≤20 的既有 AA 残差，放宽到 30 只
        # 守住 Wiping 相仍按前沿分侧（完全丢裁切时峰值差会到数百）。
        mask = grouped_cols >= 50
        assert mask.any()
        column_delta = np.abs(
            inline_cols[mask].astype(np.int32) - grouped_cols[mask].astype(np.int32)
        )
        assert column_delta.max() <= (30 if index == 1 else 12)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_no_wipe_holds_before_pixels_then_switches_at_end(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = _g1_track()
    track.lines[0].wipe_reverse = True
    style = _g1_style(
        karaoke_anim="utopia",
        reverse_karaoke_anim="no_wipe",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _configured, frames = _render_g1_frames(
            renderer,
            style,
            (100, 400, 500),
            force_warp=True,
            track=track,
        )

    assert frames[0] == frames[1]
    assert frames[1] != frames[2]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("vertical", [False, True])
@pytest.mark.parametrize("karaoke_anim", ["inherit", "utopia"])
def test_gpu_reversed_line_wipe_matches_painter_direction(
    monkeypatch, vertical, karaoke_anim
) -> None:
    """严格逆序行仍按 before -> after，且单字锋面从右/下向左/上。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 4_000),
                    TimingChar("B", 3_000),
                    TimingChar("C", 2_000),
                ],
                end_ms=1_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="C",
                reading="しー",
                pos_start_ms=2_000,
                pos_end_ms=1_000,
                target_line_index=0,
                target_char_start=2,
                target_char_end=3,
            )
        ],
    )
    normalize_reversed_wipe_lines(track)
    style = _g1_style(
        vertical=vertical,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        karaoke_anim=karaoke_anim,
    )
    t_ms = 1_500
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, gpu_frames = _render_g1_frames(
            renderer,
            style,
            (t_ms,),
            force_warp=True,
            track=track,
        )
    assert configured["cached_rubies"] == 0
    painter = _render_painter_oracle(style, t_ms=t_ms, track=track)

    def red_center(payload: bytes) -> tuple[float, float]:
        points = [
            ((index // 4) % 640, (index // 4) // 640)
            for index in range(0, len(payload), 4)
            if payload[index] > 180
            and payload[index + 1] < 100
            and payload[index + 3] > 16
        ]
        assert points
        return (
            sum(point[0] for point in points) / len(points),
            sum(point[1] for point in points) / len(points),
        )

    gpu_center = red_center(gpu_frames[0])
    painter_center = red_center(painter)
    if vertical:
        assert gpu_center[1] > 180
        assert painter_center[1] > 180
    else:
        assert gpu_center[0] > 320
        assert painter_center[0] > 320

    single_track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("M", 2_000)], end_ms=1_000)]
    )
    normalize_reversed_wipe_lines(single_track)
    sample_times = (1_000, 1_500, 1_999)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, single_gpu = _render_g1_frames(
            renderer,
            style,
            sample_times,
            force_warp=True,
            track=single_track,
        )
    single_painter = [
        _render_painter_oracle(style, t_ms=t, track=single_track)
        for t in sample_times
    ]

    def color_counts(payload: bytes) -> tuple[int, int]:
        red = white = 0
        for index in range(0, len(payload), 4):
            r, g, b, a = payload[index : index + 4]
            if a <= 16:
                continue
            red += r > 180 and g < 100 and b < 120
            white += r > 180 and g > 180 and b > 180
        return red, white

    def mid_after_halves(payload: bytes) -> tuple[int, int]:
        left, top, right, bottom = _payload_alpha_bounds(payload)
        split = (top + bottom) // 2 if vertical else (left + right) // 2
        first = second = 0
        for index in range(0, len(payload), 4):
            r, g, b, a = payload[index : index + 4]
            if not (a > 16 and r > 180 and g < 100 and b < 120):
                continue
            pixel = index // 4
            coordinate = pixel // 640 if vertical else pixel % 640
            if coordinate <= split:
                first += 1
            else:
                second += 1
        return first, second

    for frames in (single_gpu, single_painter):
        before_red, before_white = color_counts(frames[0])
        after_red, after_white = color_counts(frames[2])
        assert before_white > before_red
        assert after_red > after_white
        first_half, second_half = mid_after_halves(frames[1])
        assert second_half > first_half


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_main_ruby_progress_modes_follow_painter_and_preserve_empty_pause(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("M", 0),
                    TimingChar("M", 500),
                    TimingChar("M", 1_000),
                    TimingChar("M", 1_500),
                ],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="MMMM",
                reading="ab",
                reading_parts=["a", "", "b"],
                reading_part_ms=[100, 1_900],
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    before = KaraokeColorState(text=PaintFill(mode="solid", color="#FFFF2020"))
    after = KaraokeColorState(text=PaintFill(mode="solid", color="#FF2040FF"))
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        stroke2=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    base_style = _g1_style(
        font_family="Times New Roman",
        font_family_latin="Times New Roman",
        font_size_px=96,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=before, after=after),
        ruby_font_family="Times New Roman",
        ruby_font_family_latin="Times New Roman",
        ruby_font_follow_main=False,
        ruby_font_size_px=24,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="none",
        ruby_karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        line_tail_ms=1,
    )

    def after_ratio(payload: bytes, full: bytes) -> float:
        def count(frame: bytes) -> int:
            return sum(
                1
                for index in range(0, len(frame), 4)
                if frame[index + 2] > frame[index] + 40
                and frame[index + 2] > frame[index + 1] + 20
                and frame[index + 3] > 16
            )

        return count(payload) / max(count(full), 1)

    gpu_ratios: dict[str, float] = {}
    painter_ratios: dict[str, float] = {}
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for mode in ("checkpoint_segments", "reading_units"):
            style = replace(base_style, ruby_main_progress_mode=mode)
            _, gpu = _render_g1_frames(
                renderer, style, (300, 2_000), force_warp=True, track=track
            )
            painter = [
                _render_painter_oracle(style, t_ms=t_ms, track=track)
                for t_ms in (300, 2_000)
            ]
            gpu_ratios[mode] = after_ratio(gpu[0], gpu[1])
            painter_ratios[mode] = after_ratio(painter[0], painter[1])

    for mode in ("checkpoint_segments", "reading_units"):
        assert abs(gpu_ratios[mode] - painter_ratios[mode]) <= 0.08, (
            mode, gpu_ratios, painter_ratios
        )
    assert gpu_ratios["reading_units"] > gpu_ratios["checkpoint_segments"] + 0.08

    explicit_track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("M", 6_220, explicit_start=True, explicit_end=True),
                    TimingChar("M", 6_470, explicit_start=True, explicit_end=True),
                    TimingChar("M", 6_740, explicit_start=True, explicit_end=True),
                    TimingChar("M", 6_920, explicit_start=True),
                    TimingChar("M", 7_265, explicit_end=True),
                ],
                end_ms=7_610,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="MMMMM",
                reading="melody",
                reading_parts=["me", "lo", "d", "y"],
                reading_part_ms=[250, 520, 700],
                pos_start_ms=6_220,
                pos_end_ms=7_610,
            )
        ],
    )
    timestamps = (6_740, 6_920, 7_610)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for mode in ("checkpoint_segments", "reading_units"):
            explicit_style = replace(base_style, ruby_main_progress_mode=mode)
            _, explicit_gpu_frames = _render_g1_frames(
                renderer,
                explicit_style,
                timestamps,
                force_warp=True,
                track=explicit_track,
            )
            explicit_painter_frames = [
                _render_painter_oracle(
                    explicit_style, t_ms=t_ms, track=explicit_track
                )
                for t_ms in timestamps
            ]
            explicit_gpu_ratios = [
                after_ratio(frame, explicit_gpu_frames[-1])
                for frame in explicit_gpu_frames[:-1]
            ]
            explicit_painter_ratios = [
                after_ratio(frame, explicit_painter_frames[-1])
                for frame in explicit_painter_frames[:-1]
            ]

            assert all(
                abs(gpu - painter) <= 0.08
                for gpu, painter in zip(
                    explicit_gpu_ratios, explicit_painter_ratios
                )
            ), (mode, explicit_gpu_ratios, explicit_painter_ratios)
            assert 0.30 <= explicit_gpu_ratios[0] <= 0.50
            assert 0.50 <= explicit_gpu_ratios[1] <= 0.70


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_overlapping_char_wipe_hands_off_at_following_draw_left(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("W", 0), TimingChar("W", 1_000)],
                end_ms=2_000,
                display_end_override_ms=2_500,
            )
        ]
    )
    before = KaraokeColorState(text=PaintFill(mode="solid", color="#FFFF2020"))
    after = KaraokeColorState(text=PaintFill(mode="solid", color="#FF2040FF"))
    style = _g1_style(
        font_family="Times New Roman",
        font_family_latin="Times New Roman",
        font_size_px=120,
        letter_spacing_px=-55,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=before, after=after),
    )
    timestamps = (1_000, 1_001, 2_000)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    def after_count(payload: bytes) -> int:
        return sum(
            1
            for index in range(0, len(payload), 4)
            if payload[index + 2] > payload[index] + 40
            and payload[index + 2] > payload[index + 1] + 20
            and payload[index + 3] > 16
        )

    gpu_full = after_count(gpu[-1])
    painter_full = after_count(painter[-1])
    assert gpu_full > 0 and painter_full > 0
    for gpu_frame, painter_frame in zip(gpu[:-1], painter[:-1]):
        assert abs(
            after_count(gpu_frame) / gpu_full
            - after_count(painter_frame) / painter_full
        ) <= 0.05
    # The exact hand-off frame retains the first character's adjusted end;
    # the following scanline starts moving on the next sample.
    assert after_count(gpu[0]) <= after_count(gpu[1])
    assert after_count(painter[0]) <= after_count(painter[1])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_tight_overlap_uses_n3_phase_z_order(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("W", 1_000, role_label="left"),
                    TimingChar("W", 2_000, role_label="right"),
                ],
                end_ms=3_000,
                display_start_override_ms=0,
                display_end_override_ms=4_000,
            )
        ]
    )

    def scheme(color: str) -> SubtitleStyleScheme:
        state = KaraokeColorState(
            text=PaintFill(mode="solid", color=color),
            stroke=PaintFill(mode="solid", color=color),
        )
        return SubtitleStyleScheme(
            font_family="Times New Roman",
            font_family_latin="Times New Roman",
            font_size_px=120,
            stroke_width_px=9,
            decoration_kind="none",
            karaoke_colors=KaraokeColors(before=state, after=state),
        )

    transparent = scheme("#00000000")
    base = _g1_style(
        font_family="Times New Roman",
        font_family_latin="Times New Roman",
        font_size_px=120,
        letter_spacing_px=-80,
        stroke_width_px=9,
        stroke2_enabled=False,
        decoration_kind="none",
        line_horizontal_layout="left",
        horizontal_margin_px=180,
        custom_style_schemes={
            "left": scheme("#FFFF2020"),
            "right": scheme("#FF2040FF"),
        },
    )
    variants = (
        base,
        replace(
            base,
            custom_style_schemes={"left": scheme("#FFFFFFFF"), "right": transparent},
        ),
        replace(
            base,
            custom_style_schemes={"left": transparent, "right": scheme("#FFFFFFFF")},
        ),
    )
    rendered: list[list[bytes]] = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for style in variants:
            _, frames = _render_g1_frames(
                renderer, style, (0, 3_000), force_warp=True, track=track
            )
            rendered.append(frames)

    overlap = [
        index
        for index in range(0, len(rendered[1][0]), 4)
        if rendered[1][0][index + 3] > 160 and rendered[2][0][index + 3] > 160
    ]
    assert overlap

    def ownership(payload: bytes) -> tuple[int, int]:
        left = sum(payload[index] > payload[index + 2] + 30 for index in overlap)
        right = sum(payload[index + 2] > payload[index] + 30 for index in overlap)
        return left, right

    before_left, before_right = ownership(rendered[0][0])
    after_left, after_right = ownership(rendered[0][1])
    assert before_left > before_right
    assert after_right > after_left


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("decoration_kind", ["none", "shadow", "glow"])
def test_gpu_completed_main_wipe_releases_outer_layers(
    monkeypatch, decoration_kind: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020"),
        stroke=PaintFill(mode="solid", color="#FFFF2020"),
        stroke2=PaintFill(mode="solid", color="#FFFF2020"),
        shadow=PaintFill(mode="solid", color="#FFFF2020"),
    )
    after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF"),
        stroke=PaintFill(mode="solid", color="#FF2040FF"),
        stroke2=PaintFill(mode="solid", color="#FF2040FF"),
        shadow=PaintFill(mode="solid", color="#FF2040FF"),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u5186", 0)],
                end_ms=1_000,
                display_end_override_ms=2_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=120,
        stroke_width_px=7,
        stroke2_enabled=True,
        stroke2_width_px=7,
        decoration_kind=decoration_kind,
        shadow_offset_x=8,
        shadow_offset_y=7,
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        karaoke_colors=KaraokeColors(before=before, after=after),
        line_tail_ms=1_000,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer,
            style,
            (1_200,),
            force_warp=True,
            track=track,
        )

    payload = frames[0]
    before_pixels = sum(
        payload[index] > payload[index + 2] + 40
        and payload[index] > payload[index + 1] + 40
        and payload[index + 3] > 16
        for index in range(0, len(payload), 4)
    )
    after_pixels = sum(
        payload[index + 2] > payload[index] + 40
        and payload[index + 2] > payload[index + 1] + 20
        and payload[index + 3] > 16
        for index in range(0, len(payload), 4)
    )
    assert after_pixels > 0
    assert before_pixels == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_utopia_keeps_finished_char_body_while_next_char_wipes(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020"),
        stroke=PaintFill(mode="solid", color="#FFFF2020"),
        stroke2=PaintFill(mode="solid", color="#FFFF2020"),
        shadow=PaintFill(mode="solid", color="#FFFF2020"),
    )
    after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF"),
        stroke=PaintFill(mode="solid", color="#FF2040FF"),
        stroke2=PaintFill(mode="solid", color="#FF2040FF"),
        shadow=PaintFill(mode="solid", color="#FF2040FF"),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("円", 0), TimingChar("円", 1_000)],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=4_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=120,
        stroke_width_px=7,
        stroke2_enabled=True,
        stroke2_width_px=7,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=before, after=after),
        entry_anim="utopia",
        exit_anim="utopia",
        line_tail_ms=1_000,
    )

    # 1500ms sits in the wipe delegation window: the first character finished
    # at 1000ms while the second keeps wiping until 2000ms, so the first
    # character's after clip follows the second character's edge. Its own
    # solid body must stay visible instead of being clipped down to the
    # following character's bounds.
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (1_500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_500, track=track)

    # x < 280 covers only the first character's glyph; the second character
    # (and its utopia entry transform) stays right of it. With the delegation
    # bug the region is empty because the after clip collapses onto the
    # second character's bounds.
    def solid_after_first_char(payload: bytes) -> int:
        count = 0
        for y in range(360):
            row = y * 640 * 4
            for x in range(280):
                offset = row + x * 4
                if (
                    payload[offset + 3] > 200
                    and payload[offset + 2] > payload[offset] + 40
                ):
                    count += 1
        return count

    gpu_solid = solid_after_first_char(frames[0])
    painter_solid = solid_after_first_char(painter)
    assert painter_solid > 1_000
    # Lower bound only: GPU and Painter currently disagree on the utopia
    # glyph scale by ~1.2x, which is a separate parity gap. The delegation
    # bug drops this to ~0.
    assert gpu_solid > painter_solid * 0.5


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_utopia_glow_is_continuous_when_character_settles(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    transparent = PaintFill(mode="solid", color="#00000000")
    before = KaraokeColorState(
        text=transparent,
        stroke=transparent,
        stroke2=transparent,
        shadow=PaintFill(mode="solid", color="#FF822D3C"),
    )
    after = KaraokeColorState(
        text=transparent,
        stroke=transparent,
        stroke2=transparent,
        shadow=PaintFill(mode="solid", color="#FFB7EADF"),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("\u306e", 0),
                    TimingChar("\u6d99", 1_000),
                    TimingChar("\u3067", 2_000),
                ],
                end_ms=3_000,
                display_start_override_ms=0,
                display_end_override_ms=4_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6d99",
                reading="\u306a\u307f\u3060",
                reading_part_ms=[500, 900],
                pos_start_ms=1_000,
                pos_end_ms=2_000,
                reading_parts=["\u306a", "\u307f", "\u3060"],
            )
        ],
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=100,
        base_color="#00000000",
        fill_color="#00000000",
        stroke_color="#00000000",
        stroke_width_px=8,
        stroke2_enabled=True,
        stroke2_width_px=5,
        decoration_kind="glow",
        glow_before_radius_px=10,
        glow_after_radius_px=10,
        glow_concentration_level=0,
        karaoke_colors=KaraokeColors(before=before, after=after),
        karaoke_anim="utopia",
        entry_anim="char_fade",
        exit_anim="fade",
        line_tail_ms=1_000,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )
        active_event = renderer.render_gpu_frame(
            1_950,
            force_warp=True,
            frame_index=0,
        )
        # N3 draws transformed Utopia geometry into the shared line
        # decoration source. A dedicated inline glow layer here would
        # reintroduce the visible representation handoff near completion.
        assert active_event["end_draw_inline_glow_source_count"] == 0

    # 这里原本还逐帧断言过 alpha 涨幅 <= 2（"角色定型后发光必须连续"）。那个不变量
    # 两个渲染器都不满足：1975–2000 之间 `涙` 的卡拉ok 填色边界仍在右移，before /
    # after 两层发光沿扫光边界交接，像素 alpha 本来就会涨。同一批帧上 Python
    # painter oracle 的涨幅是 +46 / +22 / +13 / +61，GPU 是 +50 / +15 / +18 / +26
    # ——painter 有两组比 GPU 更差。所以那不是 GPU 的缺陷，而是预算定错了，已移除。
    # 本测试要守的"不要为 Utopia 单开一层 inline glow"由上面那条断言保证。


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("decoration_kind", ["none", "shadow", "glow"])
def test_gpu_utopia_releases_each_completed_character_wipe(
    monkeypatch, decoration_kind: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020"),
        stroke=PaintFill(mode="solid", color="#FFFF2020"),
        stroke2=PaintFill(mode="solid", color="#FFFF2020"),
        shadow=PaintFill(mode="solid", color="#FFFF2020"),
    )
    after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF"),
        stroke=PaintFill(mode="solid", color="#FF2040FF"),
        stroke2=PaintFill(mode="solid", color="#FF2040FF"),
        shadow=PaintFill(mode="solid", color="#FF2040FF"),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("\u5186", 0),
                    TimingChar("            ", 1_000),
                    TimingChar("\u5186", 2_000),
                ],
                end_ms=3_000,
                display_start_override_ms=0,
                display_end_override_ms=4_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=120,
        stroke_width_px=7,
        stroke2_enabled=True,
        stroke2_width_px=7,
        decoration_kind=decoration_kind,
        shadow_offset_x=8,
        shadow_offset_y=7,
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        karaoke_colors=KaraokeColors(before=before, after=after),
        entry_anim="utopia",
        exit_anim="utopia",
        line_tail_ms=1_000,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer,
            style,
            (1_200,),
            force_warp=True,
            track=track,
        )

    payload = frames[0]
    left_half = [
        payload[y * 640 * 4 + x * 4 : y * 640 * 4 + x * 4 + 4]
        for y in range(360)
        for x in range(320)
    ]
    before_pixels = sum(
        pixel[0] > pixel[2] + 40
        and pixel[0] > pixel[1] + 40
        and pixel[3] > 16
        for pixel in left_half
    )
    after_pixels = sum(
        pixel[2] > pixel[0] + 40
        and pixel[2] > pixel[1] + 20
        and pixel[3] > 16
        for pixel in left_half
    )
    assert after_pixels > 0
    assert before_pixels == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("decoration_kind", ["none", "shadow", "glow"])
def test_gpu_completed_ruby_wipe_releases_outer_layers(
    monkeypatch, decoration_kind: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        stroke2=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020"),
        stroke=PaintFill(mode="solid", color="#FFFF2020"),
        stroke2=PaintFill(mode="solid", color="#FFFF2020"),
        shadow=PaintFill(mode="solid", color="#FFFF2020"),
    )
    after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF"),
        stroke=PaintFill(mode="solid", color="#FF2040FF"),
        stroke2=PaintFill(mode="solid", color="#FF2040FF"),
        shadow=PaintFill(mode="solid", color="#FF2040FF"),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u6f22", 0), TimingChar("\u5b57", 1_000)],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6f22\u5b57",
                reading="\u304d\u3083\u304b\u3099",
                reading_parts=["\u304d\u3083", "", "\u304b\u3099"],
                reading_part_ms=[650, 1_300],
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        dual_line_layout=False,
        line_y_position="center",
        line_horizontal_layout="center",
        line_y_margin_px=22,
        line_lead_in_ms=0,
        line_tail_ms=1,
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=28,
        ruby_gap_px=4,
        ruby_stroke_width_px=5,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=5,
        ruby_decoration_kind=decoration_kind,
        ruby_shadow_offset_x=6,
        ruby_shadow_offset_y=5,
        ruby_glow_before_radius_px=6,
        ruby_glow_after_radius_px=6,
        ruby_karaoke_colors=KaraokeColors(before=before, after=after),
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer,
            style,
                (2_000,),
            force_warp=True,
            track=track,
        )

    payload = frames[0]
    before_pixels = sum(
        payload[index] > payload[index + 2] + 40
        and payload[index] > payload[index + 1] + 40
        and payload[index + 3] > 16
        for index in range(0, len(payload), 4)
    )
    after_pixels = sum(
        payload[index + 2] > payload[index] + 40
        and payload[index + 2] > payload[index + 1] + 20
        and payload[index + 3] > 16
        for index in range(0, len(payload), 4)
    )
    assert after_pixels > 0
    assert before_pixels == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("decoration_kind", ["none", "shadow", "glow"])
def test_gpu_utopia_releases_each_completed_ruby_unit_wipe(
    monkeypatch, decoration_kind: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        stroke2=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020"),
        stroke=PaintFill(mode="solid", color="#FFFF2020"),
        stroke2=PaintFill(mode="solid", color="#FFFF2020"),
        shadow=PaintFill(mode="solid", color="#FFFF2020"),
    )
    after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF"),
        stroke=PaintFill(mode="solid", color="#FF2040FF"),
        stroke2=PaintFill(mode="solid", color="#FF2040FF"),
        shadow=PaintFill(mode="solid", color="#FF2040FF"),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 1_200),
                    TimingChar("\u6f22", 1_700),
                    TimingChar("\u5b57", 2_200),
                    TimingChar("B", 2_700),
                ],
                end_ms=3_200,
                display_start_override_ms=0,
                display_end_override_ms=4_400,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6f22\u5b57",
                reading="\u304b\u306a",
                reading_parts=["\u304b", "\u306a"],
                reading_part_ms=[500],
                pos_start_ms=1_700,
                pos_end_ms=2_700,
            )
        ],
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=64,
        ruby_stroke_width_px=7,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=7,
        ruby_decoration_kind=decoration_kind,
        ruby_shadow_offset_x=8,
        ruby_shadow_offset_y=7,
        ruby_glow_before_radius_px=8,
        ruby_glow_after_radius_px=8,
        ruby_karaoke_colors=KaraokeColors(before=before, after=after),
        entry_anim="utopia",
        exit_anim="utopia",
        line_tail_ms=1_000,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer,
            style,
            (2_300,),
            force_warp=True,
            track=track,
        )

    payload = frames[0]
    left_half = [
        payload[y * 640 * 4 + x * 4 : y * 640 * 4 + x * 4 + 4]
        for y in range(360)
        for x in range(320)
    ]
    before_pixels = sum(
        pixel[0] > pixel[2] + 40
        and pixel[0] > pixel[1] + 40
        and pixel[3] > 16
        for pixel in left_half
    )
    after_pixels = sum(
        pixel[2] > pixel[0] + 40
        and pixel[2] > pixel[1] + 20
        and pixel[3] > 16
        for pixel in left_half
    )
    assert after_pixels > 0
    assert before_pixels == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_layers_outer_stroke_stroke_and_body(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, body = _render_g1_frames(
            renderer,
            _g1_style(stroke_width_px=0, stroke2_enabled=False, stroke2_width_px=0),
            (750,),
            force_warp=True,
        )
        _, stroke = _render_g1_frames(
            renderer,
            _g1_style(stroke_width_px=5, stroke2_enabled=False, stroke2_width_px=0),
            (750,),
            force_warp=True,
        )
        _, stroke2 = _render_g1_frames(
            renderer,
            _g1_style(stroke_width_px=5, stroke2_enabled=True, stroke2_width_px=5),
            (750,),
            force_warp=True,
        )

    assert _alpha_count(body[0]) < _alpha_count(stroke[0]) < _alpha_count(stroke2[0])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_repeated_configure_hits_geometry_layout_cache(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first = renderer.configure_gpu(
            _g1_track(),
            _g1_style(),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )
        second = renderer.configure_gpu(
            _g1_track(),
            _g1_style(),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )

    assert first["cache_hits"] == 0
    assert first["cache_misses"] == 1
    assert second["cache_hits"] == 1
    assert second["cache_misses"] == 1
    assert second["cached_lines"] == 1
    assert second["cached_chars"] == 3
    assert second["cached_geometries"] >= 3
    assert second["estimated_cache_bytes"] > 0
    assert second["configure_ms"] < first["configure_ms"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_configure_shares_repeated_text_glyph_and_stroke_geometry(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_DYNAMIC_DIRECT_STROKE", "0")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", index * 250) for index in range(3)],
                end_ms=750,
            ),
            TimingLine(
                chars=[TimingChar("歌", 750 + index * 250) for index in range(3)],
                end_ms=1_500,
            ),
        ]
    )
    style = _g1_style(
        stroke_width_px=10,
        stroke2_enabled=True,
        stroke2_width_px=5,
        decoration_kind="none",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )
        frame = renderer.render_gpu_frame(750, force_warp=True)

    assert configured["cached_chars"] == 6
    assert configured["glyph_geometry_cache_misses"] == 1
    assert configured["glyph_geometry_cache_hits"] == 5
    assert configured["glyph_geometry_cache_size"] == 1
    assert configured["glyph_stroke_cache_misses"] == 2
    assert configured["glyph_stroke_cache_hits"] == 10
    assert configured["glyph_geometry_build_ms"] >= 0.0
    assert configured["glyph_stroke_build_ms"] >= 0.0
    assert frame["event"] == "gpu_frame_ready"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("resource_cache", [True, False])
def test_gpu_configure_reuses_text_geometry_across_scene_changes(
    monkeypatch, resource_cache: bool
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "1" if resource_cache else "0")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", index * 250) for index in range(3)],
                end_ms=750,
            ),
            TimingLine(
                chars=[TimingChar("歌", 750 + index * 250) for index in range(3)],
                end_ms=1_500,
            ),
        ]
    )

    def style(fill_color: str) -> Style:
        state = KaraokeColorState(
            text=PaintFill(mode="solid", color=fill_color),
            stroke=PaintFill(mode="solid", color="#FF0000"),
        )
        return _g1_style(
            stroke_width_px=10,
            stroke2_enabled=False,
            decoration_kind="none",
            karaoke_colors=KaraokeColors(before=state, after=state),
        )

    initial_style = style("#80FFFFFF")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first = renderer.configure_gpu(
            track,
            initial_style,
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )
        first_frame = renderer.render_gpu_frame(750, force_warp=True)
        second = renderer.configure_gpu(
            track,
            replace(initial_style, viewport_offset_x=1),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )
        second_frame = renderer.render_gpu_frame(750, force_warp=True)

    assert first["glyph_geometry_cache_misses"] == 1
    assert first["glyph_stroke_cache_misses"] == 1
    assert second["glyph_geometry_cache_misses"] == (0 if resource_cache else 1)
    assert second["glyph_geometry_cache_hits"] == (6 if resource_cache else 5)
    assert second["glyph_stroke_cache_misses"] == (0 if resource_cache else 1)
    assert second["glyph_stroke_cache_hits"] == (6 if resource_cache else 5)
    assert (second["glyph_geometry_build_ms"] == 0.0) is resource_cache
    assert (second["glyph_stroke_build_ms"] == 0.0) is resource_cache
    assert second["glyph_geometry_cache_size"] == 1
    assert second["glyph_geometry_cache_evictions"] == 0
    assert second["glyph_geometry_cache_capacity"] == (
        1024 if resource_cache else 0
    )
    assert first_frame["checksum"] != second_frame["checksum"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_cross_config_glyph_cache_evicts_lru(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "1")
    monkeypatch.setenv("KROK_GPU_GLYPH_GEOMETRY_CAPACITY", "1")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 0), TimingChar("夢", 250)],
                end_ms=500,
            )
        ]
    )
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#80FFFFFF"),
        stroke=PaintFill(mode="solid", color="#FF0000"),
    )
    style = _g1_style(
        stroke_width_px=10,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first = renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )
        second = renderer.configure_gpu(
            track,
            replace(style, viewport_offset_x=1),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )

    assert first["glyph_geometry_cache_misses"] == 2
    assert first["glyph_geometry_cache_size"] == 1
    assert first["glyph_geometry_cache_evictions"] == 1
    assert first["glyph_geometry_cache_capacity"] == 1
    assert second["glyph_geometry_cache_misses"] == 1
    assert second["glyph_geometry_cache_hits"] == 1
    assert second["glyph_geometry_cache_size"] == 1
    assert second["glyph_geometry_cache_evictions"] == 1


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("resource_cache", [True, False])
def test_gpu_configure_reuses_vector_glyph_geometry_across_scene_changes(
    monkeypatch, resource_cache: bool
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "1" if resource_cache else "0")
    symbol = GuideSymbol(
        path_commands=(
            ("M", 0.0, 0.0),
            ("C", 250.0, -900.0, 750.0, -900.0, 1000.0, 0.0),
            ("L", 500.0, -300.0),
            ("Z",),
        ),
        units_per_em=1000,
        advance_width=1000.0,
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("\uFFFC", row * 1000, vector_glyph=symbol)
                    for row in range(6)
                ],
                end_ms=6000,
            )
        ]
    )
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#80FFFFFF"),
        stroke=PaintFill(mode="solid", color="#FF0000"),
    )
    style = _g1_style(
        stroke_width_px=10,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=state, after=state),
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first = renderer.configure_gpu(
            track, style, width=640, height=360, fps=60,
            force_warp=True, realization_enabled=False,
        )
        first_frame = renderer.render_gpu_frame(2500, force_warp=True)
        second = renderer.configure_gpu(
            track,
            replace(style, viewport_offset_x=1),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )
        second_frame = renderer.render_gpu_frame(2500, force_warp=True)

    assert first["vector_glyph_cache_misses"] == 1
    assert first["vector_glyph_cache_hits"] == 5
    assert second["vector_glyph_cache_misses"] == (0 if resource_cache else 1)
    assert second["vector_glyph_cache_hits"] == (6 if resource_cache else 5)
    assert (second["vector_glyph_build_ms"] == 0.0) is resource_cache
    assert second["vector_glyph_cache_size"] == 1
    assert second["vector_glyph_cache_evictions"] == 0
    assert second["vector_glyph_cache_capacity"] == (
        256 if resource_cache else 0
    )
    assert second["glyph_stroke_cache_misses"] == (0 if resource_cache else 1)
    assert first_frame["checksum"] != second_frame["checksum"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_cross_config_vector_glyph_cache_evicts_lru(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "1")
    monkeypatch.setenv("KROK_GPU_VECTOR_GLYPH_CAPACITY", "1")
    first_symbol = GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 1000.0, -1000.0), ("Z",))
    )
    second_symbol = GuideSymbol(
        path_commands=(("M", 0.0, -1000.0), ("L", 1000.0, 0.0), ("Z",))
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("\uFFFC", 0, vector_glyph=first_symbol),
                    TimingChar("\uFFFC", 500, vector_glyph=second_symbol),
                ],
                end_ms=1000,
            )
        ]
    )
    style = _g1_style(
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first = renderer.configure_gpu(
            track, style, width=640, height=360, fps=60,
            force_warp=True, realization_enabled=False,
        )
        second = renderer.configure_gpu(
            track,
            replace(style, viewport_offset_x=1),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )

    assert first["vector_glyph_cache_misses"] == 2
    assert first["vector_glyph_cache_size"] == 1
    assert first["vector_glyph_cache_evictions"] == 1
    assert first["vector_glyph_cache_capacity"] == 1
    assert second["vector_glyph_cache_misses"] == 1
    assert second["vector_glyph_cache_hits"] == 1
    assert second["vector_glyph_cache_size"] == 1
    assert second["vector_glyph_cache_evictions"] == 1


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_configure_skips_unused_widened_stroke_geometry(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_DYNAMIC_DIRECT_STROKE", "1")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("歌", 0)], end_ms=500)]
    )
    style = _g1_style(
        stroke_width_px=10,
        stroke2_enabled=True,
        stroke2_width_px=5,
        decoration_kind="none",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )
        frame = renderer.render_gpu_frame(250, force_warp=True)

    assert configured["glyph_geometry_cache_misses"] == 1
    assert configured["glyph_stroke_cache_misses"] == 0
    assert configured["glyph_stroke_build_ms"] == 0.0
    assert frame["event"] == "gpu_frame_ready"
    assert frame["stroke_draw"] > 0
    assert frame["stroke2_draw"] > 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_preview_worker_pool_bounds_in_flight_and_tags_out_of_order_frames(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    shm_key = f"test-gpu-preview-pool-{uuid.uuid4().hex}"
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(),
            _g1_style(),
            width=640,
            height=360,
            fps=60,
            worker_count=2,
        )
        assert configured["worker_count"] == 2
        # 字节金标准比较点须两侧同烘焙状态（2026-10 拆门后的口径）：
        # 等预热完成再渲染，池化与串行两侧都是「全 realization」帧。
        _wait_for_realization_prewarm(renderer)
        for frame_index, t_ms in enumerate((500, 1000)):
            renderer.begin_render_gpu_frame(
                t_ms,
                generation=7,
                frame_index=frame_index,
                request_serial=100 + frame_index,
                shm_key=shm_key,
                slot_count=2,
                include_checksum=False,
            )
        events = [
            renderer.finish_render_gpu_frame(),
            renderer.finish_render_gpu_frame(),
        ]
        diagnostics = renderer.gpu_diagnostics()
        pooled_frames: dict[int, bytes] = {}
        for event in events:
            with SharedFrameRingReader.from_event(event) as reader:
                pooled_frames[int(event["t_ms"])] = bytes(reader.read_frame(event).payload)

        renderer.configure_gpu(
            _g1_track(),
            _g1_style(),
            width=640,
            height=360,
            fps=60,
            worker_count=1,
        )
        _wait_for_realization_prewarm(renderer)
        serial_frames: dict[int, bytes] = {}
        for frame_index, t_ms in enumerate((500, 1000)):
            event = renderer.render_gpu_frame(
                t_ms,
                generation=8,
                frame_index=frame_index,
                shm_key=f"{shm_key}-serial",
                include_checksum=False,
            )
            with SharedFrameRingReader.from_event(event) as reader:
                serial_frames[t_ms] = bytes(reader.read_frame(event).payload)

    assert {event["request_serial"] for event in events} == {100, 101}
    assert {event["frame_index"] for event in events} == {0, 1}
    assert all(event["generation"] == 7 for event in events)
    assert all(event["worker_index"] in {0, 1} for event in events)
    assert diagnostics["worker_count"] == 2
    assert diagnostics["in_flight"] == 0
    assert diagnostics["max_in_flight"] <= 2
    assert pooled_frames == serial_frames


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_preview_deferred_followers_and_target_cache(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(),
            _g1_style(),
            width=640,
            height=360,
            fps=60,
            dpr=0.5,
            worker_count=2,
            realization_enabled=False,
            defer_followers=True,
            defer_realizations_until_first_frame=True,
        )
        assert configured["worker_count"] == 1

        first = renderer.render_gpu_frame(
            750,
            generation=1,
            frame_index=0,
            shm_key=f"test-gpu-deferred-{uuid.uuid4().hex}",
            include_checksum=True,
        )
        assert first["worker_count_ready"] == 1

        resized = renderer.resize_gpu_target(
            width=640,
            height=360,
            dpr=0.25,
            prewarm_t_ms=750,
            worker_count=2,
            realization_enabled=False,
        )
        assert resized["target_cache_hit"] is False
        restored = renderer.resize_gpu_target(
            width=640,
            height=360,
            dpr=0.5,
            prewarm_t_ms=750,
            worker_count=2,
            realization_enabled=False,
        )
        assert restored["target_cache_hit"] is True
        assert restored["worker_count"] == 1

        restored_frame = renderer.render_gpu_frame(
            750,
            generation=2,
            frame_index=1,
            shm_key=f"test-gpu-restored-{uuid.uuid4().hex}",
            include_checksum=True,
        )
        assert restored_frame["worker_count_ready"] == 1
        assert restored_frame["checksum"] == first["checksum"]

        deadline = time.monotonic() + 5.0
        diagnostics = renderer.gpu_diagnostics()
        while (
            diagnostics.get("worker_count_ready", 1) < 2
            and time.monotonic() < deadline
        ):
            time.sleep(0.02)
            diagnostics = renderer.gpu_diagnostics()
        assert diagnostics["worker_count_ready"] == 2


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_glow_scratch_reuse_is_worker_history_independent(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar(char, index * 100)
                    for index, char in enumerate("WIDE GLOW SOURCE")
                ],
                end_ms=700,
                display_start_override_ms=0,
                display_end_override_ms=750,
            ),
            TimingLine(
                chars=[TimingChar("I", 800), TimingChar("I", 1_100)],
                end_ms=1_400,
                display_start_override_ms=800,
                display_end_override_ms=1_600,
            ),
        ]
    )
    style = _g1_style(
        decoration_kind="glow",
        glow_radius_px=18,
        line_horizontal_layout="right",
    )
    times = (500, 1_000)
    shm_key = f"test-gpu-glow-history-{uuid.uuid4().hex}"

    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        renderer.configure_gpu(
            track, style, width=640, height=360, fps=60, worker_count=1,
            realization_enabled=False,
        )
        serial = {}
        for frame_index, t_ms in enumerate(times):
            event = renderer.render_gpu_frame(
                t_ms,
                frame_index=frame_index,
                shm_key=f"{shm_key}-serial",
                include_checksum=False,
            )
            with SharedFrameRingReader.from_event(event) as reader:
                serial[t_ms] = bytes(reader.read_frame(event).payload)

        renderer.configure_gpu(
            track, style, width=640, height=360, fps=60, worker_count=2,
            realization_enabled=False,
        )
        for frame_index, t_ms in enumerate(times):
            renderer.begin_render_gpu_frame(
                t_ms,
                frame_index=frame_index,
                shm_key=f"{shm_key}-pooled",
                slot_count=2,
                include_checksum=False,
            )
        pooled = {}
        for _ in times:
            event = renderer.finish_render_gpu_frame()
            with SharedFrameRingReader.from_event(event) as reader:
                pooled[int(event["t_ms"])] = bytes(reader.read_frame(event).payload)

    assert pooled == serial


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_diagnostics_report_cache_and_dxgi_memory_without_rendering(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(),
            _g1_style(),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )
        diagnostics = renderer.gpu_diagnostics(force_warp=True)

    assert diagnostics["event"] == "gpu_diagnostics"
    assert diagnostics["cache_hits"] == configured["cache_hits"]
    assert diagnostics["cache_misses"] == configured["cache_misses"]
    assert diagnostics["estimated_cache_bytes"] == configured["estimated_cache_bytes"]
    assert diagnostics["video_memory_info_available"] is True
    for segment in ("local", "non_local"):
        usage = diagnostics[f"{segment}_video_memory_usage_bytes"]
        budget = diagnostics[f"{segment}_video_memory_budget_bytes"]
        assert usage >= 0
        assert budget >= usage


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_frame_diagnostics_expose_resource_timing_and_glow_counters(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        decoration_kind="glow",
        glow_radius_px=10,
        glow_before_radius_px=10,
        glow_after_radius_px=10,
        glow_concentration_level=1,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(), style, width=640, height=360, fps=60, force_warp=True
        )
        event = renderer.render_gpu_frame(750, force_warp=True)
        diagnostics = renderer.gpu_diagnostics(force_warp=True)

    assert configured["counters_enabled"] is True
    assert configured["geometry_created_stable"] > 0
    assert event["counters_enabled"] is True
    assert event["brush_created"] > 0
    assert event["geometry_created_stable"] == 0
    assert event["geometry_created_dynamic"] == 0
    assert event["stroke_draw"] > 0
    assert event["stroke2_draw"] > 0
    assert event["glow_source_area_px"] > 0
    assert event["layer_push"] > 0
    for field in (
        "animation_layout_ms",
        "geometry_ms",
        "stroke_ms",
        "glow_ms",
        "end_draw_wait_ms",
        "end_draw_glow_source_ms",
        "end_draw_ruby_glow_source_ms",
        "end_draw_inline_glow_source_ms",
        "end_draw_frame_layers_ms",
        "end_draw_empty_frame_ms",
        "gpu_wait_ms",
        "readback_copy_ms",
        "shm_copy_ms",
    ):
        assert event[field] >= 0.0
    assert event["end_draw_count"] == sum(
        event[field]
        for field in (
            "end_draw_glow_source_count",
            "end_draw_ruby_glow_source_count",
            "end_draw_inline_glow_source_count",
            "end_draw_frame_layers_count",
            "end_draw_empty_frame_count",
        )
    )
    assert event["end_draw_wait_ms"] == pytest.approx(
        sum(
            event[field]
            for field in (
                "end_draw_glow_source_ms",
                "end_draw_ruby_glow_source_ms",
                "end_draw_inline_glow_source_ms",
                "end_draw_frame_layers_ms",
                "end_draw_empty_frame_ms",
            )
        )
    )
    assert diagnostics["frames_rendered"] == 1
    assert diagnostics["brush_created"] == event["brush_created"]
    assert diagnostics["glow_source_area_px"] == event["glow_source_area_px"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_frame_counters_can_be_disabled_without_disabling_timing(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_COUNTERS", "0")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(), _g1_style(), width=640, height=360, fps=60, force_warp=True
        )
        event = renderer.render_gpu_frame(750, force_warp=True)
        diagnostics = renderer.gpu_diagnostics(force_warp=True)

    assert configured["counters_enabled"] is False
    assert event["counters_enabled"] is False
    assert diagnostics["counters_enabled"] is False
    for field in (
        "brush_created",
        "geometry_created_stable",
        "geometry_created_dynamic",
        "stroke_draw",
        "stroke2_draw",
        "glow_source_area_px",
        "layer_push",
    ):
        assert event[field] == 0
        assert diagnostics[field] == 0
    assert event["render_ms"] >= 0.0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_brush_cache_eliminates_steady_frame_resource_creation(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_RESOURCE_CACHE", raising=False)
    style = _g1_style(
        decoration_kind="glow",
        glow_before_radius_px=8,
        glow_after_radius_px=8,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            _g1_track(), style, width=640, height=360, fps=60, force_warp=True
        )
        warmup = renderer.render_gpu_frame(750, force_warp=True)
        steady = renderer.render_gpu_frame(750, force_warp=True, frame_index=1)
        diagnostics = renderer.gpu_diagnostics(force_warp=True)

    assert diagnostics["resource_cache_enabled"] is True
    assert warmup["brush_created"] > 0
    assert steady["brush_created"] == 0
    assert steady["geometry_created_stable"] == 0
    assert diagnostics["brush_cache_hits"] > 0
    assert diagnostics["brush_cache_misses"] == warmup["brush_created"]
    assert 0 < diagnostics["brush_cache_size"] <= diagnostics["brush_cache_capacity"]
    assert diagnostics["brush_cache_evictions"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_brush_cache_can_be_disabled_for_ab_comparison(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "0")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            _g1_track(), _g1_style(), width=640, height=360, fps=60, force_warp=True
        )
        first = renderer.render_gpu_frame(750, force_warp=True)
        second = renderer.render_gpu_frame(750, force_warp=True, frame_index=1)
        diagnostics = renderer.gpu_diagnostics(force_warp=True)

    assert diagnostics["resource_cache_enabled"] is False
    assert first["brush_created"] > 0
    assert second["brush_created"] == first["brush_created"]
    assert diagnostics["brush_cache_size"] == 0
    assert diagnostics["brush_cache_hits"] == 0
    assert diagnostics["brush_cache_misses"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    "changed_style",
    [
        _g1_style(font_size_px=108),
        _g1_style(font_family="Meiryo"),
        _g1_style(stroke_width_px=14),
        _g1_style(fill_color="#12AB34"),
    ],
    ids=("size", "font", "stroke", "color"),
)
def test_gpu_brush_cache_invalidates_on_style_changes(monkeypatch, changed_style) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            _g1_track(), _g1_style(), width=640, height=360, fps=60, force_warp=True
        )
        renderer.render_gpu_frame(750, force_warp=True)
        before = renderer.gpu_diagnostics(force_warp=True)
        renderer.configure_gpu(
            _g1_track(), changed_style, width=640, height=360, fps=60,
            force_warp=True,
        )
        after_configure = renderer.gpu_diagnostics(force_warp=True)
        changed = renderer.render_gpu_frame(750, force_warp=True, frame_index=1)

    assert before["brush_cache_size"] > 0
    assert after_configure["brush_cache_size"] == 0
    assert after_configure["brush_cache_invalidations"] == (
        before["brush_cache_invalidations"] + 1
    )
    assert changed["brush_created"] > 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("resource_kind", ("gradient", "image", "role"))
def test_gpu_brush_cache_invalidates_paint_and_role_resources(
    monkeypatch, tmp_path, resource_kind
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def state(fill: PaintFill) -> KaraokeColorState:
        return KaraokeColorState(
            text=fill,
            stroke=PaintFill(mode="solid", color="#202020"),
            stroke2=PaintFill(mode="solid", color="#000000"),
            shadow=PaintFill(mode="solid", color="#000000"),
        )

    track = _g1_track()
    if resource_kind == "gradient":
        first_fill = PaintFill(
            mode="gradient_horizontal",
            gradient_stops=[(0, "#FF0000"), (100, "#0000FF")],
        )
        second_fill = replace(
            first_fill,
            gradient_stops=[(0, "#00FF00"), (100, "#FF00FF")],
        )
        first = _g1_style(
            karaoke_colors=KaraokeColors(
                before=state(first_fill), after=state(first_fill)
            )
        )
        second = replace(
            first,
            karaoke_colors=KaraokeColors(
                before=state(second_fill), after=state(second_fill)
            ),
        )
    elif resource_kind == "image":
        paths = [tmp_path / "red.png", tmp_path / "blue.png"]
        for path, color in zip(paths, ("#FFFF0000", "#FF0000FF")):
            image = QImage(8, 8, QImage.Format.Format_ARGB32)
            image.fill(QColor(color))
            assert image.save(str(path))
        fills = [PaintFill(mode="image", image_path=str(path)) for path in paths]
        first = _g1_style(
            karaoke_colors=KaraokeColors(
                before=state(fills[0]), after=state(fills[0])
            )
        )
        second = replace(
            first,
            karaoke_colors=KaraokeColors(
                before=state(fills[1]), after=state(fills[1])
            ),
        )
    else:
        track = TimingTrack(
            lines=[
                TimingLine(
                    chars=[
                        TimingChar("角", 0, role_label="角色"),
                        TimingChar("色", 750, role_label="角色"),
                    ],
                    end_ms=1500,
                )
            ]
        )
        first_scheme = SubtitleStyleScheme(fill_color="#FF0000")
        second_scheme = replace(first_scheme, fill_color="#00FF00")
        first = _g1_style(custom_style_schemes={"角色": first_scheme})
        second = replace(first, custom_style_schemes={"角色": second_scheme})

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track, first, width=640, height=360, fps=60, force_warp=True
        )
        first_frame = renderer.render_gpu_frame(750, force_warp=True)
        before = renderer.gpu_diagnostics(force_warp=True)
        renderer.configure_gpu(
            track, second, width=640, height=360, fps=60, force_warp=True
        )
        after_configure = renderer.gpu_diagnostics(force_warp=True)
        second_frame = renderer.render_gpu_frame(
            750, force_warp=True, frame_index=1
        )

    assert before["brush_cache_size"] > 0
    assert after_configure["brush_cache_size"] == 0
    assert after_configure["brush_cache_invalidations"] == (
        before["brush_cache_invalidations"] + 1
    )
    assert second_frame["brush_created"] > 0
    assert second_frame["checksum"] != first_frame["checksum"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_rgb_only_change_preserves_realizations(monkeypatch) -> None:
    """纯 RGB 换色只刷新画刷，不丢失已完成的 GPU realization。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = _g1_track()
    first = _g1_style(
        stroke_width_px=12,
        latin_stroke_width_px=12,
        fill_color="#FF0000",
    )
    second = replace(first, fill_color="#00FF00")

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track, first, width=640, height=360, fps=60,
            force_warp=False,
        )
        baseline_diagnostics = _wait_for_realization_prewarm(renderer)
        first_frame = renderer.render_gpu_frame(750, force_warp=False)
        changed = renderer.configure_gpu(
            track, second, width=640, height=360, fps=60,
            force_warp=False,
        )
        changed_diagnostics = renderer.gpu_diagnostics(force_warp=False)
        second_frame = renderer.render_gpu_frame(
            750, force_warp=False, frame_index=1
        )

    assert baseline_diagnostics["realization_count"] > 0
    assert changed_diagnostics["realization_count"] == baseline_diagnostics[
        "realization_count"
    ]
    assert changed["realization_prewarm_tasks"] == 0
    assert second_frame["realization_miss"] == 0
    assert second_frame["checksum"] != first_frame["checksum"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("layer", ["text", "stroke", "stroke2", "shadow"])
@pytest.mark.parametrize("mode", ["solid", "gradient_horizontal", "gradient_vertical", "split_vertical"])
def test_gpu_alpha_change_reuses_protected_geometry(monkeypatch, layer, mode) -> None:
    """透明度只更新画笔，复用预先准备的正文保护描边。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = _g1_track()
    def make_style(color):
        paint = PaintFill(mode=mode, color=color,
                          gradient_stops=[(0, color), (100, "#FFFF0000")],
                          split_stops=[(0, color), (50, color), (100, "#FFFF0000")])
        state = replace(KaraokeColorState(), **{layer: paint})
        return _g1_style(stroke_width_px=12, stroke2_enabled=True,
                         stroke2_width_px=6,
                         karaoke_colors=KaraokeColors(before=state, after=state))
    first = make_style("#FFFF0000")
    second = make_style("#80FF0000")

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track, first, width=640, height=360, fps=60,
            force_warp=False,
        )
        before = renderer.gpu_diagnostics(force_warp=False)
        changed = renderer.configure_gpu(
            track, second, width=640, height=360, fps=60,
            force_warp=False,
        )

    assert changed["cache_misses"] == before["cache_misses"]
    assert changed["cache_hits"] == before["cache_hits"] + 1
    assert changed["glyph_stroke_cache_misses"] == before["glyph_stroke_cache_misses"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_role_size_change_reuses_unaffected_realizations(monkeypatch) -> None:
    """改一个角色字号时，其他角色相同位置的 realization 跨代复用。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("甲", 0, role_label="A"),
                    TimingChar("乙", 600, role_label="A"),
                ],
                end_ms=1_200,
            ),
            TimingLine(
                chars=[
                    TimingChar("丙", 1_300, role_label="B"),
                    TimingChar("丁", 1_900, role_label="B"),
                ],
                end_ms=2_500,
            ),
        ]
    )
    role = SubtitleStyleScheme(
        font_family="Microsoft YaHei",
        font_size_px=80,
        stroke_width_px=12,
        stroke2_enabled=False,
        decoration_kind="none",
    )
    first = _g1_style(
        stroke_width_px=12,
        stroke2_enabled=False,
        decoration_kind="none",
        custom_style_schemes={"A": role, "B": role},
    )
    schemes = dict(first.custom_style_schemes)
    schemes["A"] = replace(role, font_size_px=88)
    second = replace(first, custom_style_schemes=schemes)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        baseline = renderer.configure_gpu(
            track, first, width=640, height=360, fps=60,
            force_warp=False,
        )
        baseline_diagnostics = _wait_for_realization_prewarm(renderer)
        changed = renderer.configure_gpu(
            track, second, width=640, height=360, fps=60,
            force_warp=False,
        )
        changed_diagnostics = renderer.gpu_diagnostics(force_warp=False)

    assert baseline["realization_prewarm_tasks"] > 0
    assert baseline_diagnostics["realization_count"] > 0
    assert changed_diagnostics["realization_count"] > 0
    assert 0 < changed["realization_prewarm_tasks"] < baseline["realization_prewarm_tasks"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_brush_cache_is_bounded_and_reports_evictions(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    role_count = 520
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", index * 2, role_label=f"role-{index}")
                    for index in range(role_count)
                ],
                end_ms=role_count * 2 + 1_000,
            )
        ]
    )
    schemes = {
        f"role-{index}": SubtitleStyleScheme(fill_color=f"#{index + 1:06X}")
        for index in range(role_count)
    }
    style = _g1_style(
        font_size_px=8,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        custom_style_schemes=schemes,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        renderer.configure_gpu(
            track, style, width=640, height=360, fps=60, force_warp=True
        )
        for frame_index, t_ms in enumerate(range(0, role_count * 2 + 1, 40)):
            renderer.render_gpu_frame(
                t_ms, force_warp=True, frame_index=frame_index
            )
        diagnostics = renderer.gpu_diagnostics(force_warp=True)

    assert diagnostics["brush_cache_size"] == diagnostics["brush_cache_capacity"]
    assert diagnostics["brush_cache_capacity"] == 512
    assert diagnostics["brush_cache_evictions"] > 0


def _wait_for_realization_prewarm(
    renderer: NativeRendererProcess,
    *,
    force_warp: bool = False,
    timeout_s: float = 10.0,
) -> dict:
    deadline = time.monotonic() + timeout_s
    diagnostics = renderer.gpu_diagnostics(force_warp=force_warp)
    while (
        not diagnostics.get("realization_prewarm_complete", True)
        and time.monotonic() < deadline
    ):
        time.sleep(0.02)
        diagnostics = renderer.gpu_diagnostics(force_warp=force_warp)
    assert diagnostics["realization_prewarm_complete"] is True
    return diagnostics


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_prewarms_off_frame_and_hits_on_steady_frame(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    style = _g1_style(
        stroke_width_px=14,
        stroke2_width_px=7,
        decoration_kind="none",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(), style, width=640, height=360, fps=60,
            force_warp=False, prewarm_t_ms=750,
        )
        diagnostics = _wait_for_realization_prewarm(renderer)
        frame = renderer.render_gpu_frame(750, force_warp=False)

    assert configured["realization_enabled"] is True
    assert configured["realization_supported"] is True
    assert diagnostics["realization_count"] > 0
    assert diagnostics["realization_prewarm_skipped"] == 0
    assert frame["realization_hit"] > 0
    assert frame["realization_miss"] == 0
    assert frame["realization_path_ready"] is True
    assert frame["realization_ready"] is True


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("worker_count", [1, 4])
def test_gpu_realization_publication_never_returns_to_raw_path(monkeypatch, worker_count) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_COUNTERS", "0")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    shm_key = f"test-gpu-path-floor-{uuid.uuid4().hex}"
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        renderer.configure_gpu(
            _g1_track(), _g1_style(), width=640, height=360, fps=60,
            worker_count=worker_count, defer_followers=True,
            defer_realizations_until_first_frame=True,
        )
        ready_seen = False
        raw_seen = False
        all_workers_seen = False
        deadline = time.monotonic() + 12.0
        index = 0
        while time.monotonic() < deadline:
            # Fill all in-flight credits; responses can finish out of order.
            for offset in range(worker_count):
                renderer.begin_render_gpu_frame(
                    750, generation=19, frame_index=index + offset,
                    request_serial=index + offset, shm_key=shm_key,
                    slot_count=worker_count, include_checksum=False,
                )
            for _ in range(worker_count):
                event = renderer.finish_render_gpu_frame()
                assert event["generation"] == 19
                assert event["counters_enabled"] is False
                path_ready = event["realization_path_ready"]
                global_ready = event["realization_ready"]
                if event.get("worker_count_ready", 1) == worker_count:
                    all_workers_seen = True
                if global_ready:
                    ready_seen = True
                if worker_count > 1 and event["worker_count_ready"] < worker_count:
                    assert not global_ready
                if event["event"] == "gpu_frame_dropped":
                    assert event["reason"] == "realization_ready"
                    assert global_ready and not path_ready
                    continue
                assert event["event"] == "gpu_frame_ready"
                if ready_seen:
                    assert global_ready and path_ready
                raw_seen |= not path_ready
                with SharedFrameRingReader.from_event(event) as reader:
                    image = reader.read_qimage(event)
                assert image.text("gpu_realization_path") == ("baked" if path_ready else "raw")
                assert image.text("gpu_generation") == "19"
            index += worker_count
            time.sleep(0.015)
        assert raw_seen
        assert ready_seen
        assert all_workers_seen


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g6_drops_raw_stored_frame_after_baking(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(), _g1_style(), width=640, height=360, fps=60,
            worker_count=1, defer_realizations_until_first_frame=True,
        )
        assert not configured["realization_prewarm_complete"]
        renderer.render_gpu_frame_direct(750, generation=20)
        _wait_for_realization_prewarm(renderer)
        # A stale raw slot must be rejected before creating a DComp window.
        # HWND 1 is deliberately unusable: reaching presentation would fail.
        event = renderer.present_rendered_gpu_frame(
            parent_hwnd=1, x=0, y=0, width=640, height=360,
            t_ms=750, generation=20,
        )
        assert event["event"] == "gpu_frame_dropped"
        assert event["dropped"] is True
        assert event["reason"] == "realization_ready"
        assert event["realization_ready"] is True
        assert event["realization_path_ready"] is False
        assert event["generation"] == 20 and event["t_ms"] == 750
        frame = renderer.render_gpu_frame(750, generation=20)
        assert frame["event"] == "gpu_frame_ready"
        assert frame["realization_path_ready"] is True
        assert frame["realization_ready"] is True


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_prewarm_keeps_positioned_instances_below_capacity(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", index * 250) for index in range(3)],
                end_ms=750,
            ),
            TimingLine(
                chars=[TimingChar("歌", 750 + index * 250) for index in range(3)],
                end_ms=1_500,
            ),
        ]
    )
    style = _g1_style(
        stroke_width_px=14,
        latin_stroke_width_px=14,
        stroke2_enabled=True,
        stroke2_width_px=7,
        latin_stroke2_width_px=7,
        decoration_kind="none",
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=False,
            prewarm_t_ms=750,
        )
        diagnostics = _wait_for_realization_prewarm(renderer)
        frame = renderer.render_gpu_frame(750, force_warp=False)

    # Below capacity, positioned realizations remain the faster hot path.
    # Two successive identical lines reuse the same three positioned glyphs,
    # each with fill, stroke and stroke2; all six instances remain assigned.
    assert diagnostics["realization_prewarm_tasks"] == 9
    assert diagnostics["realization_count"] == 9
    assert diagnostics["realization_prewarm_skipped"] == 0
    assert frame["realization_hit"] > 0
    assert frame["realization_miss"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_prewarm_shares_instances_when_capacity_bound(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    char_count = 2_731  # fill + stroke + stroke2 exceeds the 8192 budget.
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", index * 10) for index in range(char_count)],
                end_ms=char_count * 10,
            )
        ]
    )
    style = _g1_style(
        font_size_px=8,
        stroke_width_px=14,
        latin_stroke_width_px=14,
        stroke2_enabled=True,
        stroke2_width_px=7,
        latin_stroke2_width_px=7,
        decoration_kind="none",
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=False,
            prewarm_t_ms=char_count * 5,
        )
        diagnostics = _wait_for_realization_prewarm(renderer, timeout_s=20.0)
        frame = renderer.render_gpu_frame(char_count * 5, force_warp=False)

    assert diagnostics["realization_capacity"] == 8_192
    assert diagnostics["realization_prewarm_tasks"] == 3
    assert diagnostics["realization_count"] == 3
    assert diagnostics["realization_prewarm_skipped"] == 0
    assert frame["realization_hit"] > 0
    assert frame["realization_miss"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_accepts_export_capacity_override(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(stroke_width_px=14, stroke2_width_px=7)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(),
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=False,
            realization_capacity=65_536,
        )

    assert configured["realization_capacity"] == 65_536


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_can_be_disabled_per_configuration(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    style = _g1_style(
        stroke_width_px=14,
        stroke2_width_px=7,
        decoration_kind="none",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(),
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=False,
            prewarm_t_ms=750,
            worker_count=2,
            realization_enabled=False,
        )
        frame = renderer.render_gpu_frame(750, force_warp=False)

    assert configured["realization_enabled"] is False
    assert configured["worker_count"] == 2
    assert configured["realization_prewarm_complete"] is True
    assert configured["realization_prewarm_tasks"] == 0
    assert configured["realization_count"] == 0
    assert frame["realization_hit"] == 0
    assert frame["realization_miss"] == 0
    assert frame["event"] == "gpu_frame_ready"
    assert frame["realization_ready"] is False
    assert frame["realization_path_ready"] is False


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_finishes_during_continuous_60fps_playback(monkeypatch) -> None:
    """Prewarm must make progress without a 100ms paused/idle window."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    style = _g1_style(
        stroke_width_px=14,
        stroke2_width_px=7,
        decoration_kind="none",
    )
    recent_hits: list[int] = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            _g1_track(), style, width=640, height=360, fps=60,
            force_warp=False, prewarm_t_ms=750, worker_count=1,
        )
        next_frame_at = time.monotonic()
        for frame_index in range(120):
            frame = renderer.render_gpu_frame(
                750,
                force_warp=False,
                generation=1,
                frame_index=frame_index,
            )
            if frame_index >= 90:
                recent_hits.append(int(frame["realization_hit"]))
            next_frame_at += 1.0 / 60.0
            remaining = next_frame_at - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
        diagnostics = renderer.gpu_diagnostics()

    assert diagnostics["realization_prewarm_tasks"] > 0
    assert diagnostics["realization_prewarm_complete"] is True
    assert diagnostics["realization_count"] > 0
    assert any(hit > 0 for hit in recent_hits)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_rapid_style_churn_discards_stale_prewarm(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION", raising=False)
    track = _g1_track()
    wide_style = _g1_style(
        stroke_width_px=14,
        latin_stroke_width_px=14,
        stroke2_width_px=7,
        latin_stroke2_width_px=7,
        decoration_kind="none",
    )
    fine_style = replace(
        wide_style,
        stroke_width_px=5,
        latin_stroke_width_px=5,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track, wide_style, width=640, height=360, fps=60,
            force_warp=False, prewarm_t_ms=750,
        )
        time.sleep(0.11)
        for stroke_width in (15, 16, 17):
            renderer.configure_gpu(
                track,
                replace(
                    wide_style,
                    stroke_width_px=stroke_width,
                    latin_stroke_width_px=stroke_width,
                ),
                width=640,
                height=360,
                fps=60,
                force_warp=False,
                prewarm_t_ms=750,
            )
        renderer.configure_gpu(
            track, fine_style, width=640, height=360, fps=60,
            force_warp=False, prewarm_t_ms=750,
        )
        storm_settled = _wait_for_realization_prewarm(renderer)
        # 对照：同进程直接单独一次 fine 配置（干净代际）——风暴后的
        # 定居计数必须与之一致，宽样式时代的陈旧任务/资源不得残留。
        renderer.configure_gpu(
            track, fine_style, width=640, height=360, fps=60,
            force_warp=False, prewarm_t_ms=750,
        )
        control = _wait_for_realization_prewarm(renderer)
        frame = renderer.render_gpu_frame(750, force_warp=False)

    # 细描边同样参与预热（2026-10 拆门，用户二次确认）：计数 > 0，
    # 预热完成后整帧全命中、无 miss。
    assert storm_settled["realization_count"] == control["realization_count"]
    assert control["realization_count"] > 0
    assert frame["realization_miss"] == 0
    assert frame["realization_hit"] > 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_threshold_preserves_fine_stroke_pixels(monkeypatch) -> None:
    """细描边同样参与 realization（2026-10 拆门），但不得劣化其像素。

    口径（用户拍板）：realization 与直绘两种绘制基元的边缘 AA/覆盖允许
    小差——差异字节 <1%，其中 >60 的大差 ≤32 字节（个别边缘像素的覆盖
    重估）；真劣化（丢描边/错宽度/错色）是千字节级、三个数量级之上。
    enabled 侧等预热完成后取「全 realization」帧，与 disabled 的
    「全直绘」帧比较。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        stroke_width_px=5,
        latin_stroke_width_px=5,
        stroke2_enabled=True,
        stroke2_width_px=7,
        latin_stroke2_width_px=7,
        decoration_kind="none",
    )

    def render(enabled: bool) -> tuple[dict, dict, bytes]:
        monkeypatch.setenv("KROK_GPU_REALIZATION", "1" if enabled else "0")
        shm_key = f"test-gpu-fine-stroke-{uuid.uuid4().hex}"
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            configured = renderer.configure_gpu(
                _g1_track(), style, width=640, height=360, fps=60,
                force_warp=False, prewarm_t_ms=750,
            )
            if enabled:
                configured = _wait_for_realization_prewarm(renderer)
            event = renderer.render_gpu_frame(
                750,
                force_warp=False,
                shm_key=shm_key,
                include_checksum=False,
            )
            with SharedFrameRingReader.from_event(event) as reader:
                payload = bytes(reader.read_frame(event).payload)
        return configured, event, payload

    enabled_diagnostics, enabled_frame, enabled_pixels = render(True)
    _, _, disabled_pixels = render(False)

    assert enabled_diagnostics["realization_count"] > 0
    assert enabled_frame["realization_miss"] == 0
    diffs = [
        abs(int(a) - int(b))
        for a, b in zip(enabled_pixels, disabled_pixels)
        if a != b
    ]
    # 实测分布（2026-10-05）：0.45% 字节有差，绝大多数 ≤60（AA 重估），
    # 仅 ~17 字节 >60（个别字形边缘的覆盖差，如 198→135）。真劣化（丢
    # 描边/错宽度）是千字节级全差——双约束隔开三个数量级。
    # 2026-10-11 回退链对齐 Qt（CJK 回退 JhengHei→SimSun）后实测 55：
    # 宋体细笔画在 realization/直画两条基元的边缘覆盖差略多于旧回退字
    # 体，仍远低于千字节级真劣化，阈值放宽到 64。
    assert len(diffs) / len(enabled_pixels) < 0.01, (
        f"differing bytes: {len(diffs)}/{len(enabled_pixels)}"
    )
    assert sum(1 for d in diffs if d > 60) <= 64, (
        f"bytes with delta>60: {sum(1 for d in diffs if d > 60)}"
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_is_disabled_for_warp_by_default(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("KROK_GPU_REALIZATION_WARP", raising=False)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            _g1_track(), _g1_style(stroke_width_px=14),
            width=640, height=360, fps=60, force_warp=True,
        )
        frame = renderer.render_gpu_frame(750, force_warp=True)

    assert configured["realization_enabled"] is False
    assert configured["realization_count"] == 0
    assert frame["realization_hit"] == 0
    assert frame["realization_miss"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("stroke_width", [14, 30, 50])
def test_gpu_realization_wide_stroke_pixels_stay_within_bounded_diff(
    monkeypatch,
    stroke_width: int,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        stroke_width_px=stroke_width,
        latin_stroke_width_px=stroke_width,
        stroke2_width_px=7,
        latin_stroke2_width_px=7,
        decoration_kind="none",
    )

    def render(enabled: bool) -> bytes:
        monkeypatch.setenv("KROK_GPU_REALIZATION", "1" if enabled else "0")
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            renderer.configure_gpu(
                _g1_track(), style, width=640, height=360, fps=60,
                force_warp=False, prewarm_t_ms=750,
            )
            if enabled:
                _wait_for_realization_prewarm(renderer)
            event = renderer.render_gpu_frame(750, force_warp=False)
            reader = SharedFrameRingReader.from_event(event)
            reader.attach()
            try:
                image = reader.read_qimage(event).convertToFormat(
                    QImage.Format.Format_RGBA8888
                )
                bits = image.constBits()
                bits.setsize(image.sizeInBytes())
                return bytes(bits)
            finally:
                reader.close()

    realized = render(True)
    fallback = render(False)
    realized_bounds = _payload_alpha_bounds(realized)
    fallback_bounds = _payload_alpha_bounds(fallback)
    assert all(
        abs(actual - expected) <= 2
        for actual, expected in zip(realized_bounds, fallback_bounds)
    )
    channel_deltas = [abs(a - b) for a, b in zip(realized, fallback)]
    mean_channel_delta = sum(channel_deltas) / len(channel_deltas)
    large_channel_delta_count = sum(delta > 8 for delta in channel_deltas)
    assert mean_channel_delta < 0.2, (stroke_width, mean_channel_delta)
    assert large_channel_delta_count < 3_000, (
        stroke_width,
        large_channel_delta_count,
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_realization_utopia_dynamic_units_fall_back_without_visual_jump(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, base_style = _g4_utopia_main_scene()
    style = replace(
        base_style,
        stroke_width_px=14,
        latin_stroke_width_px=14,
        stroke2_enabled=True,
        stroke2_width_px=7,
        latin_stroke2_width_px=7,
        decoration_kind="none",
    )
    timestamps = (100, 350, 700, 1_250, 2_400, 3_600)

    def render(enabled: bool) -> tuple[list[dict], list[bytes]]:
        monkeypatch.setenv("KROK_GPU_REALIZATION", "1" if enabled else "0")
        events: list[dict] = []
        payloads: list[bytes] = []
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            renderer.configure_gpu(
                track, style, width=640, height=360, fps=60,
                force_warp=False, prewarm_t_ms=350,
            )
            if enabled:
                _wait_for_realization_prewarm(renderer)
            reader: SharedFrameRingReader | None = None
            try:
                for frame_index, t_ms in enumerate(timestamps):
                    event = renderer.render_gpu_frame(
                        t_ms, force_warp=False, frame_index=frame_index
                    )
                    events.append(event)
                    if reader is None:
                        reader = SharedFrameRingReader.from_event(event)
                        reader.attach()
                    image = reader.read_qimage(event).convertToFormat(
                        QImage.Format.Format_RGBA8888
                    )
                    bits = image.constBits()
                    bits.setsize(image.sizeInBytes())
                    payloads.append(bytes(bits))
            finally:
                if reader is not None:
                    reader.close()
        return events, payloads

    realized_events, realized = render(True)
    _, fallback = render(False)

    assert all(event["realization_miss"] == 0 for event in realized_events)
    assert any(event["realization_hit"] > 0 for event in realized_events)
    for t_ms, realized_frame, fallback_frame in zip(timestamps, realized, fallback):
        deltas = [abs(a - b) for a, b in zip(realized_frame, fallback_frame)]
        assert sum(deltas) / len(deltas) < 1.2
        if any(realized_frame[3::4]) and any(fallback_frame[3::4]):
            actual_bounds = _payload_alpha_bounds(realized_frame)
            expected_bounds = _payload_alpha_bounds(fallback_frame)
            assert all(
                abs(actual - expected) <= 2
                for actual, expected in zip(
                    actual_bounds,
                    expected_bounds,
                )
            ), (t_ms, actual_bounds, expected_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_n3_glow_concentration_adds_blur_passes(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    low = _g1_style(
        decoration_kind="glow",
        glow_radius_px=10,
        glow_before_radius_px=10,
        glow_after_radius_px=10,
        glow_concentration_level=0,
    )
    high = replace(low, glow_concentration_level=2)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, low_frames = _render_g1_frames(renderer, low, (750,), force_warp=True)
        _, high_frames = _render_g1_frames(renderer, high, (750,), force_warp=True)

    low_alpha = low_frames[0][3::4]
    high_alpha = high_frames[0][3::4]
    assert sum(high_alpha) > sum(low_alpha)
    assert _alpha_count(high_frames[0]) >= _alpha_count(low_frames[0])
    assert any(
        payload[index + 1] > payload[index] + 20 and payload[index + 3] > 0
        for payload in high_frames
        for index in range(0, len(payload), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("concentration", [0, 1, 2])
def test_gpu_glow_dirty_scratch_matches_full_surface_for_wide_utopia_ruby(
    monkeypatch,
    concentration: int,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_REALIZATION", "0")
    track, base_style = _g4_utopia_ruby_scene()
    style = replace(
        base_style,
        stroke_width_px=50,
        latin_stroke_width_px=50,
        stroke2_enabled=True,
        stroke2_width_px=7,
        latin_stroke2_enabled=True,
        latin_stroke2_width_px=7,
        glow_before_radius_px=12,
        glow_after_radius_px=12,
        glow_concentration_level=concentration,
        ruby_stroke_width_px=10,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=5,
        ruby_glow_before_radius_px=8,
        ruby_glow_after_radius_px=8,
        ruby_glow_concentration_level=concentration,
    )
    timestamps = (100, 350, 700, 1_250, 2_400, 3_600)

    def render(enabled: bool) -> tuple[list[dict], list[bytes]]:
        monkeypatch.setenv(
            "KROK_GPU_GLOW_DIRTY_RECT", "1" if enabled else "0"
        )
        events: list[dict] = []
        payloads: list[bytes] = []
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            renderer.configure_gpu(
                track, style, width=640, height=360, fps=60,
                force_warp=False,
            )
            reader: SharedFrameRingReader | None = None
            try:
                for frame_index, t_ms in enumerate(timestamps):
                    event = renderer.render_gpu_frame(
                        t_ms, force_warp=False, frame_index=frame_index
                    )
                    events.append(event)
                    if reader is None:
                        reader = SharedFrameRingReader.from_event(event)
                        reader.attach()
                    image = reader.read_qimage(event).convertToFormat(
                        QImage.Format.Format_RGBA8888
                    )
                    bits = image.constBits()
                    bits.setsize(image.sizeInBytes())
                    payloads.append(bytes(bits))
            finally:
                if reader is not None:
                    reader.close()
        return events, payloads

    dirty_events, dirty_frames = render(True)
    full_events, full_frames = render(False)

    dirty_area = sum(event["glow_source_area_px"] for event in dirty_events)
    full_area = sum(event["glow_source_area_px"] for event in full_events)
    # Utopia now follows N3 and contributes transformed glyphs to one shared
    # line/ruby blur source. That removes the old per-glyph full-surface
    # sources, so the former percentage comparison no longer has the same
    # denominator. Dirty cropping must still save a material absolute area.
    assert dirty_area < full_area
    assert full_area - dirty_area > 25_000
    for t_ms, dirty, full in zip(timestamps, dirty_frames, full_frames):
        dirty_bounds = _payload_alpha_bounds(dirty)
        full_bounds = _payload_alpha_bounds(full)
        assert all(
            abs(actual - expected) <= 2
            for actual, expected in zip(
                dirty_bounds,
                full_bounds,
            )
        ), (t_ms, dirty_bounds, full_bounds)
        deltas = [abs(a - b) for a, b in zip(dirty, full)]
        mean_delta = sum(deltas) / len(deltas)
        large_delta_count = sum(delta > 8 for delta in deltas)
        assert mean_delta < 0.5, (t_ms, mean_delta)
        assert large_delta_count < 5_000, (t_ms, large_delta_count)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_glow_dirty_rect_switch_is_zero_cost_when_glow_is_disabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_REALIZATION", "0")
    style = _g1_style(
        stroke_width_px=14,
        stroke2_width_px=7,
        decoration_kind="none",
    )

    def render(enabled: bool) -> tuple[dict, dict]:
        monkeypatch.setenv(
            "KROK_GPU_GLOW_DIRTY_RECT", "1" if enabled else "0"
        )
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            configured = renderer.configure_gpu(
                _g1_track(), style, width=640, height=360, fps=60,
                force_warp=False,
            )
            frame = renderer.render_gpu_frame(750, force_warp=False)
        return configured, frame

    dirty_config, dirty_frame = render(True)
    full_config, full_frame = render(False)

    assert dirty_config["glow_dirty_rect_enabled"] is True
    assert full_config["glow_dirty_rect_enabled"] is False
    assert dirty_frame["glow_source_area_px"] == 0
    assert full_frame["glow_source_area_px"] == 0
    assert dirty_frame["checksum"] == full_frame["checksum"]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_ruby_has_independent_geometry_and_wipe(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        base_color="#FFFFFF",
        fill_color="#FFFFFF",
        ruby_color="#FF2030",
        ruby_font_size_px=36,
        ruby_gap_px=4,
        ruby_stroke_width_px=3,
        ruby_stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (0, 700, 1_200, 1_999),
            force_warp=True,
            track=_g3_ruby_track(),
        )

    red_counts = [
        sum(
            payload[index] > 180
            and payload[index + 1] < 100
            and payload[index + 3] > 0
            for index in range(0, len(payload), 4)
        )
        for payload in frames
    ]
    assert configured["cached_rubies"] == 1
    assert configured["cached_chars"] == 5
    assert red_counts[0] < red_counts[1] == red_counts[2] < red_counts[3]
    assert len({_alpha_count(payload) for payload in frames}) == 1


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_ruby_latin_strokes_override_for_alnum_readings(monkeypatch) -> None:
    """英数注音的一重/二重描边必须走 ruby-latin 轨（CPU 同口径）。

    修复前协议/投影链没有 ruby-latin 描边字段：GPU 英数注音永远用日文轨
    描边，用户设置的注音-英数描边在 GPU 预览/导出里不生效。修复后仅英数
    读音消费这些字段，假名读音不受影响。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def alnum_track() -> TimingTrack:
        return TimingTrack(
            lines=[TimingLine(chars=[TimingChar("愛", 0)], end_ms=2_000)],
            rubies=[
                RubyAnnotation("愛", "LOVE", pos_start_ms=0, pos_end_ms=2_000)
            ],
        )

    def kana_track() -> TimingTrack:
        return TimingTrack(
            lines=[TimingLine(chars=[TimingChar("漢", 0)], end_ms=2_000)],
            rubies=[
                RubyAnnotation("漢", "かんじ", pos_start_ms=0, pos_end_ms=2_000)
            ],
        )

    def ruby_style(latin_stroke: int, latin_stroke2: int) -> Style:
        return _g1_style(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=48,
            dual_line_layout=False,
            stroke_width_px=0,
            stroke2_enabled=False,
            ruby_stroke_width_px=4,
            ruby_stroke2_enabled=True,
            ruby_stroke2_width_px=2,
            ruby_latin_stroke_width_px=latin_stroke,
            ruby_latin_stroke2_width_px=latin_stroke2,
        )

    def opaque_pixels(payload: bytes) -> int:
        return sum(
            payload[index + 3] > 0 for index in range(0, len(payload), 4)
        )

    thin = ruby_style(2, 1)
    thick = ruby_style(14, 10)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _configured, thin_frames = _render_g1_frames(
            renderer, thin, (1_999,), force_warp=True, track=alnum_track()
        )
        _configured, thick_frames = _render_g1_frames(
            renderer, thick, (1_999,), force_warp=True, track=alnum_track()
        )
        _configured, kana_thin_frames = _render_g1_frames(
            renderer, thin, (1_999,), force_warp=True, track=kana_track()
        )
        _configured, kana_thick_frames = _render_g1_frames(
            renderer, thick, (1_999,), force_warp=True, track=kana_track()
        )

    # 英数读音：拉丁描边加粗必须有可见增量（修复前两组逐字节相同）。
    assert opaque_pixels(thick_frames[0]) > opaque_pixels(thin_frames[0]) + 40
    # 假名读音：拉丁轨字段不得泄漏进日文轨。
    assert opaque_pixels(kana_thick_frames[0]) == opaque_pixels(kana_thin_frames[0])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_latin_strokes_override_for_alnum_main_text(monkeypatch) -> None:
    """主文字英数字符的一重/二重描边必须走拉丁轨（CPU 同口径）。

    修复前协议/投影链没有拉丁描边字段：GPU 主文字英数永远用日文轨描边。
    修复后投影按脚本派生变体样式——仅拉丁覆盖与日文轨实际不同才派生，
    假名字符与未设置拉丁描边的工程不受影响。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def alnum_track() -> TimingTrack:
        return TimingTrack(
            lines=[TimingLine(chars=[TimingChar("L", 0), TimingChar("V", 800)], end_ms=2_000)]
        )

    def kana_track() -> TimingTrack:
        return TimingTrack(
            lines=[TimingLine(chars=[TimingChar("漢", 0), TimingChar("字", 800)], end_ms=2_000)]
        )

    def stroke_style(latin_stroke: int, latin_stroke2: int) -> Style:
        return _g1_style(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=64,
            dual_line_layout=False,
            stroke_width_px=4,
            stroke2_enabled=True,
            stroke2_width_px=2,
            latin_stroke_width_px=latin_stroke,
            latin_stroke2_width_px=latin_stroke2,
        )

    def opaque_pixels(payload: bytes) -> int:
        return sum(
            payload[index + 3] > 0 for index in range(0, len(payload), 4)
        )

    thin = stroke_style(2, 1)
    thick = stroke_style(16, 12)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _configured, thin_frames = _render_g1_frames(
            renderer, thin, (1_999,), force_warp=True, track=alnum_track()
        )
        _configured, thick_frames = _render_g1_frames(
            renderer, thick, (1_999,), force_warp=True, track=alnum_track()
        )
        _configured, kana_thin_frames = _render_g1_frames(
            renderer, thin, (1_999,), force_warp=True, track=kana_track()
        )
        _configured, kana_thick_frames = _render_g1_frames(
            renderer, thick, (1_999,), force_warp=True, track=kana_track()
        )

    # 英数字符：拉丁描边加粗必须有可见增量（修复前两组逐字节相同）。
    assert opaque_pixels(thick_frames[0]) > opaque_pixels(thin_frames[0]) + 60
    # 假名字符：拉丁轨字段不得泄漏进日文轨。
    assert opaque_pixels(kana_thick_frames[0]) == opaque_pixels(kana_thin_frames[0])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_ruby_auto_alignment_keeps_symbol_mixed_alnum_centered(monkeypatch) -> None:
    """auto 对齐：含符号的英数读音（e-bay）居中成簇，不被均分撑开。

    N3 原「全文纯 ASCII 字母数字」判定下一个连字符就把整条读音踢进
    均分；现按「拉丁占多数或纯符号」居中（CPU/D2D 同口径，
    text_semantics.cpp rubyAutoCenterLayout），假名读音仍均分。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def track(reading: str) -> TimingTrack:
        base = "漢" * 8
        return TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar(text, 1_000) for text in base],
                    end_ms=2_000,
                )
            ],
            rubies=[
                RubyAnnotation(base, reading, pos_start_ms=0, pos_end_ms=2_000)
            ],
        )

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        dual_line_layout=False,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
    )

    def ruby_band_width(payload: bytes) -> int:
        # 只统计注音带（主文字行上方 y<160）的不透明像素跨度；主文字无
        # 描边、无装饰，墨迹集中在行带内，不干扰注音带测量。
        xs = [
            (index // 4) % 640
            for index in range(0, len(payload), 4)
            if payload[index + 3] > 0 and (index // 4) // 640 < 160
        ]
        assert xs
        return max(xs) - min(xs)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _configured, ebay_frames = _render_g1_frames(
            renderer, style, (1_999,), force_warp=True, track=track("e-bay")
        )
        _configured, kana_frames = _render_g1_frames(
            renderer, style, (1_999,), force_warp=True, track=track("ありがとう")
        )

    ebay_width = ruby_band_width(ebay_frames[0])
    kana_width = ruby_band_width(kana_frames[0])
    # e-bay 居中成簇（自然宽度），ありがとう 均分铺满八字正文跨度。
    assert ebay_width < 250
    assert kana_width > 350
    assert ebay_width < kana_width - 150


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_next_line_ruby_is_not_cached_at_previous_line_end(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("笑", 1_000), TimingChar(" ", 1_900)],
                end_ms=2_000,
            ),
            TimingLine(chars=[TimingChar("笑", 2_000)], end_ms=2_500),
        ],
        rubies=[
            RubyAnnotation(
                kanji="笑",
                reading="わら",
                pos_start_ms=1_000,
                pos_end_ms=1_500,
            ),
            RubyAnnotation(
                kanji="笑",
                reading="わら",
                pos_start_ms=2_000,
                pos_end_ms=2_100,
            ),
        ],
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            track,
            _g1_style(dual_line_layout=False),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )

    # Each source ruby belongs to exactly one line.  The second ruby starts at
    # the first line's exclusive end and must not be cached against both lines.
    assert configured["cached_rubies"] == 2


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_overlapping_next_line_rubies_are_not_cached_on_previous_line(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("私", 16_000),
                    TimingChar("を", 16_600),
                    TimingChar(" ", 16_900),
                    TimingChar("私", 17_200),
                    TimingChar("た", 17_800),
                    TimingChar("ら", 18_200),
                    TimingChar("し", 18_500),
                    TimingChar("め", 18_600),
                    TimingChar("て", 19_000),
                    TimingChar("よ", 19_200),
                ],
                end_ms=20_300,
            ),
            TimingLine(
                chars=[
                    TimingChar("ど", 18_550),
                    TimingChar("の", 18_700),
                    TimingChar("私", 18_870),
                    TimingChar("も", 19_460),
                    TimingChar("私", 20_020),
                    TimingChar("よ", 21_030),
                ],
                end_ms=21_440,
            ),
        ],
        rubies=[
            RubyAnnotation("私", "わたし", pos_start_ms=16_000, pos_end_ms=16_600),
            RubyAnnotation("私", "わたし", pos_start_ms=17_200, pos_end_ms=17_800),
            RubyAnnotation("私", "わたし", pos_start_ms=18_870, pos_end_ms=19_460),
            RubyAnnotation("私", "わたし", pos_start_ms=20_020, pos_end_ms=21_030),
        ],
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(
            track,
            _g1_style(),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )

    assert configured["cached_rubies"] == 4


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_space_width_does_not_include_outline(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 0),
                    TimingChar(" ", 500),
                    TimingChar("A", 1_000),
                ],
                end_ms=1_500,
            )
        ]
    )
    style = _g1_style(
        font_family="Times New Roman",
        font_family_latin="Times New Roman",
        font_size_px=100,
        space_width_percent=20,
        stroke_width_px=15,
        stroke2_enabled=False,
        decoration_kind="none",
        base_color="#FFFFFFFF",
        fill_color="#FFFFFFFF",
        stroke_color="#FFFFFFFF",
        dual_line_layout=False,
    )
    painter = _render_painter_oracle(style, track=track)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (750,), force_warp=True, track=track
        )

    painter_bounds = _payload_alpha_bounds(painter)
    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_width = painter_bounds[2] - painter_bounds[0] + 1
    gpu_width = gpu_bounds[2] - gpu_bounds[0] + 1
    assert abs(gpu_width - painter_width) <= 6, (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    "direction_changes",
    [{}, {"right_to_left": True}, {"vertical": True}],
)
def test_gpu_g4_shared_timing_span_uses_painter_resolved_intervals(
    monkeypatch,
    direction_changes: dict[str, object],
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    span = {
        "source_span_start_ms": 0,
        "source_span_end_ms": 3_000,
        "source_span_count": 3,
    }
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("W", 0, source_span_index=0, **span),
                    TimingChar(" ", 1_000, source_span_index=1, **span),
                    TimingChar("M", 2_000, source_span_index=2, **span),
                ],
                end_ms=3_000,
            )
        ]
    )
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF")
    )
    style = _g1_style(
        font_family="Times New Roman",
        font_family_latin="Times New Roman",
        font_size_px=82,
        dual_line_layout=False,
        line_horizontal_layout="center",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=before, after=after),
        **direction_changes,
    )
    from krok_helper.subtitle_render.engine.painter import (
        resolved_char_intervals_for_line,
    )

    intervals = resolved_char_intervals_for_line(track.lines[0], style)
    if style.vertical:
        assert intervals == [(0, 1_000), (1_000, 2_000), (2_000, 3_000)]
    else:
        assert intervals != [(0, 1_000), (1_000, 2_000), (2_000, 3_000)]
    timestamps = tuple(
        sorted(
            {
                0,
                500,
                intervals[0][1] - 1,
                intervals[0][1] + 1,
                intervals[1][1] - 1,
                intervals[1][1] + 1,
                2_999,
            }
        )
    )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    def blue_progress(payload: bytes) -> int:
        return sum(
            max(int(payload[index + 2]) - int(payload[index]), 0)
            for index in range(0, len(payload), 4)
        )

    gpu_full = blue_progress(gpu[-1])
    painter_full = blue_progress(painter[-1])
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_ratio = blue_progress(gpu_frame) / gpu_full
        painter_ratio = blue_progress(painter_frame) / painter_full
        assert abs(gpu_ratio - painter_ratio) <= 0.06, (
            direction_changes,
            t_ms,
            intervals,
            gpu_ratio,
            painter_ratio,
        )
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(
            _payload_alpha_bounds(gpu[-1]),
            _payload_alpha_bounds(painter[-1]),
        )
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("mode", ["prefix", "replacement", "inline"])
@pytest.mark.parametrize(
    "direction_changes",
    [{}, {"right_to_left": True}, {"vertical": True}],
)
def test_gpu_g4_guide_symbols_follow_painter_vector_glyphs(
    monkeypatch,
    mode: str,
    direction_changes: dict[str, object],
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    symbol = GuideSymbol(
        path_commands=(
            ("M", 100.0, 0.0),
            ("L", 500.0, -820.0),
            ("L", 900.0, 0.0),
            ("Z",),
        ),
        duration_ms=400,
        count=2,
        role_labels=("lead", None),
        replacement_prefix=(("3", "2") if mode == "replacement" else ()),
    )
    if mode == "prefix":
        line = TimingLine(
            chars=[TimingChar(" ", 1_200)],
            end_ms=1_600,
            guide_symbol=symbol,
        )
        timestamps = (400, 600, 800, 1_000, 1_599)
    elif mode == "replacement":
        line = TimingLine(
            chars=[
                TimingChar("3", 400),
                TimingChar("2", 800),
                TimingChar(" ", 1_200),
            ],
            end_ms=1_600,
            guide_symbol=symbol,
        )
        timestamps = (400, 600, 800, 1_000, 1_599)
    else:
        line = TimingLine(
            chars=[TimingChar("*", 400, role_label="lead")],
            end_ms=800,
            inline_guide_symbols={0: replace(symbol, count=1)},
        )
        timestamps = (400, 600, 799)
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    after = KaraokeColorState(text=PaintFill(mode="solid", color="#FF2040FF"))
    role_before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFE020"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    role_after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF8040FF"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=80,
        dual_line_layout=False,
        line_horizontal_layout="center",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=before, after=after),
        custom_style_schemes={
            "lead": SubtitleStyleScheme(
                font_size_px=80,
                karaoke_colors=KaraokeColors(
                    before=role_before,
                    after=role_after,
                ),
            )
        },
        **direction_changes,
    )
    track = TimingTrack(lines=[line])
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    def blue_progress(payload: bytes) -> int:
        return sum(
            max(int(payload[index + 2]) - int(payload[index]), 0)
            for index in range(0, len(payload), 4)
        )

    gpu_full = blue_progress(gpu[-1])
    painter_full = blue_progress(painter[-1])
    assert gpu_full > 0 and painter_full > 0
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_ratio = blue_progress(gpu_frame) / gpu_full
        painter_ratio = blue_progress(painter_frame) / painter_full
        assert abs(gpu_ratio - painter_ratio) <= 0.06, (
            mode,
            direction_changes,
            t_ms,
            gpu_ratio,
            painter_ratio,
        )
    if not style.vertical:
        def role_after_pixels(payload: bytes) -> int:
            return sum(
                payload[index] > 90
                and payload[index + 2] > 180
                and payload[index + 3] > 0
                for index in range(0, len(payload), 4)
            )

        assert role_after_pixels(gpu[-1]) > 0
        assert role_after_pixels(painter[-1]) > 0
    gpu_bounds = _payload_alpha_bounds(gpu[-1])
    painter_bounds = _payload_alpha_bounds(painter[-1])
    if not style.vertical and mode in {"prefix", "replacement"}:
        # DirectWrite and QPainter use different origin bearings for a generated
        # prefix vector followed only by whitespace.  Compare its extent and
        # vertical placement; progression/color parity above remains exact.
        gpu_extent = (
            gpu_bounds[2] - gpu_bounds[0],
            gpu_bounds[3] - gpu_bounds[1],
        )
        painter_extent = (
            painter_bounds[2] - painter_bounds[0],
            painter_bounds[3] - painter_bounds[1],
        )
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(gpu_extent, painter_extent)
        ), (mode, direction_changes, gpu_bounds, painter_bounds)
        assert abs(gpu_bounds[1] - painter_bounds[1]) <= 12
    else:
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                gpu_bounds,
                painter_bounds,
            )
        ), (mode, direction_changes, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_right_aligned_vector_guide_keeps_right_margin(monkeypatch) -> None:
    """Right-aligned rows carrying SVG guides must anchor the full layout box.

    回归闸：GPU 曾用「源正文锚点盒」替换整行边界做右对齐，坐标系少算一个
    导唱符 advance，导致靠右行越过错右余白、直接溢出画布（SVG 导唱符 +
    无字体角色的行才会触发）。修复后两条后端都按完整布局盒（含导唱符
    单元格）对齐，右缘回到 W − 右余白。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    symbol = GuideSymbol(
        path_commands=(
            ("M", 100.0, 0.0),
            ("L", 500.0, -820.0),
            ("L", 900.0, 0.0),
            ("Z",),
        ),
        duration_ms=400,
        count=1,
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("短", 0), TimingChar("い", 700)],
                end_ms=2_000,
            ),
            TimingLine(
                chars=[TimingChar("何", 2_000), TimingChar("度", 2_600)],
                end_ms=3_400,
                guide_symbol=symbol,
            ),
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_y_position="bottom",
        horizontal_margin_px=90,
        decoration_kind="none",
    )
    timestamps = (2_400, 3_200)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    # 90 px 余白按 1080 参考高度授权，360 画布上应为 30 px；
    # +8 容纳描边墨水越过布局盒的部分。
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert painter_bounds[2] <= 640 - 30 + 8, (t_ms, painter_bounds)
        assert abs(gpu_bounds[2] - painter_bounds[2]) <= 12, (
            t_ms,
            gpu_bounds,
            painter_bounds,
        )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_detailed_svg_guide_symbol_configures_within_budget(monkeypatch) -> None:
    """精细 SVG（数千轮廓命令）× 多行导唱符必须在 configure 超时预算内完成。

    Schema 2 之前每个导唱字符内嵌整份轮廓且逐字符重建 D2D geometry，
    3000 命令 × 200 行的 configure 实测超过 50 秒（产品超时 30 秒），
    表现为「GPU 渲染错误回退 CPU、CPU 也几乎不渲染」。
    """
    import time

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    commands = tuple(
        ("C", float(i % 40) * 12.0, -6.0, float(i % 40) * 12.0 + 4.0, -18.0,
         float(i % 40) * 12.0 + 8.0, -12.0)
        for i in range(3_000)
    )
    base_symbol = GuideSymbol(
        path_commands=commands,
        duration_ms=400,
        count=2,
        replacement_prefix=("h", "h"),
        role_labels=(None, None),
    )
    # 批量替换的真实形态：每行 duration/角色各异，但共享同一份轮廓。
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("h", row * 3_000),
                    TimingChar("h", row * 3_000 + 600),
                ],
                end_ms=row * 3_000 + 2_600,
                guide_symbol=replace(
                    base_symbol,
                    duration_ms=300 + row,
                    role_labels=("lead", None) if row % 2 else (None, None),
                ),
            )
            for row in range(60)
        ]
    )
    style = _g1_style(
        font_size_px=64,
        stroke_width_px=3,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
    )
    painter_frame = _render_painter_oracle(style, t_ms=5_000, track=track)
    assert _alpha_count(painter_frame) > 0

    started = time.perf_counter()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        _, gpu_frames = _render_g1_frames(
            renderer,
            style,
            (5_000,),
            force_warp=True,
            track=track,
        )
    elapsed = time.perf_counter() - started
    assert _alpha_count(gpu_frames[0]) > 0
    assert elapsed < 10.0, f"configure+render took {elapsed:.1f}s; outline dedup regressed"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("effect", ["char_fade", "char_drip", "spin_flip", "utopia"])
@pytest.mark.parametrize("images", ["before_only", "both", "after_only", "same_image"])
@pytest.mark.parametrize("same_start", [False, True])
def test_qpainter_bitmap_image_states_and_alpha_match_existing_gpu(
    monkeypatch, tmp_path: Path, effect, images, same_start
) -> None:
    """The unchanged Direct2D bitmap phase/alpha path is the reference."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    paths = []
    for name, color in [("before", QColor(255, 0, 0, 128)),
                        ("after", QColor(0, 0, 255, 128))]:
        path = tmp_path / (name + ".png")
        image = QImage(48, 48, QImage.Format.Format_RGBA8888)
        image.fill(color)
        assert image.save(str(path))
        paths.append(str(path))
    symbol = GuideSymbol(
        kind="bitmap", bitmap_no_decor=True,
        bitmap_before_path=paths[0] if images != "after_only" else None,
        bitmap_after_path=(
            paths[0] if images == "same_image"
            else paths[1] if images != "before_only" else None
        ),
    )
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("\uFFFC", 2000, vector_glyph=symbol),
               TimingChar("a", 2000 if same_start else 3000), TimingChar("b", 3500)],
        end_ms=4000,
    )])
    style = _g1_style(
        font_size_px=48, decoration_kind="none", stroke_width_px=0,
        stroke2_enabled=False, dual_line_layout=False,
        line_lead_in_ms=1000, line_tail_ms=1000,
        entry_anim=effect, entry_lead_ms=1000,
        exit_anim=effect, exit_fade_ms=600, karaoke_anim="none",
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(color="#FFFFFFFF")),
            after=KaraokeColorState(text=PaintFill(color="#FFFFFFFF")),
        ),
    )
    timestamps = (1000, 1125, 1250, 1400, 1700, 2000, 2250, 2750,
                  3200, 3500, 3875, 4400, 4525, 4675, 4900)
    painter_frames = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu_frames = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    def image_states(frame):
        pixels = np.frombuffer(frame, dtype=np.uint8).reshape(-1, 4)
        states = []
        for channel, other in [(0, 2), (2, 0)]:
            mask = ((pixels[:, channel] > 240) & (pixels[:, 1] < 16)
                    & (pixels[:, other] < 16) & (pixels[:, 3] > 0))
            alpha = pixels[mask, 3]
            states.append((int(alpha.max()) if alpha.size else 0,
                           int(alpha.astype(np.uint32).sum())))
        return states

    for t_ms, painter, gpu in zip(timestamps, painter_frames, gpu_frames):
        expected = image_states(gpu)
        actual = image_states(painter)
        assert [value[0] for value in actual] == pytest.approx(
            [value[0] for value in expected], abs=3
        ), (effect, images, t_ms, actual, expected)
        expected_total = sum(value[1] for value in expected)
        actual_total = sum(value[1] for value in actual)
        if expected_total > 0 and actual_total > 0:
            assert actual[1][1] / actual_total == pytest.approx(
                expected[1][1] / expected_total, abs=0.05
            ), (effect, images, t_ms, actual, expected)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_bitmap_guide_symbol_renders_during_utopia_exit(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    image_path = tmp_path / "avatar.png"
    avatar = QImage(24, 18, QImage.Format.Format_RGBA8888)
    avatar.fill(QColor(255, 0, 0, 255))
    assert avatar.save(str(image_path))
    symbol = GuideSymbol(
        kind="bitmap",
        bitmap_before_path=str(image_path),
        bitmap_zoom_percent=120,
        bitmap_no_decor=True,
        bitmap_margin_right_px=6,
        duration_ms=0,
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("\uFFFC", 1_000, vector_glyph=symbol),
                    TimingChar("何", 1_000),
                    TimingChar("度", 1_600),
                ],
                end_ms=2_400,
            )
        ],
        rubies=[
            RubyAnnotation("何度", "なんど", pos_start_ms=1_000, pos_end_ms=2_400)
        ],
    )
    transparent = PaintFill(mode="solid", color="#00000000")
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=48,
        dual_line_layout=False,
        line_horizontal_layout="center",
        stroke_width_px=0,
        stroke2_enabled=False,
        # 本测试专测动图导唱符的 utopia 退场；Ruby 描边钉 0 让逐对净空
        # 恒为 0，避免无字体 offscreen 下回退字体的负 side bearing 把
        # CPU/GPU 的行锚点漂移推过容差（真实字体下假名净空本就为 0）。
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        decoration_kind="none",
        exit_anim="utopia",
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(
                text=PaintFill(mode="solid", color="#FFFFFFFF"),
                stroke=transparent,
                shadow=transparent,
            ),
            after=KaraokeColorState(text=PaintFill(mode="solid", color="#FF2040FF")),
        ),
    )
    timestamps = (1_200, 1_900)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    def red_pixels(payload: bytes) -> int:
        return sum(
            payload[index] > 200
            and payload[index + 1] < 80
            and payload[index + 2] < 80
            and payload[index + 3] > 80
            for index in range(0, len(payload), 4)
        )

    def red_bounds(payload: bytes) -> tuple[int, int, int, int]:
        xs: list[int] = []
        ys: list[int] = []
        width = 640
        for offset in range(0, len(payload), 4):
            if (
                payload[offset] > 200
                and payload[offset + 1] < 80
                and payload[offset + 2] < 80
                and payload[offset + 3] > 80
            ):
                pixel = offset // 4
                xs.append(pixel % width)
                ys.append(pixel // width)
        assert xs and ys
        return min(xs), min(ys), max(xs), max(ys)

    assert red_pixels(painter[0]) > 200
    assert red_pixels(gpu[0]) > 200
    gpu_red_bounds = red_bounds(gpu[0])
    painter_red_bounds = red_bounds(painter[0])
    assert abs(gpu_red_bounds[0] - painter_red_bounds[0]) <= 16
    assert abs(gpu_red_bounds[3] - painter_red_bounds[3]) <= 8
    assert red_pixels(painter[1]) > 0
    assert red_pixels(gpu[1]) > 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("resource_cache", [True, False])
def test_gpu_gif_guide_frames_survive_cross_config_resource_cache(
    monkeypatch, resource_cache: bool
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "1" if resource_cache else "0")
    gif_path = Path(__file__).parent / "data" / "guide_anim_3frames.gif"
    symbol = GuideSymbol(
        name="anim",
        kind="bitmap",
        bitmap_before_path=str(gif_path),
        bitmap_after_path=str(gif_path),
        duration_ms=400,
        count=1,
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(" ", 1000), TimingChar("GPU", 1100)],
                end_ms=1600,
                inline_guide_symbols={0: symbol},
            )
        ]
    )
    style = _g1_style(
        font_size_px=48,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first_configured, first_frames = _render_g1_frames(
            renderer, style, (1050, 1150), force_warp=True, track=track
        )
        second_configured, second_frames = _render_g1_frames(
            renderer,
            replace(style, viewport_offset_x=1),
            (1050, 1150),
            force_warp=True,
            track=track,
        )

    assert first_configured["image_cache_misses"] == 1
    assert first_configured["image_cache_hits"] >= 1
    assert second_configured["image_cache_misses"] == (0 if resource_cache else 1)
    assert second_configured["image_cache_hits"] >= 1
    assert (second_configured["image_build_ms"] == 0.0) is resource_cache
    assert second_configured["image_cache_size"] == 1
    assert second_configured["image_cache_capacity"] == (
        64 if resource_cache else 0
    )
    # Both the cold and reused entry must retain the animated frame sequence.
    assert first_frames[0] != first_frames[1]
    assert second_frames[0] != second_frames[1]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_vertical_title_remains_in_screen_coordinates(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        meta=TimingTrackMeta(title="Vertical", artist="Title"),
        lines=[TimingLine(chars=[TimingChar("Later", 4_000)], end_ms=5_000)],
    )
    title = TitleOverlay(
        enabled=True,
        text_template="{title} / {artist}",
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=42,
        fill=PaintFill(mode="solid", color="#40FF60"),
        stroke=PaintFill(mode="solid", color="#102010"),
        stroke_width_px=2,
        anchor="top_left",
        align="left",
        offset_x=41,
        offset_y=33,
        show_mode="head",
        duration_ms=2_000,
        fade_in_ms=0,
        fade_out_ms=0,
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        vertical=True,
        title_overlays=[title],
    )
    painter = _render_painter_oracle(style, t_ms=1_000, track=track)
    flat_style = replace(style, vertical=False)
    flat_painter = _render_painter_oracle(flat_style, t_ms=1_000, track=track)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_000,), force_warp=True, track=track
        )
        _, flat_gpu = _render_g1_frames(
            renderer, flat_style, (1_000,), force_warp=True, track=track
        )
    assert painter == flat_painter
    assert gpu[0] == flat_gpu[0]
    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 24
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


def _payload_core_pixels(
    payload: bytes,
    rgb: tuple[int, int, int],
    width: int = 640,
    height: int = 360,
) -> set[tuple[int, int]]:
    """Opaque pixels exactly equal to ``rgb`` — the interior of one flat layer."""
    red, green, blue = rgb
    found: set[tuple[int, int]] = set()
    for y in range(height):
        row = y * width * 4
        for x in range(width):
            index = row + x * 4
            if (
                payload[index] == red
                and payload[index + 1] == green
                and payload[index + 2] == blue
                and payload[index + 3] == 255
            ):
                found.add((x, y))
    return found


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_title_overlay_draws_below_lyrics(monkeypatch) -> None:
    """标题的 compositeOrder 最小：重叠处歌词压住标题，与 Painter 同口径。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    text = "あいうえおかきくけこ"
    meta = TimingTrackMeta(title="曲名", artist="歌手")
    track = TimingTrack(
        meta=meta,
        lines=[TimingLine(chars=[TimingChar(ch, 0) for ch in text], end_ms=30_000)],
    )
    # 歌词远在时间轴后段的同构轨，用来单独量出标题自己的覆盖范围。
    offscreen_track = TimingTrack(
        meta=meta,
        lines=[
            TimingLine(
                chars=[TimingChar(ch, 60_000) for ch in text], end_ms=70_000
            )
        ],
    )
    lyrics_style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        stroke_width_px=0,
        stroke2_enabled=False,
        stroke2_width_px=0,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(mode="solid", color="#FF0000")),
            after=KaraokeColorState(text=PaintFill(mode="solid", color="#FF0000")),
        ),
    )
    schemes = dict(lyrics_style.custom_style_schemes)
    schemes["标题"] = replace(
        schemes["标题"],
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=80,
        stroke_width_px=0,
        stroke2_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        glow_concentration_level=-1,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(mode="solid", color="#0000FF"))
        ),
    )
    style = replace(
        lyrics_style,
        custom_style_schemes=schemes,
        title_overlays=[TitleOverlay(
            enabled=True,
            # 显式 anchor/offset 生效，把标题抬到与歌词重叠的位置。
            layout_index=None,
            text_template=text,
            show_mode="head",
            head_offset_ms=0,
            duration_ms=30_000,
            fade_in_ms=0,
            fade_out_ms=0,
            anchor="bottom_left",
            offset_x=0,
            offset_y=20,
        )],
    )

    titleless = replace(
        style, title_overlays=[replace(style.title_overlays[0], enabled=False)])

    # 三帧全部由 sidecar 自己光栅化，才能直接比核心像素集合——跨后端比会被
    # DirectWrite 与 Qt 的抗锯齿差异淹没（同一几何下红/蓝核心只重合几百像素）。
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, lyrics_frames = _render_g1_frames(
            renderer, titleless, (500,), force_warp=True, track=track
        )
        _, title_frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=offscreen_track
        )
        _, both_frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )

    overlap = _payload_core_pixels(
        lyrics_frames[0], (255, 0, 0)
    ) & _payload_core_pixels(title_frames[0], (0, 0, 255))
    assert overlap, "测试几何失效：标题与歌词没有互相覆盖的核心像素"
    still_lyrics = _payload_core_pixels(both_frames[0], (255, 0, 0))
    assert overlap <= still_lyrics, sorted(overlap - still_lyrics)[:16]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_vertical_inline_role_styles_follow_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def role_scheme(color: str, size: int) -> SubtitleStyleScheme:
        state = KaraokeColorState(text=PaintFill(mode="solid", color=color))
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=size,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=KaraokeColors(before=state, after=state),
        )

    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 0, role_label="large"),
                    TimingChar("漢", 500, role_label="small"),
                    TimingChar("B", 1_000, role_label="large"),
                ],
                end_ms=1_500,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=60,
        vertical=True,
        dual_line_layout=False,
        line_y_position="center",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        custom_style_schemes={
            "large": role_scheme("#FF2020", 76),
            "small": role_scheme("#20FF40", 46),
        },
    )
    plain_track = replace(
        track,
        lines=[
            replace(
                track.lines[0],
                chars=[replace(ch, role_label=None) for ch in track.lines[0].chars],
            )
        ],
    )
    painter = _render_painter_oracle(style, t_ms=1_499, track=track)
    plain_painter = _render_painter_oracle(style, t_ms=1_499, track=plain_track)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_499,), force_warp=True, track=track
        )
        _, plain_gpu = _render_g1_frames(
            renderer, style, (1_499,), force_warp=True, track=plain_track
        )
    assert painter == plain_painter
    assert gpu[0] == plain_gpu[0]
    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_rtl_inline_roles_and_volume_signal_follow_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("W", 4_000, role_label="red"),
                    TimingChar("i", 4_200, role_label="green"),
                    TimingChar("M", 4_400, role_label="red"),
                ],
                end_ms=5_000,
            )
        ]
    )

    def role_scheme(color: str, size: int) -> SubtitleStyleScheme:
        state = KaraokeColorState(text=PaintFill(mode="solid", color=color))
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=size,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=KaraokeColors(before=state, after=state),
        )

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        right_to_left=True,
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=500,
        line_tail_ms=500,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        custom_style_schemes={
            "red": role_scheme("#FF2020", 74),
            "green": role_scheme("#20FF40", 48),
        },
        lit_enabled=True,
        lit_style="volume",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_stroke_width=2,
        volume_size=42,
        volume_column_width=12,
        volume_column_count=4,
        volume_column_spacing=3,
    )
    timestamps = (500, 2_500, 4_500)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (t_ms, gpu_bounds, painter_bounds, configured)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_rtl_vertical_combination_follows_vertical_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("縦", 0),
                    TimingChar("書", 500),
                    TimingChar("き", 1_000),
                ],
                end_ms=1_500,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        vertical=True,
        right_to_left=True,
        dual_line_layout=False,
        line_y_position="center",
        decoration_kind="glow",
        glow_before_radius_px=7,
        glow_after_radius_px=7,
        glow_concentration_level=1,
    )
    timestamps = (250, 750, 1_499)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    for gpu_frame, painter_frame in zip(gpu, painter):
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        )
    for index in range(len(timestamps)):
        assert abs(
            sum(gpu[index][3::4]) / sum(gpu[-1][3::4])
            - sum(painter[index][3::4]) / sum(painter[-1][3::4])
        ) <= 0.09


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("direction_changes", [{"vertical": True}, {"right_to_left": True}])
@pytest.mark.parametrize(
    "entry_anim,exit_anim",
    [("fade", "fade"), ("slide_in", "slide_out"), ("rise", "rise")],
)
def test_gpu_g4_directional_basic_line_animations_follow_painter(
    monkeypatch,
    direction_changes: dict[str, object],
    entry_anim: str,
    exit_anim: str,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("動", 1_000), TimingChar("画", 1_500)],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=3_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        dual_line_layout=False,
        line_horizontal_layout="center",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        entry_anim=entry_anim,
        entry_lead_ms=1_000,
        exit_anim=exit_anim,
        exit_fade_ms=1_000,
        **direction_changes,
    )
    timestamps = (500, 1_000, 2_500)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    for index in (0, 2):
        assert abs(
            sum(gpu[index][3::4]) / sum(gpu[1][3::4])
            - sum(painter[index][3::4]) / sum(painter[1][3::4])
        ) <= 0.08
        gpu_bounds = _payload_alpha_bounds(gpu[index])
        painter_bounds = _payload_alpha_bounds(painter[index])
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (direction_changes, entry_anim, index, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("direction_changes", [{"vertical": True}, {"right_to_left": True}])
@pytest.mark.parametrize("animation", ["char_fade", "spin_flip", "utopia"])
def test_gpu_g4_directional_character_animations_follow_painter(
    monkeypatch,
    direction_changes: dict[str, object],
    animation: str,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 1_000),
                    TimingChar("漢", 1_300),
                    TimingChar("字", 1_600),
                    TimingChar("B", 1_900),
                ],
                end_ms=2_100,
                display_start_override_ms=0,
                display_end_override_ms=3_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        dual_line_layout=False,
        line_horizontal_layout="center",
        stroke_width_px=2,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        glow_concentration_level=1,
        entry_anim=animation,
        entry_lead_ms=1_000,
        exit_anim=animation,
        exit_fade_ms=1_000,
        **direction_changes,
    )
    timestamps = (250, 750, 1_500, 2_500)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    gpu_full = sum(gpu[2][3::4])
    painter_full = sum(painter[2][3::4])
    assert gpu_full > 0 and painter_full > 0
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_alpha = sum(gpu_frame[3::4])
        painter_alpha = sum(painter_frame[3::4])
        assert abs(gpu_alpha / gpu_full - painter_alpha / painter_full) <= 0.16
        if gpu_alpha == 0 or painter_alpha == 0:
            assert gpu_alpha == painter_alpha == 0
            continue
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 20
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (direction_changes, animation, t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_cross_page_placement_window_follows_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("OLD-A", 0)],
                end_ms=500,
                display_start_override_ms=0,
                display_end_override_ms=1_000,
            ),
            TimingLine(
                chars=[TimingChar("OLD-B", 0)],
                end_ms=500,
                display_start_override_ms=0,
                display_end_override_ms=1_000,
            ),
            TimingLine(
                chars=[TimingChar("NEW-A", 800)],
                end_ms=1_300,
                display_start_override_ms=800,
                display_end_override_ms=2_000,
            ),
            TimingLine(
                chars=[TimingChar("NEW-B", 800)],
                end_ms=1_300,
                display_start_override_ms=800,
                display_end_override_ms=2_000,
            ),
        ],
        page_plan=TrackPagePlan(
            [TrackSection([TrackPage(2, "default"), TrackPage(2, "default")])]
        ),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=48,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_y_position="bottom",
        line_y_margin_px=40,
        line_gap_px=20,
        line_lead_in_ms=0,
        line_tail_ms=0,
        entry_anim="none",
        exit_anim="none",
    )
    timestamps = (900, 1_200)
    painter = [
        _render_painter_oracle(
            style, t_ms=t_ms, track=track, width=1280, height=720
        )
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=True,
            track=track,
            width=1280,
            height=720,
        )

    painter_bounds = [
        _payload_alpha_bounds(frame, width=1280, height=720)
        for frame in painter
    ]
    gpu_bounds = [
        _payload_alpha_bounds(frame, width=1280, height=720)
        for frame in gpu
    ]
    for actual, expected in zip(gpu_bounds, painter_bounds):
        assert all(
            abs(gpu_value - painter_value) <= 24
            for gpu_value, painter_value in zip(actual, expected)
        ), (actual, expected)
    # The older page is gone at 1200 ms, but the shifted new page must keep the
    # same vertical position until its own display window ends.
    assert abs(painter_bounds[1][1] - painter_bounds[0][1]) <= 2
    assert abs(gpu_bounds[1][1] - gpu_bounds[0][1]) <= 2


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_per_row_offsets_and_alignments_follow_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def singer_scheme(color: str) -> SubtitleStyleScheme:
        state = KaraokeColorState(text=PaintFill(mode="solid", color=color))
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=62,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=KaraokeColors(before=state, after=state),
        )

    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(ch, 0) for ch in "LEFT"],
                end_ms=1_000,
                singer_id=1,
            ),
            TimingLine(
                chars=[TimingChar(ch, 0) for ch in "RIGHT"],
                end_ms=1_000,
                singer_id=2,
            ),
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=62,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="per_row",
        line_alignments=["left", "right"],
        line_y_position="center",
        line_gap_px=26,
        row1_align="left",
        row1_offset_x=57,
        row1_offset_y=-18,
        row2_align="right",
        row2_offset_x=-73,
        row2_offset_y=24,
        singer_style_overrides={
            1: singer_scheme("#FF2020"),
            2: singer_scheme("#20FF40"),
        },
    )
    painter = _render_painter_oracle(style, t_ms=500, track=track)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )

    def color_bounds(payload: bytes, *, green: bool) -> tuple[int, int, int, int]:
        points: list[tuple[int, int]] = []
        for index in range(0, len(payload), 4):
            red, value_green, _blue, alpha = payload[index : index + 4]
            matches = value_green > red + 80 if green else red > value_green + 80
            if alpha > 0 and matches:
                pixel = index // 4
                points.append((pixel % 640, pixel // 640))
        assert points
        return (
            min(x for x, _ in points),
            min(y for _, y in points),
            max(x for x, _ in points),
            max(y for _, y in points),
        )

    for green in (False, True):
        gpu_bounds = color_bounds(gpu[0], green=green)
        painter_bounds = color_bounds(painter, green=green)
        assert all(
            abs(actual - expected) <= 8
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (green, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_per_row_alignment_includes_volume_signal_union(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=60,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="per_row",
        row1_align="left",
        row1_offset_x=43,
        row1_offset_y=-16,
        line_lead_in_ms=500,
        line_tail_ms=500,
        lit_enabled=True,
        lit_style="volume",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_stroke_width=2,
        volume_size=42,
        volume_column_width=12,
        volume_column_count=4,
        volume_column_spacing=3,
    )
    timestamps = (500, 2_500, 3_999)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    for gpu_frame, painter_frame in zip(gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        # union 锚定两端精确一致（native dx == Painter text_x）；残余 ±14px
        # 是 DWrite 与 Qt 的首字形轴承差（native 行内墨迹左界 ~+12px），
        # 与信号几何无关——柱间间隔由
        # test_gpu_g4_volume_column_ink_gaps_follow_painter 单独钉住。
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (gpu_bounds, painter_bounds)


def test_gpu_g5_volume_bars_follow_char_exit_animations_painter(monkeypatch) -> None:
    # 柱体逐字入退场动画两端同口径：char_fade 交错淡出与 utopia 逐柱飞行
    # 都由 d2d_backend_render 的 barAnimationAt 镜像 Painter 的
    # volume_bar_transition_states；alpha 包络对齐即几何/透明度一致。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1_000), TimingChar("詞", 1_400)],
                end_ms=2_000,
            )
        ]
    )
    for exit_anim in ("char_fade", "utopia"):
        style = _g1_style(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=64,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
            dual_line_layout=False,
            line_horizontal_layout="center",
            line_lead_in_ms=0,
            line_tail_ms=1_000,
            exit_anim=exit_anim,
            exit_fade_ms=600,
            volume_enabled=True,
            volume_duration_ms=1_500,
            volume_waiting_time_ms=0,
            volume_time_offset_ms=0,
            volume_size=36,
            volume_column_width=10,
            volume_column_count=4,
            volume_column_spacing=2,
        )
        timestamps = (1_200, 1_600, 2_600)
        painter = [
            _render_painter_oracle(style, t_ms=t_ms, track=track)
            for t_ms in timestamps
        ]
        with NativeRendererProcess(
            _renderer_path(), response_timeout_s=15.0
        ) as renderer:
            _, gpu = _render_g1_frames(
                renderer, style, timestamps, force_warp=True, track=track
            )
        for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
            gpu_bounds = _payload_alpha_bounds(gpu_frame)
            painter_bounds = _payload_alpha_bounds(painter_frame)
            assert all(
                abs(actual - expected) <= 14
                for actual, expected in zip(gpu_bounds, painter_bounds)
            ), (exit_anim, t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_volume_auto_decorations_follow_painter(monkeypatch) -> None:
    # auto 外观模式柱体走主文字装饰管线（渐变填充/描边/发光/整字放大），
    # native 端镜像 _draw_volume_decorated_group：alpha 包络逐帧对齐。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1_000), TimingChar("詞", 1_400)],
                end_ms=2_000,
            )
        ]
    )
    for decoration, karaoke in (("glow", "zoom_pulse"), ("shadow", "inherit")):
        style = _g1_style(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=64,
            stroke_width_px=4,
            stroke2_enabled=True,
            stroke2_width_px=2,
            decoration_kind=decoration,
            glow_radius_px=6,
            glow_before_radius_px=6,
            glow_after_radius_px=6,
            base_color="#FFFFFF",
            fill_color="#FF2030",
            karaoke_anim=karaoke,
            dual_line_layout=False,
            line_horizontal_layout="center",
            line_lead_in_ms=0,
            line_tail_ms=1_000,
            volume_enabled=True,
            volume_appearance_mode="auto",
            volume_duration_ms=1_500,
            volume_waiting_time_ms=0,
            volume_time_offset_ms=0,
            volume_flash_times=0,
            volume_size=36,
            volume_column_spacing=2,
        )
        timestamps = (600, 1_200, 1_800)
        painter = [
            _render_painter_oracle(style, t_ms=t_ms, track=track)
            for t_ms in timestamps
        ]
        with NativeRendererProcess(
            _renderer_path(), response_timeout_s=15.0
        ) as renderer:
            _, gpu = _render_g1_frames(
                renderer, style, timestamps, force_warp=True, track=track
            )
        for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
            gpu_bounds = _payload_alpha_bounds(gpu_frame)
            painter_bounds = _payload_alpha_bounds(painter_frame)
            assert all(
                abs(actual - expected) <= 14
                for actual, expected in zip(gpu_bounds, painter_bounds)
            ), (decoration, karaoke, t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_volume_auto_decorations_follow_first_role_painter(monkeypatch) -> None:
    # 装饰源取段首行第一个角色：角色配色（含渐变）驱动柱体，native 端取
    # 第一个有几何字符的样式，两端 alpha 包络对齐。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 1_000, role_label="主"),
                    TimingChar("詞", 1_400),
                ],
                end_ms=2_000,
            )
        ]
    )

    def role_state(color: str) -> KaraokeColorState:
        return KaraokeColorState(text=PaintFill(mode="solid", color=color))

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=4,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_radius_px=6,
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        base_color="#FFFFFF",
        fill_color="#FF2030",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=1_000,
        volume_enabled=True,
        volume_appearance_mode="auto",
        volume_duration_ms=1_500,
        volume_waiting_time_ms=0,
        volume_time_offset_ms=0,
        volume_flash_times=0,
        volume_size=36,
        volume_column_spacing=2,
        custom_style_schemes={
            "主": SubtitleStyleScheme(
                font_family="Meiryo",
                font_family_latin="Meiryo",
                font_size_px=64,
                stroke_width_px=0,
                decoration_kind="none",
                karaoke_colors=KaraokeColors(
                    before=role_state("#40FFFF"),
                    after=role_state("#FFFF40"),
                ),
            ),
        },
    )
    timestamps = (600, 1_200)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_volume_auto_first_char_without_role_matches_painter(
    monkeypatch,
) -> None:
    # 首字符口径的两端对齐（2026-10 修复回归）：行首字符无角色、行中才有
    # 角色方案——native 端旧实现要求 styleIndex>=0 会跳过无角色字符、错跟
    # 后续「主」方案（已唱柱呈黄 #FFFF40，与 Painter 的全局红 #FF2030 通道
    # 距离 ~223）；修复后两端都用行样式，柱体填充逐通道一致。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 1_000),
                    TimingChar("詞", 1_400, role_label="主"),
                ],
                end_ms=2_000,
            )
        ]
    )

    def role_state(color: str) -> KaraokeColorState:
        return KaraokeColorState(text=PaintFill(mode="solid", color=color))

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        # 无描边/无装饰（_g1_style 默认 glow 的 shadow 色 #00FF40 会盖住柱
        # 体采样点）：本测试只验证装饰源的填充色选择，柱体即纯填充。
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        base_color="#FFFFFF",
        fill_color="#FF2030",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=1_000,
        volume_enabled=True,
        volume_appearance_mode="auto",
        volume_duration_ms=1_500,
        volume_waiting_time_ms=0,
        volume_time_offset_ms=0,
        volume_flash_times=0,
        volume_size=36,
        volume_column_spacing=2,
        custom_style_schemes={
            "主": SubtitleStyleScheme(
                font_family="Meiryo",
                font_family_latin="Meiryo",
                font_size_px=64,
                stroke_width_px=0,
                decoration_kind="none",
                karaoke_colors=KaraokeColors(
                    before=role_state("#40FFFF"),
                    after=role_state("#FFFF40"),
                ),
            ),
        },
    )
    timestamps = (600, 1_200)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    def _channel_distance(a: bytes, b: bytes, x: int, y: int) -> int:
        offset = (y * 640 + x) * 4
        return max(
            abs(a[offset + i] - b[offset + i]) for i in range(3)
        )

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        # 柱组左缘 = 全帧最左墨迹；其所在列的墨迹行取中点为采样行。
        leftmost = min(
            x
            for x in range(640)
            for y in range(0, 360, 4)
            if painter_frame[(y * 640 + x) * 4 + 3] > 60
        )
        rows = [
            y
            for y in range(360)
            if painter_frame[(y * 640 + leftmost) * 4 + 3] > 60
        ]
        sample_y = (min(rows) + max(rows)) // 2
        x = leftmost + 2
        assert _channel_distance(gpu_frame, painter_frame, x, sample_y) <= 45, (
            t_ms,
            tuple(gpu_frame[(sample_y * 640 + x) * 4 : (sample_y * 640 + x) * 4 + 3]),
            tuple(painter_frame[(sample_y * 640 + x) * 4 : (sample_y * 640 + x) * 4 + 3]),
        )
        # 两端一致地错也不允许：Painter 自身必须是全局红（非「主」的
        # 黄/青系）——t=1200 时全部柱已唱完（elapsed ≥ duration）。
        pixel = painter_frame[(sample_y * 640 + x) * 4 : (sample_y * 640 + x) * 4 + 3]
        if t_ms == 1_200:
            assert pixel[0] > 150 and pixel[2] < 110, tuple(pixel)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_volume_gradient_band_matches_painter(monkeypatch) -> None:
    # 「真一组」渐变带跨端对齐：auto 档横向渐变下柱组与正文共用同一条
    # 带——柱组左缘取渐变 0%（红端）、柱组右缘未走完渐变（非蓝端），
    # 且柱带两端像素与 Painter 逐通道一致（native configure 把第一角色
    # 跨度左缘拓宽到柱左缘 + 柱画刷取并集跨度，镜像 Painter 的
    # fill_band_rect / apply_signal_band_left）。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1_000), TimingChar("詞", 1_400)],
                end_ms=2_000,
            )
        ]
    )
    gradient_fill = PaintFill(
        mode="gradient_horizontal",
        gradient_stops=((0, "#FF0000"), (100, "#0000FF")),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        base_color="#FFFFFF",
        fill_color="#FF2030",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=1_000,
        volume_enabled=True,
        volume_appearance_mode="auto",
        volume_duration_ms=1_500,
        volume_waiting_time_ms=0,
        volume_time_offset_ms=0,
        volume_flash_times=0,
        volume_size=36,
        volume_column_spacing=2,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=gradient_fill),
            after=KaraokeColorState(text=gradient_fill),
        ),
    )
    t_ms = 900
    painter_frame = _render_painter_oracle(style, t_ms=t_ms, track=track)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, (gpu_frame,) = _render_g1_frames(
            renderer, style, (t_ms,), force_warp=True, track=track
        )

    def _channel_distance(a: bytes, b: bytes, x: int, y: int) -> int:
        offset = (y * 640 + x) * 4
        return max(
            abs(a[offset + i] - b[offset + i]) for i in range(3)
        )

    # 柱组左缘 = 全帧最左墨迹；其所在列的墨迹行取中点为采样行。
    leftmost = min(
        x
        for x in range(640)
        for y in range(0, 360, 4)
        if painter_frame[(y * 640 + x) * 4 + 3] > 60
    )
    rows = [
        y
        for y in range(360)
        if painter_frame[(y * 640 + leftmost) * 4 + 3] > 60
    ]
    sample_y = (min(rows) + max(rows)) // 2
    from krok_helper.subtitle_render.engine.render.elements.signal import (
        volume_signal_geometry,
        volume_style,
    )

    geometry = volume_signal_geometry(volume_style(style))
    bar_right = leftmost + int(geometry.group_width) - 2
    for x in (leftmost + 1, bar_right):
        gpu_pixel = gpu_frame[(sample_y * 640 + x) * 4 : (sample_y * 640 + x) * 4 + 3]
        painter_pixel = painter_frame[
            (sample_y * 640 + x) * 4 : (sample_y * 640 + x) * 4 + 3
        ]
        assert _channel_distance(gpu_frame, painter_frame, x, sample_y) <= 45, (
            x,
            tuple(gpu_pixel),
            tuple(painter_pixel),
        )
    head = painter_frame[
        (sample_y * 640 + leftmost + 1) * 4 : (sample_y * 640 + leftmost + 1) * 4 + 3
    ]
    tail = painter_frame[
        (sample_y * 640 + bar_right) * 4 : (sample_y * 640 + bar_right) * 4 + 3
    ]
    # 柱左 = 红端；柱右未走完渐变（非蓝端）——BUG2 的柱内自走 0→100%
    # 症状在两端都不允许复现。
    assert head[0] > 150 and head[2] < 110, tuple(head)
    assert tail[2] < 150, tuple(tail)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_volume_role_decorations_follow_named_scheme_painter(
    monkeypatch,
) -> None:
    # role 外观档（复用配色方案）：装饰源 = 指定方案（副），不随所在行
    # 第一个角色（主）。native 端经 scene 级 volumeDecorStyle（gpu_scene_
    # projection 按名解析），与 Painter 的 appearance_role_source 同口径，
    # alpha 包络逐帧对齐。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 1_000, role_label="主"),
                    TimingChar("詞", 1_400),
                ],
                end_ms=2_000,
            )
        ]
    )

    def role_state(color: str) -> KaraokeColorState:
        return KaraokeColorState(text=PaintFill(mode="solid", color=color))

    def scheme(before: str, after: str) -> SubtitleStyleScheme:
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=64,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=KaraokeColors(
                before=role_state(before),
                after=role_state(after),
            ),
        )

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=4,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_radius_px=6,
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        base_color="#FFFFFF",
        fill_color="#FF2030",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=1_000,
        volume_enabled=True,
        volume_appearance_mode="role",
        volume_role_name="副",
        volume_duration_ms=1_500,
        volume_waiting_time_ms=0,
        volume_time_offset_ms=0,
        volume_flash_times=0,
        volume_size=36,
        volume_column_spacing=2,
        custom_style_schemes={
            "主": scheme("#40FFFF", "#FFFF40"),
            "副": scheme("#FF40FF", "#40FF40"),
        },
    )
    timestamps = (600, 1_200)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_volume_role_does_not_leak_into_lit_auto_painter(
    monkeypatch,
) -> None:
    # 双模块同开的装饰源独立性：音量柱 role 档选「青」（红系柱体），
    # 指示灯 auto 档仍取所在行配色（无角色 → 行样式，绿系灯体）。修复前
    # native 的灯装饰源借用柱体的 role 方案（auto 档沿用 barDecor），
    # 灯被染成柱体方案的颜色——绿系像素计数两端显著分歧。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1_000), TimingChar("詞", 1_400)],
                end_ms=2_000,
            )
        ]
    )

    def role_state(color: str) -> KaraokeColorState:
        return KaraokeColorState(text=PaintFill(mode="solid", color=color))

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        base_color="#FFFFFF",
        fill_color="#20FF50",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=1_000,
        volume_enabled=True,
        volume_appearance_mode="role",
        volume_role_name="青",
        volume_duration_ms=1_500,
        volume_waiting_time_ms=0,
        volume_time_offset_ms=0,
        volume_flash_times=0,
        lit_enabled=True,
        lit_style="circle",
        signals_duration_ms=1_500,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_transition_mode="fade",
        custom_style_schemes={
            "青": SubtitleStyleScheme(
                font_family="Meiryo",
                font_family_latin="Meiryo",
                font_size_px=64,
                stroke_width_px=0,
                decoration_kind="none",
                karaoke_colors=KaraokeColors(
                    before=role_state("#FF20FF"),
                    after=role_state("#FF2050"),
                ),
            ),
        },
    )
    timestamps = (700, 1_400)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    def green_pixels(payload: bytes) -> int:
        return sum(
            payload[index + 1] > payload[index] + 40
            and payload[index + 1] > payload[index + 2] + 40
            and payload[index + 3] > 16
            for index in range(0, len(payload), 4)
        )

    def red_pixels(payload: bytes) -> int:
        return sum(
            payload[index] > payload[index + 1] + 40
            and payload[index] > payload[index + 2] + 40
            and payload[index + 3] > 16
            for index in range(0, len(payload), 4)
        )

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (t_ms, gpu_bounds, painter_bounds)
        # 柱体按「青」方案渲染（红系像素两端都有），灯体不被串染成柱色
        # （绿系像素 = 文字走字后 + 灯体，两端计数一致）。
        gpu_green = green_pixels(gpu_frame)
        painter_green = green_pixels(painter_frame)
        assert painter_green > 500, (t_ms, painter_green)
        assert abs(gpu_green / painter_green - 1.0) <= 0.15, (
            t_ms,
            gpu_green,
            painter_green,
        )
        assert red_pixels(gpu_frame) > 500, t_ms
        assert abs(
            red_pixels(gpu_frame) / red_pixels(painter_frame) - 1.0
        ) <= 0.15, (t_ms, red_pixels(gpu_frame), red_pixels(painter_frame))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_lit_role_decorations_follow_named_scheme_painter(
    monkeypatch,
) -> None:
    # 指示灯 role 外观档：装饰源 = 「标题」方案（不被任何字符引用也能
    # 选用），native 端经 scene.litDecorStyle 与 Painter 对齐；悬空名回退
    # auto 口径（第一个角色）两端同样一致。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 1_000, role_label="主"),
                    TimingChar("詞", 1_400),
                ],
                end_ms=2_000,
            )
        ]
    )

    def role_state(color: str) -> KaraokeColorState:
        return KaraokeColorState(text=PaintFill(mode="solid", color=color))

    def scheme(after: str) -> SubtitleStyleScheme:
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=64,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=KaraokeColors(
                before=role_state("#FFFFFF"),
                after=role_state(after),
            ),
        )

    base = dict(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=4,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_radius_px=6,
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=1_000,
        lit_enabled=True,
        lit_style="circle",
        signals_duration_ms=1_500,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_transition_mode="fade",
        custom_style_schemes={
            "主": scheme("#40FFFF"),
            "标题": scheme("#FF40FF"),
        },
    )
    timestamps = (700, 1_400)
    for mode, name in (("role", "标题"), ("role", "无此方案")):
        style = _g1_style(
            lit_appearance_mode=mode,
            lit_role_name=name,
            **base,
        )
        painter = [
            _render_painter_oracle(style, t_ms=t_ms, track=track)
            for t_ms in timestamps
        ]
        with NativeRendererProcess(
            _renderer_path(), response_timeout_s=15.0
        ) as renderer:
            _, gpu = _render_g1_frames(
                renderer, style, timestamps, force_warp=True, track=track
            )
        for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
            gpu_bounds = _payload_alpha_bounds(gpu_frame)
            painter_bounds = _payload_alpha_bounds(painter_frame)
            assert all(
                abs(actual - expected) <= 14
                for actual, expected in zip(gpu_bounds, painter_bounds)
            ), (mode, name, t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_signal_effects_enter_with_long_display_line(monkeypatch) -> None:
    # 所在行显示时长超过特效时长时，特效随行一并入场（显示窗起点即可
    # 见，初始满灯/初帧柱体），动画时间轴锚点不变；native 与 Painter
    # 逐帧对齐。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("A", 6_000)], end_ms=8_000)
        ]
    )
    base = dict(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=8_000,
        line_tail_ms=0,
        entry_anim="none",
        exit_anim="none",
        section_head_anim="none",
        lit_appearance_mode="custom",
        lit_number=4,
        lit_size=34,
        lit_stroke_width=2,
        lit_shadow=False,
        lit_transition_mode="none",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
    )
    for lit_style, enabled in (("circle", True), ("volume", True)):
        style = _g1_style(
            lit_enabled=enabled,
            lit_style=lit_style,
            volume_enabled=(lit_style == "volume"),
            volume_duration_ms=4_000,
            volume_waiting_time_ms=0,
            volume_time_offset_ms=0,
            volume_flash_times=0,
            **{k: v for k, v in base.items()
               if k not in {"lit_transition_mode", "signals_duration_ms"}
               or lit_style == "circle"},
        )
        # 显示窗 [−2000, 8000)，动画窗 [2000, 6000)。
        timestamps = (1_000, 2_500, 3_300, 6_100)
        painter = [
            _render_painter_oracle(style, t_ms=t_ms, track=track)
            for t_ms in timestamps
        ]
        with NativeRendererProcess(
            _renderer_path(), response_timeout_s=15.0
        ) as renderer:
            _, gpu = _render_g1_frames(
                renderer, style, timestamps, force_warp=True, track=track
            )
        for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
            gpu_bounds = _payload_alpha_bounds(gpu_frame)
            painter_bounds = _payload_alpha_bounds(painter_frame)
            assert all(
                abs(actual - expected) <= 20
                for actual, expected in zip(gpu_bounds, painter_bounds)
            ), (lit_style, t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_lit_auto_decorations_follow_painter(monkeypatch) -> None:
    # auto 外观模式指示灯走主文字装饰管线（全程走字后配色/二重描边/发光/
    # 阴影/整字放大），native 端镜像 _draw_lit_decorated_group：alpha 包络
    # 逐帧对齐。含熄灭灯淡出中段帧（转场 alpha 逐灯整体合成）。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1_000), TimingChar("詞", 1_400)],
                end_ms=2_000,
            )
        ]
    )
    # 三档：glow+zoom_pulse（默认 125%）、glow+zoom_pulse 峰值 200%
    # （2026-11 开放后指示灯 auto 装饰的 pulse_peak 镜像）、shadow+inherit。
    for decoration, karaoke, peak_pct in (
        ("glow", "zoom_pulse", 125),
        ("glow", "zoom_pulse", 200),
        ("shadow", "inherit", 125),
    ):
        style = _g1_style(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=64,
            stroke_width_px=4,
            stroke2_enabled=True,
            stroke2_width_px=2,
            decoration_kind=decoration,
            glow_radius_px=6,
            glow_before_radius_px=6,
            glow_after_radius_px=6,
            base_color="#FFFFFF",
            fill_color="#FF2030",
            karaoke_anim=karaoke,
            dual_line_layout=False,
            line_horizontal_layout="center",
            line_lead_in_ms=1_500,
            line_tail_ms=1_000,
            lit_enabled=True,
            lit_style="circle",
            lit_number=4,
            signals_duration_ms=1_500,
            lit_waiting_time_ms=0,
            lit_time_offset_ms=0,
            lit_transition_mode="fade",
        )
        style = replace(style, zoom_pulse_peak_pct=peak_pct)
        timestamps = (300, 600, 900)
        painter = [
            _render_painter_oracle(style, t_ms=t_ms, track=track)
            for t_ms in timestamps
        ]
        with NativeRendererProcess(
            _renderer_path(), response_timeout_s=15.0
        ) as renderer:
            _, gpu = _render_g1_frames(
                renderer, style, timestamps, force_warp=True, track=track
            )
        for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
            gpu_bounds = _payload_alpha_bounds(gpu_frame)
            painter_bounds = _payload_alpha_bounds(painter_frame)
            assert all(
                abs(actual - expected) <= 14
                for actual, expected in zip(gpu_bounds, painter_bounds)
            ), (
                decoration, karaoke, peak_pct, t_ms,
                gpu_bounds, painter_bounds,
            )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g5_lit_auto_entry_sync_and_exit_independent_painter(monkeypatch) -> None:
    # auto 档灯组跟随行入场动画、退场不跟随（独立悬浮模块靠自身倒计时
    # 转场淡出）：入场淡变帧两端逐帧对齐（native 灯组把入场透明度并进
    # 组级图层、变换保留入场分量）；退场淡变帧 fade/none 的差异区只允许
    # 覆盖文字带——若 native 把行级退场透明度/位移泄漏给灯组，差异区
    # 上沿会越过文字顶伸进灯带。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1_000), TimingChar("詞", 1_400)],
                end_ms=2_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=4,
        stroke2_enabled=True,
        stroke2_width_px=2,
        decoration_kind="glow",
        glow_radius_px=6,
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        base_color="#FFFFFF",
        fill_color="#FF2030",
        karaoke_anim="inherit",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=2_500,
        line_tail_ms=1_500,
        entry_anim="fade",
        section_head_anim="fade",
        entry_lead_ms=1_200,
        exit_anim="fade",
        exit_fade_ms=800,
        lit_enabled=True,
        lit_style="circle",
        lit_number=4,
        signals_duration_ms=5_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=2_000,
        lit_transition_mode="none",
    )

    def _style_variant(**changes) -> Style:
        return _g1_style(
            **{
                **{k: v for k, v in style.__dict__.items()
                   if k in Style.__dataclass_fields__},
                **changes,
            }
        )

    def _alpha_diff_top(a: bytes, b: bytes) -> int:
        top: int | None = None
        for y in range(360):
            row = y * 640 * 4
            for x in range(640):
                if a[row + x * 4 + 3] != b[row + x * 4 + 3]:
                    top = y
                    break
            if top is not None:
                break
        assert top is not None, "fade/none 两帧应存在差异"
        return top

    entry_none_style = _style_variant(
        entry_anim="none", section_head_anim="none"
    )
    exit_none_style = _style_variant(exit_anim="none")
    # 信号窗 [−2000, 3500)：t=100 入场淡变中段（灯组跟随正文淡入）、
    # t=2800 行退场淡变中段且灯组仍在倒计时（退场不跟随）。
    t_entry, t_exit = 100, 2_800
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu_frames = _render_g1_frames(
            renderer,
            style,
            (t_entry, t_exit),
            force_warp=True,
            track=track,
        )
        _, gpu_entry_none = _render_g1_frames(
            renderer, entry_none_style, (t_entry,), force_warp=True, track=track
        )
        _, gpu_exit_none = _render_g1_frames(
            renderer, exit_none_style, (t_exit,), force_warp=True, track=track
        )
    # 入场：两端逐帧对齐（灯组随行淡入）。fade/none 的差异区必须伸进
    # 灯带（差异上沿 ≈ 灯带顶部）且两端一致——若 native 没把入场透明度
    # 乘给灯组，其差异区上沿会停在文字顶。
    painter_entry = _render_painter_oracle(style, t_ms=t_entry, track=track)
    painter_entry_none = _render_painter_oracle(
        entry_none_style, t_ms=t_entry, track=track
    )
    assert all(
        abs(actual - expected) <= 14
        for actual, expected in zip(
            _payload_alpha_bounds(gpu_frames[0]),
            _payload_alpha_bounds(painter_entry),
        )
    )
    painter_entry_top = _alpha_diff_top(painter_entry, painter_entry_none)
    gpu_entry_top = _alpha_diff_top(gpu_frames[0], gpu_entry_none[0])
    assert abs(gpu_entry_top - painter_entry_top) <= 6, (
        gpu_entry_top,
        painter_entry_top,
    )
    # 退场：fade/none 差异区只允许覆盖文字带；若 native 把行级退场
    # 透明度泄漏给灯组，差异区上沿会越过文字顶、伸进灯带。
    painter_exit = _render_painter_oracle(style, t_ms=t_exit, track=track)
    painter_exit_none = _render_painter_oracle(
        exit_none_style, t_ms=t_exit, track=track
    )
    painter_top = _alpha_diff_top(painter_exit, painter_exit_none)
    gpu_top = _alpha_diff_top(gpu_frames[1], gpu_exit_none[0])
    assert gpu_top >= painter_top - 6, (gpu_top, painter_top)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_volume_column_ink_gaps_follow_painter(monkeypatch) -> None:
    """相邻柱的墨迹间隔必须与 Painter 同口径（pitch 含 2×stroke 预留）。

    柱间可见间隔 = column_spacing + 2×(stroke_extent − stroke/2)。Painter 与
    native 的 pitch 公式一旦分歧（native 漏掉每列 2×stroke 预留时间隔会缩
    到 spacing − stroke），整体 bounds 对比会被文本宽度差异抵消，只有逐柱
    间隔能钉住几何回归。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=60,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="per_row",
        row1_align="left",
        row1_offset_x=43,
        line_lead_in_ms=500,
        line_tail_ms=500,
        lit_enabled=True,
        lit_style="volume",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_stroke_width=2,
        volume_size=42,
        volume_column_width=12,
        volume_column_count=4,
        volume_column_spacing=3,
        volume_offset_y=-120,
        volume_flash_duration_ratio=0.0,
    )

    def column_gaps(frame: bytes) -> list[int]:
        # 把柱整体抬到文字墨迹上方，柱带内的水平扫描线只穿柱。默认
        # ratio=3 时最短柱只有 size/3，逐行扫柱带、取恰好 4 段墨迹的行。
        left, top, _, _ = _payload_alpha_bounds(frame)
        stride = 640 * 4
        candidates: list[list[int]] = []
        for y in range(top, top + 46):
            row = y * stride
            runs: list[tuple[int, int]] = []
            run_start: int | None = None
            for x in range(640):
                ink = frame[row + x * 4 + 3] > 16
                if ink and run_start is None:
                    run_start = x
                elif not ink and run_start is not None:
                    runs.append((run_start, x))
                    run_start = None
            if run_start is not None:
                runs.append((run_start, 640))
            if len(runs) == 4 and runs[3][1] - runs[0][0] < 120:
                candidates.append(
                    [runs[i + 1][0] - runs[i][1] for i in range(3)]
                )
        assert candidates, "no scanline crosses exactly the 4 volume columns"
        mid = candidates[len(candidates) // 2]
        return mid

    timestamps = (3_500,)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    for gpu_frame, painter_frame in zip(gpu, painter):
        gpu_gaps = column_gaps(gpu_frame)
        painter_gaps = column_gaps(painter_frame)
        assert all(
            abs(actual - expected) <= 1
            for actual, expected in zip(gpu_gaps, painter_gaps)
        ), (gpu_gaps, painter_gaps)
        # Painter 口径的期望间隔 ≈ spacing + 2×(stroke − stroke/2) = 3+2 = 5。
        assert all(3 <= gap <= 7 for gap in painter_gaps), painter_gaps


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_lit_image_mode_follows_painter(monkeypatch, tmp_path) -> None:
    """形状灯「图片」模式：native 用共享位图缓存 contain 绘制，与 Painter
    同口径（含缺图回退圆形）。红素材两端都必须画出来。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtGui import QColor, QImage

    sprite = QImage(24, 16, QImage.Format.Format_ARGB32)
    sprite.fill(QColor("#FF0000"))
    sprite_path = str(tmp_path / "lamp.png")
    assert sprite.save(sprite_path)

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)]
    )

    def image_style(path: str) -> Style:
        return _g1_style(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=64,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
            dual_line_layout=False,
            line_horizontal_layout="center",
            line_lead_in_ms=500,
            line_tail_ms=500,
            entry_anim="none",
            lit_enabled=True,
            lit_appearance_mode="custom",
            lit_style="image",
            lit_image_path=path,
            lit_number=3,
            lit_size=34,
            lit_offset_x=-24,
            lit_offset_y=-16,
            lit_stroke_color="#00FF00",
            lit_stroke_width=3,
            lit_shadow=True,
            signals_duration_ms=4_000,
        )

    def red_pixels(frame: bytes) -> int:
        return sum(
            frame[index] > 200
            and frame[index + 1] < 80
            and frame[index + 2] < 80
            and frame[index + 3] > 32
            for index in range(0, len(frame), 4)
        )

    timestamps = (2_000,)
    painter = [
        _render_painter_oracle(image_style(sprite_path), t_ms=t, track=track)
        for t in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, image_style(sprite_path), timestamps, force_warp=True, track=track
        )
        _, gpu_fallback = _render_g1_frames(
            renderer, image_style(""), timestamps, force_warp=True, track=track
        )
    painter_fallback = [
        _render_painter_oracle(image_style(""), t_ms=t, track=track)
        for t in timestamps
    ]

    assert red_pixels(painter[0]) >= 200
    assert red_pixels(gpu[0]) >= 200
    assert all(
        abs(actual - expected) <= 14
        for actual, expected in zip(
            _payload_alpha_bounds(gpu[0]),
            _payload_alpha_bounds(painter[0]),
        )
    )
    # 缺图回退圆形：无红色像素，两端 bounds 仍一致。
    assert red_pixels(gpu_fallback[0]) == 0
    assert red_pixels(painter_fallback[0]) == 0
    assert all(
        abs(actual - expected) <= 14
        for actual, expected in zip(
            _payload_alpha_bounds(gpu_fallback[0]),
            _payload_alpha_bounds(painter_fallback[0]),
        )
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_volume_signal_follows_line_entry_fade(monkeypatch) -> None:
    """音量柱随段首行入场淡入：两端同乘行入退场动画透明度（GPU 行级
    OpacityLayer / Painter line_animation_state），入场中段帧的总 alpha
    比例必须一致，否则一端柱体会比另一端早亮。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=60,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=500,
        line_tail_ms=500,
        entry_anim="fade",
        entry_lead_ms=1_000,
        lit_enabled=True,
        lit_style="volume",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_stroke_width=2,
        volume_size=42,
        volume_column_width=12,
        volume_column_count=4,
        volume_column_spacing=3,
        volume_flash_duration_ratio=0.0,
    )
    timestamps = (200, 400, 2_500)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    gpu_total = [sum(frame[3::4]) for frame in gpu]
    painter_total = [sum(frame[3::4]) for frame in painter]
    assert gpu_total[-1] > 0 and painter_total[-1] > 0
    for index in range(len(timestamps) - 1):
        gpu_ratio = gpu_total[index] / gpu_total[-1]
        painter_ratio = painter_total[index] / painter_total[-1]
        assert abs(gpu_ratio - painter_ratio) <= 0.1, (
            timestamps[index],
            gpu_ratio,
            painter_ratio,
        )
        # ease_out 曲线在尾段很接近 1（0.9→0.99），只有前段帧能证明淡入生效。
        assert painter_ratio < 0.9, painter_ratio
    for gpu_frame, painter_frame in zip(gpu, painter):
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_line_layout_override_geometry_and_ruby_follow_painter(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("漢", 0), TimingChar("字", 1_000)],
                end_ms=2_000,
                layout_index=1,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="漢字",
                reading="かんじ",
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    layout = LyricsLayout(
        name="GPU layout",
        line_y_position="top",
        line_y_margin_px=34,
        line_gap_px=21,
        smart_horizontal="none",
        horizontal_margin_px=71,
        line_alignments=["right"],
        letter_spacing_px=11,
        allow_biting=True,
        ruby_interval_px=14,
        ruby_alignment="center",
        ruby_gap_px=9,
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=68,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=28,
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_alignments=["left", "right"],
        line_y_position="bottom",
        line_y_margin_px=80,
        layouts=[layout],
    )
    timestamps = (500, 1_500)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    for gpu_frame, painter_frame in zip(gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 10
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_line_layout_space_width_override_follows_painter(monkeypatch) -> None:
    """布局级空格宽度：D2D 与 Painter 同语义，且布局覆盖优先于全局值。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("A", 0), TimingChar(" ", 500), TimingChar("A", 1_000)],
                end_ms=1_500,
                layout_index=1,
            )
        ],
    )
    layout = LyricsLayout(
        name="GPU space",
        line_alignments=["center"],
        smart_horizontal="none",
        space_width_percent=80,
    )
    base = _g1_style(
        font_family="Times New Roman",
        font_family_latin="Times New Roman",
        font_size_px=100,
        space_width_percent=20,
        stroke_width_px=15,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
    )
    style = replace(base, layouts=[layout])

    painter_override = _render_painter_oracle(style, track=track)
    painter_global = _render_painter_oracle(base, track=track)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(renderer, style, (750,), force_warp=True, track=track)

    override_bounds = _payload_alpha_bounds(painter_override)
    global_bounds = _payload_alpha_bounds(painter_global)
    assert (
        override_bounds[2] - override_bounds[0] > global_bounds[2] - global_bounds[0] + 30
    ), (override_bounds, global_bounds)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    assert all(
        abs(actual - expected) <= 10
        for actual, expected in zip(gpu_bounds, override_bounds)
    ), (gpu_bounds, override_bounds)

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("LEFT", 1_000)], end_ms=2_000),
            TimingLine(chars=[TimingChar("R", 1_500)], end_ms=2_500),
        ]
    )
    style = _g1_style(
        layout_semantics="n3_1074",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=52,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_alignments=["left", "right"],
        smart_horizontal="equal_margins",
        horizontal_margin_px=24,
        line_lead_in_ms=1_000,
        line_tail_ms=500,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_600,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_600, track=track)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_title_space_width_follows_referenced_layout(monkeypatch) -> None:
    """标题的空格宽度也归布局：D2D 必须消费标题载荷里的布局值。

    回归：布局页把空格宽度写入布局后，标题 IR 不带该字段，D2D 用
    ``sourceStyle``（全局 Style）当底，标题空格宽度对 GPU 完全不生效。
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def style_for(space_percent: int):
        layout = LyricsLayout(
            name=f"标题布局 {space_percent}",
            space_width_percent=space_percent,
            line_y_position="top",
            line_y_margin_px=40,
            line_alignments=["left"],
            horizontal_margin_px=40,
        )
        title = TitleOverlay(
            enabled=True,
            text_template="AB CD",
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=80,
            stroke_width_px=0,
            stroke2_width_px=0,
            decoration_kind="none",
            layout_index=1,
            show_mode="custom",
            custom_windows=[TitleTimeWindow(begin_ms=0, end_ms=2_500)],
        )
        return replace(
            _g1_style(
                font_family="Meiryo",
                font_family_latin="Meiryo",
                font_size_px=80,
                stroke_width_px=0,
                stroke2_enabled=False,
                decoration_kind="none",
                line_y_position="top",
                line_lead_in_ms=0,
                line_tail_ms=0,
                space_width_percent=20,
            ),
            layouts=[layout],
            title_overlays=[title],
        )

    track = TimingTrack(lines=[])
    with NativeRendererProcess(_renderer_path(), response_timeout_s=20.0) as renderer:
        _, frames_narrow = _render_g1_frames(
            renderer, style_for(20), (500,), force_warp=True, track=track
        )
        _, frames_wide = _render_g1_frames(
            renderer, style_for(80), (500,), force_warp=True, track=track
        )

    narrow = _payload_alpha_bounds(frames_narrow[0])
    wide = _payload_alpha_bounds(frames_wide[0])
    assert (wide[2] - wide[0]) > (narrow[2] - narrow[0]) + 20, (narrow, wide)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("smart", ["equal_margins", "center_position"])
def test_gpu_smart_horizontal_applies_without_n3_semantics(monkeypatch, smart) -> None:
    """SmartHorizon 对默认（legacy）工程同样生效。

    布局页的智能水平配置对所有工程开放，而 ``layout_semantics`` 只有导入
    ``.n3proj`` 才会变成 ``n3_1074``——GPU 曾经把整段修正门在 N3 语义里，
    结果默认工程切档位毫无变化。字体取 Meiryo：offscreen 的 Painter 只加载
    Meiryo/Times，请求 Arial 会回退，量出来的行宽与 DirectWrite 对不上。
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("左", 1_000), TimingChar("行", 1_050)],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
            TimingLine(
                chars=[TimingChar("右", 1_500)],
                end_ms=2_500,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=52,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_alignments=["left", "right"],
        smart_horizontal=smart,
        horizontal_margin_px=24,
        line_lead_in_ms=1_000,
        line_tail_ms=500,
    )
    assert style.layout_semantics == "legacy"

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_600,), force_warp=True, track=track
        )
        _, gpu_off = _render_g1_frames(
            renderer,
            replace(style, smart_horizontal="none"),
            (1_600,),
            force_warp=True,
            track=track,
        )
    painter = _render_painter_oracle(style, t_ms=1_600, track=track)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    off_bounds = _payload_alpha_bounds(gpu_off[0])
    painter_bounds = _payload_alpha_bounds(painter)
    # 短行向中央收拢：包围盒必须比「不调整」窄，否则等于没生效。
    assert gpu_bounds[2] - gpu_bounds[0] < (off_bounds[2] - off_bounds[0]) // 2
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("force_bottom", [False, True])
@pytest.mark.parametrize("custom_layout", [False, True])
def test_gpu_single_line_page_uses_natural_alignment_unless_forced(qapp, force_bottom, custom_layout):
    from krok_helper.subtitle_render.domain.models import LyricsLayout
    from krok_helper.subtitle_render.domain.timing import TrackPage, TrackPagePlan, TrackSection
    from krok_helper.subtitle_render.engine.render.render_ir import build_render_ir

    lines = [TimingLine(chars=[TimingChar("AB", 1000 + i * 4000)], end_ms=2000 + i * 4000)
             for i in range(3)]
    track = TimingTrack(lines=lines)
    style = _g1_style(
        font_family="Arial", font_family_latin="Arial", font_size_px=40,
        stroke_width_px=0, stroke2_enabled=False, decoration_kind="none",
        dual_line_layout=True, line_horizontal_layout="asymmetric",
        line_alignments=["left", "right"], line_offsets_x=[17, -29],
        line_y_position="bottom", smart_horizontal="none", horizontal_margin_px=30,
        force_top_bottom_n3=force_bottom, line_lead_in_ms=0, line_tail_ms=0,
    )
    layout_id = "default"
    if custom_layout:
        layout_id = "two-rows"
        style = replace(style, force_top_bottom_n3=not force_bottom, layouts=[LyricsLayout(
            layout_id=layout_id, line_alignments=["left", "right"],
            line_offsets_x=[17, -29], line_y_position="bottom", smart_horizontal="none",
            horizontal_margin_px=30, force_top_bottom_n3=force_bottom,
        )])
        for line in lines:
            line.layout_index = 1
    track.page_plan = TrackPagePlan([TrackSection([
        TrackPage(2, layout_id), TrackPage(1, layout_id),
    ])])
    with NativeRendererProcess(_renderer_path(), response_timeout_s=20) as renderer:
        _, frames = _render_g1_frames(renderer, style, (9500,), force_warp=True,
                                      track=track, realization_enabled=False)
    actual = _payload_alpha_bounds(frames[0])
    painter = _render_painter_oracle(style, t_ms=9500, track=track)
    expected = _payload_alpha_bounds(painter)
    if force_bottom:
        assert actual[0] > 320
    else:
        assert actual[2] < 320
    assert all(abs(a - b) <= 12 for a, b in zip(actual, expected)), (actual, expected)
    ir = build_render_ir(track, style, width=640, height=360, fps=60)
    last = ir["track"]["lines"][-1]
    assert last["lane"] == (1 if force_bottom else 0)
    assert ir["line_layout_table"][last["layout_id"]]["force_top_bottom_n3"] == force_bottom


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_bottom_short_page_takes_alignments_from_the_tail(monkeypatch) -> None:
    """Bottom 锚定的短页取对齐列表末尾几项（N3 ``CalcHorizontalAlignment``）。

    3 行布局 ``[左, 中, 右]`` 只排两行时应是「中 + 右」。native 曾经恒从 0 正序
    取，排出来是「左 + 中」——上行会贴到左余白上。
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("上", 1_000), TimingChar("行", 1_050)],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
            TimingLine(
                chars=[TimingChar("下", 1_500), TimingChar("行", 1_550)],
                end_ms=2_500,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=52,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_alignments=["left", "center", "right"],
        line_y_position="bottom",
        smart_horizontal="none",
        horizontal_margin_px=24,
        line_lead_in_ms=1_000,
        line_tail_ms=500,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_600,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_600, track=track)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    # 上行居中、下行贴右余白 → 整体包围盒不会碰到左余白。
    assert gpu_bounds[0] > 24 + 40
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_n3_smart_horizontal_measures_inline_role_fonts(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("L", 0, role_label="head")],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
            TimingLine(
                chars=[
                    TimingChar("W", 500, role_label="wide"),
                    TimingChar("W", 1_000, role_label="wide"),
                ],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
        ]
    )
    style = _g1_style(
        layout_semantics="n3_1074",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=36,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_alignments=["left", "right"],
        smart_horizontal="equal_margins",
        horizontal_margin_px=24,
        line_lead_in_ms=0,
        line_tail_ms=0,
        custom_style_schemes={
            "head": SubtitleStyleScheme(
                font_family="Arial",
                font_family_latin="Arial",
                font_size_px=84,
                stroke_width_px=0,
            ),
            "wide": SubtitleStyleScheme(
                font_family="Arial",
                font_family_latin="Arial",
                font_size_px=112,
                stroke_width_px=0,
            )
        },
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_500, track=track)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 16
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_n3_center_lane_uses_main_text_anchor_like_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    lines = [
        TimingLine(
            chars=[TimingChar("L", 0)],
            end_ms=500,
            display_start_override_ms=0,
            display_end_override_ms=500,
        ),
        TimingLine(
            chars=[TimingChar("I", 1_000)],
            end_ms=2_000,
            display_start_override_ms=1_000,
            display_end_override_ms=2_000,
        ),
        TimingLine(
            chars=[TimingChar("R", 3_000)],
            end_ms=3_500,
            display_start_override_ms=3_000,
            display_end_override_ms=3_500,
        ),
    ]
    track = TimingTrack(
        lines=lines,
        rubies=[
            RubyAnnotation(
                kanji="I", reading="WWWWWW", pos_start_ms=1_000, pos_end_ms=2_000
            )
        ],
    )
    style = _g1_style(
        layout_semantics="n3_1074",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=60,
        ruby_font_family="Arial",
        ruby_font_family_latin="Arial",
        ruby_font_size_px=60,
        ruby_alignment="center",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_alignments=["left", "center", "right"],
        smart_horizontal="none",
        line_lead_in_ms=0,
        line_tail_ms=0,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_500, track=track)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 16
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_n3_top_margin_ignores_ruby_height_like_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    line = TimingLine(
        chars=[TimingChar("A", 0)],
        end_ms=2_000,
        display_start_override_ms=0,
        display_end_override_ms=2_000,
    )
    track = TimingTrack(
        lines=[line],
        rubies=[
            RubyAnnotation(
                kanji="A",
                reading="WWWW",
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    style = _g1_style(
        layout_semantics="n3_1074",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=64,
        ruby_font_family="Arial",
        ruby_font_family_latin="Arial",
        ruby_font_size_px=42,
        ruby_gap_px=9,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_y_position="top",
        line_y_margin_px=47,
        line_lead_in_ms=0,
        line_tail_ms=0,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_000,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_000, track=track)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 16
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_legacy_top_margin_reserves_ruby_for_rubyless_line_like_painter(
    monkeypatch,
) -> None:
    """legacy 双行置顶：无注音行也保留样式级注音预留，GPU 与 Painter 同网格。"""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    ruby_line = TimingLine(
        chars=[TimingChar("A", 0)],
        end_ms=2_000,
        display_start_override_ms=0,
        display_end_override_ms=2_000,
    )
    plain_line = TimingLine(
        chars=[TimingChar("B", 0)],
        end_ms=2_000,
        display_start_override_ms=0,
        display_end_override_ms=2_000,
    )
    track = TimingTrack(
        lines=[ruby_line, plain_line],
        rubies=[
            RubyAnnotation(
                kanji="A", reading="WWWW", pos_start_ms=0, pos_end_ms=2_000
            )
        ],
    )
    style = _g1_style(
        layout_semantics="legacy",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=64,
        ruby_font_family="Arial",
        ruby_font_family_latin="Arial",
        ruby_font_size_px=42,
        ruby_gap_px=9,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_y_position="top",
        line_y_margin_px=47,
        line_lead_in_ms=0,
        line_tail_ms=0,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        # t=500：页内两行同屏（带注音的上行 + 无注音的下行）。
        _, gpu = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=500, track=track)

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 16
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("initial_interval", [0, 40])
def test_gpu_ruby_interference_mesh_cache_preserves_final_positions(
    initial_interval, monkeypatch,
) -> None:
    """Reused meshes must include the final ruby-interference translation."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(
            chars=[TimingChar("A", 0), TimingChar("B", 1000), TimingChar("C", 2000)],
            end_ms=3000, display_start_override_ms=0, display_end_override_ms=3000,
        )],
        rubies=[RubyAnnotation(
            kanji=char, reading="WWWW", pos_start_ms=start, pos_end_ms=start + 1000,
        ) for char, start in (("A", 0), ("B", 1000), ("C", 2000))],
    )
    style = _g1_style(
        layout_semantics="n3_1074", font_family="Arial", font_family_latin="Arial",
        font_size_px=54, ruby_font_family="Arial", ruby_font_family_latin="Arial",
        ruby_font_size_px=28, ruby_alignment="center", ruby_interval_px=8,
        letter_spacing_px=-70, stroke_width_px=3, stroke2_enabled=True,
        stroke2_width_px=2, ruby_stroke_width_px=2, ruby_stroke2_enabled=False,
        decoration_kind="shadow", dual_line_layout=False,
    )
    def render(renderer, current_style):
        _, frames = _render_g1_frames(
            renderer, current_style, (1500,), force_warp=False, track=track,
            worker_count=2, wait_realizations=True,
        )
        return np.frombuffer(frames[0], dtype=np.uint8).astype(np.int16)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        render(renderer, replace(style, ruby_interval_px=initial_interval))
        reused = render(renderer, style)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        fresh = render(renderer, style)
    delta = np.abs(reused - fresh)
    assert int(delta.max()) <= 2, "Cached meshes retained an old ruby-interference position"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_n3_adjacent_ruby_interference_shifts_following_text(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    line = TimingLine(
        chars=[
            TimingChar("A", 0),
            TimingChar("B", 1_000),
            TimingChar("C", 2_000),
        ],
        end_ms=3_000,
        display_start_override_ms=0,
        display_end_override_ms=3_000,
    )
    track = TimingTrack(
        lines=[line],
        rubies=[
            RubyAnnotation(
                kanji=char,
                reading="WWWW",
                pos_start_ms=start,
                pos_end_ms=start + 1_000,
            )
            # RL keeps @RubyN in declaration order, which need not match the
            # targets' visual order.  Direct2D must sort its interference pass
            # by target position just like Painter does.
            for char, start in (("C", 2_000), ("B", 1_000), ("A", 0))
        ],
    )
    visually_sorted_track = TimingTrack(
        lines=[line],
        rubies=list(reversed(track.rubies)),
    )
    style = _g1_style(
        layout_semantics="n3_1074",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=54,
        ruby_font_family="Arial",
        ruby_font_family_latin="Arial",
        ruby_font_size_px=28,
        ruby_alignment="center",
        ruby_interval_px=8,
        letter_spacing_px=-70,
        stroke_width_px=0,
        stroke2_enabled=False,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_y_position="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_500,), force_warp=True, track=track
        )
        _, visually_sorted_gpu = _render_g1_frames(
            renderer,
            style,
            (1_500,),
            force_warp=True,
            track=visually_sorted_track,
        )
    painter = _render_painter_oracle(style, t_ms=1_500, track=track)

    assert gpu == visually_sorted_gpu
    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 16
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    ("ruby_alignment", "ruby_interval_px", "ruby_gap_px"),
    [
        ("auto", 0, 4),
        ("center", 8, 4),
        ("equal_space", -4, -4),
    ],
)
def test_gpu_g3_ruby_layout_is_bounded_by_painter_oracle(
    monkeypatch,
    ruby_alignment: str,
    ruby_interval_px: int,
    ruby_gap_px: int,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        base_color="#FFFFFF",
        fill_color="#FFFFFF",
        ruby_color="#FF2030",
        ruby_font_size_px=36,
        ruby_gap_px=ruby_gap_px,
        ruby_interval_px=ruby_interval_px,
        ruby_alignment=ruby_alignment,
        ruby_stroke_width_px=3,
        ruby_stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer,
            style,
            (1_000,),
            force_warp=True,
            track=_g3_ruby_track(),
        )
    painter = _render_painter_oracle(style, t_ms=1_000, track=_g3_ruby_track())

    gpu_bounds = _payload_alpha_bounds(gpu[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 5
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.skipif(
    not DARK_SPIRAL_N3PROJ.is_file(),
    reason="Dark Spiral N3 reference project is unavailable",
)
def test_gpu_g3_real_n3_ruby_frame_is_bounded_by_painter_oracle(monkeypatch) -> None:
    """Gate real N3 ruby segmentation while isolating later G3 features."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    project = load_n3proj(DARK_SPIRAL_N3PROJ)
    source_track = load_nicokara_lrc(
        DARK_SPIRAL_N3PROJ.with_name("Dark spiral journey.lrc")
    )
    # ``track.lines`` 含空行（该 LRC 的 lines[3] 就是空行），按可渲染行取第 4 句。
    renderable = [
        item for item in source_track.lines if not item.is_blank and item.chars
    ]
    line = renderable[3]
    line_start_ms = line.chars[0].start_ms
    line_end_ms = line.end_ms or line_start_ms
    track = TimingTrack(
        meta=source_track.meta,
        lines=[line],
        rubies=[
            ruby
            for ruby in source_track.rubies
            if ruby.pos_start_ms < line_end_ms and ruby.pos_end_ms > line_start_ms
        ],
    )

    def solid(fill):
        return replace(fill, mode="solid", gradient_stops=[])

    def solid_state(state):
        return replace(
            state,
            text=solid(state.text),
            stroke=solid(state.stroke),
            stroke2=solid(state.stroke2),
            shadow=solid(state.shadow),
        )

    def solid_colors(colors):
        if colors is None:
            return None  # Keep the ruby palette's inheritance contract.
        return replace(
            colors,
            before=solid_state(colors.before),
            after=solid_state(colors.after),
        )

    # N3 的第 0 套 フォント設定 导入后是一个具名角色方案（不再摊进全局默认），
    # 这条轨是直接从 LRC 拼的、没有角色标签，所以先把它并进来当本轨外观。
    imported_style = style_from_dict(project.project_data["style"])
    imported_style = style_for_role(
        imported_style,
        next(
            name
            for name in imported_style.custom_style_schemes
            if name != TITLE_SCHEME_NAME
        ),
    )
    style = replace(
        imported_style,
        # The reference project's UD font is not installed on every test host.
        # Meiryo keeps DirectWrite and QPainter on the same physical font while
        # retaining the real N3 text, ruby parts, timings, sizes and effects.
        font_family="Meiryo",
        font_family_latin="Meiryo",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        karaoke_colors=solid_colors(imported_style.karaoke_colors),
        ruby_karaoke_colors=solid_colors(imported_style.ruby_karaoke_colors),
        title_overlays=[],
        custom_style_schemes={},
        singer_style_overrides={},
        dual_line_layout=False,
        line_y_position="center",
        line_horizontal_layout="center",
        smart_horizontal="none",
        line_alignments=["center"],
        line_lead_in_ms=0,
        line_tail_ms=0,
        entry_anim="none",
        exit_anim="none",
    )
    t_ms = 24_900
    width, height = 1_920, 1_080
    with NativeRendererProcess(_renderer_path(), response_timeout_s=20.0) as renderer:
        configured, gpu = _render_g1_frames(
            renderer,
            style,
            (t_ms,),
            force_warp=False,
            track=track,
            width=width,
            height=height,
        )
    painter = _render_painter_oracle(
        style,
        t_ms=t_ms,
        track=track,
        width=width,
        height=height,
    )

    assert configured["cached_rubies"] == 5
    gpu_bounds = _payload_alpha_bounds(gpu[0], width, height)
    painter_bounds = _payload_alpha_bounds(painter, width, height)
    # Check the envelope center separately from hinted glyph-ink edges.
    # Meiryo at the imported 700 weight has a measured 12px left-edge delta
    # at 1920px; vertical placement and the center remain within 7px.
    assert abs(
        (gpu_bounds[0] + gpu_bounds[2]) / 2
        - (painter_bounds[0] + painter_bounds[2]) / 2
    ) <= 7
    assert all(
        abs(actual - expected) <= tolerance
        for actual, expected, tolerance in zip(
            gpu_bounds, painter_bounds, (12, 7, 12, 7)
        )
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_singer_override_matches_painter_geometry(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    base = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=54,
        ruby_font_size_px=28,
        ruby_gap_px=4,
        stroke_width_px=2,
        stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
    )
    singer_colors = KaraokeColors(
        before=KaraokeColorState(
            text=PaintFill(mode="solid", color="#00FF40"),
            stroke=PaintFill(mode="solid", color="#101010"),
        ),
        after=KaraokeColorState(
            text=PaintFill(mode="solid", color="#FF2040"),
            stroke=PaintFill(mode="solid", color="#202020"),
        ),
    )
    style = replace(
        base,
        singer_style_overrides={
            1: SubtitleStyleScheme(
                font_family="Meiryo",
                font_family_latin="Meiryo",
                font_size_px=84,
                stroke_width_px=5,
                ruby_font_size_px=42,
                ruby_stroke_width_px=3,
                ruby_gap_px=7,
                karaoke_colors=singer_colors,
                ruby_karaoke_colors=singer_colors,
            )
        },
    )
    track = _g3_singer_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        base_configured, base_frames = _render_g1_frames(
            renderer,
            base,
            (1_000,),
            force_warp=True,
            track=track,
        )
        singer_configured, singer_frames = _render_g1_frames(
            renderer,
            style,
            (1_000,),
            force_warp=True,
            track=track,
        )
    painter = _render_painter_oracle(style, t_ms=1_000, track=track)

    assert singer_configured["cache_misses"] == base_configured["cache_misses"] + 1
    base_bounds = _payload_alpha_bounds(base_frames[0])
    singer_bounds = _payload_alpha_bounds(singer_frames[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert singer_bounds[2] - singer_bounds[0] > base_bounds[2] - base_bounds[0]
    singer_width = singer_bounds[2] - singer_bounds[0]
    painter_width = painter_bounds[2] - painter_bounds[0]
    singer_height = singer_bounds[3] - singer_bounds[1]
    painter_height = painter_bounds[3] - painter_bounds[1]
    assert abs(singer_width - painter_width) <= 3
    assert abs(singer_height - painter_height) <= 12
    assert abs(
        (singer_bounds[0] + singer_bounds[2]) / 2
        - (painter_bounds[0] + painter_bounds[2]) / 2
    ) <= 3
    # DirectWrite's N3 outline origin and Qt's font-engine origin differ for
    # this Meiryo weight; retain N3 geometry while bounding Painter placement.
    assert abs(
        (singer_bounds[1] + singer_bounds[3]) / 2
        - (painter_bounds[1] + painter_bounds[3]) / 2
    ) <= 14
    assert any(
        payload[index + 1] > payload[index] + 40 and payload[index + 3] > 0
        for payload in singer_frames
        for index in range(0, len(payload), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_composites_active_lines_from_multiple_subtitle_sources(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def role_scheme(color: str) -> SubtitleStyleScheme:
        colors = KaraokeColors(
            before=KaraokeColorState(text=PaintFill(mode="solid", color=color)),
            after=KaraokeColorState(text=PaintFill(mode="solid", color=color)),
        )
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=92,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=colors,
        )

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=92,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        custom_style_schemes={
            "primary": role_scheme("#FF2020"),
            "extra": role_scheme("#20FF40"),
        },
    )
    primary = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(ch, 0, role_label="primary") for ch in "WWWW"],
                end_ms=1_000,
            )
        ]
    )
    extra = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(ch, 0, role_label="extra") for ch in "II"],
                end_ms=1_000,
            )
        ]
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (500,),
            force_warp=True,
            track=primary,
            extra_tracks=[extra],
        )
    painter = _render_painter_oracle(
        style,
        t_ms=500,
        track=primary,
        extra_tracks=[extra],
    )

    assert configured["line_count"] == 2
    gpu = frames[0]
    assert any(
        gpu[index] > gpu[index + 1] + 80 and gpu[index + 3] > 0
        for index in range(0, len(gpu), 4)
    )
    assert any(
        gpu[index + 1] > gpu[index] + 80 and gpu[index + 3] > 0
        for index in range(0, len(gpu), 4)
    )
    gpu_bounds = _payload_alpha_bounds(gpu)
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_title_overlay_matches_painter_window_fade_and_anchor(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        meta=TimingTrackMeta(title="星空", artist="歌手"),
        lines=[TimingLine(chars=[TimingChar("尾", 3_000)], end_ms=4_000)],
    )
    title = TitleOverlay(
        enabled=True,
        text_template="{title} / {artist}",
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=48,
        font_weight=700,
        fill=PaintFill(mode="solid", color="#40FF60"),
        stroke=PaintFill(mode="solid", color="#102010"),
        stroke_width_px=3,
        stroke2_width_px=0,
        decoration_kind="shadow",
        shadow=PaintFill(mode="solid", color="#00000000"),
        shadow_offset_x=0,
        shadow_offset_y=0,
        anchor="top_left",
        align="left",
        offset_x=37,
        offset_y=29,
        layout_index=None,
        show_mode="head",
        head_offset_ms=0,
        duration_ms=2_000,
        fade_in_ms=500,
        fade_out_ms=500,
    )
    style = _g1_style(
        line_lead_in_ms=0,
        line_tail_ms=0,
        custom_style_schemes={},
        title_overlays=[title],
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (0, 250, 1_000, 2_001),
            force_warp=True,
            track=track,
        )
    painter = _render_painter_oracle(style, t_ms=1_000, track=track)

    assert configured["line_count"] == 2
    assert _alpha_count(frames[0]) == 0
    assert _alpha_count(frames[3]) == 0
    assert 0 < sum(frames[1][3::4]) < sum(frames[2][3::4])
    gpu_bounds = _payload_alpha_bounds(frames[2])
    painter_bounds = _payload_alpha_bounds(painter)
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)
    assert any(
        frames[2][index + 1] > frames[2][index] + 50
        and frames[2][index + 3] > 0
        for index in range(0, len(frames[2]), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_centered_title_layout_ignores_margins_like_painter(monkeypatch) -> None:
    """居中标题布局不受左右/上下余白影响，GPU 与 Painter 同口径。

    修复前布局方案的余白被投影成标题 centerOffsetX/Y，居中标题整体偏移
    一份余白（N3 SetOneLineX 对 Center 行全宽居中、Middle 忽略上下余白）。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        meta=TimingTrackMeta(title="星空", artist="歌手"),
        lines=[TimingLine(chars=[TimingChar("尾", 3_000)], end_ms=4_000)],
    )
    title = TitleOverlay(
        enabled=True,
        text_template="{title} / {artist}",
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=48,
        font_weight=700,
        fill=PaintFill(mode="solid", color="#40FF60"),
        stroke=PaintFill(mode="solid", color="#102010"),
        stroke_width_px=3,
        stroke2_width_px=0,
        decoration_kind="shadow",
        shadow=PaintFill(mode="solid", color="#00000000"),
        shadow_offset_x=0,
        shadow_offset_y=0,
        layout_index=1,
        show_mode="whole",
        fade_in_ms=0,
        fade_out_ms=0,
    )
    style = _g1_style(
        line_lead_in_ms=0,
        line_tail_ms=0,
        custom_style_schemes={},
        layouts=[
            LyricsLayout(
                name="タイトル中央",
                line_y_position="center",
                line_y_margin_px=60,
                horizontal_margin_px=120,
                line_alignments=["center"],
            )
        ],
        title_overlays=[title],
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _configured, frames = _render_g1_frames(
            renderer,
            style,
            (2_500,),
            force_warp=True,
            track=track,
        )
    painter = _render_painter_oracle(style, t_ms=2_500, track=track)

    gpu_bounds = _payload_alpha_bounds(frames[0])
    painter_bounds = _payload_alpha_bounds(painter)
    # 修复前两个后端的水平中心都 ≈ 320+120、垂直中心都 ≈ 180+60。
    assert abs((gpu_bounds[0] + gpu_bounds[2]) / 2 - 320) <= 8
    assert abs((painter_bounds[0] + painter_bounds[2]) / 2 - 320) <= 8
    assert abs((gpu_bounds[1] + gpu_bounds[3]) / 2 - 180) <= 12
    assert abs((painter_bounds[1] + painter_bounds[3]) / 2 - 180) <= 12
    assert all(
        abs(actual - expected) <= 12
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("anchor", ["top_left", "center", "bottom_left"])
def test_gpu_g3_multiline_title_role_styles_match_painter(monkeypatch, anchor) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def role_scheme(color: str, size: int) -> SubtitleStyleScheme:
        colors = KaraokeColors(
            before=KaraokeColorState(text=PaintFill(mode="solid", color=color)),
            after=KaraokeColorState(text=PaintFill(mode="solid", color=color)),
        )
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=size,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=colors,
        )

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("尾", 3_000)], end_ms=4_000)]
    )
    title = TitleOverlay(
        enabled=True,
        text_template="AB\n\n日C",
        char_role_labels=[["red", "green"], [], [None, "red"]],
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=44,
        fill=PaintFill(mode="solid", color="#E8E8E8"),
        stroke_width_px=0,
        stroke2_width_px=0,
        decoration_kind="shadow",
        shadow=PaintFill(mode="solid", color="#00000000"),
        shadow_offset_x=0,
        shadow_offset_y=0,
        anchor=anchor,
        align="left",
        offset_x=32,
        offset_y=24,
        line_gap_px=11,
        layout_index=None,
        show_mode="whole",
        fade_in_ms=0,
        fade_out_ms=0,
    )
    style = _g1_style(
        line_lead_in_ms=0,
        line_tail_ms=0,
        custom_style_schemes={
            "red": role_scheme("#FF2020", 52),
            "green": role_scheme("#20FF40", 96),
        },
        title_overlays=[title],
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (1_000,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_000, track=track)
    gpu = frames[0]

    assert any(
        gpu[index] > gpu[index + 1] + 70 and gpu[index + 3] > 0
        for index in range(0, len(gpu), 4)
    )
    assert any(
        gpu[index + 1] > gpu[index] + 70 and gpu[index + 3] > 0
        for index in range(0, len(gpu), 4)
    )
    gpu_bounds = _payload_alpha_bounds(gpu)
    painter_bounds = _payload_alpha_bounds(painter)
    assert gpu_bounds == pytest.approx(painter_bounds, abs=24)

    # The green glyph occurs only in the large first row, the white glyph
    # only in the smaller last row. Check both positions independently.
    def row_extents(payload):
        rgba = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4)
        visible = rgba[..., 3] > 128
        green = visible & (rgba[..., 1] > 160) & (rgba[..., 0] < 96)
        white = visible & (rgba[..., :3].min(axis=2) > 160)
        extents = []
        for mask in (green, white):
            ys = np.flatnonzero(mask.any(axis=1))
            extents.extend((ys.min(), ys.max()))
        return extents

    assert row_extents(gpu) == pytest.approx(row_extents(painter), abs=5)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_role_styled_title_ignores_base_scheme_font_size(monkeypatch) -> None:
    """整块都套了角色方案的标题，不能再被「标题」方案的字号推着走。

    标题是独立的一块，没有需要对齐的行栅格，所以它的盒必须由自己实际画出来的
    字形决定。用行样式（= 基础标题方案）定盒，会让改「标题」方案字号把一个完全
    由别的方案渲染的标题整体上下移动。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("尾", 3_000)], end_ms=4_000)]
    )

    def _style_for(base_size: int) -> Style:
        role = SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=48,
            latin_font_size_px=48,
            stroke_width_px=0,
            decoration_kind="none",
        )
        title = TitleOverlay(
            enabled=True,
            text_template="AB",
            char_role_labels=[["role", "role"]],
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=base_size,
            fill=PaintFill(mode="solid", color="#E8E8E8"),
            stroke_width_px=0,
            stroke2_width_px=0,
            decoration_kind="shadow",
            shadow=PaintFill(mode="solid", color="#00000000"),
            shadow_offset_x=0,
            shadow_offset_y=0,
            anchor="top_left",
            align="left",
            offset_x=32,
            offset_y=24,
            layout_index=None,
            show_mode="whole",
            fade_in_ms=0,
            fade_out_ms=0,
        )
        return _g1_style(
            line_lead_in_ms=0,
            line_tail_ms=0,
            custom_style_schemes={"role": role},
            title_overlays=[title],
        )

    small = _style_for(40)
    large = _style_for(140)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, small_frames = _render_g1_frames(
            renderer, small, (1_000,), force_warp=True, track=track
        )
        _, large_frames = _render_g1_frames(
            renderer, large, (1_000,), force_warp=True, track=track
        )

    small_gpu = _payload_alpha_bounds(small_frames[0])
    large_gpu = _payload_alpha_bounds(large_frames[0])
    assert small_gpu == large_gpu, (small_gpu, large_gpu)

    small_cpu = _payload_alpha_bounds(
        _render_painter_oracle(small, t_ms=1_000, track=track)
    )
    large_cpu = _payload_alpha_bounds(
        _render_painter_oracle(large, t_ms=1_000, track=track)
    )
    assert small_cpu == large_cpu, (small_cpu, large_cpu)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_applies_each_source_track_offset_like_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
    )
    primary = TimingTrack(
        meta=TimingTrackMeta(offset_ms=1_000),
        lines=[TimingLine(chars=[TimingChar("主", 0)], end_ms=800)],
    )
    extra = TimingTrack(
        meta=TimingTrackMeta(offset_ms=2_000),
        lines=[TimingLine(chars=[TimingChar("副", 0)], end_ms=800)],
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer,
            style,
            (500, 1_500, 2_500),
            force_warp=True,
            track=primary,
            extra_tracks=[extra],
        )

    assert _alpha_count(frames[0]) == 0
    assert _alpha_count(frames[1]) > 0
    assert _alpha_count(frames[2]) > 0
    assert frames[1] != frames[2]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_banded_readback_reconstructs_full_frame_exactly(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        meta=TimingTrackMeta(title="Band"),
        lines=[TimingLine(chars=[TimingChar("歌词", 0)], end_ms=1_500)],
    )
    title = TitleOverlay(
        enabled=True,
        text_template="{title}",
        font_family="Meiryo",
        font_size_px=42,
        anchor="top_left",
        offset_x=30,
        offset_y=24,
        layout_index=None,
        show_mode="head",
        duration_ms=1_500,
        fade_in_ms=0,
        fade_out_ms=0,
    )
    style = _g1_style(
        font_family="Meiryo",
        line_y_position="bottom",
        line_lead_in_ms=0,
        line_tail_ms=0,
        glow_radius_px=10,
        glow_before_radius_px=10,
        glow_after_radius_px=10,
        dual_line_layout=False,
        custom_style_schemes={},
        title_overlays=[title],
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )
        full_event = renderer.render_gpu_frame(
            750,
            force_warp=True,
            shm_key=f"krok-gpu-full-{uuid.uuid4().hex}",
        )
        with SharedFrameRingReader.from_event(full_event) as reader:
            full_slot = reader.read_frame(full_event)
        band_event = renderer.render_gpu_frame(
            750,
            force_warp=True,
            shm_key=f"krok-gpu-bands-{uuid.uuid4().hex}",
            readback_bands=True,
        )
        with SharedFrameRingReader.from_event(band_event) as reader:
            band_slot = reader.read_frame(band_event)
        empty_event = renderer.render_gpu_frame(
            2_500,
            force_warp=True,
            shm_key=f"krok-gpu-empty-bands-{uuid.uuid4().hex}",
            readback_bands=True,
        )
        with SharedFrameRingReader.from_event(empty_event) as reader:
            empty_image = reader.read_qimage(empty_event)

    assert band_event["pixel_format"] == "bgra8888_premultiplied_bands"
    assert len(band_event["bands"]) == 2
    assert band_event["payload_bytes"] < full_event["payload_bytes"] * 0.7
    assert band_event["readback_ratio"] < 0.7
    assert band_slot.pixel_format == "bgra8888_premultiplied"
    assert band_slot.payload == full_slot.payload
    assert empty_event["bands"] == []
    assert empty_event["payload_bytes"] == 0
    empty_bits = empty_image.constBits()
    empty_bits.setsize(empty_image.sizeInBytes())
    assert not any(bytes(empty_bits))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_export_packed_rgba_matches_qimage_unpremultiply(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = _g1_track()
    style = _g1_style(
        base_color="#80FF40",
        fill_color="#2040FF",
        decoration_kind="glow",
        glow_radius_px=6,
    )
    shm_key = f"krok-gpu-packed-{uuid.uuid4().hex}"
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track,
            style,
            width=160,
            height=90,
            fps=60,
            force_warp=True,
            realization_enabled=False,
        )
        full_event = renderer.render_gpu_frame(
            750,
            force_warp=True,
            shm_key=shm_key,
        )
        with SharedFrameRingReader.from_event(full_event) as reader:
            expected_image = reader.read_qimage(full_event).convertToFormat(
                QImage.Format.Format_RGBA8888
            )
            expected_bits = expected_image.constBits()
            expected_bits.setsize(expected_image.sizeInBytes())
            full_expected = bytes(expected_bits)

        crop_top = 20
        crop_height = 40
        row_bytes = 160 * 4
        expected = full_expected[
            crop_top * row_bytes : (crop_top + crop_height) * row_bytes
        ]
        renderer.configure_gpu(
            track,
            style,
            width=160,
            height=90,
            fps=60,
            force_warp=True,
            realization_enabled=False,
            export_crop_top=crop_top,
            export_crop_height=crop_height,
        )

        packed_event = renderer.render_gpu_frame(
            750,
            force_warp=True,
            shm_key=shm_key,
            packed_rgba=True,
            packed_height=crop_height,
            include_checksum=False,
        )
        with SharedFrameRingReader.from_event(packed_event) as reader:
            with reader.borrow_packed_rgba_view(packed_event) as view:
                actual = bytes(view)

        export_bands = [(10, 10), (60, 10)]
        renderer.configure_gpu(
            track,
            style,
            width=160,
            height=90,
            fps=60,
            force_warp=True,
            realization_enabled=False,
            export_bands=export_bands,
        )
        bands_event = renderer.render_gpu_frame(
            750,
            force_warp=True,
            shm_key=shm_key,
            packed_rgba=True,
            packed_height=20,
            include_checksum=False,
        )
        with SharedFrameRingReader.from_event(bands_event) as reader:
            with reader.borrow_packed_rgba_view(bands_event) as view:
                actual_bands = bytes(view)

    assert packed_event["pixel_format"] == "rgba8888"
    assert packed_event["native_pack_ms"] >= 0.0
    assert packed_event["shm_copy_ms"] == 0.0
    assert actual == expected
    assert actual_bands == b"".join(
        full_expected[top * row_bytes : (top + height) * row_bytes]
        for top, height in export_bands
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("layout_semantics", ["legacy", "n3_1074"])
def test_gpu_large_guide_role_keeps_painter_lane_baselines(
    monkeypatch, layout_semantics: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    symbol = GuideSymbol(
        path_commands=(
            ("M", 100.0, 0.0),
            ("L", 500.0, -820.0),
            ("L", 900.0, 0.0),
            ("Z",),
        ),
        duration_ms=400,
        role_label="lead",
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("A", 1_000)],
                end_ms=2_000,
                guide_symbol=symbol,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
            TimingLine(
                chars=[TimingChar("B", 1_000)],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            ),
        ]
    )
    white = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
        after=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
    )
    red = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#FF2020")),
        after=KaraokeColorState(text=PaintFill(color="#FF2020")),
    )
    style = _g1_style(
        layout_semantics=layout_semantics,
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=48,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_y_position="center",
        line_gap_px=24,
        line_lead_in_ms=0,
        line_tail_ms=0,
        karaoke_colors=white,
        custom_style_schemes={
            "lead": SubtitleStyleScheme(
                font_family="Meiryo",
                font_size_px=260,
                affects_ruby_anchor=False,
                stroke_width_px=0,
                decoration_kind="none",
                karaoke_colors=red,
            )
        },
    )

    painter = _render_painter_oracle(style, t_ms=1_500, track=track)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (1_500,), force_warp=True, track=track
        )

    def white_vertical_bounds(payload: bytes) -> tuple[int, int]:
        ys = [
            index // (640 * 4)
            for index in range(0, len(payload), 4)
            if payload[index] > 180
            and payload[index + 1] > 180
            and payload[index + 2] > 180
            and payload[index + 3] > 0
        ]
        assert ys
        return min(ys), max(ys)

    gpu_bounds = white_vertical_bounds(gpu[0])
    painter_bounds = white_vertical_bounds(painter)
    assert all(
        abs(actual - expected) <= 8
        for actual, expected in zip(gpu_bounds, painter_bounds)
    ), (gpu_bounds, painter_bounds)


def _white_row_bands(
    payload: bytes, *, width: int = 640, height: int = 360
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Split a two-row frame into each row's white ink band.

    The two rows are separated by the widest run of empty scanlines, so the
    split point never depends on the very lane geometry under test.
    """

    rows = [
        y
        for y in range(height)
        if any(
            payload[(y * width + x) * 4] > 180
            and payload[(y * width + x) * 4 + 1] > 180
            and payload[(y * width + x) * 4 + 2] > 180
            and payload[(y * width + x) * 4 + 3] > 0
            for x in range(width)
        )
    ]
    assert len(rows) >= 2, rows
    gaps = [
        (rows[index + 1] - rows[index], index)
        for index in range(len(rows) - 1)
    ]
    widest, split = max(gaps)
    assert widest > 1, (rows, widest)
    return (rows[0], rows[split]), (rows[split + 1], rows[-1])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_legacy_lane_grid_ignores_mixed_font_line_content(monkeypatch) -> None:
    """A half-width space is Latin text, so it resolves to the Latin font.

    ``MS Gothic`` (49 px box at 48 px) and ``Comic Sans MS`` (67 px) disagree by
    18 px of face metrics.  The shared lane grid is a page-level constant in
    Painter, so adding that space must not move either row: deriving the grid
    from the line's own characters shifts the upper row by the two faces'
    ascent difference and the lower row by the descent difference.
    """

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    white = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
        after=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
    )
    style = _g1_style(
        font_family="MS Gothic",
        font_family_latin="Comic Sans MS",
        font_size_px=48,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_y_position="bottom",
        line_y_margin_px=24,
        line_gap_px=24,
        line_lead_in_ms=0,
        line_tail_ms=0,
        karaoke_colors=white,
    )

    def two_row_track(upper: str) -> TimingTrack:
        return TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar(char, 1_000) for char in upper],
                    end_ms=2_000,
                    display_start_override_ms=0,
                    display_end_override_ms=2_000,
                ),
                TimingLine(
                    chars=[TimingChar(char, 1_000) for char in "下行"],
                    end_ms=2_000,
                    display_start_override_ms=0,
                    display_end_override_ms=2_000,
                ),
            ]
        )

    plain = two_row_track("上行")
    spaced = two_row_track("上 行")

    painter_plain = _white_row_bands(
        _render_painter_oracle(style, t_ms=1_500, track=plain)
    )
    painter_spaced = _white_row_bands(
        _render_painter_oracle(style, t_ms=1_500, track=spaced)
    )
    # Painter is the content-independent reference: the space changes nothing.
    assert painter_plain == painter_spaced, (painter_plain, painter_spaced)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames_plain = _render_g1_frames(
            renderer, style, (1_500,), force_warp=True, track=plain
        )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames_spaced = _render_g1_frames(
            renderer, style, (1_500,), force_warp=True, track=spaced
        )
    gpu_plain = _white_row_bands(frames_plain[0])
    gpu_spaced = _white_row_bands(frames_spaced[0])

    assert all(
        abs(actual - expected) <= 1
        for actual_row, expected_row in zip(gpu_spaced, gpu_plain)
        for actual, expected in zip(actual_row, expected_row)
    ), (gpu_spaced, gpu_plain)
    assert all(
        abs(actual - expected) <= 2
        for actual_row, expected_row in zip(gpu_spaced, painter_spaced)
        for actual, expected in zip(actual_row, expected_row)
    ), (gpu_spaced, painter_spaced)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_uses_painter_resolved_display_overrides(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("A", 1_000)],
                end_ms=1_500,
                display_start_override_ms=200,
                display_end_override_ms=400,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_lead_in_ms=900,
        line_tail_ms=900,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer,
            style,
            (199, 300, 1_501, 2_000),
            force_warp=True,
            track=track,
        )

    assert _alpha_count(frames[0]) == 0
    assert _alpha_count(frames[1]) > 0
    assert _alpha_count(frames[2]) == 0
    assert _alpha_count(frames[3]) == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    ("entry_anim", "exit_anim", "axis"),
    [
        ("fade", "fade", None),
        ("slide_in", "slide_out", "x"),
        ("rise", "rise", "y"),
    ],
)
def test_gpu_g4_basic_line_animations_follow_painter(
    monkeypatch, entry_anim: str, exit_anim: str, axis: str | None
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("动画", 1_000)],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=3_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        entry_anim=entry_anim,
        entry_lead_ms=1_000,
        exit_anim=exit_anim,
        exit_fade_ms=1_000,
    )
    timestamps = (500, 1_000, 2_500, 3_000)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    assert _alpha_count(gpu[3]) == _alpha_count(painter[3]) == 0
    for animated_index in (0, 2):
        gpu_ratio = sum(gpu[animated_index][3::4]) / sum(gpu[1][3::4])
        painter_ratio = sum(painter[animated_index][3::4]) / sum(painter[1][3::4])
        assert abs(gpu_ratio - painter_ratio) <= 0.06

    if axis is not None:
        coordinate = 0 if axis == "x" else 1

        def center(payload: bytes) -> float:
            bounds = _payload_alpha_bounds(payload)
            return (bounds[coordinate] + bounds[coordinate + 2]) / 2.0

        for animated_index in (0, 2):
            gpu_shift = center(gpu[animated_index]) - center(gpu[1])
            painter_shift = center(painter[animated_index]) - center(painter[1])
            assert abs(gpu_shift - painter_shift) <= 3.0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_char_fade_staggers_main_ruby_and_glow_like_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 500),
                    TimingChar("漢", 900),
                    TimingChar("字", 1_300),
                    TimingChar("B", 1_700),
                ],
                end_ms=2_100,
                display_start_override_ms=0,
                display_end_override_ms=3_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="漢字",
                reading="かんじ",
                reading_parts=["かん", "じ"],
                reading_part_ms=[1_100],
                pos_start_ms=900,
                pos_end_ms=1_700,
            )
        ],
    )
    ruby_state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF20E0"),
        stroke=PaintFill(mode="solid", color="#301030"),
        shadow=PaintFill(mode="solid", color="#FF20E0"),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=32,
        ruby_stroke_width_px=2,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=6,
        ruby_glow_after_radius_px=6,
        ruby_glow_concentration_level=1,
        ruby_karaoke_colors=KaraokeColors(before=ruby_state, after=ruby_state),
        stroke_width_px=3,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=1,
        dual_line_layout=False,
        line_horizontal_layout="center",
        entry_anim="char_fade",
        entry_lead_ms=1_000,
        exit_anim="char_fade",
        exit_fade_ms=1_000,
    )
    timestamps = (100, 350, 600, 2_750, 2_900, 3_000)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    assert _alpha_count(gpu[-1]) == _alpha_count(painter[-1]) == 0
    full_gpu_alpha = sum(gpu[2][3::4])
    full_painter_alpha = sum(painter[2][3::4])
    for index in (0, 1, 3, 4):
        gpu_ratio = sum(gpu[index][3::4]) / full_gpu_alpha
        painter_ratio = sum(painter[index][3::4]) / full_painter_alpha
        assert abs(gpu_ratio - painter_ratio) <= 0.09

    def magenta_count(payload: bytes) -> int:
        return sum(
            payload[index] > payload[index + 1] + 50
            and payload[index + 2] > payload[index + 1] + 50
            and payload[index + 3] > 8
            for index in range(0, len(payload), 4)
        )

    assert magenta_count(gpu[0]) == magenta_count(painter[0]) == 0
    assert magenta_count(gpu[1]) > 0 and magenta_count(painter[1]) > 0
    assert magenta_count(gpu[4]) == magenta_count(painter[4]) == 0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_spin_flip_transforms_all_character_layers_like_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, style = _g4_spin_scene()
    timestamps = (100, 350, 600, 2_750, 2_900, 3_000)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
        _, fade_only = _render_g1_frames(
            renderer,
            replace(style, entry_anim="char_fade", exit_anim="char_fade"),
            timestamps,
            force_warp=True,
            track=track,
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    assert _alpha_count(gpu[-1]) == _alpha_count(painter[-1]) == 0
    assert gpu[0] != fade_only[0]
    assert gpu[1] != fade_only[1]
    assert gpu[3] != fade_only[3]
    full_gpu_alpha = sum(gpu[2][3::4])
    full_painter_alpha = sum(painter[2][3::4])
    for index in (0, 1, 3, 4):
        gpu_ratio = sum(gpu[index][3::4]) / full_gpu_alpha
        painter_ratio = sum(painter[index][3::4]) / full_painter_alpha
        assert abs(gpu_ratio - painter_ratio) <= 0.12
        gpu_bounds = _payload_alpha_bounds(gpu[index])
        painter_bounds = _payload_alpha_bounds(painter[index])
        # The N3-compatible dynamic path strokes the already-transformed base
        # geometry.  Its edge therefore keeps a stable device-space width
        # while Painter's baked outline narrows with the spin matrix.
        assert all(
            abs(actual - expected) <= 52
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (index, gpu_bounds, painter_bounds)

    # At the settled point all residual transforms are identity.
    settled_gpu_bounds = _payload_alpha_bounds(gpu[2])
    settled_painter_bounds = _payload_alpha_bounds(painter[2])
    assert all(
        abs(actual - expected) <= 8
        for actual, expected in zip(settled_gpu_bounds, settled_painter_bounds)
    )

    # Painter bakes the shadow (including its stroke silhouette and offset)
    # before applying the per-character affine transform.
    shadow_style = replace(
        style,
        decoration_kind="shadow",
        shadow_offset_x=12,
        shadow_offset_y=10,
        ruby_decoration_kind="shadow",
        ruby_shadow_offset_x=6,
        ruby_shadow_offset_y=5,
    )
    shadow_timestamps = (100, 350, 2_750, 2_900)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, shadow_gpu = _render_g1_frames(
            renderer,
            shadow_style,
            shadow_timestamps,
            force_warp=True,
            track=track,
        )
    shadow_painter = [
        _render_painter_oracle(shadow_style, t_ms=t_ms, track=track)
        for t_ms in shadow_timestamps
    ]
    for gpu_frame, painter_frame in zip(shadow_gpu, shadow_painter):
        assert all(
            abs(actual - expected) <= 52
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (_payload_alpha_bounds(gpu_frame), _payload_alpha_bounds(painter_frame))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_char_drip_matches_painter_right_edge_shear(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 1_000),
                    TimingChar("B", 1_300),
                    TimingChar("C", 1_600),
                ],
                end_ms=1_900,
                display_start_override_ms=0,
                display_end_override_ms=3_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        dual_line_layout=False,
        line_horizontal_layout="center",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=1,
        entry_anim="char_drip",
        entry_lead_ms=1_000,
        exit_anim="char_drip",
        exit_fade_ms=1_000,
    )
    timestamps = (125, 600, 2_875)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
        _, fade_only = _render_g1_frames(
            renderer,
            replace(style, entry_anim="char_fade", exit_anim="char_fade"),
            timestamps,
            force_warp=True,
            track=track,
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    assert gpu[0] != fade_only[0]
    assert gpu[2] != fade_only[2]
    for index in (0, 1, 2):
        assert all(
            abs(actual - expected) <= 18
            for actual, expected in zip(
                _payload_alpha_bounds(gpu[index]),
                _payload_alpha_bounds(painter[index]),
            )
        ), (index, _payload_alpha_bounds(gpu[index]), _payload_alpha_bounds(painter[index]))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    ("animation", "t_ms"),
    [("utopia", 350), ("spin_flip", 125), ("char_drip", 350)],
)
def test_gpu_dynamic_overflow_band_readback_matches_full_frame(
    animation: str, t_ms: int, monkeypatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, base_style = _g4_spin_scene()
    style = replace(
        base_style,
        stroke_width_px=15,
        stroke2_enabled=True,
        stroke2_width_px=3,
        ruby_stroke_width_px=4,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=2,
        entry_anim=animation,
        exit_anim=animation,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track, style, width=640, height=360, fps=60, force_warp=True
        )
        full_event = renderer.render_gpu_frame(
            t_ms,
            force_warp=True,
            shm_key=f"krok-gpu-dynamic-full-{uuid.uuid4().hex}",
        )
        with SharedFrameRingReader.from_event(full_event) as reader:
            full_frame = bytes(reader.read_frame(full_event).payload)
        band_event = renderer.render_gpu_frame(
            t_ms,
            force_warp=True,
            shm_key=f"krok-gpu-dynamic-band-{uuid.uuid4().hex}",
            readback_bands=True,
        )
        with SharedFrameRingReader.from_event(band_event) as reader:
            band_frame = bytes(reader.read_frame(band_event).payload)

    assert _alpha_count(full_frame) > 0
    assert band_event["pixel_format"] == "bgra8888_premultiplied_bands"
    if animation != "char_drip":
        assert band_event["readback_ratio"] < 1.0
    assert band_frame == full_frame


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("animation", ["utopia", "spin_flip", "char_drip"])
def test_gpu_dynamic_actions_use_direct_stroke_without_expanded_frame_geometry(
    animation: str, monkeypatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, base_style = _g4_spin_scene()
    style = replace(
        base_style,
        stroke_width_px=15,
        stroke2_enabled=True,
        stroke2_width_px=3,
        ruby_stroke_width_px=4,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=2,
        entry_anim=animation,
        exit_anim=animation,
    )

    def render(direct_stroke: bool) -> tuple[dict, bytes]:
        monkeypatch.setenv(
            "KROK_GPU_DYNAMIC_DIRECT_STROKE", "1" if direct_stroke else "0"
        )
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            renderer.configure_gpu(
                track, style, width=640, height=360, fps=60, force_warp=True
            )
            event = renderer.render_gpu_frame(350, force_warp=True)
            with SharedFrameRingReader.from_event(event) as reader:
                payload = bytes(reader.read_frame(event).payload)
        return event, payload

    direct_event, direct_frame = render(True)
    legacy_event, legacy_frame = render(False)

    assert _alpha_count(direct_frame) > 0
    assert direct_event["stroke_draw"] > 0
    assert direct_event["stroke2_draw"] > 0
    assert direct_event["geometry_created_dynamic"] < legacy_event[
        "geometry_created_dynamic"
    ]
    # Constant-width N3 edges intentionally differ during a non-identity
    # transform, but the visible silhouette must remain in the same region.
    assert all(
        abs(actual - expected) <= 52
        for actual, expected in zip(
            _payload_alpha_bounds(direct_frame),
            _payload_alpha_bounds(legacy_frame),
        )
    ), (
        animation,
        _payload_alpha_bounds(direct_frame),
        _payload_alpha_bounds(legacy_frame),
        direct_event["geometry_created_dynamic"],
        legacy_event["geometry_created_dynamic"],
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("animation", ["utopia", "spin_flip", "char_drip"])
def test_gpu_dynamic_direct_stroke_preserves_alpha_fill_body_protection(
    animation: str, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    image_path = tmp_path / "dynamic-alpha-fill.png"
    source = QImage(1, 1, QImage.Format.Format_RGBA8888)
    source.fill(QColor(255, 255, 255, 128))
    assert source.save(str(image_path))
    image_fill = PaintFill(
        mode="image", image_path=str(image_path), image_scale_pct=100
    )
    state = KaraokeColorState(
        text=image_fill,
        stroke=PaintFill(mode="solid", color="#FF0000"),
    )
    track, base_style = _g4_spin_scene()
    style = replace(
        base_style,
        stroke_width_px=15,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=state, after=state),
        entry_anim=animation,
        exit_anim=animation,
    )

    def render(direct_stroke: bool) -> bytes:
        monkeypatch.setenv(
            "KROK_GPU_DYNAMIC_DIRECT_STROKE", "1" if direct_stroke else "0"
        )
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            _, frames = _render_g1_frames(
                renderer, style, (350,), force_warp=True, track=track
            )
        return frames[0]

    # The optimized path deliberately keeps the transformed outside-only
    # outline for translucent/image glyph bodies. Independent D2D processes
    # can differ by a few antialiasing values, so gate the visible result and
    # silhouette instead of requiring byte identity.
    direct = np.frombuffer(render(True), dtype=np.uint8).reshape(-1, 4)
    legacy = np.frombuffer(render(False), dtype=np.uint8).reshape(-1, 4)
    visible = (direct[:, 3] > 2) | (legacy[:, 3] > 2)
    delta = np.abs(
        direct[visible].astype(np.int16) - legacy[visible].astype(np.int16)
    )
    direct_ink = direct[:, 3] > 2
    legacy_ink = legacy[:, 3] > 2
    union = np.count_nonzero(direct_ink | legacy_ink)
    intersection = np.count_nonzero(direct_ink & legacy_ink)
    assert float(np.mean(delta)) <= 1.0
    assert float(np.percentile(delta, 99)) <= 16
    assert intersection / max(union, 1) >= 0.995


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("effect", ["char_fade", "spin_flip"])
@pytest.mark.parametrize("utopia_phase", ["entry", "exit"])
def test_gpu_g4_utopia_does_not_override_opposite_character_transition(
    monkeypatch,
    effect: str,
    utopia_phase: str,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, base = _g4_utopia_main_scene()
    base = replace(
        base,
        stroke_width_px=0,
        decoration_kind="none",
        glow_before_radius_px=0,
        glow_after_radius_px=0,
    )
    if utopia_phase == "entry":
        style = replace(base, entry_anim="utopia", exit_anim=effect)
        reference = replace(base, entry_anim="utopia", exit_anim="none")
        t_ms = 4_000
    else:
        style = replace(base, entry_anim=effect, exit_anim="utopia")
        reference = replace(base, entry_anim="none", exit_anim="utopia")
        t_ms = 200

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (t_ms,), force_warp=True, track=track
        )
        _, gpu_reference = _render_g1_frames(
            renderer, reference, (t_ms,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=t_ms, track=track)
    painter_reference = _render_painter_oracle(
        reference, t_ms=t_ms, track=track
    )

    assert gpu[0] != gpu_reference[0]
    gpu_ratio = sum(gpu[0][3::4]) / max(sum(gpu_reference[0][3::4]), 1)
    painter_ratio = sum(painter[3::4]) / max(sum(painter_reference[3::4]), 1)
    assert abs(gpu_ratio - painter_ratio) <= 0.15


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_utopia_main_intro_wipe_and_outro_follow_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, style = _g4_utopia_main_scene()
    timestamps = (100, 350, 700, 1_250, 2_400, 3_600, 4_300)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    assert _alpha_count(gpu[-1]) == _alpha_count(painter[-1]) == 0
    settled_gpu_alpha = sum(gpu[2][3::4])
    settled_painter_alpha = sum(painter[2][3::4])
    for index in range(len(timestamps) - 1):
        gpu_ratio = sum(gpu[index][3::4]) / settled_gpu_alpha
        painter_ratio = sum(painter[index][3::4]) / settled_painter_alpha
        assert abs(gpu_ratio - painter_ratio) <= 0.14, (
            timestamps[index], gpu_ratio, painter_ratio
        )
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(
                _payload_alpha_bounds(gpu[index]),
                _payload_alpha_bounds(painter[index]),
            )
        ), (
            timestamps[index],
            _payload_alpha_bounds(gpu[index]),
            _payload_alpha_bounds(painter[index]),
        )

    shadow_style = replace(
        style,
        decoration_kind="shadow",
        shadow_offset_x=12,
        shadow_offset_y=10,
        ruby_decoration_kind="shadow",
        ruby_shadow_offset_x=6,
        ruby_shadow_offset_y=5,
    )
    shadow_timestamps = (350, 2_300, 3_600)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, shadow_gpu = _render_g1_frames(
            renderer,
            shadow_style,
            shadow_timestamps,
            force_warp=True,
            track=track,
        )
    shadow_painter = [
        _render_painter_oracle(shadow_style, t_ms=t_ms, track=track)
        for t_ms in shadow_timestamps
    ]
    for gpu_frame, painter_frame in zip(shadow_gpu, shadow_painter):
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (_payload_alpha_bounds(gpu_frame), _payload_alpha_bounds(painter_frame))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_utopia_karaoke_bounce_is_independent_and_legacy_compatible(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, legacy_style = _g4_utopia_main_scene()
    explicit_style = replace(legacy_style, karaoke_anim="utopia")
    disabled_style = replace(legacy_style, karaoke_anim="none")
    standalone_style = replace(
        legacy_style,
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="utopia",
    )
    timestamps = (350, 1_350, 3_600)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, legacy_gpu = _render_g1_frames(
            renderer, legacy_style, timestamps, force_warp=True, track=track
        )
        _, explicit_gpu = _render_g1_frames(
            renderer, explicit_style, timestamps, force_warp=True, track=track
        )
        _, disabled_gpu = _render_g1_frames(
            renderer, disabled_style, (1_350,), force_warp=True, track=track
        )
        _, standalone_gpu = _render_g1_frames(
            renderer, standalone_style, (1_350,), force_warp=True, track=track
        )

    legacy_painter = [
        _render_painter_oracle(legacy_style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    explicit_painter = [
        _render_painter_oracle(explicit_style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    disabled_painter = _render_painter_oracle(
        disabled_style, t_ms=1_350, track=track
    )
    standalone_painter = _render_painter_oracle(
        standalone_style, t_ms=1_350, track=track
    )

    assert legacy_gpu == explicit_gpu
    assert legacy_painter == explicit_painter
    assert legacy_gpu[1] == standalone_gpu[0]
    assert legacy_painter[1] == standalone_painter
    assert legacy_gpu[1] != disabled_gpu[0]
    assert legacy_painter[1] != disabled_painter

    ruby_track, ruby_legacy_style = _g4_utopia_ruby_scene()
    ruby_standalone_style = replace(
        ruby_legacy_style,
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="utopia",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, ruby_legacy_gpu = _render_g1_frames(
            renderer,
            ruby_legacy_style,
            (1_800,),
            force_warp=True,
            track=ruby_track,
        )
        _, ruby_standalone_gpu = _render_g1_frames(
            renderer,
            ruby_standalone_style,
            (1_800,),
            force_warp=True,
            track=ruby_track,
        )
    assert ruby_legacy_gpu == ruby_standalone_gpu
    assert _render_painter_oracle(
        ruby_legacy_style, t_ms=1_800, track=ruby_track
    ) == _render_painter_oracle(
        ruby_standalone_style, t_ms=1_800, track=ruby_track
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_zoom_pulse_wipe_follows_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, base_style = _g4_utopia_main_scene()
    style = replace(
        base_style,
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="zoom_pulse",
    )
    # 1_450："A" 唱字中缓出放大；1_800："A" 尾窗缩回 + "夢" 唱字中；
    # 2_350："夢" 尾窗 + "想" 唱字中；3_400："B" 尾窗后段（快速落回）。
    timestamps = (1_450, 1_800, 2_350, 3_400)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, zoom_gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
        _, utopia_gpu = _render_g1_frames(
            renderer,
            replace(style, karaoke_anim="utopia"),
            (1_450,),
            force_warp=True,
            track=track,
        )

    zoom_painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    for t_ms, gpu_frame, painter_frame in zip(timestamps, zoom_gpu, zoom_painter):
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (t_ms, _payload_alpha_bounds(gpu_frame), _payload_alpha_bounds(painter_frame))

    # 与 utopia 走字脉冲的画面必须可区分（1.25 中心生长 vs 1.15 右上生长）。
    zoom_bounds = _payload_alpha_bounds(zoom_gpu[0])
    utopia_bounds = _payload_alpha_bounds(utopia_gpu[0])
    assert zoom_bounds != utopia_bounds
    zoom_span = zoom_bounds[1] - zoom_bounds[0]
    utopia_span = utopia_bounds[1] - utopia_bounds[0]
    assert zoom_span > utopia_span

    # 缓动档位（0=线性 / 5=强停留）随 style IR 下发，GPU 曲线必须与 Painter
    # 同步参数化：两档都对照 Painter oracle，且彼此画面可区分。
    linear_style = replace(style, zoom_pulse_curve_level=0)
    steep_style = replace(style, zoom_pulse_curve_level=5)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, linear_gpu = _render_g1_frames(
            renderer, linear_style, (1_450,), force_warp=True, track=track
        )
        _, steep_gpu = _render_g1_frames(
            renderer, steep_style, (1_450,), force_warp=True, track=track
        )
    for curve_style, gpu_frame in (
        (linear_style, linear_gpu[0]),
        (steep_style, steep_gpu[0]),
    ):
        painter_frame = _render_painter_oracle(curve_style, t_ms=1_450, track=track)
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            curve_style.zoom_pulse_curve_level,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )
    assert _payload_alpha_bounds(linear_gpu[0]) != _payload_alpha_bounds(steep_gpu[0])

    # 峰值倍数（zoom_pulse_peak_pct，100~200，2026-11 开放）随 style IR
    # 下发，GPU 的峰值缩放必须与 Painter 同步参数化：2.00× 档对照 Painter
    # oracle。时间点覆盖缓出中段（1_450）、逼近峰值帧（1_699）、缩回段
    # （1_800/2_199）——发光 scratch 在大峰值下曾按静态包络硬裁切，峰值/
    # 缩回帧是裁切最显形的位置。
    peak_style = replace(style, zoom_pulse_peak_pct=200)
    peak_timestamps = (1_450, 1_699, 1_800, 2_199)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, peak_gpu = _render_g1_frames(
            renderer, peak_style, peak_timestamps, force_warp=True, track=track
        )
    for peak_t_ms, gpu_frame in zip(peak_timestamps, peak_gpu):
        painter_frame = _render_painter_oracle(
            peak_style, t_ms=peak_t_ms, track=track
        )
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            peak_t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )
    # 峰值以字符中心生长：水平墨迹跨度（max_x - min_x）必须大于默认 1.25×
    # 档（bounds = min_x, min_y, max_x, max_y；1_450 处线性半程 1.125× vs
    # 1.500×，宽度差约 33%）。
    peak_bounds = _payload_alpha_bounds(peak_gpu[0])
    assert (peak_bounds[2] - peak_bounds[0]) > (zoom_bounds[2] - zoom_bounds[0])

    # 组合档「整字放大+扫字线」：IR 三标志（utopia 本体 + zoom_pulse + scanline）
    # 齐全，锋面高亮带叠加在缩放字形之上，GPU 与 Painter oracle 对照。
    combo_style = replace(style, karaoke_anim="zoom_pulse_scanline")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, combo_gpu = _render_g1_frames(
            renderer, combo_style, (1_450,), force_warp=True, track=track
        )
    combo_painter = _render_painter_oracle(combo_style, t_ms=1_450, track=track)
    assert all(
        abs(actual - expected) <= 14
        for actual, expected in zip(
            _payload_alpha_bounds(combo_gpu[0]),
            _payload_alpha_bounds(combo_painter),
        )
    ), (
        _payload_alpha_bounds(combo_gpu[0]),
        _payload_alpha_bounds(combo_painter),
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_zoom_pulse_peak_200_glow_not_clipped(monkeypatch) -> None:
    """大字号 + 细描边 + 发光 + 峰值 2.00×：发光 scratch 不得裁切放大字形。

    GPU 编组发光的 scratch 曾按静态墨迹包络取框，峰值开放到 2.00× 后放大
    字形越出余量被硬裁（Painter 侧发光图跟随字符变换整体贴图、不裁），
    大字号下顶部包络比 Painter 少 14~24px。修复后 content 按峰值外扩，
    两侧 alpha≥16 的包络逐帧对齐（阈值 16 避开半透明 AA 边缘抖动）。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, base_style = _g4_utopia_main_scene()
    style = replace(
        base_style,
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="zoom_pulse",
        font_size_px=110,
        stroke_width_px=2,
        stroke2_enabled=False,
        glow_radius_px=6,
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        zoom_pulse_peak_pct=200,
    )
    # 1_699："A" 逼近峰值；2_199："夢" 尾窗缩回段（放大字形 + 发光仍大）。
    timestamps = (1_699, 2_199)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame, alpha_min=16)
        painter_bounds = _payload_alpha_bounds(painter_frame, alpha_min=16)
        assert all(
            abs(actual - expected) <= 8
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (t_ms, gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_zoom_pulse_inline_glow_shrinks_with_glyph(monkeypatch) -> None:
    """整字放大缩回时，行内分色（inline style）的发光必须跟着一起缩。

    编组 glow 的跨帧模糊缓存签名只含阶段/透明度，不含逐字动画矩阵；带
    变换字符的帧一旦命中缓存，光晕会冻结在放大峰值大小（文字缩回、发光
    不缩）。用洋红发光隔离光晕，断言包围盒随缩回单调变小。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    glow = PaintFill(mode="solid", color="#FF00FF")
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        stroke=PaintFill(mode="solid", color="#000000"),
        shadow=glow,
    )
    role = SubtitleStyleScheme(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        stroke_width_px=3,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_radius_px=14,
        glow_before_radius_px=14,
        glow_after_radius_px=14,
        glow_concentration_level=1,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    style = Style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        stroke_width_px=3,
        stroke2_enabled=False,
        decoration_kind="none",
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="zoom_pulse",
        line_lead_in_ms=0,
        line_tail_ms=1_000,
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        dual_line_layout=False,
        custom_style_schemes={"A": role},
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("M", 0, role_label="A"),
                    TimingChar("M", 400, role_label="A"),
                    TimingChar("M", 800, role_label="A"),
                ],
                end_ms=1_000,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            )
        ]
    )
    stamps = (1_000, 1_075, 1_150, 1_225, 1_300)

    def glow_span(payload: bytes) -> tuple[int, int]:
        arr = np.frombuffer(payload, np.uint8).reshape(360, 640, 4).astype(int)
        mask = (
            (arr[:, :, 3] > 30)
            & (arr[:, :, 0] > 120)
            & (arr[:, :, 2] > 120)
            & (arr[:, :, 1] < 120)
        )
        ys, xs = np.nonzero(mask)
        assert xs.size, "no glow pixels"
        return int(xs.max() - xs.min()), int(ys.max() - ys.min())

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, stamps, force_warp=True, track=track
        )
    spans = [glow_span(frame) for frame in frames]
    assert spans[0][0] >= spans[-1][0] + 4, spans
    assert spans[0][1] >= spans[-1][1] + 4, spans


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("exit_anim", ["char_fade", "snow"])
def test_gpu_zoom_pulse_glow_survives_opacity_exit(
    monkeypatch, inline, exit_anim
) -> None:
    """纯透明度逐字退场与整字放大缩回重叠时，光晕必须仍在且跟着字形缩。

    char_fade / 粒子出入场自身不变形，叠加整字放大后字符变成 transformed；
    旧分类会把它同时踢出编组 glow 和逐字 glow 兜底，退场期间整个光晕消失
    （阴影正常）。snow 覆盖粒子类退出档。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    glow = PaintFill(mode="solid", color="#FF00FF")
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        stroke=PaintFill(mode="solid", color="#000000"),
        shadow=glow,
    )
    role = SubtitleStyleScheme(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        stroke_width_px=3,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_radius_px=14,
        glow_before_radius_px=14,
        glow_after_radius_px=14,
        glow_concentration_level=1,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    common = dict(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        stroke_width_px=3,
        stroke2_enabled=False,
        entry_anim="none",
        exit_anim=exit_anim,
        exit_fade_ms=600,
        karaoke_anim="zoom_pulse",
        line_lead_in_ms=0,
        line_tail_ms=600,
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        dual_line_layout=False,
    )
    style = Style(
        **common,
        decoration_kind="none" if inline else "glow",
        glow_radius_px=14,
        glow_before_radius_px=14,
        glow_after_radius_px=14,
        glow_concentration_level=1,
        karaoke_colors=KaraokeColors(before=state, after=state),
        custom_style_schemes={"A": role} if inline else {},
    )
    labels = {"role_label": "A"} if inline else {}
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("M", 0, **labels),
                    TimingChar("M", 500, **labels),
                ],
                end_ms=1_000,
                display_start_override_ms=0,
                display_end_override_ms=1_600,
            )
        ]
    )
    stamps = (1_000, 1_200, 1_250, 1_300)

    def glow_stats(payload: bytes) -> tuple[int, tuple[int, int, int, int] | None]:
        arr = np.frombuffer(payload, np.uint8).reshape(360, 640, 4).astype(int)
        mask = (
            (arr[:, :, 3] > 20)
            & (arr[:, :, 0] > 100)
            & (arr[:, :, 2] > 100)
            & (arr[:, :, 1] < 120)
        )
        ys, xs = np.nonzero(mask)
        if xs.size == 0:
            return 0, None
        return int(mask.sum()), (
            int(xs.min()),
            int(xs.max()),
            int(ys.min()),
            int(ys.max()),
        )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, stamps, force_warp=True, track=track
        )
    stats = [glow_stats(frame) for frame in frames]
    # 退场全程必须一直有光晕（旧实现 t=1250 时只剩个位数杂散像素）。
    assert stats[0][0] > 0
    assert all(
        count >= stats[0][0] * 0.25 for count, _bounds in stats
    ), stats
    first_bounds = stats[0][1]
    last_bounds = stats[-1][1]
    assert first_bounds is not None and last_bounds is not None
    assert (first_bounds[1] - first_bounds[0]) >= (
        (last_bounds[1] - last_bounds[0]) + 4
    ), stats


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_utopia_karaoke_bounce_uses_ruby_main_wipe_points(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("二", 13_712, explicit_start=True),
                    TimingChar("人", 14_804, explicit_start=False),
                ],
                end_ms=15_897,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="二人",
                reading="ふたり",
                reading_parts=["ふ", "た", "り"],
                reading_part_ms=[1_391, 1_824],
                pos_start_ms=13_712,
                pos_end_ms=15_897,
            )
        ],
    )
    style = Style(
        font_size_px=86,
        line_y_position="center",
        entry_anim="none",
        exit_anim="none",
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        karaoke_anim="utopia",
        decoration_kind="shadow",
        stroke_width_px=2,
        stroke2_enabled=False,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
            after=KaraokeColorState(text=PaintFill(color="#FF5A6F")),
        ),
    )
    timestamps = (15_100, 15_400)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=True,
            track=track,
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 20
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_utopia_ruby_units_and_group_outro_follow_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, style = _g4_utopia_ruby_scene()
    timestamps = (350, 700, 1_800, 2_300, 3_300, 3_600, 4_300)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    assert _alpha_count(gpu[-1]) == _alpha_count(painter[-1]) == 0
    full_gpu_alpha = sum(gpu[1][3::4])
    full_painter_alpha = sum(painter[1][3::4])
    for index in range(len(timestamps) - 1):
        gpu_ratio = sum(gpu[index][3::4]) / full_gpu_alpha
        painter_ratio = sum(painter[index][3::4]) / full_painter_alpha
        assert abs(gpu_ratio - painter_ratio) <= 0.15, (
            timestamps[index], gpu_ratio, painter_ratio
        )
        assert all(
            abs(actual - expected) <= 16
            for actual, expected in zip(
                _payload_alpha_bounds(gpu[index]),
                _payload_alpha_bounds(painter[index]),
            )
        ), (
            timestamps[index],
            _payload_alpha_bounds(gpu[index]),
            _payload_alpha_bounds(painter[index]),
        )

    shadow_style = replace(
        style,
        decoration_kind="shadow",
        shadow_offset_x=12,
        shadow_offset_y=10,
        ruby_decoration_kind="shadow",
        ruby_shadow_offset_x=6,
        ruby_shadow_offset_y=5,
    )
    shadow_timestamps = (350, 2_300, 3_600)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, shadow_gpu = _render_g1_frames(
            renderer,
            shadow_style,
            shadow_timestamps,
            force_warp=True,
            track=track,
        )
    shadow_painter = [
        _render_painter_oracle(shadow_style, t_ms=t_ms, track=track)
        for t_ms in shadow_timestamps
    ]
    for gpu_frame, painter_frame in zip(shadow_gpu, shadow_painter):
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (_payload_alpha_bounds(gpu_frame), _payload_alpha_bounds(painter_frame))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_volume_and_shape_signals_render_together_without_fallback(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        lit_enabled=True,
        lit_style="circle",
        lit_number=4,
        lit_size=28,
        lit_offset_y=-16,
        signals_duration_ms=3_000,
        volume_enabled=True,
        volume_duration_ms=4_000,
        volume_stroke_width=3,
        volume_opacity_pct=75,
        volume_size=44,
        volume_column_width=12,
        volume_column_count=4,
    )
    timestamps = (500, 2_000, 3_500)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    assert "dual_signal_modules" not in gpu_unsupported_features(track, style)
    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 14
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (t_ms, _payload_alpha_bounds(gpu_frame), _payload_alpha_bounds(painter_frame))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_signal_slider_reconfiguration_stays_alive(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)]
    )
    base_style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        dual_line_layout=False,
        lit_enabled=True,
        lit_style="circle",
        volume_enabled=True,
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for index in range(12):
            style = replace(
                base_style,
                lit_offset_x=index * 12,
                volume_offset_y=-index * 4,
            )
            configured, frames = _render_g1_frames(
                renderer,
                style,
                (1_500,),
                force_warp=True,
                track=track,
                width=640,
                height=360,
            )
            assert configured["ok"] is True
            assert frames[0]

def test_gpu_g4_volume_signal_timing_union_layout_and_colors_follow_painter(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("Signal", 4_000)],
                end_ms=5_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=500,
        line_tail_ms=500,
        lit_enabled=True,
        lit_style="volume",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_opacity_pct=80,
        lit_stroke_width=3,
        volume_size=52,
        volume_column_width=14,
        volume_column_count=4,
        volume_column_spacing=3,
        volume_align=1,
        volume_ratio=3.0,
        volume_offset_x=-8,
        volume_offset_y=4,
        volume_fill_color="#F8F8F8",
        volume_stroke_color="#1040FF",
        volume_overlay_fill_color="#1040FF",
        volume_overlay_stroke_color="#FFFFFF",
        volume_flash_times=3,
        volume_flash_duration_ratio=1.0,
        volume_transition_ratio_pct=67,
    )
    timestamps = (0, 500, 1_000, 2_500, 3_000, 3_500, 3_999, 4_500)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )
    # The flash phase disappears at 500 ms in both implementations, then the
    # overlay advances left-to-right during the final fill phase.
    assert sum(gpu[1][3::4]) < sum(gpu[0][3::4])
    assert sum(painter[1][3::4]) < sum(painter[0][3::4])
    gpu_text_alpha = sum(gpu[1][3::4])
    painter_text_alpha = sum(painter[1][3::4])
    for index in (0, 2, 4, 5, 6):
        gpu_signal_alpha = sum(gpu[index][3::4]) - gpu_text_alpha
        painter_signal_alpha = sum(painter[index][3::4]) - painter_text_alpha
        assert abs(gpu_signal_alpha / painter_signal_alpha - 1.0) <= 0.05

    def blue_pixels(payload: bytes) -> int:
        return sum(
            payload[index + 2] > payload[index] + 40
            and payload[index + 2] > payload[index + 1] + 20
            and payload[index + 3] > 16
            for index in range(0, len(payload), 4)
        )

    assert blue_pixels(gpu[4]) < blue_pixels(gpu[6])
    assert blue_pixels(painter[4]) < blue_pixels(painter[6])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_volume_auto_flash_mid_fade_matches_painter(monkeypatch) -> None:
    """auto 档 + 发光：闪烁中段（0<α<1）两端一致。

    修复前 CPU 把闪烁 α 连乘（α²/α³）而 GPU 只乘一次，且两端发光的
    多 pass 叠加都发生在乘 α 之后 —— 中段帧 GPU/CPU 信号亮度差近一倍，
    明灭中段描边处残留"空心柱"残影。修复后两端都改为整组先合成、再
    整体乘 α（CPU 离屏 QImage，GPU OpacityLayer），中段帧必须同亮度。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("Signal", 4_000)],
                end_ms=5_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=3,
        stroke2_enabled=True,
        stroke2_width_px=2,
        decoration_kind="glow",
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=2,
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=500,
        line_tail_ms=500,
        volume_enabled=True,
        volume_appearance_mode="auto",
        volume_duration_ms=4_000,
        volume_waiting_time_ms=0,
        volume_time_offset_ms=0,
        volume_column_count=4,
        volume_flash_times=3,
        volume_flash_duration_ratio=1.0,
        volume_transition_ratio_pct=67,
    )
    # duration=4000、times=3、ratio=1 → flash=3000、per_flash=1000。
    # 0/125：α=1（顶部平台）；250/750/1250：三角波中段 α=0.5；1500：α=0
    # （熄灭帧，作文字基准）；3500：闪烁已结束，进入填充段（α=1）。
    timestamps = (0, 125, 250, 750, 1_250, 1_500, 3_500)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )

    # 熄灭帧（1500）只剩正文，作为文字基准；各帧"信号 alpha 总量" =
    # 全帧 alpha 求和 − 文字基准。中段帧两端必须同亮度（修复前
    # CPU α² 与 GPU α¹ 差出一倍）。
    gpu_text_alpha = sum(gpu[5][3::4])
    painter_text_alpha = sum(painter[5][3::4])
    mid_fade_indices = (2, 3, 4)  # 250 / 750 / 1250
    full_strength_indices = (0, 1, 6)  # α=1 帧
    for indices, label in (
        (mid_fade_indices, "mid-fade"),
        (full_strength_indices, "full-strength"),
    ):
        for index in indices:
            gpu_signal = sum(gpu[index][3::4]) - gpu_text_alpha
            painter_signal = sum(painter[index][3::4]) - painter_text_alpha
            assert gpu_signal > 0, (label, index)
            assert painter_signal > 0, (label, index)
            assert abs(gpu_signal / painter_signal - 1.0) <= 0.1, (
                label,
                timestamps[index],
                gpu_signal,
                painter_signal,
            )

    # 明灭本身仍在工作：中段帧的信号亮度约为 α=1 帧的一半。
    gpu_full = sum(gpu[0][3::4]) - gpu_text_alpha
    gpu_half = sum(gpu[2][3::4]) - gpu_text_alpha
    assert 0.3 <= gpu_half / gpu_full <= 0.7
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    # 两段三行：行 0（S1 第一页第一行）与行 2（S2 第一页第一行）是段首，
    # 行 1 是页内第二行。音量柱只允许出现在段首行旁。
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("あ", 5_000)], end_ms=6_000),
            TimingLine(chars=[TimingChar("い", 8_000)], end_ms=9_000),
            TimingLine(chars=[TimingChar("う", 20_000)], end_ms=21_000),
        ]
    )
    track.page_plan = TrackPagePlan(
        sections=[
            TrackSection(pages=[TrackPage(2)]),
            TrackSection(pages=[TrackPage(1)]),
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="center",
        line_lead_in_ms=500,
        line_tail_ms=500,
        lit_enabled=True,
        lit_style="volume",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_stroke_width=2,
        volume_size=42,
        volume_column_width=12,
        volume_column_count=4,
        volume_column_spacing=3,
    )
    # 2_000：段首页（行 0）的信号窗口内，行 0 画柱、同页行 1 无柱；
    # 4_500：行 1 的信号窗口起点附近，页仍在显示但行 1 不画柱；
    # 17_000：第二段段首行（行 2）的信号窗口内。
    timestamps = (2_000, 4_500, 17_000)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_legacy_ir_without_signal_head_keeps_per_line_lamps(
    monkeypatch,
) -> None:
    """旧宿主发的 IR 没有 ``signal_head`` 字段：native 必须按 true 解析。"""

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    # 两行一页：行 1（非段首）在自身信号窗口内上屏的时段（开唱前 300ms）
    # 是新旧行为的可观察差异带——旧 IR 行 1 旁有形状灯，新 IR 没有。
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("あ", 5_000)], end_ms=6_000),
            TimingLine(chars=[TimingChar("い", 12_000)], end_ms=13_000),
        ]
    )
    track.page_plan = TrackPagePlan(sections=[TrackSection(pages=[TrackPage(2)])])
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="center",
        line_lead_in_ms=500,
        line_tail_ms=500,
        lit_enabled=True,
        lit_style="circle",
        lit_number=4,
        lit_size=34,
        lit_stroke_width=2,
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
    )
    timestamps = (11_700,)

    import krok_helper.subtitle_render.native.backend as native_backend

    original_build = native_backend.build_render_ir

    def legacy_build(track_obj, style_obj=None, **kwargs):
        ir = original_build(track_obj, style_obj, **kwargs)
        for source in [ir.get("track"), *(ir.get("extra_tracks") or [])]:
            for line in source["lines"]:
                # 模拟旧宿主：分模块旗标（volume_head/lit_head）随 signal_head
                # 一起缺席，native 回退旧行为（全部行挂灯）。
                line.pop("signal_head", None)
                line.pop("volume_head", None)
                line.pop("lit_head", None)
        return ir

    monkeypatch.setattr(native_backend, "build_render_ir", legacy_build)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, legacy = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    monkeypatch.setattr(native_backend, "build_render_ir", original_build)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, stamped = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )

    # 行 1 在屏且处于其信号窗口：旧 IR（缺字段，按 true 解析）画出形状灯，
    # 新 IR（盖章 false）不画。
    assert sum(legacy[0][3::4]) > sum(stamped[0][3::4])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    "lit_style", ["circle", "square", "rounded", "star", "note8", "note16", "notepair"]
)
@pytest.mark.parametrize("transition_mode", ["fade", "slide"])
def test_gpu_g4_shape_signal_geometry_and_extinguish_transition_follow_painter(
    monkeypatch, lit_style: str, transition_mode: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        line_horizontal_layout="center",
        line_lead_in_ms=500,
        line_tail_ms=500,
        lit_enabled=True,
        lit_appearance_mode="custom",
        lit_style=lit_style,
        lit_number=4,
        lit_size=34,
        lit_offset_x=-6,
        lit_offset_y=-12,
        lit_tracking=5,
        lit_fill_color="#2040FF",
        lit_stroke_color="#FFFFFF",
        lit_stroke_width=3,
        lit_stroke_soften=2,
        lit_opacity_pct=85,
        lit_edge_brightness_pct=70,
        lit_shadow=True,
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_transition_mode=transition_mode,
        lit_transition_ratio_pct=67,
        lit_transition_angle_deg=35,
        lit_transition_distance=28,
    )
    timestamps = (0, 500, 1_000, 1_500, 2_000, 2_500, 3_000, 3_500, 4_000)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 20
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            lit_style,
            transition_mode,
            t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )

    def blue_pixels(payload: bytes) -> int:
        return sum(
            payload[index + 2] > payload[index] + 50
            and payload[index + 2] > payload[index + 1] + 20
            and payload[index + 3] > 16
            for index in range(0, len(payload), 4)
        )

    gpu_counts = [blue_pixels(frame) for frame in gpu[:-1]]
    painter_counts = [blue_pixels(frame) for frame in painter[:-1]]
    assert gpu_counts[0] > gpu_counts[-1] > 0
    assert painter_counts[0] > painter_counts[-1] > 0
    assert blue_pixels(gpu[-1]) == blue_pixels(painter[-1]) == 0
    gpu_text_alpha = sum(gpu[-1][3::4])
    painter_text_alpha = sum(painter[-1][3::4])
    gpu_full_signal = sum(gpu[0][3::4]) - gpu_text_alpha
    painter_full_signal = sum(painter[0][3::4]) - painter_text_alpha
    assert gpu_full_signal > 0 and painter_full_signal > 0
    for index in range(1, len(timestamps) - 1):
        gpu_ratio = (sum(gpu[index][3::4]) - gpu_text_alpha) / gpu_full_signal
        painter_ratio = (
            sum(painter[index][3::4]) - painter_text_alpha
        ) / painter_full_signal
        assert abs(gpu_ratio - painter_ratio) <= 0.08, (
            lit_style,
            transition_mode,
            timestamps[index],
            gpu_ratio,
            painter_ratio,
        )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("decoration_kind", ["shadow", "glow"])
def test_gpu_g4_rtl_main_layout_and_right_to_left_wipe_follow_painter(
    monkeypatch, decoration_kind: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("W", 0),
                    TimingChar("i", 500),
                    TimingChar("M", 1_000),
                    TimingChar(".", 1_500),
                ],
                end_ms=2_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        right_to_left=True,
        dual_line_layout=False,
        line_y_position="center",
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
        stroke_width_px=3,
        stroke2_enabled=True,
        stroke2_width_px=2,
        decoration_kind=decoration_kind,
        shadow_offset_x=7,
        shadow_offset_y=6,
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=1,
    )
    timestamps = (0, 250, 500, 750, 1_000, 1_250, 1_500, 1_750, 1_999)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    def after_pixels(payload: bytes) -> int:
        return sum(
            payload[index] > payload[index + 1] + 60
            and payload[index] > payload[index + 2] + 30
            and payload[index + 3] > 16
            for index in range(0, len(payload), 4)
        )

    for gpu_frame, painter_frame in zip(gpu, painter):
        assert all(
            abs(actual - expected) <= 10
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        )
    gpu_full = after_pixels(gpu[-1])
    painter_full = after_pixels(painter[-1])
    assert gpu_full > 0 and painter_full > 0
    for gpu_frame, painter_frame in zip(gpu, painter):
        assert abs(
            after_pixels(gpu_frame) / gpu_full
            - after_pixels(painter_frame) / painter_full
        ) <= 0.08


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_rtl_ruby_reverses_visual_units_and_keeps_empty_timing_pause(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u6f22", 0), TimingChar("\u5b57", 1_000)],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6f22\u5b57",
                reading="\u304d\u3083\u304b\u3099",
                reading_parts=["\u304d\u3083", "", "\u304b\u3099"],
                reading_part_ms=[650, 1_300],
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    ruby_before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020")
    )
    ruby_after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF")
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        right_to_left=True,
        dual_line_layout=False,
        line_y_position="center",
        line_horizontal_layout="center",
        line_y_margin_px=22,
        line_lead_in_ms=0,
        line_tail_ms=0,
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=28,
        ruby_gap_px=4,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="none",
        ruby_karaoke_colors=KaraokeColors(before=ruby_before, after=ruby_after),
    )
    timestamps = (0, 300, 800, 1_200, 1_600, 1_999)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    def blue_positions(payload: bytes) -> list[int]:
        return [
            (index // 4) % 640
            for index in range(0, len(payload), 4)
            if payload[index + 2] > payload[index] + 40
            and payload[index + 2] > payload[index + 1] + 20
            and payload[index + 3] > 16
        ]

    for gpu_frame, painter_frame in zip(gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 5
            for actual, expected in zip(
                gpu_bounds,
                painter_bounds,
            )
        ), (gpu_bounds, painter_bounds)
    gpu_full = len(blue_positions(gpu[-1]))
    painter_full = len(blue_positions(painter[-1]))
    assert gpu_full > 0 and painter_full > 0
    for gpu_frame, painter_frame in zip(gpu, painter):
        gpu_positions = blue_positions(gpu_frame)
        painter_positions = blue_positions(painter_frame)
        assert abs(
            len(gpu_positions) / gpu_full
            - len(painter_positions) / painter_full
        ) <= 0.12
        if gpu_positions and painter_positions:
            assert abs(min(gpu_positions) - min(painter_positions)) <= 10
            assert abs(max(gpu_positions) - max(painter_positions)) <= 10
    assert len(blue_positions(gpu[2])) == len(blue_positions(gpu[3]))
    assert len(blue_positions(painter[2])) == len(blue_positions(painter[3]))
    # The first logical reading unit is visually placed on the right in RTL.
    gpu_initial = blue_positions(gpu[1])
    painter_initial = blue_positions(painter[1])
    assert sum(gpu_initial) / len(gpu_initial) > 320
    assert sum(painter_initial) / len(painter_initial) > 320


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    ("decoration_kind", "bounds_tolerance"), [("shadow", 6), ("glow", 7)]
)
def test_gpu_g4_rtl_ruby_shadow_and_glow_follow_painter(
    monkeypatch, decoration_kind: str, bounds_tolerance: int
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u6f22", 0), TimingChar("\u5b57", 1_000)],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6f22\u5b57",
                reading="\u304d\u3083\u304b\u3099",
                reading_parts=["\u304d\u3083", "\u304b\u3099"],
                reading_part_ms=[1_000],
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    ruby_state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFFFF"),
        stroke=PaintFill(mode="solid", color="#101010"),
        shadow=PaintFill(mode="solid", color="#20FF40"),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        right_to_left=True,
        dual_line_layout=False,
        line_y_position="center",
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=28,
        ruby_gap_px=4,
        ruby_stroke_width_px=2,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=1,
        ruby_decoration_kind=decoration_kind,
        ruby_shadow_offset_x=7,
        ruby_shadow_offset_y=9,
        ruby_glow_before_radius_px=8,
        ruby_glow_after_radius_px=8,
        ruby_glow_concentration_level=1,
        ruby_karaoke_colors=KaraokeColors(before=ruby_state, after=ruby_state),
    )
    timestamps = (0, 500, 1_500, 1_999)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for gpu_frame, painter_frame in zip(gpu, painter):
        assert all(
            abs(actual - expected) <= bounds_tolerance
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            decoration_kind,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )
    gpu_full = sum(gpu[-1][3::4])
    painter_full = sum(painter[-1][3::4])
    for gpu_frame, painter_frame in zip(gpu, painter):
        assert abs(
            sum(gpu_frame[3::4]) / gpu_full
            - sum(painter_frame[3::4]) / painter_full
        ) <= 0.03


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_vertical_ruby_geometry_and_empty_timing_slot_follow_painter(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u6f22", 0), TimingChar("\u5b57", 1_000)],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6f22\u5b57",
                reading="\u304b\u3093\u3058",
                reading_parts=["\u304b", "", "\u3093\u3058"],
                reading_part_ms=[650, 1_300],
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    ruby_before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFF2020")
    )
    ruby_after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FF2040FF")
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        vertical=True,
        dual_line_layout=False,
        line_y_position="center",
        line_y_margin_px=22,
        line_lead_in_ms=0,
        line_tail_ms=0,
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=28,
        ruby_gap_px=4,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="none",
        ruby_karaoke_colors=KaraokeColors(before=ruby_before, after=ruby_after),
    )
    timestamps = (0, 300, 800, 1_200, 1_600, 1_999)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    def blue_pixels(payload: bytes) -> int:
        return sum(
            payload[index + 2] > payload[index] + 40
            and payload[index + 2] > payload[index + 1] + 20
            and payload[index + 3] > 16
            for index in range(0, len(payload), 4)
        )

    for gpu_frame, painter_frame in zip(gpu, painter):
        assert all(
            abs(actual - expected) <= 10
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        )
    gpu_full = blue_pixels(gpu[-1])
    painter_full = blue_pixels(painter[-1])
    assert gpu_full > 0 and painter_full > 0
    for gpu_frame, painter_frame in zip(gpu, painter):
        assert abs(
            blue_pixels(gpu_frame) / gpu_full
            - blue_pixels(painter_frame) / painter_full
        ) <= 0.05
    # The empty middle reading part still owns its interval, so neither oracle
    # advances the visible wipe between these two samples.
    assert blue_pixels(gpu[2]) == blue_pixels(gpu[3])
    assert blue_pixels(painter[2]) == blue_pixels(painter[3])


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    ("decoration_kind", "bounds_tolerance", "trajectory_tolerance"),
    [
        # 逐帧像素边界仍是严格护栏（2px）。首帧 alpha 和之比受 Qt/D2D 抗锯齿
        # 覆盖率差异影响较大（实测：纯文字 ~15%、加描边 ~6%、再加阴影 ~2.2%），
        # 这里只作为「走字趋势一致」的粗护栏，与 glow 一样取 3%。
        ("shadow", 2, 0.03),
        ("glow", 8, 0.03),
    ],
)
def test_gpu_g4_vertical_ruby_shadow_and_glow_follow_painter(
    monkeypatch,
    decoration_kind: str,
    bounds_tolerance: int,
    trajectory_tolerance: float,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u6f22", 0), TimingChar("\u5b57", 1_000)],
                end_ms=2_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6f22\u5b57",
                reading="\u304b\u3093\u3058",
                reading_parts=["\u304b\u3093", "\u3058"],
                reading_part_ms=[1_000],
                pos_start_ms=0,
                pos_end_ms=2_000,
            )
        ],
    )
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    ruby_state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFFFF"),
        stroke=PaintFill(mode="solid", color="#101010"),
        shadow=PaintFill(mode="solid", color="#20FF40"),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        vertical=True,
        dual_line_layout=False,
        line_y_position="center",
        line_y_margin_px=22,
        line_lead_in_ms=0,
        line_tail_ms=0,
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=28,
        ruby_gap_px=4,
        ruby_stroke_width_px=2,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=1,
        ruby_decoration_kind=decoration_kind,
        ruby_shadow_offset_x=7,
        ruby_shadow_offset_y=9,
        ruby_glow_before_radius_px=8,
        ruby_glow_after_radius_px=8,
        ruby_glow_concentration_level=1,
        ruby_karaoke_colors=KaraokeColors(before=ruby_state, after=ruby_state),
    )
    timestamps = (0, 500, 1_500, 1_999)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for gpu_frame, painter_frame in zip(gpu, painter):
        assert all(
            abs(actual - expected) <= bounds_tolerance
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        )
    gpu_full = sum(gpu[-1][3::4])
    painter_full = sum(painter[-1][3::4])
    assert gpu_full > 0 and painter_full > 0
    for gpu_frame, painter_frame in zip(gpu, painter):
        assert abs(
            sum(gpu_frame[3::4]) / gpu_full
            - sum(painter_frame[3::4]) / painter_full
        ) <= trajectory_tolerance


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("line_y_position", ["top", "center", "bottom"])
def test_gpu_g4_vertical_main_glyph_orientation_wipe_and_shadow_follow_painter(
    monkeypatch, line_y_position: str
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("縦", 0),
                    TimingChar("A", 500),
                    TimingChar("ー", 1_000),
                    TimingChar("。", 1_500),
                ],
                end_ms=2_000,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        vertical=True,
        dual_line_layout=False,
        line_y_position=line_y_position,
        line_y_margin_px=22,
        line_lead_in_ms=0,
        line_tail_ms=0,
        stroke_width_px=3,
        stroke2_enabled=True,
        stroke2_width_px=2,
        decoration_kind="shadow",
        shadow_offset_x=7,
        shadow_offset_y=6,
    )
    timestamps = (0, 250, 750, 1_250, 1_750, 1_999)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 3
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            line_y_position,
            t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )
        gpu_alpha = sum(gpu_frame[3::4])
        painter_alpha = sum(painter_frame[3::4])
        # 逐帧 3px 边界是严格护栏。alpha 总量只作趋势护栏：竖排 CPU 侧先整字
        # 画「走字前」再叠裁剪后的「走字后」（单矩形裁剪的既有取舍，见
        # vertical_ruby_allowance 注释），边缘抗锯齿被叠两次，实测与 D2D 的
        # 总量差随唱字进度从 2.2% 涨到 3.1%，故取 4%。
        assert abs(gpu_alpha / painter_alpha - 1.0) <= 0.04


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_vertical_dual_columns_flow_right_to_left_like_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(char, 0) for char in "右列"],
                end_ms=1_000,
            ),
            TimingLine(
                chars=[TimingChar(char, 0) for char in "左列"],
                end_ms=1_000,
            ),
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=60,
        vertical=True,
        dual_line_layout=True,
        line_y_position="center",
        line_y_margin_px=28,
        line_gap_px=24,
        line_lead_in_ms=0,
        line_tail_ms=0,
        stroke_width_px=2,
        stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_offset_x=5,
        shadow_offset_y=4,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=500, track=track)

    assert all(
        abs(actual - expected) <= 4
        for actual, expected in zip(
            _payload_alpha_bounds(gpu[0]), _payload_alpha_bounds(painter)
        )
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_vertical_glow_before_after_clip_follows_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("光", 0),
                    TimingChar("ー", 600),
                    TimingChar("彩", 1_200),
                ],
                end_ms=1_800,
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=68,
        vertical=True,
        dual_line_layout=False,
        line_y_position="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
        stroke_width_px=3,
        stroke2_enabled=True,
        stroke2_width_px=2,
        decoration_kind="glow",
        glow_before_radius_px=10,
        glow_after_radius_px=10,
        glow_concentration_level=1,
    )
    timestamps = (0, 300, 900, 1_500, 1_799)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track)
        for t_ms in timestamps
    ]

    for t_ms, gpu_frame, painter_frame in zip(timestamps, gpu, painter):
        assert all(
            abs(actual - expected) <= 12
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            t_ms,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )
    full_gpu = sum(gpu[-1][3::4])
    full_painter = sum(painter[-1][3::4])
    for index in range(len(timestamps) - 1):
        gpu_ratio = sum(gpu[index][3::4]) / full_gpu
        painter_ratio = sum(painter[index][3::4]) / full_painter
        assert abs(gpu_ratio - painter_ratio) <= 0.09


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_dual_lane_alignments_follow_painter_schedule(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def role_scheme(color: str) -> SubtitleStyleScheme:
        colors = KaraokeColors(
            before=KaraokeColorState(text=PaintFill(mode="solid", color=color)),
            after=KaraokeColorState(text=PaintFill(mode="solid", color=color)),
        )
        return SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=70,
            stroke_width_px=0,
            decoration_kind="none",
            karaoke_colors=colors,
        )

    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(ch, 0, role_label="left") for ch in "AAA"],
                end_ms=1_000,
            ),
            TimingLine(
                chars=[TimingChar(ch, 0, role_label="right") for ch in "BBBB"],
                end_ms=1_000,
            ),
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=70,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=True,
        line_horizontal_layout="asymmetric",
        line_alignments=["left", "right"],
        horizontal_margin_px=44,
        smart_horizontal="none",
        custom_style_schemes={
            "left": role_scheme("#FF2020"),
            "right": role_scheme("#20FF40"),
        },
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=500, track=track)

    def color_bounds(payload: bytes, *, green: bool) -> tuple[int, int]:
        xs = []
        for index in range(0, len(payload), 4):
            red, value_green, _blue, alpha = payload[index : index + 4]
            matches_color = (
                value_green > red + 80 if green else red > value_green + 80
            )
            if alpha > 0 and matches_color:
                xs.append((index // 4) % 640)
        assert xs
        return min(xs), max(xs)

    for green in (False, True):
        gpu_bounds = color_bounds(frames[0], green=green)
        painter_bounds = color_bounds(painter, green=green)
        assert all(
            abs(actual - expected) <= 8
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_inline_role_fonts_sizes_colors_and_strokes_match_painter(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def colors(before: str, after: str, stroke: str) -> KaraokeColors:
        return KaraokeColors(
            before=KaraokeColorState(
                text=PaintFill(mode="solid", color=before),
                stroke=PaintFill(mode="solid", color=stroke),
            ),
            after=KaraokeColorState(
                text=PaintFill(mode="solid", color=after),
                stroke=PaintFill(mode="solid", color=stroke),
            ),
        )

    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=60,
        stroke_width_px=2,
        stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
        custom_style_schemes={
            "lead": SubtitleStyleScheme(
                font_family="Meiryo",
                font_family_latin="Meiryo",
                font_size_px=92,
                latin_font_size_px=92,
                stroke_width_px=6,
                stroke2_enabled=False,
                karaoke_colors=colors("#2040FF", "#FF2040", "#101010"),
            ),
            "back": SubtitleStyleScheme(
                font_family="Times New Roman",
                font_family_latin="Times New Roman",
                font_size_px=50,
                latin_font_size_px=50,
                stroke_width_px=3,
                stroke2_enabled=False,
                karaoke_colors=colors("#20FF40", "#FFE020", "#202020"),
            ),
        },
    )
    track = _g3_inline_role_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured, frames = _render_g1_frames(
            renderer,
            style,
            (1_200,),
            force_warp=True,
            track=track,
        )
    painter = _render_painter_oracle(style, t_ms=1_200, track=track)

    gpu_bounds = _payload_alpha_bounds(frames[0])
    painter_bounds = _payload_alpha_bounds(painter)
    assert configured["cached_chars"] == 3
    assert configured["cached_styles"] == 4
    assert abs(
        (gpu_bounds[2] - gpu_bounds[0])
        - (painter_bounds[2] - painter_bounds[0])
    ) <= 7
    assert abs(
        (gpu_bounds[3] - gpu_bounds[1])
        - (painter_bounds[3] - painter_bounds[1])
    ) <= 8
    payload = frames[0]
    assert any(
        payload[index] > payload[index + 1] + 50 and payload[index + 3] > 0
        for index in range(0, len(payload), 4)
    )
    assert any(
        payload[index + 1] > payload[index] + 50 and payload[index + 3] > 0
        for index in range(0, len(payload), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_inline_roles_use_independent_n3_glow(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def glow_colors(color: str) -> KaraokeColors:
        state = KaraokeColorState(
            text=PaintFill(mode="solid", color="#FFFFFF"),
            stroke=PaintFill(mode="solid", color="#202020"),
            shadow=PaintFill(mode="solid", color=color),
        )
        return KaraokeColors(before=state, after=state)

    schemes = {
        "lead": SubtitleStyleScheme(
            font_family="Meiryo",
            font_family_latin="Meiryo",
            font_size_px=82,
            latin_font_size_px=82,
            stroke_width_px=4,
            decoration_kind="glow",
            glow_before_radius_px=10,
            glow_after_radius_px=10,
            glow_concentration_level=2,
            karaoke_colors=glow_colors("#00FF40"),
        ),
        "back": SubtitleStyleScheme(
            font_family="Times New Roman",
            font_family_latin="Times New Roman",
            font_size_px=52,
            latin_font_size_px=52,
            stroke_width_px=3,
            decoration_kind="glow",
            glow_before_radius_px=3,
            glow_after_radius_px=6,
            glow_concentration_level=0,
            karaoke_colors=glow_colors("#2040FF"),
        ),
    }
    glow_style = _g1_style(
        font_family="Meiryo",
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
        custom_style_schemes=schemes,
    )
    no_glow_style = replace(
        glow_style,
        custom_style_schemes={
            name: replace(scheme, decoration_kind="none")
            for name, scheme in schemes.items()
        },
    )
    track = _g3_inline_role_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, no_glow_frames = _render_g1_frames(
            renderer,
            no_glow_style,
            (1_200,),
            force_warp=True,
            track=track,
        )
        _, glow_frames = _render_g1_frames(
            renderer,
            glow_style,
            (1_200,),
            force_warp=True,
            track=track,
        )

    assert sum(glow_frames[0][3::4]) > sum(no_glow_frames[0][3::4]) * 1.05
    payload = glow_frames[0]
    assert any(
        payload[index + 1] > payload[index] + 30
        and payload[index + 1] > payload[index + 2] + 30
        and payload[index + 3] > 0
        for index in range(0, len(payload), 4)
    )
    assert any(
        payload[index + 2] > payload[index] + 30
        and payload[index + 2] > payload[index + 1] + 30
        and payload[index + 3] > 0
        for index in range(0, len(payload), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_affects_ruby_anchor_matches_painter_direction(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    white = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
        after=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
    )
    red = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#FF0000")),
        after=KaraokeColorState(text=PaintFill(color="#FF0000")),
    )
    base = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=72,
        ruby_font_size_px=30,
        ruby_gap_px=4,
        stroke_width_px=0,
        ruby_stroke_width_px=0,
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
        karaoke_colors=white,
        ruby_karaoke_colors=red,
    )
    ignored = replace(
        base,
        custom_style_schemes={
            "decor": SubtitleStyleScheme(
                font_family="Meiryo",
                font_size_px=190,
                affects_ruby_anchor=False,
                karaoke_colors=white,
            )
        },
    )
    included = replace(
        ignored,
        custom_style_schemes={
            "decor": replace(
                ignored.custom_style_schemes["decor"],
                affects_ruby_anchor=True,
            )
        },
    )
    track = _g3_ruby_anchor_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu_ignored = _render_g1_frames(
            renderer, ignored, (700,), force_warp=True, track=track
        )
        _, gpu_included = _render_g1_frames(
            renderer, included, (700,), force_warp=True, track=track
        )
    painter_ignored = _render_painter_oracle(ignored, t_ms=700, track=track)
    painter_included = _render_painter_oracle(included, t_ms=700, track=track)

    def ruby_top(payload: bytes) -> int:
        ys = [
            index // (640 * 4)
            for index in range(0, len(payload), 4)
            if payload[index] > 180
            and payload[index + 1] < 80
            and payload[index + 2] < 80
            and payload[index + 3] > 0
        ]
        assert ys
        return min(ys)

    gpu_delta = ruby_top(gpu_ignored[0]) - ruby_top(gpu_included[0])
    painter_delta = ruby_top(painter_ignored) - ruby_top(painter_included)
    assert gpu_delta > 20
    assert painter_delta > 20
    assert abs(gpu_delta - painter_delta) <= 6


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_role_ruby_font_colors_and_outline_match_painter(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def solid_colors(color: str, stroke: str = "#000000") -> KaraokeColors:
        state = KaraokeColorState(
            text=PaintFill(mode="solid", color=color),
            stroke=PaintFill(mode="solid", color=stroke),
        )
        return KaraokeColors(before=state, after=state)

    style = _g1_style(
        font_family="Meiryo",
        font_size_px=72,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Arial",
        ruby_font_size_px=24,
        ruby_gap_px=4,
        ruby_stroke_width_px=1,
        ruby_stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
        karaoke_colors=solid_colors("#FFFFFF"),
        ruby_karaoke_colors=solid_colors("#FF2020"),
        custom_style_schemes={
            "lead": SubtitleStyleScheme(
                font_family="Meiryo",
                font_size_px=72,
                karaoke_colors=solid_colors("#2040FF"),
                ruby_font_family="Meiryo",
                ruby_font_family_latin="Times New Roman",
                ruby_font_size_px=46,
                ruby_latin_font_size_px=40,
                ruby_latin_font_weight=700,
                ruby_gap_px=7,
                ruby_stroke_width_px=5,
                ruby_stroke2_enabled=False,
                ruby_karaoke_colors=solid_colors("#20FF40", "#101010"),
            )
        },
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("A", 0, role_label="lead")],
                end_ms=1_200,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="A",
                reading="abc",
                pos_start_ms=0,
                pos_end_ms=1_200,
                reading_parts=["a", "b", "c"],
                reading_part_ms=[400, 800],
            )
        ],
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (999,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=1_000, track=track)

    def green_bounds(payload: bytes) -> tuple[int, int, int, int]:
        xs: list[int] = []
        ys: list[int] = []
        for index in range(0, len(payload), 4):
            if (
                payload[index + 1] > 160
                and payload[index + 1] > payload[index] + 70
                and payload[index + 1] > payload[index + 2] + 70
                and payload[index + 3] > 0
            ):
                pixel = index // 4
                xs.append(pixel % 640)
                ys.append(pixel // 640)
        assert xs and ys
        return min(xs), min(ys), max(xs), max(ys)

    gpu_bounds = green_bounds(frames[0])
    painter_bounds = green_bounds(painter)
    assert abs((gpu_bounds[2] - gpu_bounds[0]) - (painter_bounds[2] - painter_bounds[0])) <= 8
    assert abs((gpu_bounds[3] - gpu_bounds[1]) - (painter_bounds[3] - painter_bounds[1])) <= 8
    assert abs(gpu_bounds[1] - painter_bounds[1]) <= 12
    assert not any(
        frames[0][index] > frames[0][index + 1] + 80
        and frames[0][index + 1] < 100
        and frames[0][index + 3] > 0
        for index in range(0, len(frames[0]), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_role_ruby_uses_independent_n3_glow(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    ruby_state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        stroke=PaintFill(mode="solid", color="#202020"),
        shadow=PaintFill(mode="solid", color="#FF20E0"),
    )
    role = SubtitleStyleScheme(
        font_family="Meiryo",
        font_size_px=72,
        ruby_font_family="Meiryo",
        ruby_font_size_px=42,
        ruby_stroke_width_px=3,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=11,
        ruby_glow_after_radius_px=6,
        ruby_glow_concentration_level=2,
        ruby_karaoke_colors=KaraokeColors(before=ruby_state, after=ruby_state),
    )
    glow_style = _g1_style(
        font_family="Meiryo",
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
        custom_style_schemes={"lead": role},
    )
    no_glow_style = replace(
        glow_style,
        custom_style_schemes={"lead": replace(role, ruby_decoration_kind="none")},
    )
    track = _g3_role_ruby_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, no_glow = _render_g1_frames(
            renderer, no_glow_style, (300,), force_warp=True, track=track
        )
        _, glow = _render_g1_frames(
            renderer, glow_style, (300,), force_warp=True, track=track
        )

    assert sum(glow[0][3::4]) > sum(no_glow[0][3::4]) * 1.12
    assert any(
        glow[0][index] > glow[0][index + 1] + 20
        and glow[0][index + 2] > glow[0][index + 1] + 20
        and glow[0][index + 3] > 0
        for index in range(0, len(glow[0]), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_vertical_gradient_tracks_painter_fill_direction(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    fill = PaintFill(
        mode="gradient_vertical",
        color="#FF0000",
        gradient_stops=[(0, "#FF0000"), (50, "#20FF20"), (100, "#0000FF")],
    )
    state = KaraokeColorState(text=fill)
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=140,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    track = _g3_fill_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (700,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=700, track=track)

    def row_colors(payload: bytes) -> list[tuple[float, float, float]]:
        bounds = _payload_alpha_bounds(payload)
        rows: list[tuple[float, float, float]] = []
        for y in range(bounds[1], bounds[3] + 1):
            pixels = [
                payload[y * 640 * 4 + x * 4 : y * 640 * 4 + x * 4 + 4]
                for x in range(bounds[0], bounds[2] + 1)
                if payload[y * 640 * 4 + x * 4 + 3] >= 240
            ]
            if pixels:
                rows.append(tuple(sum(pixel[channel] for pixel in pixels) / len(pixels) for channel in range(3)))
        assert len(rows) > 20
        return rows

    gpu_rows = row_colors(frames[0])
    painter_rows = row_colors(painter)
    for rows in (gpu_rows, painter_rows):
        top = rows[len(rows) // 8]
        middle = rows[len(rows) // 2]
        bottom = rows[len(rows) * 7 // 8]
        assert top[0] > top[2] + 80
        assert middle[1] > middle[0] + 50 and middle[1] > middle[2] + 50
        assert bottom[2] > bottom[0] + 80
    for ratio in (0.125, 0.5, 0.875):
        gpu = gpu_rows[min(int(len(gpu_rows) * ratio), len(gpu_rows) - 1)]
        cpu = painter_rows[min(int(len(painter_rows) * ratio), len(painter_rows) - 1)]
        assert max(abs(gpu[channel] - cpu[channel]) for channel in range(3)) <= 42


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_vertical_gradient_is_not_retargeted_by_matching_ruby_glow(
    monkeypatch,
) -> None:
    """A ruby brush must not mutate an already-held main-text brush.

    N3 projects can use the same vertical gradient for the sung body and glow,
    with ruby colors following the main text.  The brush cache used to return
    one mutable D2D brush for both the main and ruby bounds; preparing the ruby
    glow then moved the main gradient into the ruby box and clamped the body to
    one end color.
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    gradient = PaintFill(
        mode="gradient_vertical",
        color="#FF0000",
        gradient_stops=[(0, "#FF0000"), (50, "#20FF20"), (100, "#0000FF")],
    )
    transparent = PaintFill(mode="solid", color="#00000000")
    state = KaraokeColorState(
        text=gradient,
        stroke=transparent,
        stroke2=transparent,
        shadow=gradient,
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=140,
        dual_line_layout=False,
        line_y_position="center",
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="glow",
        glow_before_radius_px=4,
        glow_after_radius_px=4,
        karaoke_colors=KaraokeColors(before=state, after=state),
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=48,
        ruby_gap_px=5,
        ruby_stroke_width_px=0,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=4,
        ruby_glow_after_radius_px=4,
        ruby_colors_follow_main=True,
        ruby_karaoke_colors=KaraokeColors(before=state, after=state),
        layout_semantics="n3_1074",
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("\u6f22", 0), TimingChar("\u5b57", 500)],
                end_ms=1_000,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="\u6f22\u5b57",
                reading="\u304b\u3093\u3058",
                reading_part_ms=[0, 500],
                pos_start_ms=0,
                pos_end_ms=1_000,
                reading_parts=["\u304b\u3093", "\u3058"],
            )
        ],
    )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (999,), force_warp=True, track=track
        )

    payload = frames[0]
    bounds = _payload_alpha_bounds(payload)
    main_top = (bounds[1] + bounds[3]) // 2
    top_half_pixels = [
        payload[y * 640 * 4 + x * 4 : y * 640 * 4 + x * 4 + 4]
        for y in range(bounds[1], main_top)
        for x in range(bounds[0], bounds[2] + 1)
        if payload[y * 640 * 4 + x * 4 + 3] >= 240
    ]
    opaque_main_pixels = [
        payload[y * 640 * 4 + x * 4 : y * 640 * 4 + x * 4 + 4]
        for y in range(main_top, bounds[3] + 1)
        for x in range(bounds[0], bounds[2] + 1)
        if payload[y * 640 * 4 + x * 4 + 3] >= 240
    ]
    red_pixels = sum(
        pixel[0] > pixel[1] + 80 and pixel[0] > pixel[2] + 80
        for pixel in top_half_pixels
    )
    green_pixels = sum(
        pixel[1] > pixel[0] + 50 and pixel[1] > pixel[2] + 50
        for pixel in opaque_main_pixels
    )
    blue_pixels = sum(
        pixel[2] > pixel[0] + 80 and pixel[2] > pixel[1] + 80
        for pixel in opaque_main_pixels
    )
    # 墨水锚定后红带位于字形上半（含注音顶部），绿/蓝带覆盖下半区；
    # 三段都有足量像素即证明主渐变没有被 ruby 画刷钳成单端色。
    assert red_pixels > 100
    assert green_pixels > 1_000
    assert blue_pixels > 100


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_split_vertical_preserves_painter_hard_bands(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    colors = ((255, 255, 255), (255, 32, 32), (32, 64, 255))
    fill = PaintFill(
        mode="split_vertical",
        color="#FFFFFF",
        split_stops=[
            (0, "#FFFFFF"),
            (30, "#FF2020"),
            (65, "#2040FF"),
            (100, "#2040FF"),
        ],
    )
    state = KaraokeColorState(text=fill)
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=140,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    track = _g3_fill_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (700,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=700, track=track)

    def band_rows(payload: bytes) -> list[int]:
        bounds = _payload_alpha_bounds(payload)
        rows: list[int] = []
        for y in range(bounds[1], bounds[3] + 1):
            pixels = [
                tuple(payload[y * 640 * 4 + x * 4 + channel] for channel in range(3))
                for x in range(bounds[0], bounds[2] + 1)
                if payload[y * 640 * 4 + x * 4 + 3] >= 240
            ]
            if not pixels:
                continue
            mean = tuple(sum(pixel[channel] for pixel in pixels) / len(pixels) for channel in range(3))
            rows.append(min(range(3), key=lambda index: sum((mean[c] - colors[index][c]) ** 2 for c in range(3))))
        assert len(rows) > 20
        return rows

    gpu_rows = band_rows(frames[0])
    painter_rows = band_rows(painter)
    gpu_transitions = [
        index for index in range(1, len(gpu_rows))
        if gpu_rows[index] != gpu_rows[index - 1]
    ]
    painter_transitions = [
        index for index in range(1, len(painter_rows))
        if painter_rows[index] != painter_rows[index - 1]
    ]
    # Both anchors follow the glyph ink union (padded by the symmetric stroke
    # extent), so the band texture never wraps outside the fill rectangle:
    # the ink starts in the top band and the 30% / 65% hard boundaries must
    # hit the same scanlines on both backends.
    assert gpu_rows[0] == painter_rows[0] == 0
    assert len(gpu_transitions) >= 2
    assert len(painter_transitions) >= 2
    assert gpu_transitions[:2] == pytest.approx(painter_transitions[:2], abs=1)
    assert [gpu_rows[index] for index in gpu_transitions[:2]] == [1, 2]
    assert [painter_rows[index] for index in painter_transitions[:2]] == [1, 2]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_image_fill_wrap_scale_and_canvas_anchor_match_painter(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pattern_path = tmp_path / "gpu-fill-pattern.png"
    pattern = QImage(8, 8, QImage.Format.Format_RGBA8888)
    palette = ("#FF2020", "#20FF40", "#2040FF", "#FFE020")
    for y in range(pattern.height()):
        for x in range(pattern.width()):
            pattern.setPixelColor(x, y, QColor(palette[(x // 4) + 2 * (y // 4)]))
    assert pattern.save(str(pattern_path))

    def render(scale_pct: int) -> tuple[list[bytes], bytes]:
        fill = PaintFill(
            mode="image",
            color="#FFFFFF",
            image_path=str(pattern_path),
            image_scale_pct=scale_pct,
        )
        state = KaraokeColorState(text=fill)
        style = _g1_style(
            font_family="Meiryo",
            font_size_px=140,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
            dual_line_layout=False,
            karaoke_colors=KaraokeColors(before=state, after=state),
        )
        track = _g3_fill_track()
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            _, frames = _render_g1_frames(
                renderer, style, (100, 900), force_warp=True, track=track
            )
        return frames, _render_painter_oracle(style, t_ms=900, track=track)

    frames_100, painter_100 = render(100)
    frames_200, painter_200 = render(200)
    assert frames_100[0] == frames_100[1]
    assert frames_200[0] == frames_200[1]
    assert frames_100[0] != frames_200[0]

    def overlapping_diffs(gpu: bytes, painter: bytes) -> list[int]:
        diffs: list[int] = []
        for index in range(0, len(gpu), 4):
            if gpu[index + 3] >= 250 and painter[index + 3] >= 250:
                diffs.append(max(abs(gpu[index + c] - painter[index + c]) for c in range(3)))
        assert len(diffs) > 2_000
        return sorted(diffs)

    for gpu, painter in ((frames_100[1], painter_100), (frames_200[1], painter_200)):
        diffs = overlapping_diffs(gpu, painter)
        assert diffs[len(diffs) // 2] <= 12
        assert diffs[int(len(diffs) * 0.90)] <= 70


def _horizontal_band_fill_transitions(
    payload: bytes, width: int, height: int, dpr: float
) -> list[float]:
    """Logical canvas rows where the sampled band colour changes inside ink.

    Mirrors the Painter's canvas-origin image-fill anchoring: with a correct
    bitmap-brush scale these rows depend only on the pattern, not on the
    render target's dpr.
    """
    bands = (
        (0xFF, 0x20, 0x20),
        (0x20, 0xFF, 0x40),
        (0x20, 0x40, 0xFF),
        (0xFF, 0xE0, 0x20),
    )

    def band_at(row_offset: int) -> int | None:
        for x in range(width // 4, width * 3 // 4, 3):
            offset = row_offset + x * 4
            alpha = payload[offset + 3]
            if alpha < 200:
                continue
            r, g, b = payload[offset], payload[offset + 1], payload[offset + 2]
            for index, (pr, pg, pb) in enumerate(bands):
                if abs(r - pr) + abs(g - pg) + abs(b - pb) < 90:
                    return index
        return None

    transitions: list[float] = []
    previous: int | None = None
    for y in range(height):
        band = band_at(y * width * 4)
        if band is not None:
            if previous is not None and band != previous:
                transitions.append(y / dpr)
            previous = band
    return transitions


def _horizontal_band_fill_row_matches(
    payload: bytes,
    width: int,
    height: int,
    dpr: float,
) -> tuple[int, int]:
    """Return (matching rows, ink rows) against the analytic band layout.

    The pattern is 128px tall with four 32px bands anchored at the canvas
    origin at image_scale 100%: row y must sample band floor((y % 128) / 32).
    """
    bands = (
        (0xFF, 0x20, 0x20),
        (0x20, 0xFF, 0x40),
        (0x20, 0x40, 0xFF),
        (0xFF, 0xE0, 0x20),
    )
    matched = 0
    ink_rows = 0
    for y in range(height):
        row_offset = y * width * 4
        observed = None
        for x in range(width // 4, width * 3 // 4, 3):
            offset = row_offset + x * 4
            alpha = payload[offset + 3]
            if alpha < 200:
                continue
            r, g, b = payload[offset], payload[offset + 1], payload[offset + 2]
            for index, (pr, pg, pb) in enumerate(bands):
                if abs(r - pr) + abs(g - pg) + abs(b - pb) < 90:
                    observed = index
                    break
            if observed is not None:
                break
        if observed is None:
            continue
        ink_rows += 1
        logical_y = y / dpr
        expected = int((logical_y % 128.0) // 32)
        if observed == expected:
            matched += 1
    return matched, ink_rows


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_image_fill_sampling_is_dpr_invariant(monkeypatch, tmp_path) -> None:
    """图片填充采样不得随预览渲染 dpr（窗口大小）漂移。

    回归：D2D 图片画刷的 Scale 未乘 ``layoutReferenceScale``，纹理按物理像素
    原尺寸平铺，小窗（低 dpr）预览里图片相对文字放大、截取区域与大窗/导出
    （dpr=1）不一致，用户无法从预览判断真实导出结果。校验口径：32px 色带
    锚定画布原点按逻辑尺度平铺，每个 ink 行采样到的色带序号 = floor((y%128)/32)。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pattern_path = tmp_path / "gpu-fill-bands.png"
    palette = ("#FF2020", "#20FF40", "#2040FF", "#FFE020")
    pattern = QImage(128, 128, QImage.Format.Format_RGBA8888)
    for band, color in enumerate(palette):
        for y in range(band * 32, (band + 1) * 32):
            for x in range(128):
                pattern.setPixelColor(x, y, QColor(color))
    assert pattern.save(str(pattern_path))

    fill = PaintFill(
        mode="image",
        color="#FFFFFF",
        image_path=str(pattern_path),
        image_scale_pct=100,
    )
    state = KaraokeColorState(text=fill)
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=200,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    track = _g3_fill_track()

    def render(dpr: float) -> tuple[int, int]:
        with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
            renderer.configure_gpu(
                track,
                style,
                width=640,
                height=360,
                fps=60,
                dpr=dpr,
                force_warp=True,
                realization_enabled=False,
            )
            event = renderer.render_gpu_frame(
                500, force_warp=True, frame_index=0
            )
            with SharedFrameRingReader.from_event(event) as reader:
                image = reader.read_qimage(event).convertToFormat(
                    QImage.Format.Format_RGBA8888
                )
                bits = image.constBits()
                bits.setsize(image.sizeInBytes())
                payload = bytes(bits)
        matched, ink_rows = _horizontal_band_fill_row_matches(
            payload, image.width(), image.height(), dpr
        )
        assert ink_rows >= 60, "字形 ink 行数异常"
        return matched, ink_rows

    # 抗锯齿边缘行允许 ±少量误差：阈值取 90%，修复前低 dpr 下周期翻倍、
    # 约半数 ink 行错位，稳定低于该阈值。
    for dpr in (1.0, 0.5):
        matched, ink_rows = render(dpr)
        assert matched / ink_rows >= 0.9, (dpr, matched, ink_rows)

    painter = _render_painter_oracle(style, t_ms=500, track=track)
    matched, ink_rows = _horizontal_band_fill_row_matches(painter, 640, 360, 1.0)
    assert matched / ink_rows >= 0.9, (matched, ink_rows)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_alpha_image_fill_protects_body_from_primary_stroke(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    image_path = tmp_path / "gpu-alpha-fill.png"
    source = QImage(1, 1, QImage.Format.Format_RGBA8888)
    source.fill(0)
    source.setPixelColor(0, 0, QColor(255, 255, 255, 128))
    assert source.save(str(image_path))
    image_fill = PaintFill(
        mode="image", image_path=str(image_path), image_scale_pct=100
    )
    state = KaraokeColorState(
        text=image_fill,
        stroke=PaintFill(mode="solid", color="#FF0000"),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=140,
        stroke_width_px=12,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    track = _g3_fill_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (100,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=100, track=track)
    bounds = _payload_alpha_bounds(painter)
    center_y = (bounds[1] + bounds[3]) // 2
    outer_index = (center_y * 640 + bounds[0] + 2) * 4
    inside_index = (center_y * 640 + bounds[0] + 8) * 4
    gpu_outer = tuple(frames[0][outer_index : outer_index + 4])
    gpu_inside = tuple(frames[0][inside_index : inside_index + 4])
    painter_inside = tuple(painter[inside_index : inside_index + 4])

    assert gpu_outer[0] > gpu_outer[1] + 150
    assert abs(gpu_inside[0] - gpu_inside[1]) <= 5
    assert abs(painter_inside[0] - painter_inside[1]) <= 5


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_image_fill_file_signature_invalidates_scene_cache(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    image_path = tmp_path / "gpu-hot-image.png"

    def save(width: int, color: str) -> None:
        image = QImage(width, 4, QImage.Format.Format_RGBA8888)
        image.fill(QColor(color))
        assert image.save(str(image_path))

    save(4, "#FF2020")
    fill = PaintFill(mode="image", image_path=str(image_path), image_scale_pct=100)
    state = KaraokeColorState(text=fill)
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=140,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    track = _g3_fill_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first_configured, first = _render_g1_frames(
            renderer, style, (100,), force_warp=True, track=track
        )
        save(5, "#2040FF")
        second_configured, second = _render_g1_frames(
            renderer, style, (100,), force_warp=True, track=track
        )

    assert second_configured["cache_misses"] == first_configured["cache_misses"] + 1
    assert first_configured["image_cache_misses"] == 1
    assert second_configured["image_cache_misses"] == 1
    assert second_configured["image_cache_size"] == 2
    assert first[0] != second[0]
    assert any(
        first[0][index] > first[0][index + 2] + 100 and first[0][index + 3] > 0
        for index in range(0, len(first[0]), 4)
    )
    assert any(
        second[0][index + 2] > second[0][index] + 100 and second[0][index + 3] > 0
        for index in range(0, len(second[0]), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("resource_cache", [True, False])
def test_gpu_png_fill_survives_cross_config_resource_cache(
    monkeypatch, tmp_path, resource_cache: bool
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "1" if resource_cache else "0")
    image_path = tmp_path / "persistent-fill.png"
    image = QImage(8, 8, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#20A0FF"))
    assert image.save(str(image_path))
    fill = PaintFill(mode="image", image_path=str(image_path), image_scale_pct=100)
    state = KaraokeColorState(text=fill)
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=100,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    track = _g3_fill_track()

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first_configured, first = _render_g1_frames(
            renderer, style, (100,), force_warp=True, track=track
        )
        second_configured, second = _render_g1_frames(
            renderer,
            replace(style, viewport_offset_x=1),
            (100,),
            force_warp=True,
            track=track,
        )

    assert first_configured["image_cache_misses"] == 1
    assert second_configured["image_cache_misses"] == (0 if resource_cache else 1)
    assert second_configured["image_cache_hits"] >= 1
    assert (second_configured["image_build_ms"] == 0.0) is resource_cache
    assert second_configured["image_cache_size"] == 1
    assert first[0] != second[0]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_cross_config_image_cache_evicts_lru(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_RESOURCE_CACHE", "1")
    monkeypatch.setenv("KROK_GPU_IMAGE_CACHE_CAPACITY", "1")

    def make_image(name: str, color: str) -> Path:
        path = tmp_path / name
        image = QImage(4, 4, QImage.Format.Format_RGBA8888)
        image.fill(QColor(color))
        assert image.save(str(path))
        return path

    red = make_image("red.png", "#FF2020")
    blue = make_image("blue.png", "#2040FF")

    def image_style(path: Path, offset: int) -> Style:
        fill = PaintFill(mode="image", image_path=str(path), image_scale_pct=100)
        state = KaraokeColorState(text=fill)
        return _g1_style(
            font_size_px=100,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
            dual_line_layout=False,
            viewport_offset_x=offset,
            karaoke_colors=KaraokeColors(before=state, after=state),
        )

    track = _g3_fill_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        first = renderer.configure_gpu(
            track, image_style(red, 0), width=640, height=360, fps=60,
            force_warp=True, realization_enabled=False,
        )
        second = renderer.configure_gpu(
            track, image_style(blue, 1), width=640, height=360, fps=60,
            force_warp=True, realization_enabled=False,
        )
        third = renderer.configure_gpu(
            track, image_style(red, 2), width=640, height=360, fps=60,
            force_warp=True, realization_enabled=False,
        )

    assert first["image_cache_misses"] == 1
    assert first["image_cache_evictions"] == 0
    assert second["image_cache_misses"] == 1
    assert second["image_cache_evictions"] == 1
    assert third["image_cache_misses"] == 1
    assert third["image_cache_evictions"] == 1
    assert third["image_cache_size"] == 1
    assert third["image_cache_capacity"] == 1


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_role_main_and_ruby_shadows_match_painter_direction(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def colors(shadow: str) -> KaraokeColors:
        state = KaraokeColorState(
            text=PaintFill(mode="solid", color="#FFFFFF"),
            stroke=PaintFill(mode="solid", color="#202020"),
            shadow=PaintFill(mode="solid", color=shadow),
        )
        return KaraokeColors(before=state, after=state)

    style = _g1_style(
        font_family="Meiryo",
        font_size_px=84,
        ruby_font_family="Meiryo",
        ruby_font_size_px=34,
        stroke_width_px=2,
        stroke2_enabled=False,
        decoration_kind="none",
        dual_line_layout=False,
        custom_style_schemes={
            "lead": SubtitleStyleScheme(
                font_family="Meiryo",
                font_size_px=84,
                stroke_width_px=2,
                stroke2_enabled=False,
                decoration_kind="shadow",
                shadow_offset_x=14,
                shadow_offset_y=9,
                karaoke_colors=colors("#20FF40"),
                ruby_font_family="Meiryo",
                ruby_font_size_px=34,
                ruby_stroke_width_px=1,
                ruby_stroke2_enabled=False,
                ruby_decoration_kind="shadow",
                ruby_shadow_offset_x=-10,
                ruby_shadow_offset_y=6,
                ruby_karaoke_colors=colors("#FF20E0"),
            )
        },
    )
    track = _g3_role_ruby_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (300,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=300, track=track)

    def color_bounds(payload: bytes, kind: str) -> tuple[int, int, int, int]:
        xs: list[int] = []
        ys: list[int] = []
        for index in range(0, len(payload), 4):
            red, green, blue, alpha = payload[index : index + 4]
            visible = alpha > 0 and (
                (green > red + 50 and green > blue + 50)
                if kind == "green"
                else (red > green + 50 and blue > green + 50)
            )
            if visible:
                pixel = index // 4
                xs.append(pixel % 640)
                ys.append(pixel // 640)
        assert xs and ys
        return min(xs), min(ys), max(xs), max(ys)

    for kind in ("green", "magenta"):
        gpu_bounds = color_bounds(frames[0], kind)
        painter_bounds = color_bounds(painter, kind)
        assert abs(
            (gpu_bounds[0] + gpu_bounds[2]) / 2
            - (painter_bounds[0] + painter_bounds[2]) / 2
        ) <= 12
        assert abs(
            (gpu_bounds[1] + gpu_bounds[3]) / 2
            - (painter_bounds[1] + painter_bounds[3]) / 2
        ) <= 14


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("target", ["main", "inline", "ruby"])
@pytest.mark.parametrize("animation", ["none", "utopia"])
@pytest.mark.parametrize("force_warp,baked", [(False, False), (False, True), (True, False)])
def test_gpu_zero_offset_shadow_does_not_leak_during_karaoke(
    monkeypatch, target, animation, force_warp, baked,
) -> None:
    """Disabled after shadow must equal none before/during/after each wipe."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    before = KaraokeColorState(
        text=PaintFill(color="#F5F5F5"), stroke=PaintFill(color="#171717"),
        stroke2=PaintFill(color="#00FFFFFF"), shadow=PaintFill(color="#171717"),
    )
    after = KaraokeColorState(
        text=PaintFill(color="#00A6FF"), stroke=PaintFill(color="#FFFFFF"),
        stroke2=PaintFill(color="#00A6FF"), shadow=PaintFill(color="#E1E196"),
    )
    style = _g1_style(
        font_family="Meiryo", font_size_px=100, stroke_width_px=15,
        stroke2_enabled=True, stroke2_width_px=8,
        decoration_kind="shadow", decoration_kind_before="glow", decoration_before_sync=False,
        glow_before_radius_px=8, glow_before_concentration_level=0,
        shadow_offset_x=0, shadow_offset_y=0,
        karaoke_colors=KaraokeColors(before=before, after=after),
        karaoke_anim=animation, entry_anim="none", exit_anim="none",
        dual_line_layout=False,
    )
    chars = [TimingChar(text, start) for text, start in zip("ABCD", (1000, 1250, 2400, 2700))]
    track = TimingTrack(lines=[TimingLine(
        chars=chars, end_ms=3000,
        display_start_override_ms=0, display_end_override_ms=3500,
    )])
    if target == "inline":
        for char in chars:
            char.role_label = "mio"
        style = replace(style, custom_style_schemes={"mio": SubtitleStyleScheme(
            decoration_kind="shadow", decoration_kind_before="glow",
            decoration_before_sync=False, shadow_offset_x=0, shadow_offset_y=0,
            karaoke_colors=style.karaoke_colors,
        )})
    elif target == "ruby":
        track.rubies = [RubyAnnotation(kanji="ABCD", reading="abcd",
            reading_parts=list("abcd"), reading_part_ms=[1250, 2400, 2700],
            pos_start_ms=1000, pos_end_ms=3000)]
        style = replace(style, decoration_kind="none", decoration_kind_before="none",
            ruby_decoration_kind="shadow", ruby_decoration_kind_before="glow",
            ruby_glow_before_radius_px=8, ruby_shadow_offset_x=0, ruby_shadow_offset_y=0)

    if target == "inline":
        disabled = replace(style, custom_style_schemes={
            "mio": replace(style.custom_style_schemes["mio"], decoration_kind="none")})
    else:
        disabled = replace(style, **{"ruby_decoration_kind" if target == "ruby" else "decoration_kind": "none"})
    timestamps = (500, 1100, 1800, 2900, 3200)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        _, shadow = _render_g1_frames(
            renderer, style, timestamps, force_warp=force_warp, track=track,
            realization_enabled=baked, wait_realizations=baked,
        )
        _, none = _render_g1_frames(
            renderer, disabled, timestamps, force_warp=force_warp, track=track,
            realization_enabled=baked, wait_realizations=baked,
        )
    for timestamp, actual, expected in zip(timestamps, shadow, none):
        assert actual == expected, f"zero-offset {target} shadow leaked at {timestamp} ms"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_utopia_after_shadow_skips_unstarted_characters(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    # At 1.5 s A is wiping, B is still before. Its thick outline must not
    # leak the after shadow past B's resting wipe edge, even with real offsets.
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("A", 1000), TimingChar("B", 4000)], end_ms=5000,
        display_start_override_ms=0, display_end_override_ms=5500,
    )])
    colors = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#FFFFFF")),
        after=KaraokeColorState(
            text=PaintFill(color="#FFFFFF"), shadow=PaintFill(color="#E1E196"),
        ),
    )
    style = _g1_style(
        font_family="Meiryo", font_family_latin="Meiryo", font_size_px=100,
        stroke_width_px=15, stroke2_enabled=True, stroke2_width_px=8,
        decoration_before_sync=False, decoration_kind_before="none",
        decoration_kind="shadow", shadow_offset_x=2, shadow_offset_y=2,
        karaoke_anim="utopia", karaoke_colors=colors, dual_line_layout=False,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (1500, 5000), force_warp=True, track=track,
        )
    def yellow_mask(payload):
        rgba = np.frombuffer(payload, dtype=np.uint8).reshape(360, 640, 4).astype(int)
        return ((rgba[:, :, 0] > rgba[:, :, 2] + 25)
                & (rgba[:, :, 1] > rgba[:, :, 2] + 25) & (rgba[:, :, 3] > 10))
    active, complete = map(yellow_mask, frames)
    assert active[:, :320].any(), "The started character must retain its shadow"
    assert not active[:, 320:].any(), "An unstarted character leaked its after shadow"
    assert complete[:, 320:].any(), "The later character must gain its shadow after singing"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_shadow_wipe_splits_source_before_offset(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        shadow=PaintFill(mode="solid", color="#20FF40"),
    )
    after = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        shadow=PaintFill(mode="solid", color="#2040FF"),
    )
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=140,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_offset_x=18,
        shadow_offset_y=8,
        dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=before, after=after),
    )
    track = _g3_fill_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=500, track=track)

    def colored_x(payload: bytes, blue: bool) -> tuple[int, int]:
        xs = []
        for index in range(0, len(payload), 4):
            red, green, value_blue, alpha = payload[index : index + 4]
            match = alpha > 0 and (
                value_blue > green + 60 and value_blue > red + 20
                if blue
                else green > value_blue + 60 and green > red + 60
            )
            if match:
                xs.append((index // 4) % 640)
        assert xs
        return min(xs), max(xs)

    # The centered block is half sung. Both halves of its shadow must move
    # with the source glyph's projected midpoint, including the shared edge.
    # Painter clips its already-offset bitmap at screen x=320.
    after_left, after_right = colored_x(frames[0], True)
    before_left, before_right = colored_x(frames[0], False)
    assert abs(after_left - colored_x(painter, True)[0]) <= 5
    assert abs(before_right - colored_x(painter, False)[1]) <= 5
    midpoint = 640 // 2 + style.shadow_offset_x
    assert after_left < midpoint - 20 and before_right > midpoint + 20
    assert abs(after_right + 1 - midpoint) <= 2
    assert abs(before_left - midpoint) <= 2


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_ruby_uses_n3_multi_pass_glow(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    base = _g1_style(
        font_family="Meiryo",
        base_color="#FFFFFF",
        fill_color="#FFFFFF",
        ruby_color="#FF2030",
        ruby_font_size_px=36,
        ruby_gap_px=4,
        ruby_stroke_width_px=3,
        ruby_stroke2_enabled=False,
        decoration_kind="shadow",
        ruby_decoration_kind="glow",
        shadow_color="#00FF40",
        ruby_glow_before_radius_px=8,
        ruby_glow_after_radius_px=8,
        ruby_glow_concentration_level=0,
    )
    high = replace(base, ruby_glow_concentration_level=2)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, low_frames = _render_g1_frames(
            renderer,
            base,
            (1_000,),
            force_warp=True,
            track=_g3_ruby_track(),
        )
        _, high_frames = _render_g1_frames(
            renderer,
            high,
            (1_000,),
            force_warp=True,
            track=_g3_ruby_track(),
        )

    low_alpha = low_frames[0][3::4]
    high_alpha = high_frames[0][3::4]
    assert sum(high_alpha) > sum(low_alpha)
    assert _alpha_count(high_frames[0]) >= _alpha_count(low_frames[0])
    assert any(
        payload[index + 1] > payload[index] + 20 and payload[index + 3] > 0
        for payload in high_frames
        for index in range(0, len(payload), 4)
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g3_ruby_uses_independent_before_and_after_glow_radii(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        decoration_kind="shadow",
        # 注意不能把 shadow_color 清成 #00000000 来关主文字阴影：注音发光
        # 的颜色同样取自配色矩阵的 shadow 槽（跟随主文字时即该标量），
        # 清零会让光晕全透明、半径设定整体失效——本测试曾因此空转，只
        # 靠 before 层双层叠加（2026-10 已修的 α²）撑过断言。主文字阴影
        # 用 offsets=0 关闭即可，shadow_color 保持不透明。
        shadow_offset_x=0,
        shadow_offset_y=0,
        ruby_font_size_px=36,
        ruby_stroke_width_px=3,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=2,
        ruby_glow_after_radius_px=12,
        ruby_glow_concentration_level=1,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, frames = _render_g1_frames(
            renderer,
            style,
            (0, 1_999),
            force_warp=True,
            track=_g3_ruby_track(),
        )

    before_alpha_mass = sum(frames[0][3::4])
    after_alpha_mass = sum(frames[1][3::4])
    # 走字前 r=2、走字后 r=12：大半径的光晕摊到字形外，可见 alpha 质量
    # 显著增加（实测 ≈1.41x）；同半径对照组（2/2、12/12）约 1.003~1.009x，
    # 1.01 阈值能可靠区分半径是否独立生效。
    assert after_alpha_mass > before_alpha_mass * 1.01


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_ruby_before_glow_keeps_full_leading_halo(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    transparent = KaraokeColorState(
        text=PaintFill(mode="solid", color="#00000000"),
        stroke=PaintFill(mode="solid", color="#00000000"),
        shadow=PaintFill(mode="solid", color="#00000000"),
    )
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFFFF"),
        stroke=PaintFill(mode="solid", color="#FF101010"),
        shadow=PaintFill(mode="solid", color="#FF2040FF"),
    )
    after = replace(before, shadow=PaintFill(mode="solid", color="#FFFF2040"))
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("星", 1_000)],
                end_ms=2_000,
                display_start_override_ms=0,
                display_end_override_ms=2_500,
            )
        ],
        rubies=[
            RubyAnnotation(
                kanji="星",
                reading="ほし",
                reading_parts=["ほ", "し"],
                reading_part_ms=[1_500],
                pos_start_ms=1_000,
                pos_end_ms=2_000,
            )
        ],
    )
    style = _g1_style(
        font_family="Meiryo",
        font_size_px=96,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        karaoke_colors=KaraokeColors(before=transparent, after=transparent),
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=42,
        ruby_stroke_width_px=2,
        ruby_stroke2_enabled=False,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=12,
        ruby_glow_after_radius_px=12,
        ruby_glow_concentration_level=1,
        ruby_karaoke_colors=KaraokeColors(before=before, after=after),
        dual_line_layout=False,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=500, track=track)

    def blue_profile(payload: bytes) -> tuple[int, int, int, int]:
        xs: list[int] = []
        alpha_mass = 0
        for index in range(0, len(payload), 4):
            red, green, blue, alpha = payload[index : index + 4]
            if blue > red + 30 and blue > green + 15 and alpha > 0:
                xs.append((index // 4) % 640)
                alpha_mass += alpha
        assert xs
        return min(xs), max(xs), len(xs), alpha_mass

    gpu_profile = blue_profile(gpu[0])
    painter_profile = blue_profile(painter)
    assert abs(gpu_profile[0] - painter_profile[0]) <= 8
    assert abs(gpu_profile[1] - painter_profile[1]) <= 8
    assert gpu_profile[2] >= painter_profile[2] * 0.85
    assert gpu_profile[3] >= painter_profile[3] * 0.90


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_utopia_before_glow_uses_character_local_wipe_scope(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, style = _g4_utopia_main_scene()
    before = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFFFF"),
        stroke=PaintFill(mode="solid", color="#FF101010"),
        shadow=PaintFill(mode="solid", color="#FF2040FF"),
    )
    after = replace(before, shadow=PaintFill(mode="solid", color="#FFFF2040"))
    style = replace(
        style,
        glow_before_radius_px=12,
        glow_after_radius_px=12,
        karaoke_colors=KaraokeColors(before=before, after=after),
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, (350,), force_warp=True, track=track
        )
    painter = _render_painter_oracle(style, t_ms=350, track=track)

    def blue_bounds(payload: bytes) -> tuple[int, int, int, int]:
        xs: list[int] = []
        ys: list[int] = []
        for index in range(0, len(payload), 4):
            red, green, blue, alpha = payload[index : index + 4]
            if blue > red + 30 and blue > green + 15 and alpha > 0:
                pixel = index // 4
                xs.append(pixel % 640)
                ys.append(pixel // 640)
        assert xs and ys
        return min(xs), min(ys), max(xs), max(ys)

    gpu_bounds = blue_bounds(gpu[0])
    painter_bounds = blue_bounds(painter)
    assert abs(gpu_bounds[0] - painter_bounds[0]) <= 8
    assert abs(gpu_bounds[2] - painter_bounds[2]) <= 12


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_alignment_uses_visible_ink_bounds(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            _g1_track(),
            _g1_style(dual_line_layout=False, decoration_kind="none"),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
        )
        event = renderer.render_gpu_frame(750, force_warp=True)
        with SharedFrameRingReader.from_event(event) as reader:
            slot = reader.read_frame(event)

    left, top, right, bottom = _alpha_bounds(slot)
    assert abs((left + right) / 2.0 - slot.width / 2.0) <= 2.0
    # legacy 单行居中按「主行盒 + 样式级注音预留」整块居中，可见墨迹
    # 中心因此低于画面中心半个注音预留。
    from krok_helper.subtitle_render.engine.render.effects import (
        ruby_vertical_extra as _ruby_extra,
    )
    from krok_helper.subtitle_render.engine.ruby import build_ruby_font as _ruby_font
    from PyQt6.QtGui import QFontMetrics as _QFontMetrics

    style = _g1_style(dual_line_layout=False, decoration_kind="none")
    reserve = _ruby_extra(style, _QFontMetrics(_ruby_font(style)))
    assert reserve > 0
    assert abs((top + bottom) / 2.0 - slot.height / 2.0 - reserve / 2.0) <= 4.0


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_hardware_and_warp_are_pixel_bounded(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        info = renderer.backend_info()
        if not info.get("available"):
            pytest.skip("hardware Direct2D adapter is unavailable")
        _, hardware = _render_g1_frames(renderer, _g1_style(), (750,), force_warp=False)
        _, warp = _render_g1_frames(renderer, _g1_style(), (750,), force_warp=True)

    hardware_alpha = hardware[0][3::4]
    warp_alpha = warp[0][3::4]
    differing_alpha = sum(a != b for a, b in zip(hardware_alpha, warp_alpha))
    max_alpha_delta = max(abs(a - b) for a, b in zip(hardware_alpha, warp_alpha))
    premultiplied_deltas = [
        abs(
            hardware[0][index + channel] * hardware[0][index + 3] // 255
            - warp[0][index + channel] * warp[0][index + 3] // 255
        )
        for index in range(0, len(hardware[0]), 4)
        for channel in range(3)
    ]
    assert differing_alpha <= len(hardware_alpha) * 0.01
    # Direct2D hardware and WARP use slightly different edge antialiasing at a
    # small number of pixels. Gate the aggregate premultiplied image error,
    # which is stable and meaningful even where straight RGB has tiny alpha.
    assert sum(abs(a - b) for a, b in zip(hardware_alpha, warp_alpha)) / len(hardware_alpha) <= 0.05
    # 2026-10-11 回退链对齐 Qt（CJK 回退 SimSun）后实测 0.0646：宋体细
    # 笔画在硬件/WARP 两侧光栅的 AA 差略升，阈值 0.06 → 0.08。
    assert sum(premultiplied_deltas) / len(premultiplied_deltas) <= 0.08
    # SimSun's thin edges can differ at one hardware/WARP sample (measured
    # max 114 over 230400 pixels, mean 0.0354). Keep the aggregate gates above
    # and permit at most one such edge sample, bounded by half opacity.
    assert sum(abs(a - b) > 96 for a, b in zip(hardware_alpha, warp_alpha)) <= 1
    assert max_alpha_delta <= 128


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    "viewport_changes,bounds_tolerance",
    [
        ({"viewport_offset_x": 90, "viewport_offset_y": 40}, 3),
        ({"viewport_scale_pct": 150, "viewport_align": "top_left"}, 5),
        ({"viewport_rotation_deg": 30}, 5),
        (
            {
                "viewport_scale_pct": 125,
                "viewport_rotation_deg": -20,
                "viewport_offset_x": -35,
                "viewport_offset_y": 24,
                "viewport_align": "bottom_right",
            },
            6,
        ),
    ],
)
def test_gpu_g4_viewport_transform_matches_painter(
    monkeypatch,
    viewport_changes: dict[str, object],
    bounds_tolerance: int,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        decoration_kind="glow",
        shadow_color="#00FF40",
        glow_radius_px=8,
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=1,
        **viewport_changes,
    )
    timestamps = (250, 750, 1_499)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms)
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True
        )

    for gpu_frame, painter_frame in zip(gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= bounds_tolerance
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (viewport_changes, gpu_bounds, painter_bounds)
    gpu_full = sum(gpu[-1][3::4])
    painter_full = sum(painter[-1][3::4])
    for gpu_frame, painter_frame in zip(gpu, painter):
        assert abs(
            sum(gpu_frame[3::4]) / gpu_full
            - sum(painter_frame[3::4]) / painter_full
        ) <= 0.04


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    "direction_changes",
    [{}, {"vertical": True}, {"right_to_left": True}],
)
def test_gpu_g4_viewport_transform_preserves_ruby_direction_layout(
    monkeypatch,
    direction_changes: dict[str, object],
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=64,
        dual_line_layout=False,
        decoration_kind="shadow",
        shadow_offset_x=7,
        shadow_offset_y=9,
        ruby_font_family="Meiryo",
        ruby_font_family_latin="Meiryo",
        ruby_font_follow_main=False,
        ruby_font_size_px=28,
        ruby_gap_px=4,
        ruby_stroke_width_px=2,
        ruby_stroke2_enabled=True,
        ruby_stroke2_width_px=1,
        ruby_decoration_kind="glow",
        ruby_glow_before_radius_px=7,
        ruby_glow_after_radius_px=7,
        ruby_glow_concentration_level=1,
        viewport_scale_pct=115,
        viewport_rotation_deg=12,
        viewport_offset_x=18,
        viewport_offset_y=-11,
        viewport_align="center",
        **direction_changes,
    )
    timestamps = (500, 1_500)
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=_g3_ruby_track())
        for t_ms in timestamps
    ]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer,
            style,
            timestamps,
            force_warp=True,
            track=_g3_ruby_track(),
        )

    for gpu_frame, painter_frame in zip(gpu, painter):
        assert all(
            abs(actual - expected) <= 15
            for actual, expected in zip(
                _payload_alpha_bounds(gpu_frame),
                _payload_alpha_bounds(painter_frame),
            )
        ), (
            direction_changes,
            _payload_alpha_bounds(gpu_frame),
            _payload_alpha_bounds(painter_frame),
        )
    assert abs(
        sum(gpu[0][3::4]) / sum(gpu[-1][3::4])
        - sum(painter[0][3::4]) / sum(painter[-1][3::4])
    ) <= 0.05


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g4_viewport_transform_applies_to_title_and_volume_signal(
    monkeypatch,
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        meta=TimingTrackMeta(title="GPU", artist="CPU"),
        lines=[TimingLine(chars=[TimingChar("Signal", 4_000)], end_ms=5_000)],
    )
    title = TitleOverlay(
        enabled=True,
        text_template="{title} / {artist}",
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=40,
        fill=PaintFill(mode="solid", color="#40FF60"),
        stroke=PaintFill(mode="solid", color="#102010"),
        stroke_width_px=2,
        anchor="top_left",
        align="left",
        offset_x=37,
        offset_y=29,
        show_mode="head",
        duration_ms=2_000,
        fade_in_ms=0,
        fade_out_ms=0,
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        title_overlays=[title],
        dual_line_layout=False,
        line_lead_in_ms=500,
        line_tail_ms=500,
        lit_enabled=True,
        lit_style="volume",
        signals_duration_ms=4_000,
        lit_waiting_time_ms=0,
        lit_time_offset_ms=0,
        lit_opacity_pct=80,
        lit_stroke_width=2,
        volume_size=42,
        volume_column_width=12,
        volume_column_count=4,
        volume_column_spacing=3,
        viewport_scale_pct=110,
        viewport_rotation_deg=-10,
        viewport_offset_x=-16,
        viewport_offset_y=12,
        viewport_align="center",
    )
    scenarios = [
        (replace(style, lit_enabled=False), 1_000),
        (replace(style, title_overlays=[]), 3_000),
    ]
    painter = [
        _render_painter_oracle(layer_style, t_ms=t_ms, track=track)
        for layer_style, t_ms in scenarios
    ]
    gpu: list[bytes] = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for layer_style, t_ms in scenarios:
            _, frames = _render_g1_frames(
                renderer, layer_style, (t_ms,), force_warp=True, track=track
            )
            gpu.append(frames[0])

    for gpu_frame, painter_frame in zip(gpu, painter):
        gpu_bounds = _payload_alpha_bounds(gpu_frame)
        painter_bounds = _payload_alpha_bounds(painter_frame)
        assert all(
            abs(actual - expected) <= 15
            for actual, expected in zip(gpu_bounds, painter_bounds)
        ), (gpu_bounds, painter_bounds)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_overlapping_titles_render_simultaneously(monkeypatch) -> None:
    """时间重叠的两个标题必须同时显示（GPU 去重与 lane 定位回归护栏）。

    - 所有标题行的 ``sourceIndex`` 若同为 -1，D2D 活动行按
      (sourceIndex, sourceLineIndex) 去重会把第二个标题整块丢掉；
    - ``lane`` 若做跨标题唯一化，``dy = firstBaseline + step*lane`` 会把
      第二个标题推出屏幕。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def title(name: str, text: str, anchor: str) -> TitleOverlay:
        return TitleOverlay(
            enabled=True,
            name=name,
            text_template=text,
            layout_index=None,
            anchor=anchor,  # type: ignore[arg-type]
            show_mode="whole",
            fade_in_ms=0,
            fade_out_ms=0,
            font_size_px=28,
        )

    style = _g1_style(
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="shadow",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
        dual_line_layout=False,
        title_overlays=[
            title("A", "AAAAAA", "top_left"),
            title("B", "BBBBBB", "bottom_right"),
        ],
    )
    track = _g1_track()

    def quadrant_pixels(frame: bytes, box: tuple[int, int, int, int]) -> int:
        x0, y0, x1, y1 = box
        stride = 640 * 4
        count = 0
        for y in range(y0, y1):
            row = frame[y * stride:(y * stride) + stride]
            for x in range(x0, x1):
                if row[x * 4 + 3] > 40:
                    count += 1
        return count

    top_left = (0, 0, 300, 120)
    bottom_right = (340, 240, 640, 360)
    painter_frame = _render_painter_oracle(style, t_ms=500, track=track)
    assert quadrant_pixels(painter_frame, top_left) > 50
    assert quadrant_pixels(painter_frame, bottom_right) > 50

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu_frames = _render_g1_frames(renderer, style, (500,), force_warp=True, track=track)
    assert quadrant_pixels(gpu_frames[0], top_left) > 50
    assert quadrant_pixels(gpu_frames[0], bottom_right) > 50


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_basic_frame_matches_python_painter_within_bounded_diff(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        shadow_color="#00000000",
        shadow_offset_x=0,
        shadow_offset_y=0,
    )
    python_payload = _render_painter_oracle(style)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu_frames = _render_g1_frames(renderer, style, (750,), force_warp=True)
    gpu_payload = gpu_frames[0]

    assert _alpha_count(python_payload) > 0
    assert _alpha_count(gpu_payload) > 0
    python_slot = type(
        "PainterFrame",
        (),
        {"payload": python_payload, "width": 640, "height": 360, "stride": 640 * 4},
    )()
    gpu_slot = type(
        "GpuFrame",
        (),
        {"payload": gpu_payload, "width": 640, "height": 360, "stride": 640 * 4},
    )()
    python_bounds = _alpha_bounds(python_slot)
    gpu_bounds = _alpha_bounds(gpu_slot)
    assert all(abs(a - b) <= 2 for a, b in zip(python_bounds, gpu_bounds)), (
        python_bounds,
        gpu_bounds,
    )

    channel_deltas = [abs(a - b) for a, b in zip(python_payload, gpu_payload)]
    assert sum(channel_deltas) / len(channel_deltas) < 1.0
    assert sum(delta > 8 for delta in channel_deltas) < 10_000


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_g1_n3_glow_matches_python_painter_within_bounded_diff(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(
        font_family="Meiryo",
        decoration_kind="glow",
        shadow_color="#00FF40",
        glow_radius_px=8,
        glow_before_radius_px=8,
        glow_after_radius_px=8,
        glow_concentration_level=1,
    )
    python_payload = _render_painter_oracle(style)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        _, gpu_frames = _render_g1_frames(renderer, style, (750,), force_warp=True)
    gpu_payload = gpu_frames[0]

    python_slot = type(
        "PainterGlowFrame",
        (),
        {"payload": python_payload, "width": 640, "height": 360, "stride": 640 * 4},
    )()
    gpu_slot = type(
        "GpuGlowFrame",
        (),
        {"payload": gpu_payload, "width": 640, "height": 360, "stride": 640 * 4},
    )()
    assert all(
        abs(a - b) <= 2
        for a, b in zip(_alpha_bounds(python_slot), _alpha_bounds(gpu_slot))
    )
    channel_deltas = [abs(a - b) for a, b in zip(python_payload, gpu_payload)]
    # Exact DirectWrite design bearings produce a slightly different glow edge
    # than QPainter's font-engine approximation; geometry and aggregate pixels
    # remain tightly bounded.
    assert sum(channel_deltas) / len(channel_deltas) < 1.3
    assert sum(delta > 8 for delta in channel_deltas) < 15_000


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("ipa", [False, True])
def test_gpu_export_pipeline_matches_serial_frames(monkeypatch, ipa) -> None:
    """G7: the two-slot pipelined export yields the same bytes as serial renders."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtGui import QImage

    from krok_helper.subtitle_render.engine.export.native_export import iter_gpu_rgba_frames

    track = _g1_track()
    if ipa:
        track = TimingTrack(
            lines=[TimingLine(chars=[TimingChar("ɛ̃", 0, checkpoint_ms=[0, 50]),
                TimingChar("t͡ʃ", 100)], end_ms=250)],
            rubies=[RubyAnnotation(kanji="ɛ̃t͡ʃ", reading="ɛ̃t͡ʃ",
                reading_parts=["ɛ̃", "", "t͡ʃ"], reading_part_ms=[50, 100],
                pos_start_ms=0, pos_end_ms=250)],
        )
    style = _g1_style(
        decoration_kind="glow",
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        glow_concentration_level=1,
    )
    width, height, fps, total = 320, 180, 60, 16

    pipelined = list(
        iter_gpu_rgba_frames(
            track,
            style,
            width=width,
            height=height,
            fps=fps,
            total_frames=total,
            renderer_path=_renderer_path(),
            force_warp=True,
        )
    )

    serial: list[bytes] = []
    shm_key = f"test-gpu-serial-{uuid.uuid4().hex}"
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            track, style, width=width, height=height, fps=fps, force_warp=True
        )
        reader = None
        try:
            for frame_index in range(total):
                event = renderer.render_gpu_frame(
                    int(round(frame_index * 1000 / fps)),
                    force_warp=True,
                    generation=1,
                    frame_index=frame_index,
                    shm_key=shm_key,
                    include_checksum=False,
                    readback_bands=True,
                )
                if reader is None:
                    reader = SharedFrameRingReader.from_event(event)
                    reader.attach()
                image = reader.read_qimage(event).convertToFormat(
                    QImage.Format.Format_RGBA8888
                )
                bits = image.constBits()
                bits.setsize(image.sizeInBytes())
                serial.append(bytes(bits))
        finally:
            if reader is not None:
                reader.close()

    assert len(pipelined) == total
    assert sum(frame[3::4].count(0) < len(frame) // 4 for frame in pipelined) > 0
    assert pipelined == serial


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_export_resume_from_frame_matches_uninterrupted(monkeypatch) -> None:
    """A restart at frame k must splice byte-identical frames into the stream."""

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.engine.export.native_export import (
        iter_gpu_rgba_frames,
    )

    track = _g1_track()
    style = _g1_style(
        decoration_kind="glow",
        glow_before_radius_px=6,
        glow_after_radius_px=6,
        glow_concentration_level=1,
    )
    width, height, fps, total = 320, 180, 30, 8
    resume_at = 3

    def render(*, total_frames: int, start_frame: int) -> list[bytes]:
        return list(
            iter_gpu_rgba_frames(
                track,
                style,
                width=width,
                height=height,
                fps=fps,
                total_frames=total_frames,
                start_frame=start_frame,
                renderer_path=_renderer_path(),
                force_warp=True,
            )
        )

    reference = render(total_frames=total, start_frame=0)
    first = render(total_frames=resume_at, start_frame=0)
    second = render(total_frames=total - resume_at, start_frame=resume_at)

    assert len(reference) == total
    assert len(first) == resume_at
    assert len(second) == total - resume_at
    assert first + second == reference


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_negative_margins_move_like_painter(monkeypatch) -> None:
    """Negative margins remain effective and consistent across both backends."""

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(char, 0), TimingChar("B", 500)],
                end_ms=1_000,
                display_start_override_ms=0,
                display_end_override_ms=2_000,
            )
            for char in "AC"
        ],
        page_plan=TrackPagePlan([TrackSection([TrackPage(2, "default")])]),
    )
    styles = []
    for margin_px in (0, -40):
        styles.append(
            _g1_style(
                dual_line_layout=True,
                line_y_position="bottom",
                line_horizontal_layout="asymmetric",
                smart_horizontal="none",
                line_alignments=["left", "right"],
                line_y_margin_px=margin_px,
                horizontal_margin_px=margin_px,
                upper_line_left_margin_px=margin_px,
                lower_line_right_margin_px=margin_px,
                line_lead_in_ms=0,
                line_tail_ms=0,
                entry_anim="none",
                exit_anim="none",
            )
        )

    gpu_bounds_by_margin = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        for style in styles:
            _, frames = _render_g1_frames(
                renderer, style, (1_200,), force_warp=True, track=track
            )
            painter = _render_painter_oracle(style, t_ms=1_200, track=track)
            gpu_bounds = _payload_alpha_bounds(frames[0])
            painter_bounds = _payload_alpha_bounds(painter)
            assert all(
                abs(actual - expected) <= 4
                for actual, expected in zip(gpu_bounds, painter_bounds)
            ), (gpu_bounds, painter_bounds)
            gpu_bounds_by_margin.append(gpu_bounds)

    assert gpu_bounds_by_margin[1] != gpu_bounds_by_margin[0]


def _concurrent_wipe_track() -> TimingTrack:
    """一行里两处同时走字。

    ``D`` 显式写了释放点（1600），比后面 ``E`` 的起点（800）晚 —— 这是 SUG 里
    主唱段与和声段交叠时的常见轴型（``sentence_end_ts`` 越过了下一段的起点）。
    以前 ``compute_char_intervals`` 会把它夹到下一字起点，``D`` 于是瞬间跳满；
    现在两个前沿各走各的。

    这里**故意不带角色标签**：带角色的行本来就按角色拆 run、各算各的裁剪带，
    那是容易的一侧。同一个 run 里出现两个前沿才是真正的一般情形。

    字用实心块 ``█``：它们左右相接不留空隙，"已唱色分成几段"才等于"有几个走字
    前沿"。换成普通字母的话，字距本身就会把已唱区切开，数出来的是字数不是前沿数。
    """
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("█", 0),
                    TimingChar("█", 200),
                    TimingChar("█", 400),
                    TimingChar("█", 600, pause_release_ms=1_600),
                    TimingChar("█", 800),
                    TimingChar("█", 1_000),
                    TimingChar("█", 1_200),
                    TimingChar("█", 1_400),
                ],
                end_ms=1_800,
            )
        ]
    )


def _fill_column_runs(payload: bytes, width: int, height: int) -> list[tuple[int, int]]:
    """已唱色（``fill_color``）在横向上分成了几段，各自的列区间。

    两个前沿之间必然留着一段还没唱到的底色，所以"段数"就是前沿数。
    """
    rgba = np.frombuffer(payload, dtype=np.uint8).reshape(height, width, 4)
    hit = (
        (np.abs(rgba[:, :, 0].astype(np.int16) - 0xFF) < 24)
        & (np.abs(rgba[:, :, 1].astype(np.int16) - 0x20) < 24)
        & (np.abs(rgba[:, :, 2].astype(np.int16) - 0x30) < 24)
        & (rgba[:, :, 3] > 128)
    )
    columns = np.where(hit.any(axis=0))[0]
    if columns.size == 0:
        return []
    runs: list[tuple[int, int]] = []
    start = int(columns[0])
    for index in np.where(np.diff(columns) > 8)[0]:
        runs.append((start, int(columns[index])))
        start = int(columns[index + 1])
    runs.append((start, int(columns[-1])))
    return runs


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_concurrent_wipe_fronts_follow_painter(monkeypatch) -> None:
    """一行两处同时走字：GPU 与 CPU 画笔要画出同样的两个前沿。

    只断言"两边一致"是不够的 —— 两个后端一起丢掉这个功能也会一致。所以先钉住
    重叠时刻真的分成了两段已唱区，再比两边的段边界。

    比的是结构（分几段、各段列区间）而不是逐像素：Direct2D 和 Qt 光栅器的抗锯齿
    本来就不可能逐像素相同，本模块其余的 GPU↔Painter 对比也都是比包围盒与比例。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    track = _concurrent_wipe_track()
    style = _g1_style(entry_anim="none", exit_anim="none")
    width, height = 640, 360
    # 700 还没重叠；900 / 1_100 / 1_300 落在重叠窗（800–1_600）内。
    timestamps = (700, 900, 1_100, 1_300)

    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        _, gpu = _render_g1_frames(
            renderer, style, timestamps, force_warp=True, track=track,
            width=width, height=height,
        )
    painter = [
        _render_painter_oracle(style, t_ms=t_ms, track=track, width=width, height=height)
        for t_ms in timestamps
    ]

    painter_runs = [_fill_column_runs(frame, width, height) for frame in painter]
    gpu_runs = [_fill_column_runs(frame, width, height) for frame in gpu]

    assert len(painter_runs[0]) == 1, f"重叠开始前 CPU 只该有一个前沿：{painter_runs[0]}"
    assert len(gpu_runs[0]) == 1, f"重叠开始前 GPU 只该有一个前沿：{gpu_runs[0]}"

    for index, t_ms in enumerate(timestamps[1:], start=1):
        assert len(painter_runs[index]) == 2, (
            f"t={t_ms} 在重叠窗内，CPU 应有两段已唱区：{painter_runs[index]}"
        )
        assert len(gpu_runs[index]) == 2, (
            f"t={t_ms} 在重叠窗内，GPU 应有两段已唱区：{gpu_runs[index]}"
        )
        for (gpu_start, gpu_end), (painter_start, painter_end) in zip(
            gpu_runs[index], painter_runs[index]
        ):
            assert abs(gpu_start - painter_start) <= 6, (
                t_ms, gpu_runs[index], painter_runs[index]
            )
            assert abs(gpu_end - painter_end) <= 6, (
                t_ms, gpu_runs[index], painter_runs[index]
            )

    # 两个前沿都得真的在往前走，而不是卡在某一处。
    for runs in (painter_runs, gpu_runs):
        leading_ends = [runs[index][0][1] for index in range(1, len(timestamps))]
        trailing_ends = [runs[index][1][1] for index in range(1, len(timestamps))]
        assert leading_ends == sorted(leading_ends) and leading_ends[0] < leading_ends[-1]
        assert trailing_ends == sorted(trailing_ends) and trailing_ends[0] < trailing_ends[-1]


@pytest.mark.skipif(os.name != "nt", reason="native sidecar build is Windows-only")
def test_native_qt_export_path_shows_both_wipe_fronts(monkeypatch, tmp_path) -> None:
    """第三个渲染核心：sidecar 自带的 Qt 渲染器（``render_range`` 导出走的就是它）。

    D2D 后端管预览与 GPU 导出，Python 画笔管 CPU 预览与 CPU 导出，但**原生导出**
    落在 sidecar 的 ``renderFrame`` 上。三处都得同时走字，否则改了两处、导出出来
    的成片还是老样子。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    track = _concurrent_wipe_track()
    style = _g1_style(entry_anim="none", exit_anim="none")
    width, height = 640, 360
    output = tmp_path / "frame.png"

    frames: dict[int, bytes] = {}
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        renderer.configure(track, style, width=width, height=height, fps=60)
        for t_ms in (700, 1_100):
            assert renderer.render_frame_png(t_ms, output)["event"] == "frame_ready"
            image = QImage(str(output)).convertToFormat(QImage.Format.Format_RGBA8888)
            assert image.width() == width and image.height() == height
            bits = image.constBits()
            bits.setsize(image.sizeInBytes())
            frames[t_ms] = bytes(bits)

    assert len(_fill_column_runs(frames[700], width, height)) == 1
    assert len(_fill_column_runs(frames[1_100], width, height)) == 2, (
        "原生 Qt 导出路径只画了一个走字前沿：" + str(_fill_column_runs(frames[1_100], width, height))
    )


@pytest.mark.skipif(os.name != "nt", reason="native sidecar build is Windows-only")
@pytest.mark.parametrize("layout_semantics", ["legacy", "n3_1074"])
@pytest.mark.parametrize("avatar_count", [1, 3])
def test_emoji_decimal_bottom_margin_preserves_offset_pixels_in_render_cores(
    tmp_path, layout_semantics, avatar_count
) -> None:
    """导入 -80.0 后头像下移；CPU、G5 回读/导出不得裁掉零宽单元的溢出图片。"""
    from krok_helper.subtitle_render.engine.export.native_export import iter_gpu_rgba_frames

    image_path = tmp_path / "avatar.png"
    avatar = QImage(24 * avatar_count, 24, QImage.Format.Format_RGBA8888)
    avatar.fill(QColor("#FF0000"))
    assert avatar.save(str(image_path))
    lrc = tmp_path / "avatars.lrc"
    style = _g1_style(
        layout_semantics=layout_semantics,
        font_family_latin="Arial",
        font_size_px=48,
        base_color="#FFFFFF",
        fill_color="#FFFFFF",
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
        entry_anim="none",
        exit_anim="none",
    )
    width, height = 640, 360
    timestamps = (1100, 1700, 2900)
    frames = {}

    def red_bounds(payload):
        pixels = np.frombuffer(payload, np.uint8).reshape(height, width, 4)
        mask = ((pixels[:, :, 0] > 200) & (pixels[:, :, 1] < 40)
                & (pixels[:, :, 2] < 40) & (pixels[:, :, 3] > 200))
        ys, xs = np.where(mask)
        assert len(xs) > 100, "下移的头像不得消失或被局部回读裁掉"
        return np.array([xs.min(), ys.min(), xs.max(), ys.max()])

    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        for margin in ("0", "-80", "-80.0"):
            lrc.write_text(
                "【A】[00:01:00]A[00:02:00]B[00:03:00]\n\n"
                "@Emoji=【A】,avatar.png,,Zoom=80%,NoDecor,"
                f"MarginRight=-999,MarginBottom={margin}\n",
                encoding="utf-8",
            )
            track = load_nicokara_lrc(lrc)
            painter = [_render_painter_oracle(style, t_ms=t, track=track)
                       for t in timestamps]
            _, gpu = _render_g1_frames(
                renderer, style, timestamps, force_warp=False, track=track,
                shared_resources=True, wait_realizations=True,
            )
            # Exercise the compact G5 transport as well as full-frame GPU export.
            event = renderer.render_gpu_frame(
                timestamps[1], force_warp=False, readback_bands=True,
            )
            with SharedFrameRingReader.from_event(event) as reader:
                image = reader.read_qimage(event).convertToFormat(QImage.Format.Format_RGBA8888)
                bands = image.constBits().asstring(image.sizeInBytes())
            assert bands == gpu[1]
            exported = []
            for packed in (False, True):
                exported.extend(bytes(frame) for frame in iter_gpu_rgba_frames(
                    track, style, width=width, height=height, fps=60,
                    total_frames=1, start_t_ms=timestamps[1],
                    renderer_path=_renderer_path(), packed_rgba=packed,
                    shared_resources=True,
                ))
            frames[margin] = (painter, gpu, exported)

    for core in range(3):
        name = ("CPU", "GPU", "GPU export")[core]
        assert frames["-80.0"][core] == frames["-80"][core], name
        for normal, shifted in zip(frames["0"][core], frames["-80.0"][core]):
            np.testing.assert_array_equal(
                red_bounds(shifted) - red_bounds(normal), [0, 80, 0, 80], err_msg=name
            )


@pytest.mark.skipif(os.name != "nt", reason="native sidecar build is Windows-only")
def test_line_avatar_and_inline_svg_survive_in_every_render_core(
    monkeypatch, tmp_path
) -> None:
    """行前 ``@Emoji`` 小头像 + 行首标记替换成的 SVG 必须在三个核心里同时出现。

    两者曾抢同一个 ``TimingLine.guide_symbol`` 槽位，行首标记替换会把小头像顶掉；
    现在小头像留在行前槽位、SVG 走行内替换，展开后是同一条 ``render_line``，因此
    Python 画笔、D2D 预览、sidecar 原生导出三条路都吃到同样的字符序列。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from krok_helper.subtitle_render.sources.guide_symbols import import_svg_guide_symbol

    image_path = tmp_path / "avatar.png"
    avatar_image = QImage(24, 18, QImage.Format.Format_RGBA8888)
    avatar_image.fill(QColor(255, 0, 0, 255))
    assert avatar_image.save(str(image_path))
    avatar = GuideSymbol(
        name="avatar",
        kind="bitmap",
        bitmap_before_path=str(image_path),
        bitmap_no_decor=True,
        prefix_timing="anchored",
        duration_ms=0,
    )
    svg_path = tmp_path / "lead.svg"
    svg_path.write_text(
        '<svg viewBox="0 0 100 100"><path d="M5 50 L85 10 L65 50 L85 90 Z"/></svg>',
        encoding="utf-8",
    )
    svg = import_svg_guide_symbol(svg_path)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("★", 1_000),
                    TimingChar("何", 1_600),
                    TimingChar("度", 2_000),
                ],
                end_ms=2_400,
                guide_symbol=avatar,
                inline_guide_symbols={0: svg},
            )
        ]
    )
    style = _g1_style(
        font_family="Meiryo",
        font_family_latin="Meiryo",
        font_size_px=48,
        entry_anim="none",
        exit_anim="none",
    )
    width, height = 640, 360
    t_ms = 1_800

    def avatar_pixels(payload: bytes) -> int:
        return sum(
            payload[index] > 200
            and payload[index + 1] < 80
            and payload[index + 2] < 80
            and payload[index + 3] > 80
            for index in range(0, len(payload), 4)
        )

    painter_frame = _render_painter_oracle(
        style, t_ms=t_ms, track=track, width=width, height=height
    )
    output = tmp_path / "frame.png"
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        _, gpu_frames = _render_g1_frames(
            renderer,
            style,
            (t_ms,),
            force_warp=True,
            track=track,
            width=width,
            height=height,
        )
        renderer.configure(track, style, width=width, height=height, fps=60)
        assert renderer.render_frame_png(t_ms, output)["event"] == "frame_ready"
    native_image = QImage(str(output)).convertToFormat(QImage.Format.Format_RGBA8888)
    native_bits = native_image.constBits()
    native_bits.setsize(native_image.sizeInBytes())
    native_frame = bytes(native_bits)

    assert avatar_pixels(painter_frame) > 100
    assert avatar_pixels(gpu_frames[0]) > 100
    assert avatar_pixels(native_frame) > 100


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_particle_stroke_style_survives_backend_recreation() -> None:
    """回归护栏（2026-10 实测）：粒子描边样式不得跨 factory 复用。

    每个后端实例有自己的 D2D factory（worker 池/导出后端并存、二次
    configure 重建）。粒子装饰规格的圆角描边样式曾用函数级 static 缓存，
    第二个 factory 的实例首帧 DrawGeometry 即报
    ``D2DERR_WRONG_FACTORY (0x88990012)``、EndDraw 失败 → GPU 预览直接
    回退 Painter。现在按 Impl 缓存；这里在同一 sidecar 进程里连续三轮
    configure（每轮重建后端 = 新 factory）渲染带描边规格的粒子帧。
    """
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
        PaintFill,
    )

    track = _g1_track()
    style = _g1_style(
        sing_fx="note",
        fx_particle_color_mode="follow_before",
        fx_particle_color_layers="stroke",
        fx_particle_size_em=0.6,
        stroke_width_px=6,
        stroke2_enabled=True,
        stroke2_width_px=3,
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(mode="solid", color="#40E0FF")),
            after=KaraokeColorState(text=PaintFill(mode="solid", color="#FF5A6F")),
        ),
    )
    with NativeRendererProcess(
        _renderer_path(), response_timeout_s=25.0
    ) as renderer:
        for round_no in range(3):
            configured = renderer.configure_gpu(
                track,
                style,
                width=640,
                height=360,
                fps=60,
                force_warp=True,
            )
            assert configured["ok"], configured
            for t_ms in (600, 1_000, 1_300):
                event = renderer.render_gpu_frame(t_ms, force_warp=True)
                assert event.get("ok"), f"round {round_no} t={t_ms}: {event}"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("band_enabled", [False, True])
def test_gpu_animated_band_with_particle_prelude_and_tail(band_enabled):
    """Particle-only passes must own exactly one draw session, also after GIF bands."""
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("A", 2000), TimingChar("B", 2500)], end_ms=3000,
    )])
    style = _g1_style(
        entry_anim="snow", exit_anim="snow", entry_lead_ms=500,
        exit_fade_ms=500, line_band_enabled=band_enabled,
        line_band_image="preset:staff_scroll",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        # Cross prelude, text, tail, empty frame and seek backwards repeatedly.
        _, frames = _render_g1_frames(
            renderer, style, (1200, 1800, 2200, 2900, 3100, 3300, 5000) * 3,
            force_warp=True, track=track,
        )
    assert any(any(frame[3::4]) for frame in frames)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("preset", ["plain_round", "staff_scroll", "stars", "bubbles"])
@pytest.mark.parametrize("force_warp", [False, True])
def test_gpu_band_presets_advance_frames(preset, force_warp):
    from krok_helper.subtitle_render.domain.band_presets import band_preset
    from krok_helper.subtitle_render.engine.render.elements.band import animated_band_frames

    asset = band_preset(preset)
    animation = animated_band_frames(str(asset.path))
    # Keep the text fully sung and stationary: differences must come from GIFs.
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("AAAA", 0)], end_ms=1000,
    )])
    style = _g1_style(
        line_tail_ms=20000, line_band_enabled=True,
        line_band_image=f"preset:{preset}",
        line_band_fill_mode=asset.default_fill_mode,
        line_band_pad_top_px=40, line_band_pad_bottom_px=40,
    )
    cycle_ms = sum(animation[1]) if animation else 1000
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (2000, 2500, 3100, 14000, 2000 + cycle_ms, 2000),
            force_warp=force_warp, track=track,
        )
    assert any(frames[0][3::4]), "Expected a visible band and text"
    if preset == "plain_round":
        assert len(set(frames)) == 1
    else:
        assert animation is not None
        assert len(set(frames)) > 1, f"{preset}: GIF is frozen on its first frame"
        assert frames[0] == frames[-2] == frames[-1], "Loop/seek must select the same frame"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("effect", ["shadow", "glow", "stroke", "inside", "center"])
@pytest.mark.parametrize("fill_mode", ["stretch", "three_slice", "cover", "repeat"])
def test_gpu_gif_effects_follow_current_alpha(tmp_path, effect, fill_mode):
    from PIL import Image, ImageDraw

    images = []
    for x in (15, 65, None):
        image = Image.new("RGBA", (100, 64), (0, 0, 0, 0))
        if x is not None:
            ImageDraw.Draw(image).rectangle((x, 15, x + 18, 45), fill="white")
        images.append(image)
    path = tmp_path / "moving-alpha.gif"
    images[0].save(path, save_all=True, append_images=images[1:],
                   duration=400, loop=0, disposal=2)
    kind = "stroke" if effect in ("inside", "center") else effect
    style = _g1_style(
        base_color="#FFFFFF", fill_color="#FFFFFF",
        line_tail_ms=20000, line_band_enabled=True, line_band_image=str(path),
        line_band_fill_mode=fill_mode, line_band_cap_left_px=10,
        line_band_cap_right_px=10, line_band_mid_mode="stretch",
        line_band_pad_top_px=40, line_band_pad_bottom_px=40,
        line_band_shadow_distance_px=0, line_band_glow_range_pct=100,
        line_band_stroke_position=effect if effect in ("inside", "center") else "outside",
        **{f"line_band_{kind}_enabled": True, f"line_band_{kind}_size_px": 6,
           f"line_band_{kind}_color": "#FF0000"},
    )
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("AAAA", 0)], end_ms=1000)])
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25) as renderer:
        _, frames = _render_g1_frames(renderer, style, (2400, 2800, 3200, 3600),
                                      force_warp=True, track=track)
        if effect == "glow" and fill_mode == "stretch":
            # Reconfigure while paused on the same GIF frame, first through the
            # RGB-only fast path, then through changes to mask geometry/curve.
            previous = frames[0]
            for changes in ({"line_band_glow_color": "#0000FF"},
                            {"line_band_glow_size_px": 12},
                            {"line_band_glow_spread_pct": 80},
                            {"line_band_glow_range_pct": 25}):
                style = replace(style, **changes)
                _, edited = _render_g1_frames(renderer, style, (2400,),
                                               force_warp=True, track=track)
                assert edited[0] != previous, f"Paused effect cache ignored {changes}"
                with NativeRendererProcess(_renderer_path(), response_timeout_s=25) as fresh:
                    _, expected = _render_g1_frames(fresh, style, (2400,),
                                                    force_warp=True, track=track)
                assert edited == expected, "Paused edits must match a fresh backend"
                previous = edited[0]
    masks = []
    for frame in frames:
        rgba = np.frombuffer(frame, np.uint8).reshape(360, 640, 4).astype(int)
        masks.append((rgba[:, :, 0] > rgba[:, :, 1] + 30)
                     & (rgba[:, :, 0] > rgba[:, :, 2] + 30) & (rgba[:, :, 3] > 20))
    assert masks[0].sum() > 20, "Effect must be visible around the first alpha shape"
    assert masks[1].sum() > 20, "Effect must follow the second alpha shape"
    assert not masks[2].any(), "Fully transparent GIF frame must leave no first-frame effect"
    assert not np.array_equal(masks[0], masks[1]), "Effect must move with alpha"
    assert frames[0] == frames[3], "Loop must reproduce the first frame without accumulated effects"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("workers", [1, 4])
@pytest.mark.parametrize("glyph_kind", ["text", "vector"])
def test_gpu_unbaked_static_layers_keep_relative_positions(workers, glyph_kind):
    symbol = GuideSymbol(
        path_commands=(("M", 0.0, 0.0),
                       ("C", 250.0, -900.0, 750.0, -900.0, 1000.0, 0.0),
                       ("L", 500.0, -300.0), ("Z",)),
        units_per_em=1000, advance_width=1000.0,
    )
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("\uFFFC", 0, vector_glyph=symbol)
               if glyph_kind == "vector" else TimingChar("A", 0)], end_ms=6000,
    )])
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        stroke=PaintFill(mode="solid", color="#FF0000"),
        stroke2=PaintFill(mode="solid", color="#0000FF"),
    )
    style = _g1_style(font_size_px=120, stroke_width_px=16,
                      stroke2_enabled=True, stroke2_width_px=9,
                      decoration_kind="none", entry_anim="none", exit_anim="none",
                      karaoke_colors=KaraokeColors(before=state, after=state))
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60) as renderer:
        _, raw = _render_g1_frames(renderer, style, (1000, 1000, 1000, 1000),
                                  force_warp=False, track=track, worker_count=workers,
                                  realization_enabled=False)
        _, baked = _render_g1_frames(renderer, style, (1000,),
                                    force_warp=False, track=track, worker_count=workers,
                                    wait_realizations=True)
    assert all(frame == raw[0] for frame in raw)
    def relative_centers(frame):
        rgba = np.frombuffer(frame, dtype=np.uint8).reshape(360, 640, 4).astype(float)
        rgb = rgba[:, :, :3] * rgba[:, :, 3:] / 255.0
        y, x = np.indices((360, 640))
        def center(weight):
            assert weight.sum() > 1000
            return np.array([(x * weight).sum(), (y * weight).sum()]) / weight.sum()
        body = center(rgb.min(axis=2))
        return np.array([
            center(np.maximum(rgb[:, :, 0] - rgb[:, :, 1:].max(axis=2), 0)) - body,
            center(np.maximum(rgb[:, :, 2] - rgb[:, :, :2].max(axis=2), 0)) - body,
        ])
    # Compare both strokes relative to the body, not the whole-frame bounds.
    # Different D2D AA paths can vary coverage at an edge, but must not move
    # the stroke contour (the old direct-stroke fallback shifted it >1px).
    assert np.abs(relative_centers(raw[0]) - relative_centers(baked[0])).max() < 0.3


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_draws_python_supplied_fallback_family(monkeypatch) -> None:
    """缺字回退用 Python 下发的族名（Qt 实测选字），而不是 GPU 自己的链。

    ``fallback_family`` 由 GUI 线程预热的覆盖表产出（本会话 offscreen 平台
    没有字体库，故这里 monkeypatch ``font_fallback_family`` 模拟预热结果）。
    断言方式与历史回退校准同口径：比较墨量指纹——注入 SimSun 的渲染必须更
    接近「直接请求 SimSun」而不是「直接请求 MS Gothic」。
    """
    import krok_helper.subtitle_render.native.protocol as native_protocol

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("漢", 0)], end_ms=1_000)]
    )
    probe = dict(
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
    )
    requested = _g1_style(font_family="Segoe UI", font_family_latin="Segoe UI", **probe)
    simsun = _g1_style(font_family="SimSun", font_family_latin="SimSun", **probe)
    gothic = _g1_style(font_family="MS Gothic", font_family_latin="MS Gothic", **probe)

    def _ink_mass(frame: bytes) -> int:
        total = 0
        for offset in range(3, len(frame), 4):
            if frame[offset] > 32:
                total += 1
        return total

    def _mass(style: Style) -> int:
        with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
            _, frames = _render_g1_frames(
                renderer, style, (500,), force_warp=True, track=track
            )
        return _ink_mass(frames[0])

    mass_simsun = _mass(simsun)
    mass_gothic = _mass(gothic)
    assert mass_simsun > 0 and mass_gothic > 0
    assert mass_simsun != mass_gothic, "两字体墨量需可区分才能做指纹断言"

    monkeypatch.setattr(
        native_protocol,
        "font_fallback_family",
        lambda style, text: "SimSun" if text == "漢" else None,
    )
    mass_injected = _mass(requested)
    assert abs(mass_injected - mass_simsun) < abs(mass_injected - mass_gothic), (
        f"注入 SimSun 的回退渲染墨量 {mass_injected} 更接近另一字体"
        f"（SimSun={mass_simsun}, MS Gothic={mass_gothic}）"
    )

    # 未下发族名时走 DirectWrite 系统回退（MapCharacters）：必须仍画出实心
    # 汉字（墨量落在 CJK 字体的量级内），不能退化成 .notdef 空框或空白。
    monkeypatch.setattr(
        native_protocol, "font_fallback_family", lambda style, text: None
    )
    mass_system = _mass(requested)
    lo, hi = min(mass_simsun, mass_gothic), max(mass_simsun, mass_gothic)
    assert lo * 0.5 <= mass_system <= hi * 2.0, (
        f"系统回退墨量 {mass_system} 不在 CJK 字形量级 "
        f"[{lo}, {hi}] 内（疑似 .notdef 空框）"
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_applies_synthetic_oblique_from_python_decision(monkeypatch) -> None:
    """斜体请求 + 族内无斜体 face ⇒ GPU 施加 OBLIQUE 模拟（与 QFont 合成倾斜同源）。

    Python 决策（``*_font_resolved.sim_italic``）在族内无真实斜体 face 时为
    true；GPU 必须据此走 ``DWRITE_FONT_SIMULATIONS_OBLIQUE``，否则斜体在 GPU
    画面上完全不倾斜（CPU 侧 QFont 会合成倾斜 → 两侧观感分叉）。
    本会话 offscreen 平台没有字体库，故直接注入决策（真实平台的全链路由
    tests/test_subtitle_render_font_resolution_windows.py 覆盖）。
    """
    import krok_helper.subtitle_render.engine.text.font_weight as font_weight
    from krok_helper.subtitle_render.engine.text.weight_resolver import (
        FontRequest,
        ResolvedFontInstance,
    )

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("l", 0)], end_ms=1_000)]
    )
    probe = dict(
        font_family="MS Gothic",
        font_family_latin="MS Gothic",
        font_size_px=96,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
    )

    def _ink_bounds(frame: bytes) -> tuple[int, int, int, int]:
        xs: list[int] = []
        ys: list[int] = []
        for y in range(360):
            row = y * 640 * 4
            for x in range(640):
                if frame[row + x * 4 + 3] > 32:
                    xs.append(x)
                    ys.append(y)
        assert xs and ys
        return min(xs), min(ys), max(xs), max(ys)

    def _render(style_kwargs: dict[str, object]) -> tuple[int, int, int, int]:
        style = _g1_style(**{**probe, **style_kwargs})
        with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
            _, frames = _render_g1_frames(
                renderer, style, (500,), force_warp=True, track=track
            )
        return _ink_bounds(frames[0])

    upright = _render({"italic": False})
    sheared = _render({"italic": True})
    width_upright = upright[2] - upright[0]
    height_upright = upright[3] - upright[1]
    width_sheared = sheared[2] - sheared[0]
    # 决策链在本会话真实跑通（模块 fixture 注册了 MS Gothic 应用字体）：
    # 族内无斜体 face ⇒ sim_italic=true ⇒ GPU 施加 OBLIQUE 模拟。
    # Qt 合成倾斜实测 tan≈0.34（MS Gothic / SimSun / Yu Gothic / YaHei /
    # Noto 五族一致）→ 斜体墨迹盒比直立宽约 0.34×字高。历史行为是 GPU 完全
    # 不倾斜（CPU 用 QFont 合成）→ 两侧斜体观感分叉。
    assert width_sheared > width_upright + 0.2 * height_upright, (
        f"斜体渲染未施加 OBLIQUE：直立宽 {width_upright}、斜体宽 {width_sheared}"
        f"（字高 {height_upright}）"
    )
    assert abs((sheared[3] - sheared[1]) - height_upright) <= max(2, height_upright // 20)

    # 反向对照：决策改成「族内有斜体 face」（sim_italic=false）后 GPU 不再
    # 合成倾斜——证明上面的加宽确实来自决策而不是别的因素。
    real_resolve = font_weight.resolve_font_instance

    def _without_oblique(family, weight, italic=False, stretch_pct=100):
        instance = real_resolve(family, weight, italic=italic, stretch_pct=stretch_pct)
        if not italic or not instance.synthetic_italic:
            return instance
        return ResolvedFontInstance(
            requested=instance.requested,
            family=instance.family,
            face_style=instance.face_style,
            face_weight=instance.face_weight,
            axis_value=instance.axis_value,
            synthetic_bold=instance.synthetic_bold,
            synthetic_italic=False,
            exact=instance.exact,
            reason=instance.reason,
            is_variable=instance.is_variable,
        )

    monkeypatch.setattr(font_weight, "resolve_font_instance", _without_oblique)
    plain = _render({"italic": True})
    assert plain == upright, (
        f"决策 sim_italic=false 时 GPU 仍倾斜：{plain} vs 直立 {upright}"
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_applies_synthetic_oblique_on_variable_axis_instance() -> None:
    """可变字体 + 斜体：轴实例上必须叠加 OBLIQUE 模拟。

    决策是「轴值实例 + 合成倾斜」（族内无斜体 face 的可变字体，如 Noto Sans
    SC）；轴只承载字重，倾斜必须由模拟补上。历史实现（轴分支提前 return，
    simulations=NONE）会让斜体在 GPU 上完全不倾斜——逐像素对照实测墨迹盒
    窄约 10px（CPU [186,230,455,321] vs GPU [195,231,445,322]）。
    """
    from PyQt6.QtGui import QFontDatabase

    from krok_helper.subtitle_render.engine.text.font_weight import (
        clear_font_weight_cache,
    )

    font_path = "C:/Windows/Fonts/NotoSansSC-VF.ttf"
    if not os.path.exists(font_path):
        pytest.skip("Noto Sans SC VF font file not present")
    font_id = QFontDatabase.addApplicationFont(font_path)
    if font_id < 0:
        pytest.skip("Noto Sans SC VF could not be registered")
    clear_font_weight_cache()
    try:
        family = QFontDatabase.applicationFontFamilies(font_id)[0]
        track = TimingTrack(
            lines=[TimingLine(chars=[TimingChar("永", 0)], end_ms=1_000)]
        )
        probe = dict(
            font_family=family,
            font_family_latin="",
            font_size_px=96,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
        )

        def _bounds(italic: bool) -> tuple[int, int, int, int]:
            style = _g1_style(**{**probe, "italic": italic})
            with NativeRendererProcess(
                _renderer_path(), response_timeout_s=60.0
            ) as renderer:
                _, frames = _render_g1_frames(
                    renderer, style, (500,), force_warp=True, track=track
                )
            return _payload_alpha_bounds(frames[0])

        upright = _bounds(False)
        sheared = _bounds(True)
        width_upright = upright[2] - upright[0]
        height_upright = upright[3] - upright[1]
        width_sheared = sheared[2] - sheared[0]
        # 全角 CJK 字形（永）左右边缘的墨迹不满字高，剪切加宽约 0.14×字高
        # （实测 12/87px）；未施加倾斜时宽差只剩 AA 噪声（≤2px）。
        assert width_sheared > width_upright + 0.1 * height_upright, (
            f"可变字体斜体未叠加 OBLIQUE：直立宽 {width_upright}、"
            f"斜体宽 {width_sheared}（字高 {height_upright}）"
        )
    finally:
        QFontDatabase.removeApplicationFont(font_id)
        clear_font_weight_cache()


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_applies_non_weight_axis_from_decision(monkeypatch) -> None:
    """GPU 按决策里**非 wght 轴**（wdth / opsz / ital / slnt / 自定义）建实例。

    Python 决策把真实轴与值放进 ``*_font_resolved``；C++ 侧用
    ``DWRITE_MAKE_FONT_AXIS_TAG`` 还原 tag 后一并设进轴实例（未列出的轴维持
    字体默认，与 Qt.setVariableAxis 同口径）。本机可作为真实多轴载体的是
    Bahnschrift（wdth 75–100）与 Segoe UI Variable（opsz 5–36）。

    这里直接注入决策（真实链路要求 Python 侧能枚举该族，offscreen 会话没有
    系统字体库），断言轴确实生效：wdth=75 的墨迹盒必须明显窄于默认。
    """
    import krok_helper.subtitle_render.engine.text.font_weight as font_weight
    from krok_helper.subtitle_render.engine.text.weight_resolver import ResolvedFontInstance

    family = "Bahnschrift"
    from PyQt6.QtGui import QFontDatabase

    if family not in QFontDatabase.families():
        pytest.skip(f"{family} not installed")

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("A", 0), TimingChar("b", 500)], end_ms=1_000)]
    )
    probe = dict(
        font_family=family,
        font_family_latin=family,
        font_size_px=96,
        stroke_width_px=0,
        stroke2_enabled=False,
        decoration_kind="none",
    )

    def _bounds(frame: bytes) -> tuple[int, int, int, int]:
        return _payload_alpha_bounds(frame)

    def _render(renderer) -> tuple[int, int, int, int]:
        style = _g1_style(**probe)
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
        return _bounds(frames[0])

    real = font_weight.resolve_font_instance

    def _with_axis(fam, weight, italic=False, stretch_pct=100):
        instance = real(fam, weight, italic=italic, stretch_pct=stretch_pct)
        if str(fam) != family:
            return instance
        values = dict(instance.axis_values) if instance.axis_values else {"wght": 400.0}
        values["wdth"] = 75.0
        return ResolvedFontInstance(
            requested=instance.requested,
            family=instance.family,
            face_style=instance.face_style,
            face_weight=instance.face_weight,
            axis_value=instance.axis_value,
            synthetic_bold=instance.synthetic_bold,
            synthetic_italic=instance.synthetic_italic,
            italic_axis_tag=instance.italic_axis_tag,
            italic_axis_value=instance.italic_axis_value,
            axis_values=tuple(sorted(values.items())),
            exact=instance.exact,
            reason=instance.reason,
            is_variable=instance.is_variable,
        )

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        # Reuse the preview backend; a fresh process hides stale face-cache hits.
        default_bounds = _render(renderer)
        monkeypatch.setattr(font_weight, "resolve_font_instance", _with_axis)
        condensed_bounds = _render(renderer)
    width_default = default_bounds[2] - default_bounds[0]
    width_condensed = condensed_bounds[2] - condensed_bounds[0]
    assert width_condensed < width_default * 0.92, (
        f"wdth=75 未生效：默认宽 {width_default}、收窄后 {width_condensed}"
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("animation", ["none", "utopia", "utopia_scanline"])
@pytest.mark.parametrize("with_hole", [False, True])
def test_gpu_vector_strokes_preserve_mirrored_solids_and_holes(animation, with_hole):
    """Independent mirrored contours are solids; nested opposite contours are holes."""
    def rectangle(left, top, right, bottom, reverse=False):
        points = [(left, top), (right, top), (right, bottom), (left, bottom)]
        if reverse:
            points.reverse()
        return (("M", *points[0]), *(('L', *point) for point in points[1:]), ("Z",))

    left = rectangle(0.0, -800.0, 350.0, 0.0)
    hole = rectangle(25.0, -650.0, 325.0, -150.0, reverse=True) if with_hole else ()
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        stroke=PaintFill(mode="solid", color="#FF0000"),
        stroke2=PaintFill(mode="solid", color="#0000FF"),
    )
    style = _g1_style(
        font_size_px=120, dual_line_layout=False,
        stroke_width_px=16, stroke2_enabled=True, stroke2_width_px=9,
        decoration_kind="none", entry_anim="none", exit_anim="none",
        karaoke_anim=animation,
        karaoke_colors=KaraokeColors(before=state, after=state),
    )
    timestamps = (1000, 1001, 1005, 1010, 1100, 1500, 1995, 2001)
    frames = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
        for mirrored in (False, True):
            symbol = GuideSymbol(
                path_commands=left + hole + rectangle(650.0, -800.0, 1000.0, 0.0, mirrored),
                units_per_em=1000, advance_width=1000.0,
            )
            track = TimingTrack(lines=[TimingLine(
                chars=[TimingChar("\uFFFC", 1000, vector_glyph=symbol)], end_ms=2000,
            )])
            _, rendered = _render_g1_frames(
                renderer, style, timestamps, force_warp=True, track=track,
                realization_enabled=False,
            )
            frames.append(rendered)

    for t_ms, reference, mirrored in zip(timestamps, *frames):
        expected = np.frombuffer(reference, dtype=np.uint8).reshape(360, 640, 4)
        actual = np.frombuffer(mirrored, dtype=np.uint8).reshape(360, 640, 4)
        assert np.abs(actual.astype(int) - expected.astype(int)).max() <= 2, t_ms
        # A hole's centre must remain transparent, while both solid contours
        # retain their body pixels. Use the static first frame's actual bounds.
        if t_ms == timestamps[0]:
            ys, xs = np.where(actual[:, :, 3] > 0)
            assert xs.size > 0
            centre_y = (ys.min() + ys.max()) // 2
            centre_x = (xs.min() + xs.max()) // 2
            left_body_x = centre_x - 39
            right_body_x = centre_x + 39
            assert actual[centre_y, right_body_x, 3] > 240
            expected_alpha = 0 if with_hole else 255
            assert int(actual[centre_y, left_body_x, 3]) == pytest.approx(expected_alpha, abs=5)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_vector_round_stroke_preserves_circular_corners():
    """Cached round joins must follow a disk, rather than coarse polygon chords."""
    symbol = GuideSymbol(
        path_commands=(("M", 0, -1000), ("L", 1000, -1000),
                       ("L", 1000, 0), ("L", 0, 0), ("Z",)),
        units_per_em=1000, advance_width=1000,
    )
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("\uFFFC", 1000, vector_glyph=symbol)], end_ms=2000,
    )])
    style = _g1_style(
        font_size_px=120, dual_line_layout=False, stroke_width_px=32,
        stroke2_enabled=False, decoration_kind="none",
        entry_anim="none", exit_anim="none", karaoke_anim="none",
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (1000,), force_warp=True, track=track,
            realization_enabled=False,
        )
    alpha = np.frombuffer(frames[0], dtype=np.uint8).reshape(360, 640, 4)[:, :, 3]
    ink = alpha > 127
    ys, xs = np.where(ink)
    radius = 16.0
    # The exact silhouette is the source rectangle expanded by a radius-16
    # disk. Evaluate pixel centres, independently of either renderer's paths.
    left, right = xs.min() + radius, xs.max() + 1 - radius
    top, bottom = ys.min() + radius, ys.max() + 1 - radius
    yy, xx = np.indices(alpha.shape, dtype=float)
    xx += 0.5
    yy += 0.5
    dx = np.maximum(np.maximum(left - xx, xx - right), 0)
    dy = np.maximum(np.maximum(top - yy, yy - bottom), 0)
    ideal = dx * dx + dy * dy <= radius * radius
    intersection = np.count_nonzero(ideal & ink)
    union = np.count_nonzero(ideal | ink)
    assert intersection / union >= 0.998


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_honours_resolved_face_style(monkeypatch) -> None:
    """GPU 按决策的 face style 选实例（[P2] 回归）。

    历史实现解析了 ``hint.style`` 却没用：静态分支只按字重取第一个匹配项，
    同族同字重不同设计/静态与可变共存时会选错实例。这里让决策的 style 与
    字重字段**互相矛盾**（字重恒为 400、style 分别是 Light/Regular/Bold）：
    若 GPU 尊重 style，三种注入渲染应分别等于直接请求 Light/Regular/Bold
    的结果；若按字重猜，三者会一模一样。
    """
    import krok_helper.subtitle_render.engine.text.font_weight as font_weight
    from krok_helper.subtitle_render.engine.text.weight_resolver import ResolvedFontInstance

    family = "Bahnschrift"
    from PyQt6.QtGui import QFontDatabase

    if family not in QFontDatabase.families():
        pytest.skip(f"{family} not installed")

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("H", 0), TimingChar("a", 500)], end_ms=1_000)]
    )

    def _ink(style, renderer=None) -> int:
        if renderer is None:
            with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as fresh:
                return _ink(style, fresh)
        _, frames = _render_g1_frames(
            renderer, style, (500,), force_warp=True, track=track
        )
        return sum(1 for index in range(3, len(frames[0]), 4) if frames[0][index] > 32)

    real = font_weight.resolve_font_instance

    def _forced(style_name: str):
        def patched(fam, weight, italic=False, stretch_pct=100):
            instance = real(fam, weight, italic=italic, stretch_pct=stretch_pct)
            if str(fam) != family:
                return instance
            return ResolvedFontInstance(
                requested=instance.requested,
                family=instance.family,
                face_style=style_name,
                face_weight=400,  # 故意与 style 不符：只能靠 style 选中
                axis_value=None,
                synthetic_bold=False,
                synthetic_italic=False,
                axis_values=(),
                exact=False,
                reason="style_probe",
                is_variable=False,
            )

        return patched

    probe_kwargs = dict(
        font_family=family, font_family_latin=family, font_size_px=96,
        stroke_width_px=0, stroke2_enabled=False, decoration_kind="none",
    )
    try:
        direct = {}
        for label, weight in (("Light", 300), ("Regular", 400), ("Bold", 700)):
            direct[label] = _ink(_g1_style(**{**probe_kwargs, "font_weight": weight}))
        injected = {}
        with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
            for label in ("Light", "Regular", "Bold"):
                monkeypatch.setattr(font_weight, "resolve_font_instance", _forced(label))
                injected[label] = _ink(
                    _g1_style(**{**probe_kwargs, "font_weight": 400}), renderer
                )
    finally:
        monkeypatch.setattr(font_weight, "resolve_font_instance", real)

    assert direct["Light"] < direct["Regular"] < direct["Bold"], direct
    for label in ("Light", "Regular", "Bold"):
        assert injected[label] == direct[label], (
            f"style={label}: GPU 墨量 {injected[label]} 与直接请求 {direct[label]} 不符"
            "（说明没有按 style 选 face）"
        )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_axis_snapshot_preserves_synthetic_bold(monkeypatch) -> None:
    """A non-weight axis snapshot must not discard requested bold simulation."""
    import krok_helper.subtitle_render.engine.text.font_weight as font_weight
    from PyQt6.QtGui import QFontDatabase

    if "Bahnschrift" not in QFontDatabase.families():
        pytest.skip("Bahnschrift not installed")
    original = font_weight.resolve_font_instance
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("H", 0)], end_ms=1000)])
    style = _g1_style(font_family="Bahnschrift", font_family_latin="Bahnschrift",
                      font_size_px=96, stroke_width_px=0, stroke2_enabled=False,
                      decoration_kind="none")
    counts = []
    for bold in (False, True):
        def forced(family, weight, italic=False, stretch_pct=100):
            instance = original(family, weight, italic=italic, stretch_pct=stretch_pct)
            return replace(instance, face_style="Regular", face_weight=400,
                           axis_value=None, is_variable=False,
                           axis_values=(("wght", 400.0), ("wdth", 100.0)),
                           synthetic_bold=bold, exact=False, reason="axis_probe")
        monkeypatch.setattr(font_weight, "resolve_font_instance", forced)
        with NativeRendererProcess(_renderer_path(), response_timeout_s=60) as renderer:
            _, frames = _render_g1_frames(renderer, style, (500,), force_warp=True, track=track)
        counts.append(sum(frames[0][index] > 32 for index in range(3, len(frames[0]), 4)))
    assert counts[1] > counts[0], counts


def _pool_prewarm_track(line_count: int = 6, chars_per_line: int = 6) -> TimingTrack:
    """池化预热用例的场景：多行多字（预热量足够观察中断/恢复）。"""
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", line_index * 2_000 + char_index * 100)
                    for char_index in range(chars_per_line)
                ],
                end_ms=line_index * 2_000 + chars_per_line * 100,
            )
            for line_index in range(line_count)
        ]
    )


def _poll_prewarm_complete(
    renderer: NativeRendererProcess, deadline_s: float = 20.0
) -> dict:
    deadline = time.monotonic() + deadline_s
    diagnostics = renderer.gpu_diagnostics()
    while time.monotonic() < deadline:
        if diagnostics.get("realization_prewarm_complete"):
            break
        time.sleep(0.05)
        diagnostics = renderer.gpu_diagnostics()
    return diagnostics


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_present_rendered_drops_cancelled_generation(monkeypatch) -> None:
    """取消代际的帧一律不得上屏（native 前置检查）。

    2026-10 探针：渲染 generation 7 的 750ms 帧 → 取消 generation 7 →
    提交该帧仍返回 gpu_frame_presented。Python 侧的有效性检查在 present
    之后，拒绝信号救不回已经写进 DComp 的像素。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            _g1_track(), _g1_style(), width=320, height=180, fps=60, force_warp=True
        )
        rendered = renderer.render_gpu_frame_direct(
            750, force_warp=True, generation=7, frame_index=0
        )
        assert rendered["event"] == "gpu_frame_rendered_direct"
        renderer.cancel_generation(7)
        dropped = renderer.present_rendered_gpu_frame(
            parent_hwnd=1,
            x=0,
            y=0,
            width=320,
            height=180,
            t_ms=750,
            force_warp=True,
            generation=7,
        )
        assert dropped["event"] == "gpu_frame_dropped", dropped
        assert dropped["reason"] == "generation_cancelled", dropped
        assert dropped["generation"] == 7
        # 取消只作用于本代际：新代际照常渲染（检查不得把整条直画路径关死）。
        fresh = renderer.render_gpu_frame_direct(
            750, force_warp=True, generation=8, frame_index=1
        )
        assert fresh["event"] == "gpu_frame_rendered_direct", fresh


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_pool_resize_cache_resume_restores_interrupted_prewarm(monkeypatch) -> None:
    """尺寸缓存复用的池必须续烘被打断的 realization 预热。

    2026-10 复现：640×360 预热未完成 → 切 800×450（pause 取消预热）→
    切回 640×360 命中缓存池 → 持续渲染 15s/795 帧预热恒未完成、全部帧
    走原路径直描。修复后 resume 会按当前 lines 续烘剩余任务。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = _pool_prewarm_track()
    style = _g1_style(stroke_width_px=12, stroke2_enabled=True, stroke2_width_px=4)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        first = renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            worker_count=2,
            defer_followers=True,
            defer_realizations_until_first_frame=True,
        )
        # defer 到首帧：预热线程一定处于「未完成」状态，保证 pause 打断的是
        # 真实在跑的预热（而不是已经烘完的空转）。
        assert first["realization_prewarm_complete"] is False, first
        renderer.resize_gpu_target(width=800, height=450, dpr=1.0, worker_count=2)
        resumed = renderer.resize_gpu_target(
            width=640, height=360, dpr=1.0, worker_count=2
        )
        assert resumed.get("target_cache_hit") is True, resumed

        diagnostics = _poll_prewarm_complete(renderer)

    assert diagnostics.get("realization_prewarm_complete") is True, {
        key: diagnostics.get(key)
        for key in (
            "realization_prewarm_complete",
            "realization_prewarm_tasks",
            "realization_count",
            "worker_count_ready",
        )
    }


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_pool_chroma_change_restores_interrupted_prewarm(monkeypatch) -> None:
    """烘焙中仅改 RGB 颜色后，池也必须续烘（同尺寸不切池，但 pause 取消了预热）。

    2026-10 复现：池 pause 取消预热 → backend 走「仅改色」快速路径提前返回
    → 持续渲染 12s/627 帧仍未恢复烘焙。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = _pool_prewarm_track()
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        first = renderer.configure_gpu(
            track,
            _g1_style(
                stroke_width_px=12,
                stroke2_enabled=True,
                stroke2_width_px=4,
                fill_color="#FF2030",
            ),
            width=640,
            height=360,
            fps=60,
            worker_count=2,
            defer_followers=True,
            defer_realizations_until_first_frame=True,
        )
        assert first["realization_prewarm_complete"] is False, first
        second = renderer.configure_gpu(
            track,
            _g1_style(
                stroke_width_px=12,
                stroke2_enabled=True,
                stroke2_width_px=4,
                fill_color="#2F6BFF",
            ),
            width=640,
            height=360,
            fps=60,
            worker_count=2,
            defer_followers=True,
            defer_realizations_until_first_frame=True,
        )
        assert second["realization_prewarm_complete"] is False, second

        diagnostics = _poll_prewarm_complete(renderer)

    assert diagnostics.get("realization_prewarm_complete") is True, {
        key: diagnostics.get(key)
        for key in (
            "realization_prewarm_complete",
            "realization_prewarm_tasks",
            "realization_count",
        )
    }


def _raw_vs_baked_metrics(expected: bytes, actual: bytes) -> dict[str, float]:
    """预乘 RGBA 帧对的画面一致性指标（2026-10 raw/baked 验收口径）。

    回读是**直读** RGBA：低 alpha 像素的 RGB 通道无意义（AA 尾巴处可以
    0 ↔ 255 乱跳），必须先乘回 alpha 再比较，否则统计被透明噪声主导。
    返回 mean（可见像素平均通道差）、iou（墨迹掩码交并比）、
    over8_px / over8_ratio（任一通道差 > 8 的像素数与占比）、
    max_diff（最大单通道差）、alpha_ratio（墨迹总量比）。
    """
    expected_rgba = np.frombuffer(expected, dtype=np.uint8).reshape(-1, 4)
    actual_rgba = np.frombuffer(actual, dtype=np.uint8).reshape(-1, 4)
    expected_ink = expected_rgba[:, 3] > 2
    actual_ink = actual_rgba[:, 3] > 2
    union = expected_ink | actual_ink
    intersection = expected_ink & actual_ink
    alpha_ratio = float(
        actual_rgba[:, 3].astype(np.int64).sum()
        / max(int(expected_rgba[:, 3].astype(np.int64).sum()), 1)
    )
    union_px = max(int(np.count_nonzero(union)), 1)
    if not np.any(union):
        return {
            "mean": 0.0,
            "iou": 1.0,
            "over8_px": 0,
            "over8_ratio": 0.0,
            "max_diff": 0,
            "alpha_ratio": alpha_ratio,
        }
    expected_premul = np.concatenate(
        [
            expected_rgba[:, :3].astype(np.int32) * expected_rgba[:, 3:4] // 255,
            expected_rgba[:, 3:4].astype(np.int32),
        ],
        axis=1,
    )
    actual_premul = np.concatenate(
        [
            actual_rgba[:, :3].astype(np.int32) * actual_rgba[:, 3:4] // 255,
            actual_rgba[:, 3:4].astype(np.int32),
        ],
        axis=1,
    )
    delta = np.abs(expected_premul[union] - actual_premul[union])
    per_pixel = delta.max(axis=1)
    return {
        "mean": float(np.mean(delta)),
        "iou": float(np.count_nonzero(intersection)) / union_px,
        "over8_px": int(np.count_nonzero(per_pixel > 8)),
        "over8_ratio": float(np.count_nonzero(per_pixel > 8)) / union_px,
        "max_diff": int(per_pixel.max()),
        "alpha_ratio": alpha_ratio,
    }


def _render_raw_and_baked(
    renderer: NativeRendererProcess,
    style: Style,
    track: TimingTrack,
    timestamps: tuple[int, ...],
    *,
    width: int,
    height: int,
) -> tuple[list[bytes], list[bytes]]:
    _, raw = _render_g1_frames(
        renderer,
        style,
        timestamps,
        force_warp=False,
        track=track,
        width=width,
        height=height,
        realization_enabled=False,
    )
    _, baked = _render_g1_frames(
        renderer,
        style,
        timestamps,
        force_warp=False,
        track=track,
        width=width,
        height=height,
        realization_enabled=True,
        wait_realizations=True,
    )
    return raw, baked


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("scenario", [(640, 360, 64), (960, 540, 96)])
def test_gpu_raw_and_baked_frames_stay_within_acceptance_bounds(
    scenario, monkeypatch
) -> None:
    """raw（原路径直描）与 baked（realization 网格）的画面一致性验收。

    Direct2D realization 把曲线展平为多边形近似（flattening 容差 0.25f），
    边缘 AA 覆盖因此与直描系统性偏移——这是两条绘制路径的固有差别，
    不是缓存脏读。2026-10 实测（Meiryo/Arial「永漢Abg」，无注音，
    预乘后比较）：

    | 样式 | 通道差 > 8 的像素 | 最大通道差 | alpha 总量变化 |
    |---|---:|---:|---:|
    | 无描边正文 | 1240 | 112 | +1.95% |
    | 双描边 | 1263 | 105 | +0.06% |
    | 发光 | 1354 | 105 | +0.01% |

    带注音时正文的墨迹更宽（差 > 8 的像素 1828、alpha +0.75%）。验收口径：
    墨迹几何一致（IoU ≥ 0.97、平均通道差有界）+ 边缘差局限在 AA 边带
    （差 > 8 占比有界、最大通道差有界）。四种组合（正文/双描边/发光 ×
    注音/无注音）在两种输出尺寸与字号下都跑，防止容差或网格选择被改动
    后画面无声退化。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    width, height, font_size = scenario
    chars = ["永", "漢", "A", "b", "g"]
    line = TimingLine(
        chars=[TimingChar(ch, index * 250) for index, ch in enumerate(chars)],
        end_ms=1_500,
    )
    ruby = RubyAnnotation(
        kanji="永漢",
        reading="よんかん",
        reading_parts=["よん", "かん"],
        reading_part_ms=[500],
        pos_start_ms=0,
        pos_end_ms=1_500,
    )
    tracks = {
        "noruby": TimingTrack(lines=[line]),
        "ruby": TimingTrack(lines=[line], rubies=[ruby]),
    }
    common_style = dict(
        font_family="Meiryo",
        font_family_latin="Arial",
        font_size_px=font_size,
    )
    styles = {
        "body": _g1_style(
            **common_style,
            stroke_width_px=0,
            stroke2_enabled=False,
            decoration_kind="none",
        ),
        "double_stroke": _g1_style(
            **common_style,
            stroke_width_px=6,
            stroke2_enabled=True,
            stroke2_width_px=4,
            decoration_kind="none",
        ),
        "glow": _g1_style(
            **common_style,
            stroke_width_px=6,
            stroke2_enabled=False,
            decoration_kind="glow",
            glow_radius_px=8,
            glow_before_radius_px=8,
            glow_after_radius_px=8,
        ),
    }
    timestamps = (500, 1_000)
    metrics: dict[str, dict[str, float]] = {}
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        for track_label, track in tracks.items():
            for style_label, style in styles.items():
                raw, baked = _render_raw_and_baked(
                    renderer, style, track, timestamps, width=width, height=height
                )
                frame_metrics = [
                    _raw_vs_baked_metrics(expected, actual)
                    for expected, actual in zip(raw, baked)
                ]
                metrics[f"{track_label}/{style_label}"] = {
                    key: max(frame[key] for frame in frame_metrics)
                    for key in frame_metrics[0]
                }

    for label, frame in metrics.items():
        # 墨迹几何一致（实测 IoU ≥ 0.982、mean ≤ 4.4）。
        assert frame["iou"] >= 0.97, (label, frame)
        assert frame["mean"] <= 6.0, (label, frame)
        # 边缘差局限在 AA 边带（实测差 > 8 最多占可见面积 25.3%，出现在
        # 墨迹最细的无注音正文；注音/描边类均 < 16%）。
        assert frame["over8_ratio"] <= 0.35, (label, frame)
        # alpha 总量（墨迹总量）变化有界：实测 |Δ| ≤ 2.0%。
        assert abs(frame["alpha_ratio"] - 1.0) <= 0.03, (label, frame)
        # 最大单通道差有界（实测 ≤ 112；容差/网格退化会把它推高）。
        assert frame["max_diff"] <= 160, (label, frame)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_prewarm_converges_under_sustained_stress(monkeypatch) -> None:
    """持续压力下预热必须仍有界推进（不可见贵任务的让路有上限）。

    2026-10 风险：预热在帧耗超预算时推迟不可见行的昂贵任务，而全池同步门
    必须等全部任务完成才放行 realization 路径——若压力恒不解除（原路径直描
    本身就超预算），无限推迟会把池锁死在「未烘焙 → 更慢 → 继续压力 →
    继续推迟」的循环里。KROK_GPU_PREWARM_FRAME_BUDGET_MS 压低预算即制造
    「持续压力」：修复前 40s/1350 帧仍停在 96/192 任务、永不完成，修复后
    ≤ 2s 让路上限 + 烘烤耗时内收敛。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("KROK_GPU_PREWARM_FRAME_BUDGET_MS", "0.2")
    style = _g1_style(stroke_width_px=14, stroke2_enabled=True, stroke2_width_px=6)
    track = _pool_prewarm_track(line_count=8, chars_per_line=8)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        configured = renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            realization_enabled=True,
        )
        assert configured["realization_prewarm_tasks"] > 0, configured
        started = time.monotonic()
        frames = 0
        diagnostics = configured
        while time.monotonic() - started < 30.0:
            # 媒体节奏播放：帧间留缝，预热线程才有切片（连续满负载下预热
            # 本就不该抢帧，那是 waitForFrameGap 的设计语义）。
            renderer.render_gpu_frame(
                int((time.monotonic() - started) * 1000.0) % 3_000,
                frame_index=frames,
                include_checksum=False,
            )
            frames += 1
            time.sleep(0.02)
            if frames % 25 == 0:
                diagnostics = renderer.gpu_diagnostics()
                if diagnostics.get("realization_prewarm_complete"):
                    break

    assert diagnostics.get("realization_prewarm_complete") is True, {
        key: diagnostics.get(key)
        for key in (
            "realization_prewarm_complete",
            "realization_prewarm_tasks",
            "realization_count",
            "realization_prewarm_skipped",
        )
    }


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_diagnostics_classifies_resource_bytes(monkeypatch) -> None:
    """资源分类字节必须随诊断上报，且计入 estimated_cache_bytes 总量。

    2026-10 风险：字体 face 缓存无容量上限，帧仓/发光缓存/网格/画笔各自
    计限，单看计数无法回答「总共占了多少显存」。分类字节是低显存机器
    的最小观测口径（多 worker 由池侧聚合求和）。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        renderer.configure_gpu(
            _g1_track(),
            _g1_style(stroke_width_px=10, stroke2_enabled=True, stroke2_width_px=4),
            width=320,
            height=180,
            fps=60,
            worker_count=2,
            realization_enabled=True,
            wait_realizations=True,
        )
        renderer.render_gpu_frame(500, frame_index=0)
        diagnostics = renderer.gpu_diagnostics()

    for key in (
        "font_face_count",
        "font_face_bytes_estimate",
        "frame_store_slots",
        "frame_store_bytes_estimate",
        "glow_cache_bytes_estimate",
        "realization_resource_bytes_estimate",
    ):
        assert key in diagnostics, diagnostics.keys()
    assert diagnostics["font_face_count"] > 0
    assert diagnostics["font_face_bytes_estimate"] >= 64 * 1024
    assert diagnostics["realization_resource_bytes_estimate"] > 0
    # 分类之和（含画笔等既有口径）不得超过总量估计。
    classified = (
        diagnostics["font_face_bytes_estimate"]
        + diagnostics["frame_store_bytes_estimate"]
        + diagnostics["glow_cache_bytes_estimate"]
        + diagnostics["realization_resource_bytes_estimate"]
    )
    assert diagnostics["estimated_cache_bytes"] >= classified


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_direct_commands_ignore_unconsumed_cancel_ack(monkeypatch) -> None:
    """未消费的取消确认不得让后续直画命令的响应整体错位。

    2026-10 探针：``send_cancel_generation`` 只写不读，sidecar 的
    ``generation_cancelled`` 确认留在响应流里；旧实现「读下一条」把它当作
    渲染成功返回，真正的渲染响应留给下一条命令（请求渲染 1000ms 拿到
    渲染 500ms 的成功消息）。修复后按事件类型 + 请求身份匹配。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        renderer.configure_gpu(
            _g1_track(), _g1_style(), width=320, height=180, fps=60, force_warp=True
        )
        first = renderer.render_gpu_frame_direct(
            500, force_warp=True, generation=3, frame_index=0
        )
        assert first["event"] == "gpu_frame_rendered_direct"
        # 模拟 GUI 侧异步取消：只写不读（确认留在响应流里）。
        renderer.send_cancel_generation(3)
        second = renderer.render_gpu_frame_direct(
            1000, force_warp=True, generation=4, frame_index=1
        )
        assert second["event"] == "gpu_frame_rendered_direct", second
        assert second["t_ms"] == 1000, second
        assert second["generation"] == 4, second
        # 错位的确认已被转入积压队列（真正的消费者仍可取到）。
        assert [
            event.get("event") for event in renderer._event_backlog
        ] == ["generation_cancelled"]


# ---------------------------------------------------------------------------
# 抖动识别验收（2026-10 第 1 项）
#
# 三类测试分别针对：
#   1. 同一时间戳重复渲染 → 必须逐字节一致（worker / 缓存冷热 / 逐出重建）；
#   2. raw→baked 切换 → 局部笔画、轮廓位置与边缘亮度，而不是整幅平均值；
#   3. 连续播放 → 记录上屏时间戳、渲染路径与资源版本，查倒帧/重复切换/冻结。
#
# 场景覆盖正文、注音、混合字体、斜体、双描边、发光、矢量导唱符与动态字；
# 第 3 类含改色 / seek / 缩放后再验证不变量。
# ---------------------------------------------------------------------------

_FILL_STYLE = dict(font_family="Meiryo", font_family_latin="Arial", font_size_px=64)


def _jit_lines():
    return TimingLine(
        chars=[
            TimingChar(ch, index * 250)
            for index, ch in enumerate(["永", "漢", "A", "b", "g"])
        ],
        end_ms=1_500,
    )


def _jit_ruby():
    return RubyAnnotation(
        kanji="永漢",
        reading="よんかん",
        reading_parts=["よん", "かん"],
        reading_part_ms=[500],
        pos_start_ms=0,
        pos_end_ms=1_500,
    )


def _jit_vector_symbol() -> GuideSymbol:
    return GuideSymbol(
        path_commands=(
            ("M", 100.0, -100.0),
            ("C", 500.0, -1_000.0, 800.0, -1_000.0, 900.0, -100.0),
            ("L", 900.0, -800.0),
            ("L", 100.0, -800.0),
            ("Z",),
        ),
        units_per_em=1000,
        advance_width=1000.0,
    )


def _jit_scene(name: str) -> tuple[TimingTrack, Style]:
    """抖动验收场景矩阵：每项 = (轨道, 样式)。"""
    fill_style = _g1_style(**_FILL_STYLE, stroke_width_px=0, stroke2_enabled=False,
                           decoration_kind="none")
    if name == "body":
        return TimingTrack(lines=[_jit_lines()]), fill_style
    if name == "ruby":
        return (
            TimingTrack(lines=[_jit_lines()], rubies=[_jit_ruby()]),
            fill_style,
        )
    if name == "mixed_font":
        return (
            TimingTrack(lines=[_jit_lines()]),
            _g1_style(
                font_family="MS Gothic", font_family_latin="Comic Sans MS",
                font_size_px=64, stroke_width_px=0, stroke2_enabled=False,
                decoration_kind="none",
            ),
        )
    if name == "italic":
        return (
            TimingTrack(lines=[_jit_lines()]),
            _g1_style(**_FILL_STYLE, stroke_width_px=0, stroke2_enabled=False,
                      decoration_kind="none", italic=True),
        )
    if name == "double_stroke":
        return (
            TimingTrack(lines=[_jit_lines()]),
            _g1_style(**_FILL_STYLE, stroke_width_px=6, stroke2_enabled=True,
                      stroke2_width_px=4, decoration_kind="none"),
        )
    if name == "glow":
        return (
            TimingTrack(lines=[_jit_lines()]),
            _g1_style(**_FILL_STYLE, stroke_width_px=6, stroke2_enabled=False,
                      decoration_kind="glow", glow_radius_px=8,
                      glow_before_radius_px=8, glow_after_radius_px=8),
        )
    if name == "vector_guide":
        symbol = _jit_vector_symbol()
        return (
            TimingTrack(
                lines=[
                    TimingLine(
                        chars=[
                            TimingChar("\uFFFC", 0, vector_glyph=symbol),
                            TimingChar("\uFFFC", 500, vector_glyph=symbol),
                        ],
                        end_ms=1_500,
                    )
                ]
            ),
            _g1_style(**{**_FILL_STYLE, "font_size_px": 120}, stroke_width_px=8,
                      stroke2_enabled=False, decoration_kind="none"),
        )
    if name == "small_latin":
        return (
            TimingTrack(
                lines=[
                    TimingLine(
                        chars=[
                            TimingChar(ch, index * 250)
                            for index, ch in enumerate("Sg@&e")
                        ],
                        end_ms=1_500,
                    )
                ]
            ),
            _g1_style(
                font_family="Times New Roman", font_family_latin="Times New Roman",
                font_size_px=12, stroke_width_px=0, stroke2_enabled=False,
                decoration_kind="none",
            ),
        )
    if name == "small_cjk":
        return (
            TimingTrack(
                lines=[
                    TimingLine(
                        chars=[
                            TimingChar(ch, index * 250)
                            for index, ch in enumerate("永漢あぬ")
                        ],
                        end_ms=1_500,
                    )
                ]
            ),
            _g1_style(**{**_FILL_STYLE, "font_size_px": 18}, stroke_width_px=0,
                      stroke2_enabled=False, decoration_kind="none"),
        )
    if name == "thin_stroke":
        return (
            TimingTrack(lines=[_jit_lines()]),
            _g1_style(**_FILL_STYLE, stroke_width_px=1, stroke2_enabled=False,
                      decoration_kind="none"),
        )
    if name == "animated":
        return (
            TimingTrack(lines=[_jit_lines()]),
            _g1_style(**_FILL_STYLE, stroke_width_px=6, stroke2_enabled=False,
                      decoration_kind="none", entry_anim="utopia",
                      exit_anim="utopia", entry_lead_ms=500, exit_fade_ms=500),
        )
    raise AssertionError(f"unknown scene {name!r}")


_JIT_SCENES = (
    "body",
    "ruby",
    "mixed_font",
    "italic",
    "double_stroke",
    "glow",
    "vector_guide",
    "animated",
    "small_latin",
    "small_cjk",
    "thin_stroke",
)


def _jit_layers_pixels(payload: bytes, width: int, height: int) -> dict:
    """预乘口径的局部差异指标（边缘亮度带 + 轮廓位置 + 墨迹总量）。"""
    rgba = np.frombuffer(payload, dtype=np.uint8).reshape(height, width, 4)
    premul = np.concatenate(
        [
            rgba[:, :, :3].astype(np.int32) * rgba[:, :, 3:4].astype(np.int32) // 255,
            rgba[:, :, 3:4].astype(np.int32),
        ],
        axis=2,
    )
    return {"premul": premul, "alpha": rgba[:, :, 3].astype(np.int32)}


def _jit_compare(
    expected: bytes, actual: bytes, width: int, height: int
) -> dict:
    e = _jit_layers_pixels(expected, width, height)
    a = _jit_layers_pixels(actual, width, height)
    ink_e = e["alpha"] > 2
    ink_a = a["alpha"] > 2
    union = ink_e | ink_a
    inter = ink_e & ink_a
    union_px = max(int(union.sum()), 1)
    delta = np.abs(e["premul"] - a["premul"])
    per_pixel = delta.max(axis=2)
    # 边缘亮度带：任一图处于半透明斜坡的像素（AA 边带）。
    edge_band = union & (
        ((e["alpha"] > 24) & (e["alpha"] < 232))
        | ((a["alpha"] > 24) & (a["alpha"] < 232))
    )
    ys, xs = np.mgrid[0:height, 0:width]
    we = e["alpha"].astype(np.float64)
    wa = a["alpha"].astype(np.float64)
    centroid = (
        float((xs * wa).sum() / wa.sum() - (xs * we).sum() / we.sum()),
        float((ys * wa).sum() / wa.sum() - (ys * we).sum() / we.sum()),
    )
    return {
        "iou": float(inter.sum()) / union_px,
        "over8": int((per_pixel[union] > 8).sum()),
        "over32": int((per_pixel[union] > 32).sum()),
        "max": int(per_pixel[union].max()) if union.any() else 0,
        "mean": float(per_pixel[union].mean()) if union.any() else 0.0,
        "alpha_ratio": float(a["alpha"].sum() / max(int(e["alpha"].sum()), 1)),
        "centroid": centroid,
        "edge_max": int(per_pixel[edge_band].max()) if edge_band.any() else 0,
        "edge_mean": float(per_pixel[edge_band].mean()) if edge_band.any() else 0.0,
        "edge_px": int(edge_band.sum()),
    }


def _jit_render(
    renderer: NativeRendererProcess,
    track: TimingTrack,
    style: Style,
    *,
    timestamps: tuple[int, ...],
    width: int = 640,
    height: int = 360,
    dpr: float = 1.0,
    realization_enabled: bool = True,
    wait_realizations: bool = False,
    extra_tracks: list[TimingTrack] | None = None,
) -> tuple[dict, list[bytes]]:
    return _render_g1_frames(
        renderer,
        style,
        timestamps,
        force_warp=False,
        track=track,
        width=width,
        height=height,
        extra_tracks=extra_tracks,
        realization_enabled=realization_enabled,
        wait_realizations=wait_realizations,
    )


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("scene", _JIT_SCENES)
def test_gpu_same_timestamp_repeats_are_byte_identical(scene, monkeypatch) -> None:
    """同一时间戳重复渲染必须逐字节一致（第 1 类抖动验收）。

    覆盖：同配置连续重复、跨时间戳/槽位复用后重复、跨 configure（资源缓存
    逐出与重建）后重复。任一情况出现像素漂移即为用户反馈的「字体抖动」。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, style = _jit_scene(scene)
    t_ms = 1_000
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, first = _jit_render(
            renderer, track, style, timestamps=(t_ms,), realization_enabled=False
        )
        _, second = _jit_render(
            renderer, track, style, timestamps=(t_ms,), realization_enabled=False
        )
        # 跨时间戳（帧仓 / 槽位 / 布局缓存周转）后回到原时间戳。
        _, churned = _jit_render(
            renderer, track, style, timestamps=(250, 750, 1_250, t_ms),
            realization_enabled=False,
        )
        # 跨 configure：换样式再换回（几何/字形资源整体重建）。
        other_style = replace(style, stroke_color="#3050FF", shadow_color="#FF00AA")
        _jit_render(
            renderer, track, other_style, timestamps=(t_ms,),
            realization_enabled=False,
        )
        _, rebuilt = _jit_render(
            renderer, track, style, timestamps=(t_ms,), realization_enabled=False
        )

    assert first[0] == second[0], f"{scene}: 同配置重复渲染像素不一致"
    assert first[0] == churned[-1], f"{scene}: 跨时间戳周转后像素不一致"
    assert first[0] == rebuilt[0], f"{scene}: 资源重建后像素不一致"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_same_timestamp_repeats_are_byte_identical_across_pool_workers(monkeypatch) -> None:
    """多 worker 池下同一时间戳重复渲染必须逐字节一致（worker 间不得有像素差）。

    预热完成（全池同步门放行）后所有 worker 走同一路径；任一 worker 输出
    不同的像素都会在播放中显形为逐帧跳动。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, style = _jit_scene("double_stroke")
    frames: list[bytes] = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        configured = renderer.configure_gpu(
            track,
            style,
            width=640,
            height=360,
            fps=60,
            worker_count=3,
            realization_enabled=True,
            wait_realizations=True,
        )
        assert configured["realization_prewarm_complete"] is True, {
            key: configured.get(key)
            for key in ("realization_prewarm_complete", "realization_prewarm_tasks")
        }
        for index in range(6):
            event = renderer.render_gpu_frame(1_000, frame_index=index)
            deadline = time.monotonic() + 20.0
            while (
                not event.get("realization_path_ready", False)
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
                event = renderer.render_gpu_frame(1_000, frame_index=index)
            assert event["event"] == "gpu_frame_ready", event
            with SharedFrameRingReader.from_event(event) as reader:
                frames.append(bytes(reader.read_frame(event).payload))

    distinct = {frame for frame in frames}
    assert len(distinct) == 1, (
        f"池化重复渲染出现 {len(distinct)} 种像素结果（worker 间像素不一致）"
    )


@pytest.mark.parametrize("dpr", [1.0, 2.0])
@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_same_timestamp_repeats_are_byte_identical_across_dpr(dpr, monkeypatch) -> None:
    """不同 DPR（预览质量）下重复渲染同样必须一致。

    两次采样都必须显式使用目标 DPR 并断言实际输出物理尺寸——辅助函数默认
    dpr=1.0，曾经把 DPR 用例变成「两次都是 DPR 1」的空跑（2026-10 审查）。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track, style = _jit_scene("ruby")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, first = _render_g1_frames(
            renderer, style, (1_000,), force_warp=False, track=track,
            width=320, height=180, realization_enabled=False, dpr=dpr,
        )
        _, second = _render_g1_frames(
            renderer, style, (1_000,), force_warp=False, track=track,
            width=320, height=180, realization_enabled=False, dpr=dpr,
        )
        # 物理尺寸 = 逻辑尺寸 × DPR（避免"逻辑尺寸相同但实际渲染不同"的假通过）。
        event = renderer.render_gpu_frame(1_000, frame_index=3)
        with SharedFrameRingReader.from_event(event) as reader:
            slot = reader.read_frame(event)
    assert slot.width == round(320 * dpr), (slot.width, dpr)
    assert slot.height == round(180 * dpr), (slot.height, dpr)
    assert first[0] == second[0], f"dpr={dpr}: 重复渲染像素不一致"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize(
    "layer",
    [
        "fill_only",
        "double_stroke",
        "glow",
        "thin_stroke",
        "small_latin",
        "small_cjk",
        "ruby_fill",
        "vector_outline_stroke",
    ],
)
def test_gpu_raw_vs_baked_local_metrics(layer, monkeypatch) -> None:
    """raw→baked 切换的局部差异验收（第 2 类）。

    逐像素预乘比较，按「轮廓位置（IoU/重心）+ 边缘亮度带（AA 斜坡最大/平均
    差）+ 墨迹总量」三维度验收，不看整幅平均值。

    2026-10 实测（640×360，预乘口径）：

    | 场景 | IoU | 重心位移 | 差>8 像素 | 最大通道差 | alpha 总量 |
    |---|---:|---:|---:|---:|---:|
    | 正文填充 64px | 0.9826 | 0.32px | 1239 | 112 | +1.95% |
    | 双描边 64px | 0.9997 | 0.04px | 1263 | 105 | +0.06% |
    | 发光 64px | 1.0000 | ~0 | 1354 | 105 | +0.01% |
    | **12px Times New Roman** | 0.9427 | 0.01px | 165 | 173 | **+32.0%** |
    | **18px Meiryo** | 0.9542 | 0.16px | 419 | 159 | **+9.4%** |
    | 注音 + 正文 64px | 0.9922 | 0.25px | 1823 | 112 | +0.74% |
    | 矢量轮廓描边（同多边形） | 0.9991 | — | 269 | 96 | −0.09% |

    **小字号的墨迹膨胀是当前最严重的一档**（12px 正文 +32%）：网格路径的
    覆盖率斜坡比直描偏外约 0.1-0.2px，特征越细影响越大。该结论经三重排除：
    展平容差 0.25→0.005 无改善；单轮廓字形膨胀更大（重叠双覆盖不成立）；
    审查者 A 原型（两路共用同一展平多边形）未消除差异。本测试钉住基线防
    回归；像素级统一的目标见 ``test_gpu_raw_baked_goal_unified_pixels``。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    if layer == "vector_outline_stroke":
        symbol = _jit_vector_symbol()
        track = TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("\uFFFC", 0, vector_glyph=symbol)],
                    end_ms=1_500,
                )
            ]
        )
        style = _g1_style(
            **{**_FILL_STYLE, "font_size_px": 160}, stroke_width_px=10,
            stroke2_enabled=False, decoration_kind="none",
            fill_color="#00FF2030", base_color="#00FF2030",
        )
    elif layer in ("small_latin", "small_cjk"):
        track, style = _jit_scene(layer)
    elif layer == "ruby_fill":
        track = TimingTrack(lines=[_jit_lines()], rubies=[_jit_ruby()])
        style = _g1_style(**_FILL_STYLE, stroke_width_px=0, stroke2_enabled=False,
                          decoration_kind="none")
    else:
        track = TimingTrack(lines=[_jit_lines()])
        styles = {
            "fill_only": dict(stroke_width_px=0, stroke2_enabled=False,
                              decoration_kind="none"),
            "double_stroke": dict(stroke_width_px=6, stroke2_enabled=True,
                                  stroke2_width_px=4, decoration_kind="none"),
            "glow": dict(stroke_width_px=6, stroke2_enabled=False,
                         decoration_kind="glow", glow_radius_px=8,
                         glow_before_radius_px=8, glow_after_radius_px=8),
            "thin_stroke": dict(stroke_width_px=1, stroke2_enabled=False,
                                decoration_kind="none"),
        }
        style = _g1_style(**_FILL_STYLE, **styles[layer])

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, raw = _jit_render(
            renderer, track, style, timestamps=(1_000,), realization_enabled=False
        )
        _, baked = _jit_render(
            renderer, track, style, timestamps=(1_000,), realization_enabled=True,
            wait_realizations=True,
        )
        diagnostics = renderer.gpu_diagnostics()
    # 预热完成 + 真的用了网格（count 在 configure 响应里还是 0：响应早于预热）。
    assert diagnostics["realization_prewarm_complete"] is True, diagnostics
    assert diagnostics["realization_count"] > 0, diagnostics
    metric = _jit_compare(raw[0], baked[0], 640, 360)

    # 轮廓位置一致：交并比 + 重心位移（局部，不用整幅均值）。小字号因
    # 覆盖率整体偏移，交并比基线本来就低（实测 0.943/0.954），单列预算。
    iou_budgets = {
        "small_latin": 0.90,
        "small_cjk": 0.92,
    }
    assert metric["iou"] >= iou_budgets.get(layer, 0.97), (layer, metric)
    assert abs(metric["centroid"][0]) <= 1.0, (layer, metric)
    assert abs(metric["centroid"][1]) <= 1.0, (layer, metric)
    # 边缘亮度带：AA 斜坡上的差必须有界。
    assert metric["edge_max"] <= 200, (layer, metric)
    # 墨迹总量变化有界：按各档实测基线留余量（小字号是已知最差档）。
    alpha_budgets = {
        "fill_only": 0.03,
        "double_stroke": 0.03,
        "glow": 0.03,
        "thin_stroke": 0.06,
        "small_latin": 0.40,
        "small_cjk": 0.15,
        "ruby_fill": 0.03,
        "vector_outline_stroke": 0.03,
    }
    assert abs(metric["alpha_ratio"] - 1.0) <= alpha_budgets[layer], (layer, metric)
    # 差 > 8 的像素数上限：按各层实测基线留 ~1.6× 余量。
    over8_budgets = {
        "fill_only": 2000,
        "double_stroke": 2000,
        "glow": 2200,
        "thin_stroke": 2000,
        "small_latin": 300,
        "small_cjk": 700,
        "ruby_fill": 2600,
        "vector_outline_stroke": 450,
    }
    assert metric["over8"] <= over8_budgets[layer], (layer, metric)
    assert metric["max"] <= 220, (layer, metric)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "像素来源尚未统一：realization 网格路径的 AA 覆盖率斜坡比直描偏外"
        "约 0.1-0.2px（小字号 ink +10~40%），与容差/几何共用无关。"
        "目标路线：静态层逐层共用栅格化结果（直描一次成位图、按缩放分资源），"
        "动态层保持稳定直描路径。"
    ),
)
@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_raw_baked_goal_unified_pixels(monkeypatch) -> None:
    """目标验收（当前已知不达标，strict xfail 钉住）：静态层 raw/baked 像素一致。

    通过条件：正文填充层 raw 与 baked 的最大通道差 ≤ 8、IoU ≥ 0.999。
    实现「逐层共用栅格化结果」（直描结果缓存成位图，两条路径取同一份像素）
    后本测试应转为通过——届时 strict xfail 会让套件失败，强制把它改成正式
    验收。
    """
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(lines=[_jit_lines()])
    style = _g1_style(**_FILL_STYLE, stroke_width_px=0, stroke2_enabled=False,
                      decoration_kind="none")
    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        _, raw = _jit_render(
            renderer, track, style, timestamps=(1_000,), realization_enabled=False
        )
        _, baked = _jit_render(
            renderer, track, style, timestamps=(1_000,), realization_enabled=True,
            wait_realizations=True,
        )
    metric = _jit_compare(raw[0], baked[0], 640, 360)
    assert metric["iou"] >= 0.999, metric
    assert metric["max"] <= 8, metric



_PRESENT_PROBE_SOURCE = '''
"""Real-present playback recording probe (run with the real Windows platform)."""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtWidgets import QApplication, QWidget

app = QApplication.instance() or QApplication(sys.argv)
if app.platformName().lower() != "windows":
    print(json.dumps({"platform": app.platformName(), "skipped": True}))
    sys.exit(3)

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import (
    TimingChar, TimingLine, TimingTrack,
)
from krok_helper.subtitle_render.native.backend import NativeRendererProcess

FPS = 60
FRAME_MS = 1000.0 / FPS
PHASE_FRAMES = 40
SUSTAINED_FRAMES = 240
WIDTH, HEIGHT = 320, 180
RESIZED = (480, 270)


def build_scene():
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar(ch, 2_000 + index * 400)
                    for index, ch in enumerate("永漢Abg")
                ],
                end_ms=10_000,
            )
        ]
    )
    style = Style(
        font_family="Meiryo",
        font_family_latin="Arial",
        font_size_px=64,
        font_reference_height=360,
        base_color="#FFFFFF",
        fill_color="#FF2030",
        stroke_color="#101010",
        stroke_width_px=6,
        stroke2_enabled=True,
        stroke2_width_px=4,
        decoration_kind="none",
        line_y_position="center",
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        line_tail_ms=0,
    )
    return track, style


def main(out_path):
    track, style = build_scene()
    parent = QWidget()
    parent.resize(WIDTH, HEIGHT)
    parent.show()
    app.processEvents()
    parent_hwnd = int(parent.winId())
    if parent_hwnd == 0:
        print(json.dumps({"platform": app.platformName(), "skipped": True}))
        return 3

    records = []
    errors = []

    def playback():
        with NativeRendererProcess(response_timeout_s=30.0) as process:
            process.configure_gpu(
                track, style, width=WIDTH, height=HEIGHT, fps=FPS,
                realization_enabled=True,
            )
            state = {"generation": 0, "t_base": 4_000, "frame_index": 0}

            def run_phase(name, frames, t_offset_ms=0):
                for step in range(frames):
                    t_ms = (state["t_base"] + t_offset_ms
                            + int(step * FRAME_MS))
                    rendered = process.render_gpu_frame_direct(
                        t_ms, generation=state["generation"],
                        frame_index=state["frame_index"],
                    )
                    state["frame_index"] += 1
                    record = {
                        "phase": name,
                        "step": step,
                        "t_ms": t_ms,
                        "generation": state["generation"],
                        "render_event": rendered.get("event"),
                        "render_path_ready": rendered.get("realization_path_ready"),
                        "render_res_version": rendered.get("realization_generation"),
                        "event": None,
                        "present_t_ms": None,
                        "present_generation": None,
                        "dropped": None,
                        "present_path_ready": None,
                        "present_res_version": None,
                        "present_ms": None,
                        "render_ms": rendered.get("render_ms"),
                    }
                    if rendered.get("reason") == "generation_cancelled":
                        record["event"] = "generation_cancelled"
                        records.append(record)
                        continue
                    presented = process.present_rendered_gpu_frame(
                        parent_hwnd=parent_hwnd,
                        x=0, y=0, width=WIDTH, height=HEIGHT,
                        t_ms=t_ms, generation=state["generation"],
                    )
                    record["event"] = presented.get("event")
                    # 以上屏完成事件回显的身份为准（不是测试自己生成的输入）。
                    record["present_t_ms"] = presented.get("t_ms")
                    record["present_generation"] = presented.get("generation")
                    record["dropped"] = bool(presented.get("dropped"))
                    record["present_path_ready"] = presented.get("realization_path_ready")
                    record["present_res_version"] = presented.get("realization_generation")
                    record["present_ms"] = presented.get("present_ms")
                    records.append(record)
                    app.processEvents()
                    time.sleep(FRAME_MS / 1000.0)
                state["t_base"] += int(frames * FRAME_MS)

            try:
                run_phase("steady", PHASE_FRAMES)
                process.configure_gpu(
                    track,
                    Style(**{**style.__dict__, "stroke_color": "#2040C0"}),
                    width=WIDTH, height=HEIGHT, fps=FPS,
                    realization_enabled=True,
                )
                run_phase("recolor", PHASE_FRAMES)
                process.resize_gpu_target(
                    width=RESIZED[0], height=RESIZED[1], dpr=1.0,
                    realization_enabled=True,
                )
                run_phase("resize", PHASE_FRAMES)
                state["generation"] += 1
                process.send_cancel_generation(state["generation"] - 1)
                run_phase("seek_fwd", PHASE_FRAMES, 600)
                state["generation"] += 1
                process.send_cancel_generation(state["generation"] - 1)
                run_phase("seek_back", PHASE_FRAMES, -600)
                run_phase("sustained", SUSTAINED_FRAMES)
            except BaseException as exc:
                errors.append("%s: %s" % (type(exc).__name__, exc))

    thread = threading.Thread(target=playback, name="present-probe", daemon=True)
    thread.start()
    deadline = time.monotonic() + 180.0
    while thread.is_alive() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    thread.join(timeout=5.0)
    if thread.is_alive():
        errors.append("playback thread did not finish")
    parent.close()
    app.processEvents()

    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(
            {"platform": app.platformName(), "frames": records, "errors": errors},
            handle,
        )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
'''


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_preview_playback_presents_recorded_frames(tmp_path, monkeypatch) -> None:
    """连续播放验收（第 3 类）：**真实上屏**的时间戳 / 路径 / 资源版本。

    套件会话固定 ``QT_QPA_PLATFORM=offscreen``（conftest），而 DComp 子窗口
    必须有真实 HWND——因此这里把录制放进子进程（真实 windows 平台、真实父
    窗口、真实 present），报告写成 JSON 再由本测试断言。上一版用例只调
    ``render_gpu_frame_direct`` 且时间戳来自测试自己的输入，单调性断言发现
    不了上屏侧倒帧（2026-10 审查指出）。

    录制的分相（各 40 帧，60fps 媒体节奏）与不变量：
      steady → recolor（同尺寸改色）→ resize（480×270）→ seek_fwd（+600ms）
      → seek_back（−600ms）→ sustained（240 帧：帧仓/缓存填满后持续运行）
    - 上屏事件回显的 t_ms 在每相内严格递增（倒帧检查用上屏确认值）；
    - seek 相允许且仅允许一次方向一致的跳变，其余相不出现回退；
    - 每次 configure 后路径最多切换一次，且必须有界帧内回到烘焙路径；
    - 资源版本单调不减；每次 present 都必须带路径/资源版本（诊断回归：
      曾经 present 返回值把帧仓诊断覆盖成默认值）；
    - 全程 0 丢帧、present 耗时无尖峰（冻结检查）。
    """
    probe = tmp_path / "gpu_present_probe.py"
    probe.write_text(_PRESENT_PROBE_SOURCE, encoding="utf-8")
    report_path = tmp_path / "present_report.json"
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)  # 真实 Windows 平台
    repo_root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(repo_root)
    completed = subprocess.run(
        [sys.executable, str(probe), str(report_path)],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
        cwd=str(repo_root),
    )
    if completed.returncode == 3:
        pytest.skip("真实上屏录制需要 Windows 桌面会话（platform != windows）")
    assert report_path.is_file(), (completed.returncode, completed.stdout[-2000:], completed.stderr[-2000:])
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert not report["errors"], report["errors"]
    assert report["platform"].lower() == "windows", report["platform"]
    frames = report["frames"]
    assert frames, "没有录制到任何帧"

    by_phase = {}
    for record in frames:
        by_phase.setdefault(record["phase"], []).append(record)
    for phase in ("steady", "recolor", "resize", "seek_fwd", "seek_back", "sustained"):
        assert by_phase.get(phase), f"缺少 {phase} 相"

    # 诊断回归：present 返回必须带路径与资源版本（此前被 preview 返回值覆盖成默认）。
    present_versions = [
        record["present_res_version"]
        for record in frames
        if record["present_res_version"] is not None
    ]
    assert present_versions, "present 响应缺少 realization_generation（诊断被覆盖）"
    assert any(record["present_path_ready"] for record in frames), (
        "present 响应从未报告烘焙路径（诊断被覆盖）"
    )

    # 上屏身份：present 回显的 (t_ms, generation) 必须与请求一致。
    mismatched = [
        (record["phase"], record["t_ms"], record["present_t_ms"])
        for record in frames
        if record["present_t_ms"] != record["t_ms"]
    ]
    assert not mismatched, mismatched[:5]

    # 丢帧：除 seek 相的首帧外不得丢帧。
    dropped = [
        (record["phase"], record["step"]) for record in frames if record["dropped"]
    ]
    assert len(dropped) <= 2, dropped

    # 倒帧：每相内上屏时间戳严格递增（用上屏确认值）。
    for phase, phase_frames in by_phase.items():
        stamps = [record["present_t_ms"] for record in phase_frames]
        assert all(current > previous for previous, current in zip(stamps, stamps[1:])), (
            phase,
            [
                (previous, current)
                for previous, current in zip(stamps, stamps[1:])
                if current <= previous
            ],
        )
    # seek 方向：前跳为正、回跳为负，各一次。
    assert by_phase["seek_fwd"][0]["t_ms"] > by_phase["resize"][-1]["t_ms"]
    assert by_phase["seek_back"][0]["t_ms"] < by_phase["seek_fwd"][-1]["t_ms"]

    # 重复切换：每相内路径切换 ≤ 1，且每相都必须回到烘焙路径。
    for phase, phase_frames in by_phase.items():
        flips = sum(
            1
            for previous, current in zip(phase_frames, phase_frames[1:])
            if previous["present_path_ready"] != current["present_path_ready"]
        )
        assert flips <= 1, (phase, [(r["step"], r["present_path_ready"]) for r in phase_frames])
        assert any(record["present_path_ready"] for record in phase_frames[60:] or phase_frames), (
            phase,
            [(r["step"], r["present_path_ready"]) for r in phase_frames[:12]],
        )

    # 资源版本：单调不减。
    versions = [value for value in present_versions]
    assert versions == sorted(versions), versions

    # 冻结：sustained 相 240 帧全部上屏且 present 无尖峰。
    sustained = by_phase["sustained"]
    assert len(sustained) == 240, len(sustained)
    assert max((record["present_ms"] or 0.0) for record in sustained) < 50.0, [
        record["present_ms"] for record in sustained
    ]


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("with_ruby", [False, True])
@pytest.mark.parametrize("weight", [300, 650, 900])
@pytest.mark.parametrize("animation", ["scanline", "utopia_scanline"])
def test_gpu_scanline_reuses_variable_font_body_geometry(weight, animation, with_ruby):
    """An unchanged highlight must not punch dark pixels into baked VF strokes."""
    from PyQt6.QtGui import QFontDatabase

    candidates = (
        Path.cwd().parent / "StrangeUtaGame" / "debugsource"
        / "IwataUDGothic08StdNVFTTF-L" / "IwataUDGothic08StdNVFTTF-L.ttf",
        Path("C:/Windows/Fonts/NotoSansSC-VF.ttf"),
    )
    font_path = next((path for path in candidates if path.is_file()), None)
    if font_path is None:
        pytest.skip("CJK variable font is not installed")
    font_id = QFontDatabase.addApplicationFont(str(font_path))
    assert font_id >= 0
    family = QFontDatabase.applicationFontFamilies(font_id)[0]
    clear_font_weight_cache()
    try:
        state = KaraokeColorState(
            text=PaintFill(color="#FFFFFF"),
            stroke=PaintFill(color="#000000"),
            stroke2=PaintFill(color="#000000"),
        )
        style = _g1_style(
            font_family=family, font_weight=weight,
            stroke_width_px=8, stroke2_enabled=False, decoration_kind="none",
            karaoke_colors=KaraokeColors(before=state, after=state),
            scanline_width_px=1500, scanline_glow_px=6,
            scanline_mode="follow_after", scanline_brightness_pct=0,
            ruby_font_family=family, ruby_font_weight=weight,
            ruby_font_follow_main=False, ruby_font_size_px=48,
            ruby_stroke_width_px=5, ruby_stroke2_enabled=False,
            ruby_karaoke_colors=KaraokeColors(before=state, after=state),
        )
        track = TimingTrack(lines=[TimingLine(
            chars=[TimingChar("\u9b31\u6b4c\u611b\u6c38", 0)], end_ms=1000,
        )])
        if with_ruby:
            track.rubies = [RubyAnnotation(
                kanji="\u9b31\u6b4c\u611b\u6c38",
                reading="\u6b4c\u611b", pos_start_ms=0, pos_end_ms=1000,
            )]
        with NativeRendererProcess(_renderer_path(), response_timeout_s=60) as renderer:
            configured, baseline = _render_g1_frames(
                renderer,
                replace(style, karaoke_anim="none" if animation == "scanline" else "utopia"),
                (500,), force_warp=False, track=track, worker_count=2,
                shared_resources=True,
            )
            if not configured.get("hardware"):
                pytest.skip("hardware realizations are required for this regression")
            _, baseline = _render_g1_frames(
                renderer,
                replace(style, karaoke_anim="none" if animation == "scanline" else "utopia"),
                (500,), force_warp=False, track=track, worker_count=2,
                shared_resources=True, wait_realizations=True,
            )
            _, highlighted = _render_g1_frames(
                renderer, replace(style, karaoke_anim=animation),
                (500,), force_warp=False, track=track, worker_count=2,
                shared_resources=True, wait_realizations=True,
            )
        before = np.frombuffer(baseline[0], np.uint8).reshape(-1, 4).astype(int)
        after = np.frombuffer(highlighted[0], np.uint8).reshape(-1, 4).astype(int)
        solid_body = (before[:, 3] > 245) & (before[:, 0] > 240)
        assert solid_body.sum() > 100
        assert not np.any(solid_body & (after[:, 0] < 170))
    finally:
        QFontDatabase.removeApplicationFont(font_id)
        clear_font_weight_cache()
        invalidate_n3_font_caches()


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("animation,phase", [
    (effect, phase)
    for phase, effects in (
        ("entry", get_args(EntryAnimation)),
        ("exit", get_args(ExitAnimation)),
    )
    for effect in effects
    if effect not in {"none", "fade", "rise", "slide_in", "slide_out", "utopia", "char_fade", "char_drip", "spin_flip"}
    if "line_animation" not in gpu_unsupported_features(TimingTrack(lines=[]), Style(**{phase + "_anim": effect}))
])
@pytest.mark.parametrize("force_warp", [True, False])
def test_gpu_inline_volume_uses_registered_geometry_transition(animation, phase, force_warp):
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("A", 2000), TimingChar("B", 2500)], end_ms=3000,
    )])
    # Red bars and white text allow observation of bars alone, including motion.
    style = _g1_style(
        volume_enabled=True, volume_appearance_mode="custom", volume_duration_ms=2000,
        volume_size=60, volume_column_width=12, volume_column_count=4,
        volume_fill_color="#FF0000", volume_overlay_fill_color="#FF0000", volume_stroke_width=0,
        base_color="#FFFFFF", fill_color="#FFFFFF", stroke_width_px=0,
        stroke2_enabled=False, decoration_kind="none", line_tail_ms=600,
        **{phase + "_anim": animation, "entry_lead_ms": 600, "exit_fade_ms": 600},
    )
    times = (50, 150, 300, 500) if phase == "entry" else (3050, 3150, 3300, 3500)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, animated = _render_g1_frames(renderer, style, times, force_warp=force_warp, track=track)
        _, static = _render_g1_frames(renderer, replace(style, **{phase + "_anim": "none"}), times, force_warp=force_warp, track=track)
    def red_mask(frame):
        pixels = np.frombuffer(frame, dtype=np.uint8).reshape(-1, 4)
        return (pixels[:, 0] > 50) & (pixels[:, 1] < 20) & (pixels[:, 2] < 20) & (pixels[:, 3] > 20)
    assert any(red_mask(frame).any() for frame in static)
    assert any(not np.array_equal(red_mask(a), red_mask(b)) for a, b in zip(animated, static))


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("alignment", ["left", "center", "right"])
def test_gpu_band_covers_inline_volume(alignment, tmp_path):
    path = tmp_path / "band.png"
    image = QImage(8, 8, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#00FF00"))
    assert image.save(str(path))
    style = _g1_style(
        volume_enabled=True, volume_appearance_mode="custom", volume_duration_ms=2000,
        volume_size=50, volume_column_width=12, volume_column_count=4,
        volume_fill_color="#FF0000", volume_overlay_fill_color="#FF0000",
        volume_stroke_width=0, volume_offset_x=-20,
        line_band_enabled=True, line_band_image=str(path), line_band_fill_mode="cover",
        line_band_pad_top_px=10, line_band_pad_bottom_px=10,
        line_band_pad_left_px=10, line_band_pad_right_px=10,
        line_horizontal_layout=alignment,
    )
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("AB", 2000)], end_ms=3000)])
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, frames = _render_g1_frames(renderer, style, (1800, 2300), force_warp=True, track=track)
    for frame in frames:
        pixels = np.frombuffer(frame, dtype=np.uint8).reshape(360, 640, 4)
        red = (pixels[:, :, 0] > 150) & (pixels[:, :, 1] < 30) & (pixels[:, :, 2] < 30)
        green = (pixels[:, :, 0] < 30) & (pixels[:, :, 1] > 150) & (pixels[:, :, 2] < 30)
        ry, rx = np.where(red)
        gy, gx = np.where(green)
        assert len(rx) and len(gx)
        assert gx.min() < rx.min() and gx.max() > rx.max()
        assert gy.min() < ry.min() and gy.max() > ry.max()


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_band_pads_follow_visible_text_box_for_multi_char_chunk(tmp_path):
    """行背景带的四边距按可见文字盒：多字符 TimingChar 不能把左右撑出配置值。"""
    path = tmp_path / "band.png"
    image = QImage(8, 8, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#00FF00"))
    assert image.save(str(path))
    style = _g1_style(
        font_family="MS Gothic", font_family_latin="MS Gothic",
        base_color="#FFFFFF", fill_color="#FFFFFF",
        stroke_width_px=0, stroke2_enabled=False, decoration_kind="none",
        line_tail_ms=1200, entry_anim="none", exit_anim="none",
        karaoke_anim="none", reverse_karaoke_anim="none",
        line_band_enabled=True, line_band_image=str(path),
        line_band_fill_mode="stretch",
        line_band_pad_top_px=20, line_band_pad_bottom_px=20,
        line_band_pad_left_px=20, line_band_pad_right_px=20,
        line_band_opacity_pct=100, line_band_include_ruby=False,
    )
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("あいうえお", 0)], end_ms=2000,
    )])

    def band_bbox(frame: bytes) -> tuple[int, int, int, int]:
        pixels = np.frombuffer(frame, dtype=np.uint8).reshape(360, 640, 4)
        green = (
            (pixels[:, :, 0] < 80)
            & (pixels[:, :, 1] > 120)
            & (pixels[:, :, 2] < 80)
            & (pixels[:, :, 3] > 20)
        )
        ys, xs = np.where(green)
        assert len(xs), "band is not visible"
        return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())

    cpu = band_bbox(_render_painter_oracle(style, t_ms=1000, track=track))
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (1000,), force_warp=True, track=track
        )
    gpu = band_bbox(frames[0])
    # 修前 GPU 用「整段墨迹宽 + 首字 advance」算行宽，左右各多出 20+px。
    assert abs((cpu[2] - cpu[0]) - (gpu[2] - gpu[0])) <= 4, (cpu, gpu)
    for cpu_edge, gpu_edge in zip(cpu, gpu):
        assert abs(cpu_edge - gpu_edge) <= 4, (cpu, gpu)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_band_anchor_includes_text_stroke(tmp_path):
    """带子四边距从可见文字（墨迹 + 描边）量起，CPU/GPU 同口径。"""
    path = tmp_path / "band.png"
    image = QImage(8, 8, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#00FF00"))
    assert image.save(str(path))
    style = _g1_style(
        font_family="Arial", font_family_latin="Arial",
        base_color="#FFFFFF", fill_color="#FFFFFF",
        stroke_width_px=20, stroke2_width_px=10, stroke2_enabled=True,
        decoration_kind="none",
        line_tail_ms=1200, entry_anim="none", exit_anim="none",
        karaoke_anim="none", reverse_karaoke_anim="none",
        line_band_enabled=True, line_band_image=str(path),
        line_band_fill_mode="stretch",
        line_band_pad_top_px=20, line_band_pad_bottom_px=20,
        line_band_pad_left_px=20, line_band_pad_right_px=20,
        line_band_opacity_pct=100, line_band_include_ruby=False,
    )
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("AVA", 0)], end_ms=2000,
    )])

    def mask_bbox(frame: bytes, green: bool) -> tuple[int, int, int, int]:
        pixels = np.frombuffer(frame, dtype=np.uint8).reshape(360, 640, 4)
        if green:
            mask = (
                (pixels[:, :, 0] < 80)
                & (pixels[:, :, 1] > 120)
                & (pixels[:, :, 2] < 80)
                & (pixels[:, :, 3] > 20)
            )
        else:
            mask = pixels[:, :, 3] > 20
        ys, xs = np.where(mask)
        assert len(xs), "mask is not visible"
        return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())

    cpu_band = mask_bbox(
        _render_painter_oracle(style, t_ms=1000, track=track), True
    )
    cpu_text = mask_bbox(
        _render_painter_oracle(
            replace(style, line_band_enabled=False), t_ms=1000, track=track
        ),
        False,
    )
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, band_frames = _render_g1_frames(
            renderer, style, (1000,), force_warp=True, track=track
        )
        _, text_frames = _render_g1_frames(
            renderer,
            replace(style, line_band_enabled=False),
            (1000,),
            force_warp=True,
            track=track,
        )
    gpu_band = mask_bbox(band_frames[0], True)
    gpu_text = mask_bbox(text_frames[0], False)
    for cpu_edge, gpu_edge in zip(cpu_band, gpu_band):
        # Qt/DirectWrite 的 Arial 墨迹边界有数像素差异，只要求同口径近似。
        assert abs(cpu_edge - gpu_edge) <= 8, (cpu_band, gpu_band)
    for band, text in ((cpu_band, cpu_text), (gpu_band, gpu_text)):
        gaps = (
            text[0] - band[0],
            band[2] - text[2],
            text[1] - band[1],
            band[3] - text[3],
        )
        assert all(abs(gap - 20) <= 3 for gap in gaps), (band, text, gaps)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_band_staff_without_notes_keeps_clef_and_lines():
    """两个音符开关都关：空底板 + 独立谱线/谱号层仍然绘制。"""
    style = _g1_style(
        line_band_enabled=True,
        line_band_image="preset:staff_scroll",
        line_band_dynamic_notes_enabled=False,
        line_band_static_notes_enabled=False,
        line_band_fill_mode="three_slice",
        line_band_opacity_pct=100,
        line_tail_ms=1200,
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="none",
        reverse_karaoke_anim="none",
    )
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("A", 0)], end_ms=2000,
    )])
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, frames = _render_g1_frames(
            renderer, style, (1000,), force_warp=True, track=track
        )
    pixels = np.frombuffer(frames[0], dtype=np.uint8).reshape(360, 640, 4)
    # 默认谱号色 #5FD8E6（青），默认谱线色 #FFFFFF。
    clef = (
        (pixels[:, :, 0] < 160)
        & (pixels[:, :, 1] > 180)
        & (pixels[:, :, 2] > 180)
        & (pixels[:, :, 3] > 20)
    )
    lines = (
        (pixels[:, :, 0] > 200)
        & (pixels[:, :, 1] > 200)
        & (pixels[:, :, 2] > 200)
        & (pixels[:, :, 3] > 20)
    )
    assert clef.any(), "clef layer disappeared when both note switches were off"
    assert lines.any(), "staff line layer disappeared when both note switches were off"


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("appearance", ["custom", "auto"])
@pytest.mark.parametrize("effect", [effect for effect in get_args(EntryAnimation)
    if effect not in {"none", "fade", "rise", "slide_in"}
    if "line_animation" not in gpu_unsupported_features(TimingTrack(lines=[]), Style(entry_anim=effect))])
def test_floating_lamp_entry_uses_shared_transitions(effect, appearance, tmp_path, force_warp=True):
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("A", 2000), TimingChar("B", 2500)], end_ms=3000,
    )])
    image_path = tmp_path / "lamp.png"
    image = QImage(16, 16, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#FF0000"))
    assert image.save(str(image_path))
    style = _g1_style(
        lit_enabled=True, lit_appearance_mode="auto" if appearance == "image" else appearance,
        lit_style="image" if appearance == "image" else "circle",
        lit_image_path=str(image_path), lit_role_name="__global__",
        lit_number=4, lit_size=32, lit_offset_y=-90, lit_transition_mode="none",
        signals_duration_ms=2000, lit_waiting_time_ms=0, lit_time_offset_ms=0,
        lit_fill_color="#FF0000", lit_stroke_width=0, lit_shadow=False,
        lit_stroke_soften=0, lit_edge_brightness_pct=0,
        fill_color="#FF0000", stroke_width_px=0, stroke2_enabled=False,
        decoration_kind="none", entry_anim=effect, section_head_anim=effect,
        entry_lead_ms=600, line_lead_in_ms=2000, exit_anim="none", karaoke_anim="none",
    )
    static_style = replace(style, entry_anim="none", section_head_anim="none")
    # Sample settled lamps before late petals cross them; other particle
    # families need longer to clear the lamp region.
    times = (50, 150, 300, 500, 900 if effect == "petal" else 1900)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=25.0) as renderer:
        _, animated = _render_g1_frames(renderer, style, times, force_warp=force_warp, track=track)
        _, static = _render_g1_frames(renderer, static_style, times, force_warp=force_warp, track=track)
    # Lamps are red; the unsung text and entry particles are white at these times.
    def lamp_pixels(frame):
        pixels = np.frombuffer(frame, dtype=np.uint8).reshape(360, 640, 4).copy()
        red = (pixels[:, :, 0] > 60) & (pixels[:, :, 1] < 30) & (pixels[:, :, 2] < 30)
        pixels[~red] = 0
        return pixels
    assert any(lamp_pixels(frame)[:, :, 3].any() for frame in static), [_payload_alpha_bounds(frame) for frame in static]
    assert any(not np.array_equal(lamp_pixels(a), lamp_pixels(b)) for a, b in zip(animated, static))
    cpu_animated = [_render_painter_oracle(style, t_ms=t, track=track) for t in times]
    cpu_static = [_render_painter_oracle(static_style, t_ms=t, track=track) for t in times]
    assert any(lamp_pixels(frame)[:, :, 3].any() for frame in cpu_static)
    assert any(not np.array_equal(lamp_pixels(a), lamp_pixels(b)) for a, b in zip(cpu_animated, cpu_static))

    assert np.array_equal(lamp_pixels(animated[-1]), lamp_pixels(static[-1]))
    assert np.array_equal(lamp_pixels(cpu_animated[-1]), lamp_pixels(cpu_static[-1]))
    if effect == "glow_in":
        for animated_frames, static_frames in ((animated, static), (cpu_animated, cpu_static)):
            ys, _ = np.where(lamp_pixels(static_frames[0])[:, :, 3] > 0)
            def white_count(frame):
                pixels = np.frombuffer(frame, dtype=np.uint8).reshape(360, 640, 4)[ys.min():ys.max()+1]
                white = (pixels[:, :, :3].min(axis=2) > 60) & (pixels[:, :, 3] > 10)
                return int(white.sum())
            assert white_count(animated_frames[0]) > white_count(static_frames[0]) + 10


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("appearance", ["role", "image"])
@pytest.mark.parametrize("effect", ["wave_in", "glow_in"])
def test_floating_lamp_entry_role_and_image(effect, appearance, tmp_path):
    test_floating_lamp_entry_uses_shared_transitions(effect, appearance, tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("appearance", ["custom", "auto"])
@pytest.mark.parametrize("effect", ["wave_in", "glow_in"])
def test_floating_lamp_entry_hardware(effect, appearance, tmp_path):
    test_floating_lamp_entry_uses_shared_transitions(effect, appearance, tmp_path, force_warp=False)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_translucent_body_is_not_tinted_by_second_stroke():
    """Outer stroke must not show through the interior of translucent glyphs."""
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("模", 0)], end_ms=2000)])
    def style(alpha, strokes):
        state = KaraokeColorState(
            text=PaintFill(mode="solid", color=f"#{alpha}FFFFFF"),
            stroke=PaintFill(mode="solid", color="#FF0000"),
            stroke2=PaintFill(mode="solid", color="#FF0000"))
        return _g1_style(font_family="Meiryo", font_size_px=160,
            stroke_width_px=16 if strokes else 0,
            stroke2_enabled=strokes, stroke2_width_px=12 if strokes else 0,
            decoration_kind="none", dual_line_layout=False,
            karaoke_colors=KaraokeColors(before=state, after=state))
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
        _, body = _render_g1_frames(renderer, style("FF", False), (500,),
                                   force_warp=True, track=track)
        _, colored = _render_g1_frames(renderer, style("80", True), (500,),
                                      force_warp=True, track=track)
    body_pixels = np.frombuffer(body[0], np.uint8).reshape(-1, 4)
    pixels = np.frombuffer(colored[0], np.uint8).reshape(-1, 4)
    interior = body_pixels[:, 3] == 255
    assert np.count_nonzero(interior) > 100
    delta = np.abs(pixels[interior, 0].astype(int) - pixels[interior, 1].astype(int))
    assert np.percentile(delta, 99) <= 3


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_shared_outline_cache_keeps_different_ring_widths_distinct():
    """The same outer width can have different inner rings on one cached glyph."""
    track = TimingTrack(lines=[TimingLine(
        chars=[TimingChar("模", 0)], end_ms=2000)])
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#80FFFFFF"),
        stroke=PaintFill(mode="solid", color="#8000FF00"),
        stroke2=PaintFill(mode="solid", color="#80FF0000"))
    base = _g1_style(font_family="Meiryo", font_size_px=160,
        stroke_width_px=8, stroke2_enabled=True, stroke2_width_px=16,
        decoration_kind="none", dual_line_layout=False,
        karaoke_colors=KaraokeColors(before=state, after=state))
    changed = replace(base, stroke_width_px=16, stroke2_width_px=8)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
        _render_g1_frames(renderer, base, (500,), force_warp=True, track=track)
        _, warm = _render_g1_frames(renderer, changed, (500,), force_warp=True, track=track)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
        _, cold = _render_g1_frames(renderer, changed, (500,), force_warp=True, track=track)
    delta = np.abs(np.frombuffer(warm[0], np.uint8).astype(int)
                   - np.frombuffer(cold[0], np.uint8).astype(int))
    assert np.percentile(delta, 99.9) <= 2


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("decoration", ["shadow", "glow"])
def test_gpu_decoration_alpha_patch_matches_fresh_render(decoration):
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("模", 0)], end_ms=2000)])
    def make(alpha):
        state = KaraokeColorState(
            text=PaintFill(mode="solid", color="#80FFFFFF"),
            shadow=PaintFill(mode="solid", color=f"#{alpha}FF0000"))
        return _g1_style(font_family="Meiryo", font_size_px=120,
            decoration_kind=decoration, glow_radius_px=14,
            glow_before_radius_px=14, glow_after_radius_px=14,
            glow_concentration_level=1, shadow_offset_x=12, shadow_offset_y=12,
            karaoke_colors=KaraokeColors(before=state, after=state))
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
        _render_g1_frames(renderer, make("FF"), (500,), force_warp=True, track=track)
        before = renderer.gpu_diagnostics(force_warp=True)
        configured, warm = _render_g1_frames(renderer, make("80"), (500,), force_warp=True, track=track)
        assert configured["cache_misses"] == before["cache_misses"]
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
        _, cold = _render_g1_frames(renderer, make("80"), (500,), force_warp=True, track=track)
    delta = np.abs(np.frombuffer(warm[0], np.uint8).astype(int)
                   - np.frombuffer(cold[0], np.uint8).astype(int))
    assert np.percentile(delta, 99.9) <= 2


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("animation", ["utopia", "spin_flip", "char_drip", "karaoke_utopia"])
def test_gpu_animated_ruby_preserves_translucent_outer_ring(animation, monkeypatch):
    track, base = _g4_spin_scene()
    state = KaraokeColorState(text=PaintFill(color="#80FFFFFF"),
        stroke=PaintFill(color="#FFFFFF"), stroke2=PaintFill(color="#FF0000"))
    style = replace(base,
        entry_anim="none" if animation == "karaoke_utopia" else animation,
        exit_anim="none" if animation == "karaoke_utopia" else animation,
        karaoke_anim="utopia" if animation == "karaoke_utopia" else "none",
        decoration_kind="none", ruby_decoration_kind="none",
        ruby_stroke_width_px=4, ruby_stroke2_enabled=True, ruby_stroke2_width_px=6,
        ruby_karaoke_colors=KaraokeColors(before=state, after=state))
    def render(direct):
        monkeypatch.setenv("KROK_GPU_DYNAMIC_DIRECT_STROKE", str(int(direct)))
        with NativeRendererProcess(_renderer_path(), response_timeout_s=30) as renderer:
            return _render_g1_frames(renderer, style, (350, 950, 1150, 1600),
                force_warp=True, track=track)[1]
    direct, expanded = render(True), render(False)
    for first, second in zip(direct, expanded):
        a = np.frombuffer(first, np.uint8).reshape(-1, 4).astype(int)
        b = np.frombuffer(second, np.uint8).reshape(-1, 4).astype(int)
        visible = (a[:, 3] > 2) | (b[:, 3] > 2)
        assert np.mean(np.abs(a[visible] - b[visible])) <= 1.0
        assert np.percentile(np.abs(a[visible] - b[visible]), 99) <= 16


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
def test_gpu_title_before_decoration_ignores_global_before_sync_flag() -> None:
    """标题的「走字前」装饰必须来自标题自己的解析结果。

    Python 把标题的走字前配色/装饰解析成一份单态快照下发（decoration_kind /
    glow_radius_px / shadow_offset 已经是走字前的值）。sidecar 若按
    ``decoration_before_sync`` 再分前后态，关闭「同步」的方案（旧工程默认）
    会读回**全局样式**的 decorationKindBefore：标题发光被换成别的档、位移
    取到 0，于是「调大走字前发光」在预览里毫无变化。
    """
    title = TitleOverlay(
        enabled=True,
        text_template="ABC",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=64,
        stroke_width_px=2,
        stroke2_width_px=0,
        layout_index=None,
        show_mode="custom",
        custom_windows=[TitleTimeWindow(begin_ms=0, end_ms=10_000)],
    )
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("尾", 9_000)], end_ms=9_500)]
    )

    def style_with(glow_radius: int) -> Style:
        scheme = SubtitleStyleScheme(
            font_family="Arial",
            font_family_latin="Arial",
            font_size_px=64,
            stroke_width_px=2,
            stroke2_enabled=False,
            decoration_kind="none",
            decoration_kind_before="glow" if glow_radius else "none",
            glow_radius_px=glow_radius,
            glow_before_radius_px=glow_radius,
            glow_after_radius_px=glow_radius,
        )
        style = _g1_style(
            title_overlays=[title],
            custom_style_schemes={TITLE_SCHEME_NAME: scheme},
        )
        # 旧工程常见组合：全局关了装饰同步、走字前是另一档装饰。
        return replace(
            style,
            decoration_before_sync=False,
            decoration_kind_before="shadow",
            decoration_kind="shadow",
        )

    def render(renderer: NativeRendererProcess, glow_radius: int) -> tuple[bytes, dict]:
        configured = renderer.configure_gpu(
            track,
            style_with(glow_radius),
            width=640,
            height=360,
            fps=60,
            force_warp=True,
            duration_ms=10_000,
            worker_count=1,
            realization_enabled=False,
        )
        assert configured.get("ok")
        reader = None
        try:
            event = renderer.render_gpu_frame(
                1_000, force_warp=True, frame_index=0
            )
            reader = SharedFrameRingReader.from_event(event)
            reader.attach()
            image = reader.read_qimage(event).convertToFormat(
                QImage.Format.Format_RGBA8888
            )
            bits = image.constBits()
            bits.setsize(image.sizeInBytes())
            return bytes(bits), event
        finally:
            if reader is not None:
                reader.close()

    with NativeRendererProcess(_renderer_path(), response_timeout_s=60.0) as renderer:
        plain, _plain_event = render(renderer, 0)
        glowing, _glow_event = render(renderer, 14)

    plain_alpha = sum(plain[3::4])
    glow_alpha = sum(glowing[3::4])
    # 走字前发光必须比无装饰多出一圈半透明像素：修复前两者逐字节相同。
    assert glow_alpha > plain_alpha * 1.5, (plain_alpha, glow_alpha)
    assert plain != glowing


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("reading, count", [
    ("ɛ̃t͡ʃa", 3), ("t̃͡ʃ", 1), ("t͡,a", 3), ("がきゃ", 3),
    # SUG's Unicode 17 additions, unassigned holes and supplementary vowels.
    ("a\u1acf", 1), ("a\u1dff", 1), ("a\u1ade", 2),
    ("a\U00016d63\U00016d67", 2),
])
@pytest.mark.parametrize("explicit_parts", [False, True])
def test_gpu_ipa_ruby_keeps_graphemes_in_cached_geometry(monkeypatch, reading, count, explicit_parts):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("字", 0)], end_ms=1000)],
        rubies=[RubyAnnotation(kanji="字", reading=reading, reading_parts=[reading] if explicit_parts else [],
            reading_part_ms=[], pos_start_ms=0, pos_end_ms=1000)],
    )
    style = _g1_style(ruby_font_family="Times New Roman", ruby_font_follow_main=False)
    with NativeRendererProcess(_renderer_path(), response_timeout_s=15.0) as renderer:
        configured = renderer.configure_gpu(track, style, width=640, height=360,
            fps=60, force_warp=True, realization_enabled=False)
        frames = [renderer.render_gpu_frame(t, force_warp=True) for t in (0, 250, 500, 750, 999)]
    assert configured["cached_chars"] == 1 + count
    assert all(frames)


@pytest.mark.skipif(os.name != "nt", reason="Direct2D GPU backend is Windows-only")
@pytest.mark.parametrize("as_ruby", [False, True])
def test_gpu_ipa_combining_mark_is_positioned_over_base(monkeypatch, as_ruby):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    style = _g1_style(font_family="Segoe UI", font_family_latin="Segoe UI",
        font_size_px=100, latin_font_size_px=100, stroke_width_px=0,
        stroke2_enabled=False, decoration_kind="none",
        ruby_font_follow_main=False, ruby_colors_follow_main=False, ruby_font_family="Segoe UI",
        ruby_font_family_latin="Segoe UI", ruby_font_size_px=48,
        ruby_stroke_width_px=0, ruby_stroke2_enabled=False, ruby_decoration_kind="none")
    if as_ruby:
        transparent = KaraokeColorState(text=PaintFill(mode="solid", color="#00000000"))
        visible = KaraokeColorState(text=PaintFill(mode="solid", color="#FFFFFFFF"))
        style = replace(style, karaoke_colors=KaraokeColors(before=transparent, after=transparent),
            ruby_karaoke_colors=KaraokeColors(before=visible, after=visible))
    bounds = []
    with NativeRendererProcess(_renderer_path(), response_timeout_s=30.0) as renderer:
        for text in ("ɛ", "ɛ̃"):
            track = TimingTrack(lines=[TimingLine(chars=[TimingChar(text, 0)], end_ms=1000)])
            if as_ruby:
                track = TimingTrack(
                    lines=[TimingLine(chars=[TimingChar("字", 0)], end_ms=1000)],
                    rubies=[RubyAnnotation(kanji="字", reading=text, reading_parts=[text],
                        reading_part_ms=[], pos_start_ms=0, pos_end_ms=1000,
                        target_line_index=0, target_char_start=0, target_char_end=1)],
                )
            _, frames = _render_g1_frames(renderer, style, (500,), force_warp=True, track=track)
            bounds.append(_payload_alpha_bounds(frames[0], alpha_min=32))
    plain, marked = bounds
    # Mark positioning must add ink above, not a second advance-width cell.
    assert abs((marked[2] - marked[0]) - (plain[2] - plain[0])) <= 4
    assert marked[3] - marked[1] > plain[3] - plain[1] + 3
