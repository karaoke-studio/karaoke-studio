"""Skia Raster reference frames for picture comparisons.

Skia is the only subtitle standard (AGENTS.md §0 rule 8): pictures are compared
only between Skia Raster and Skia GPU, never against the retiring Direct2D
renderer. :func:`render_raster_reference` takes the arguments the old Direct2D
reference helper took and renders the same track and style through the
product Skia scene builder on the Raster target. A test that compared Skia
against Direct2D therefore compares Skia GPU (and Raster) against Skia Raster
under its original budgets.
"""

from __future__ import annotations

import os

import pytest

from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack


def default_track() -> TimingTrack:
    """The short three-character line the old reference used without a track."""
    return TimingTrack(lines=[TimingLine(chars=[TimingChar("K", 0), TimingChar("a", 500), TimingChar("歌", 1000)],
                                         end_ms=1500)])


class SkiaRasterReference:
    """One Skia Raster renderer reused for every reference render in a block."""

    def __init__(self) -> None:
        self._binary = os.environ.get("KROK_TEST_SKIA_SIDECAR")
        if not self._binary:
            pytest.skip("Set KROK_TEST_SKIA_SIDECAR to the Skia sidecar executable")
        self._process = None

    def __enter__(self) -> "SkiaRasterReference":
        return self

    def __exit__(self, *exc_info) -> None:
        if self._process is not None:
            process, self._process = self._process, None
            process.__exit__(*exc_info)

    def render(self, track, style, times, *, width, height, dpr, extra_tracks) -> list[bytes]:
        from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
        from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir
        from test_subtitle_skia_protocol import collect, selection

        ir = prepare_skia_scene_ir(track, style, executable=self._binary, width=width, height=height, fps=60,
                                   dpr=dpr, extra_tracks=list(extra_tracks or ()))
        if self._process is None:
            self._process = SkiaRendererProcess(self._binary, selection=selection("raster"))
            self._process.__enter__()
        self._process._send({"cmd": "configure", "ir": ir})
        self._process._expect_ok(self._process._read_until_event("configured"))
        # One shared-memory batch holds at most 256 MiB; stay well below it.
        frame_bytes = round(width * dpr) * round(height * dpr) * 4
        per_batch = max(1, (128 << 20) // frame_bytes)
        times = list(times)
        frames = []
        for start in range(0, len(times), per_batch):
            batch, _ = collect(self._process, times[start:start + per_batch], generation=start // per_batch + 1)
            frames.extend(frame.tobytes() for frame in batch)
        return frames


def render_raster_reference(reference: SkiaRasterReference, style, times, *, track=None, width=640, height=360,
                            dpr=1.0, extra_tracks=None, **_retired_options) -> tuple[None, list[bytes]]:
    """Skia Raster RGBA frames, row-major with no padding, one per time.

    Options of the old Direct2D helper (``force_warp``, ``realization_enabled``
    and the like) have no Skia meaning and are ignored.
    """
    frames = reference.render(track or default_track(), style, times, width=width, height=height, dpr=dpr,
                              extra_tracks=extra_tracks)
    return None, frames
