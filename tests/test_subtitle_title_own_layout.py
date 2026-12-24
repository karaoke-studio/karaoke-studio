"""标题自己的位置和大小：保存、换算、渲染载荷与新工程沿用。"""
from __future__ import annotations

from dataclasses import replace

import pytest

from krok_helper.subtitle_render.domain.models import (
    LyricsLayout, Style, SubtitleStyleScheme, TitleOverlay, rescale_layout_sizes, style_from_dict, style_to_dict,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
from krok_helper.subtitle_render.engine.style.title_semantics import resolve_title_overlay
from krok_helper.subtitle_render.settings.layout_presets import default_layout_presets, style_for_new_project

PLACE = LyricsLayout(
    line_y_position="center", line_y_margin_px=0, line_gap_px=24, horizontal_margin_px=60,
    line_alignments=["center", "right"], line_offsets_x=[-12, 30], line_offsets_y=[8, 8],
)


def _title(**changes) -> TitleOverlay:
    return replace(TitleOverlay(enabled=True, text_template="上\n下", layout_index=None, own_layout=PLACE), **changes)


def test_own_layout_and_scale_survive_a_project_round_trip():
    style = Style(title_overlays=[_title(scale_pct=180), TitleOverlay()])
    loaded = style_from_dict(style_to_dict(style))
    first, second = loaded.title_overlays
    assert (first.own_layout, first.layout_index, first.scale_pct) == (PLACE, None, 180)
    assert (second.own_layout, second.layout_index, second.scale_pct) == (None, 1, 100)
    # 自己的位置不会变成布局目录里的新条目。
    assert loaded.layouts == style.layouts


def test_titles_without_own_layout_keep_their_saved_form():
    saved = style_to_dict(Style(title_overlays=[TitleOverlay()]))["title_overlays"][0]
    assert "own_layout" not in saved and "scale_pct" not in saved


def test_an_older_version_reads_the_same_corner():
    place = LyricsLayout(line_y_position="bottom", line_y_margin_px=70, horizontal_margin_px=40,
                         line_gap_px=12, line_alignments=["right"])
    saved = style_to_dict(Style(title_overlays=[_title(own_layout=place)]))
    # 旧版本会忽略不认识的键，再把锚点字段换算成一个布局。
    del saved["title_overlays"][0]["own_layout"]
    loaded = style_from_dict(saved)
    layout = loaded.layouts[loaded.title_overlays[0].layout_index - 1]
    assert (layout.line_y_position, layout.line_y_margin_px, layout.horizontal_margin_px, layout.line_gap_px,
            layout.line_alignments) == ("bottom", 70, 40, 12, ["right"])


def test_own_layout_follows_the_output_height():
    style = rescale_layout_sizes(Style(title_overlays=[_title()]), 2160)
    place = style.title_overlays[0].own_layout
    assert (place.line_gap_px, place.horizontal_margin_px) == (48, 120)
    assert (place.line_offsets_x, place.line_offsets_y) == ([-24, 60], [16, 16])


def test_own_layout_reaches_the_renderer_row_by_row():
    title = _title()
    payload = title_to_ir(TimingTrack(), Style(title_overlays=[title]), duration_ms=1000, overlay=title)
    assert payload["anchor"] == "center"
    assert payload["row_alignments"] == ["center", "right"]
    assert (payload["row_offsets_x"], payload["row_offsets_y"]) == ([-12, 30], [8, 8])
    assert payload["line_gap_px"] == 24


def test_scale_covers_every_size_of_the_title_and_its_roles():
    role = SubtitleStyleScheme(font_size_px=60, latin_font_size_px=50, stroke_width_px=8, letter_spacing_px=3)
    base = Style()
    style = replace(base, custom_style_schemes={**base.custom_style_schemes, "角色A": role})
    title = _title(char_role_labels=[["角色A"], [None]])

    def payload(percent):
        scaled = replace(title, scale_pct=percent)
        return title_to_ir(TimingTrack(), style, duration_ms=1000, overlay=scaled)

    normal, double = payload(100), payload(200)
    for name in ("font_size_px", "latin_font_size_px", "stroke_width_px", "glow_radius_px"):
        assert double[name] == 2 * normal[name], name
    for name in ("font_size_px", "latin_font_size_px", "stroke_width_px"):
        assert double["role_styles"]["角色A"][name] == 2 * normal["role_styles"]["角色A"][name], name
    # 位置不随大小变化。
    assert (double["offset_x"], double["line_gap_px"]) == (normal["offset_x"], normal["line_gap_px"])


def test_shrinking_keeps_thin_strokes():
    style = Style(title_overlays=[_title(scale_pct=20)])
    assert resolve_title_overlay(style).glow_radius_px >= 1


@pytest.mark.parametrize("value, expected", [("big", 100), (5, 20), (900, 500)])
def test_a_damaged_scale_is_brought_back_into_range(value, expected):
    saved = style_to_dict(Style(title_overlays=[_title(scale_pct=150)]))
    saved["title_overlays"][0]["scale_pct"] = value
    assert style_from_dict(saved).title_overlays[0].scale_pct == expected


def test_new_projects_keep_a_remembered_own_position():
    title = _title(text_template="{title}")
    style = style_for_new_project(Style(title_overlays=[title]), default_layout_presets(), "タイトル左上")
    assert style.title_overlays[0].own_layout == PLACE
    assert style.title_overlays[0].layout_index is None
