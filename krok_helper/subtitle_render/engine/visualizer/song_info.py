"""歌曲信息栏（封面、歌手、歌名、时间与进度线）的文字：选字体、拆成单元。

文字用歌词样式的字体（英数用英数字体），也可以另选一种。渲染线程不查找系统字体，
所以预览与导出开始前要在界面线程跑一遍 :func:`iter_prepare_song_info`。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import Any, Iterator, Optional

from krok_helper.subtitle_render.engine.text.font_fallback import grapheme_clusters
from krok_helper.subtitle_render.engine.text.font_slots import font_style_for_cell
from krok_helper.subtitle_render.engine.text.skia_batch import TextMeasurementBatch

EM_PX = 100
"""字形轮廓的统一字号，与 native 的 ``SongInfo::kEm`` 相同；实际大小由绘制时缩放。"""
CLOCK_UNITS = "0123456789:"
BOLD_WEIGHT = 700


def _text_style(info: dict[str, Any], style):
    if family := info.get("font_family"):
        style = replace(style, font_family=family, font_family_latin=None, font_weight=400, italic=False,
                        latin_font_weight=None, latin_italic=None, latin_font_stretch_pct=100)
    if info.get("bold"):
        style = replace(style, font_weight=max(BOLD_WEIGHT, int(style.font_weight)),
                        latin_font_weight=max(BOLD_WEIGHT, int(style.latin_font_weight or 0)))
    return replace(style, font_size_px=EM_PX, latin_font_size_px=None)


def song_title(info):
    """Use the title editor's schemes and character units, including with no lyric track."""
    from ...domain.models import LyricsLayout, TitleOverlay
    from ...domain.timing import TimingTrack, TimingTrackMeta
    from ...domain.title_rows import TitleRowStyle

    part = info["role_title"]
    track = TimingTrack(meta=TimingTrackMeta(title=info["title"], artist=info["artist"]))
    layout = LyricsLayout(line_y_position="center", horizontal_margin_px=0, line_gap_px=8,
                          line_alignments=[part["align"]])
    title = TitleOverlay(enabled=True, text_template="{title}\n{artist}", scheme_name=part["scheme_name"],
                         char_role_labels=[list(row) for row in part["char_role_labels"]],
                         show_mode="whole", own_layout=layout, layout_index=None,
                         row_styles={1: TitleRowStyle(scale_pct=70)} if info["title"] and info["artist"] else {})
    return track, title


def clock_only(info):
    """The native progress bar needs just its clock when the words are a title."""
    return {**{k: v for k, v in info.items() if k != "role_title"}, "title": "", "artist": ""}


def compile_song_info(info: dict[str, Any], style, resolve_font) -> dict[str, Any]:
    """把 ``VisualizerScene.to_ir`` 给出的文字与字体名换成 sidecar 可直接使用的字体文件与单元。"""
    style = _text_style(info, style)
    batch = TextMeasurementBatch(resolve_font)

    def cells(units) -> list[dict[str, Any]]:
        result = []
        for unit in units:
            selected, stretch = font_style_for_cell(style, unit)
            result.append({"run": batch.instance(selected, stretch, text=unit, body=True), "text": unit})
        return result

    compiled = {key: value for key, value in info.items() if key not in {"font_family", "bold"}}
    compiled["title"] = cells(grapheme_clusters(info.get("title") or ""))
    compiled["artist"] = cells(grapheme_clusters(info.get("artist") or ""))
    compiled["clock"] = cells(CLOCK_UNITS)
    compiled["fonts"] = batch.fonts
    compiled["runs"] = list(batch.resolved_runs())
    return compiled


def iter_prepare_song_info(info: Optional[dict[str, Any]], style) -> Iterator[None]:
    """界面线程：准备信息栏用到的字体与缺字回退；没有信息栏时什么也不做。"""
    if not info or style is None:
        return
    from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_font_requests

    if info.get("role_title"):
        from ...native.skia_font_preparation import iter_prepare_skia_fallbacks

        from ...domain.player_title import player_title_style

        track, title = song_title(info)
        look = player_title_style(style, info["role_title"].get("scene_style"))
        yield from iter_prepare_skia_fallbacks(track, replace(look, title_overlays=[title]))
        info = clock_only(info)
    style = _text_style(info, style)
    requests = defaultdict(set)
    for unit in (*grapheme_clusters((info.get("title") or "") + (info.get("artist") or "")), *CLOCK_UNITS):
        selected, _ = font_style_for_cell(style, unit)
        requests[selected.font_family, selected.font_weight, selected.italic].add(unit)
    yield from iter_prepare_font_requests(requests)


__all__ = ["compile_song_info", "iter_prepare_song_info"]
