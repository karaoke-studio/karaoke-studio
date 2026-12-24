"""Every title drawn on its own, so the canvas can move one without rendering again."""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QImage

from ....domain.models import TitleTimeWindow
from ....domain.timing import TimingTrack
from ....engine.style.title_semantics import freeze_title_text, title_place
from ....native.skia_thumbnails import ThumbnailClip, thumbnail_style

_SLOT_MS = 100
_VISIBLE_ALPHA = 64  # Fainter pixels belong to a glow, not to the letters.


@dataclass(frozen=True)
class Sprite:
    """One title in output pixels: its picture and the part that is clearly visible."""

    image: QImage
    area: QRectF
    ink: QRectF


def titles_clip(style, titles, track, size, max_px):
    """One frame per title. Its time, transitions and switch do not matter here."""
    drawn = []
    for slot, title in enumerate(titles):
        begin = slot * _SLOT_MS
        drawn.append(replace(
            freeze_title_text(title, track or TimingTrack()),
            enabled=True, layout_index=None, own_layout=title_place(style, title),
            show_mode="custom", custom_windows=[TitleTimeWindow(begin, begin + _SLOT_MS // 2, 0, 0)],
            entry_effect="fade", exit_effect="fade", title_id="", time_source_id=None,
        ))
    look = thumbnail_style(style, title_overlays=drawn)
    times = tuple(slot * _SLOT_MS + _SLOT_MS // 4 for slot in range(len(drawn)))
    return ThumbnailClip(TimingTrack(), look, size, min(1., max_px / max(size)), times,
                         (len(drawn) + 1) * _SLOT_MS)


def sprites(loop, size) -> list[Sprite | None]:
    """Cut each frame down to its title; ``None`` for a title without visible text."""
    scale = size[0] / loop.pixel_size[0]
    found = []
    for image in loop.images:
        data = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
        alpha = data.reshape(image.height(), image.bytesPerLine())[:, 3:image.width() * 4:4]
        area = _bounds(alpha > 0)
        if area is None:
            found.append(None)
            continue
        left, top, right, bottom = area
        cut = image.copy(left, top, right - left, bottom - top)

        def output(box):
            return QRectF((loop.origin[0] + box[0]) * scale, (loop.origin[1] + box[1]) * scale,
                          (box[2] - box[0]) * scale, (box[3] - box[1]) * scale)

        found.append(Sprite(cut, output(area), output(_bounds(alpha > _VISIBLE_ALPHA) or area)))
    return found


def _bounds(mask):
    rows, columns = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    if not len(rows):
        return None
    return int(columns[0]), int(rows[0]), int(columns[-1]) + 1, int(rows[-1]) + 1
