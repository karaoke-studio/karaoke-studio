"""Titles drawn on their own, so a canvas can move one without rendering again."""
from __future__ import annotations

from dataclasses import dataclass, replace

from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QImage

from ....domain.models import TitleTimeWindow
from ....domain.timing import TimingTrack
from ....engine.render.skia_title_ir import TitleRowView
from ....engine.style.title_semantics import freeze_title_text, title_place
from ....native.skia_thumbnails import ThumbnailClip, thumbnail_style

_SLOT_MS = 100
_ROWS = "rows"


@dataclass(frozen=True)
class Sprite:
    """One title or row in output pixels: its picture and the part that is clearly visible."""

    image: QImage
    area: QRectF
    ink: QRectF


def titles_clip(style, titles, track, size, max_px, rows=None):
    """One frame per title. Its time, transitions and switch do not matter here.

    ``rows`` is a title that follows with one frame per visible row.
    """
    drawn = []
    for slot, title in enumerate([*titles, rows] if rows is not None else titles):
        begin = slot * _SLOT_MS
        drawn.append(replace(
            freeze_title_text(title, track or TimingTrack()),
            enabled=True, layout_index=None, own_layout=title_place(style, title),
            show_mode="custom", custom_windows=[TitleTimeWindow(begin, begin + _SLOT_MS // 2, 0, 0)],
            entry_effect="fade", exit_effect="fade", title_id="", time_source_id=None,
        ))
    frames, view = len(drawn), None
    if rows is not None:
        drawn[-1] = replace(drawn[-1], title_id=_ROWS)
        view = TitleRowView(_ROWS, len(titles) * _SLOT_MS, _SLOT_MS)
        frames += drawn[-1].text_template.count("\n")
    look = thumbnail_style(style, title_overlays=drawn)
    times = tuple(slot * _SLOT_MS + _SLOT_MS // 4 for slot in range(frames))
    return ThumbnailClip(TimingTrack(), look, size, min(1., max_px / max(size)), times,
                         (frames + 1) * _SLOT_MS, cut_frames=True, title_row_view=view)


def sprites(loop, size) -> list[Sprite | None]:
    """What each frame shows; ``None`` for a title or row without visible text."""
    scale = size[0] / loop.pixel_size[0]
    return [None if piece is None else Sprite(
        piece.image, QRectF(*(value * scale for value in (*piece.origin, piece.image.width(), piece.image.height()))),
        QRectF(*piece.ink)) for piece in loop.pieces]
