"""The titles that can be added: an empty one, or the song title with everything filled in."""
from __future__ import annotations

from ....domain.models import TitleOverlay
from .placement import corner

PURPOSES = (("blank", "空白标题"), ("opening", "开场曲名"))

# Tag names are free text; these are the usual ones.
TAG_NAMES = {
    "title": "曲名", "artist": "歌手", "album": "专辑", "tagging_by": "打轴",
    "lyrics": "作词", "lyric": "作词", "lyricist": "作词", "lyricsby": "作词",
    "music": "作曲", "composer": "作曲", "arranger": "编曲", "arrange": "编曲", "arrangement": "编曲",
    "vocal": "演唱", "singer": "演唱",
}


def unique_name(name: str, titles) -> str:
    taken = {str(title.name).strip() for title in titles}
    if name not in taken:
        return name
    number = 2
    while f"{name} {number}" in taken:
        number += 1
    return f"{name} {number}"


def _opening_time(first_lyric: int | None) -> dict:
    """On screen before the first lyric when there is room, and at least three seconds."""
    room = 5000 if first_lyric is None else first_lyric - 1000
    return dict(show_mode="head", head_offset_ms=500, duration_ms=min(max(room, 3000), 6000),
                fade_in_ms=500, fade_out_ms=500)


def opening_title(*, size, first_lyric: int | None = None) -> TitleOverlay:
    gap = max(round(20 * size[1] / 1080), 1)
    return TitleOverlay(enabled=True, layout_index=None, custom_windows=[], purpose="opening",
                        text_template="{title}\n{artist}", scale_pct=200,
                        own_layout=corner(size, "center", "center", gap), **_opening_time(first_lyric))


__all__ = ["PURPOSES", "TAG_NAMES", "opening_title", "unique_name"]
