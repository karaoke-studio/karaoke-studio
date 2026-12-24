"""New titles by what they are for: text, place, size and time are filled in."""
from __future__ import annotations

from dataclasses import replace

from ....domain.models import TitleOverlay
from ..text import t
from .placement import corner

PURPOSES = (
    ("opening", "开场曲名"),
    ("corner", "角落常驻"),
    ("credits", "制作信息"),
    ("ending", "片尾名单"),
    ("blank", "空白标题"),
)

# Tag names are free text; these are the usual ones.
TAG_NAMES = {
    "title": "曲名", "artist": "歌手", "album": "专辑", "tagging_by": "打轴",
    "lyrics": "作词", "lyric": "作词", "lyricist": "作词", "lyricsby": "作词",
    "music": "作曲", "composer": "作曲", "arranger": "编曲", "arrange": "编曲", "arrangement": "编曲",
    "vocal": "演唱", "singer": "演唱",
}
_SONG_TAGS = {"title", "artist", "album"}
_MAX_CREDITS = 6


def unique_name(name: str, titles) -> str:
    taken = {str(title.name).strip() for title in titles}
    if name not in taken:
        return name
    number = 2
    while f"{name} {number}" in taken:
        number += 1
    return f"{name} {number}"


def credits_text(tags) -> str:
    """One row per tag the subtitle file has, or empty rows to fill in."""
    rows = [f"{t(TAG_NAMES.get(name.lower(), name))}：{{{name}}}"
            for name, _ in tags if name.lower() not in _SONG_TAGS]
    return "\n".join(rows[:_MAX_CREDITS] or [f"{t(label)}：" for label in ("作词", "作曲", "编曲")])


def _opening_time(first_lyric: int | None) -> dict:
    """On screen before the first lyric when there is room, and at least three seconds."""
    room = 5000 if first_lyric is None else first_lyric - 1000
    return dict(show_mode="head", head_offset_ms=500, duration_ms=min(max(room, 3000), 6000),
                fade_in_ms=500, fade_out_ms=500)


def purpose_title(key: str, *, size, tags=(), first_lyric: int | None = None,
                  blank: TitleOverlay | None = None) -> TitleOverlay:
    """``blank`` carries the user's own habits and is used for an empty title."""
    gap = max(round(20 * size[1] / 1080), 1)
    base = TitleOverlay(enabled=True, layout_index=None, custom_windows=[], purpose=key)
    if key == "opening":
        return replace(base, text_template="{title}\n{artist}", scale_pct=200,
                       own_layout=corner(size, "center", "center", gap), **_opening_time(first_lyric))
    if key == "corner":
        return replace(base, text_template="{title} / {artist}", own_layout=corner(size, "top", "left", gap),
                       show_mode="whole", fade_in_ms=500, fade_out_ms=500)
    if key == "credits":
        return replace(base, text_template=credits_text(tags), own_layout=corner(size, "bottom", "right", gap),
                       **_opening_time(first_lyric))
    if key == "ending":
        return replace(base, text_template=credits_text(tags), scale_pct=150,
                       own_layout=corner(size, "center", "center", gap), show_mode="tail",
                       tail_offset_ms=0, tail_duration_ms=6000, duration_ms=6000,
                       fade_in_ms=500, fade_out_ms=500, tail_fade_in_ms=500, tail_fade_out_ms=500)
    return replace(blank if blank is not None else TitleOverlay(), enabled=True)


__all__ = ["PURPOSES", "TAG_NAMES", "credits_text", "purpose_title", "unique_name"]
