"""Rows of a title with a place, a size and a look of their own."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import (
    GuideSymbol,
    LyricsLayout,
    Style,
    SubtitleStyleScheme,
    TitleOverlay,
    TitleTimeWindow,
    rescale_font_sizes,
    rescale_layout_sizes,
    style_from_dict,
    style_to_dict,
    with_title_rows,
)
from krok_helper.subtitle_render.domain.paint import KaraokeColors, KaraokeColorState, PaintFill
from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingTrackMeta
from krok_helper.subtitle_render.domain.title_rows import TitleRowStyle
from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
from krok_helper.subtitle_render.engine.style.title_rows import title_row_tops
from krok_helper.subtitle_render.engine.style.title_semantics import drop_hidden_title_rows, freeze_title_text
from krok_helper.subtitle_render.frontend.properties.titles.rows import TitleRows
from krok_helper.subtitle_render.settings.property_controllers import TitleOverlaysController
from krok_helper.subtitle_render.settings.title_templates import apply_template, capture_title
from test_subtitle_skia_protocol import application, binary, collect, sample, selection, solid_title  # noqa: F401

SIZE = (1920, 1080)
TRACK = TimingTrack()


def _place(vertical="top", side="left", margin=50, gap=10):
    return LyricsLayout(line_y_position=vertical, horizontal_margin_px=margin, line_y_margin_px=margin,
                        line_gap_px=gap, line_alignments=[side])


def _title(text="A\nB\nC\nD\nE", rows=None, place=None, **changes):
    title = TitleOverlay(enabled=True, text_template=text, own_layout=place or _place(), layout_index=None, **changes)
    return with_title_rows(title, rows or {})


def _style(*titles, **changes):
    return replace(Style(title_overlays=list(titles)), **changes)


def _rows(title, heights=(40, 40, 40, 40, 40), track=TRACK):
    return TitleRows(_style(title), title, track, SIZE, [(300, height) for height in heights])


def _tops(view):
    """Where the rows are on the screen, with what they were displaced by."""
    return {row: top + view.spot(row)[2] for row, top in view.tops.items()}


# ---------------------------------------------------------------------- model


def test_row_settings_survive_a_saved_project():
    rows = {1: TitleRowStyle(align="right", offset_x=5, gap_px=0, scale_pct=60),
            3: TitleRowStyle(place=_place("bottom"), letter_spacing_px=0)}
    assert style_from_dict(style_to_dict(_style(_title(rows=rows)))).title_overlays[0].row_styles == rows
    assert "row_styles" not in style_to_dict(_style(_title()))["title_overlays"][0]


def test_unusable_row_settings_are_ignored():
    payload = style_to_dict(_style(_title("A\nB")))
    payload["title_overlays"][0]["row_styles"] = [
        [1, {"scale_pct": 99999, "align": "up", "font_family": "Arial", "gap_px": True, "later": 1}],
        [7, {"scale_pct": 50}], ["x", {}], 3, [0, None]]
    assert style_from_dict(payload).title_overlays[0].row_styles == {1: TitleRowStyle(scale_pct=1000)}


@pytest.mark.parametrize(("text", "expected"), [
    ("A\nB\nC\nD!\nE", {1: (60, False), 3: (50, True), 4: (40, False)}),  # Another text in the same row.
    ("A\nB\nC\nD\nNew\nE", {1: (60, False), 3: (50, True), 4: (50, False), 5: (40, False)}),  # Like the one above.
    ("A\nC\nD\nE", {2: (50, True), 3: (40, False)}),
    ("A\nB\nC\nE", {1: (60, False), 3: (40, True)}),  # The rest of the group stays where it is.
    ("A\nB\nC", {1: (60, False)}),
])
def test_row_settings_follow_their_text(text, expected):
    title = _title(rows={1: TitleRowStyle(scale_pct=60), 3: TitleRowStyle(place=_place("bottom"), scale_pct=50),
                         4: TitleRowStyle(scale_pct=40)})
    edited = TitleOverlaysController().update(_style(title), 0, {"text_template": text}).title_overlays[0]
    assert {row: (item.scale_pct, item.place is not None) for row, item in edited.row_styles.items()} == expected


def test_the_place_of_the_first_row_is_the_place_of_the_title():
    title = _title(rows={1: TitleRowStyle(place=_place("bottom", "right"))})
    edited = TitleOverlaysController().update(_style(title), 0, {"text_template": "B\nC\nD\nE"}).title_overlays[0]
    assert edited.own_layout == _place("bottom", "right") and not edited.row_styles


def test_rows_without_text_hand_their_group_on():
    title = _title("{album}\n{album}\nC\nD", rows={1: TitleRowStyle(place=_place("bottom")), 3: TitleRowStyle(scale_pct=50)})
    for shown in (drop_hidden_title_rows(title, TRACK), freeze_title_text(title, TRACK)):
        assert shown.text_template == "C\nD" and shown.own_layout == _place("bottom")
        assert shown.row_styles == {1: TitleRowStyle(scale_pct=50)}
    filled = TimingTrack(meta=TimingTrackMeta(album="Album"))
    assert freeze_title_text(title, filled).row_styles == title.row_styles


def test_another_output_height_scales_the_rows():
    title = _title(rows={1: TitleRowStyle(place=_place(margin=90), offset_y=30, gap_px=9, letter_spacing_px=6)})
    style = rescale_font_sizes(rescale_layout_sizes(_style(title), 720), 720)
    row = style.title_overlays[0].row_styles[1]
    assert (row.place.line_y_margin_px, row.offset_y, row.gap_px, row.letter_spacing_px) == (60, 20, 6, 4)


def test_a_template_keeps_the_rows():
    title = _title(rows={3: TitleRowStyle(place=_place("bottom", margin=90), scale_pct=50, letter_spacing_px=6)})
    template = capture_title(_style(title), title, "T", 0)
    _, applied = apply_template(_style(layout_reference_height=720), template, 0)
    assert applied.row_styles == {3: TitleRowStyle(place=_place("bottom", margin=60, gap=6), scale_pct=50,
                                                   letter_spacing_px=4)}


# ---------------------------------------------------------------------- place


def test_groups_flow_from_their_own_anchor():
    assert title_row_tops([(0, "top_left", 50, 10), (2, "bottom_left", 30, 5)], [40, 40, 20, 20, 20],
                          [None, 0, 99, None, 8], 1080) == [50, 90, 977, 1002, 1030]


@pytest.mark.parametrize("vertical", ["top", "center", "bottom"])
@pytest.mark.parametrize(("first", "last"), [(0, 1), (1, 2), (2, 4), (3, 3)])
def test_rows_stay_in_place_when_they_become_a_group(vertical, first, last):
    title = _title(place=_place(vertical), rows={1: TitleRowStyle(offset_y=7, gap_px=30)})
    view = _rows(title)
    alone = view.isolate(first, last)
    assert _tops(alone) == pytest.approx(_tops(view), abs=.5)
    assert alone.group(first).start == first and alone.group(first).stop == last + 1


def test_a_group_no_longer_follows_the_rows_above():
    view = _rows(_title()).corner({3, 4}, "bottom", "left")
    place = view.place(3)
    assert (place.line_y_position, place.line_alignments, place.line_y_margin_px) == ("bottom", ["left"], 50)
    assert [group.start for group in view.groups] == [0, 3]
    assert _tops(view)[4] == 1080 - 50 - 40
    longer = TitleOverlaysController().update(_style(view.title), 0, {"text_template": "A\nB\nC\nNew\nD\nE"})
    after = TitleRows(longer, longer.title_overlays[0], TRACK, SIZE, ((300, 40),) * 6)
    assert _tops(after)[5] == _tops(view)[4] and _tops(after)[0] == _tops(view)[0]


def test_a_group_joins_the_rows_above_again():
    view = _rows(_title())
    assert view.corner({3, 4}, "bottom", "right").merge(4).title == view.title


def test_the_corner_a_row_already_has_only_puts_it_back():
    title = _title(rows={2: TitleRowStyle(offset_x=30, offset_y=4)})
    assert not _rows(title).corner({2}, "top", "left").title.row_styles


def test_all_rows_become_one_group_in_a_corner():
    view = _rows(_title()).corner({3, 4}, "bottom", "right").corner({0, 1, 2, 3, 4}, "center", "center")
    assert len(view.groups) == 1 and not view.title.row_styles
    assert (view.place(0).line_y_position, view.place(0).line_alignments) == ("center", ["center"])


def test_a_small_drag_keeps_a_row_in_line_and_a_long_one_takes_it_out():
    view = _rows(_title())
    near = view.move({2}, 6, 12)
    assert near.title.row_styles == {2: TitleRowStyle(offset_x=6, offset_y=12)}
    assert not view.lifted({2}, 12) and view.lifted({2}, 300)
    far = near.move({2}, 100, 300)
    assert [group.start for group in far.groups] == [0, 2, 3]
    before, after = _tops(view), _tops(far)
    assert after[2] == before[2] + 312 and {**after, 2: 0} == {**before, 2: 0}
    assert far.place(2).horizontal_margin_px == 156


def test_whole_groups_move_by_their_margins():
    view = _rows(_title()).corner({3, 4}, "bottom", "right")
    moved = view.move({3, 4}, -10, -20)
    assert (moved.place(3).horizontal_margin_px, moved.place(3).line_y_margin_px) == (60, 70)
    assert moved.place(0) == view.place(0)
    centered = view.move({0, 1, 2}, 0, 5, middle_x=True)
    assert centered.place(0).line_alignments == ["left"]  # Several rows keep their edge.


def test_one_row_dropped_on_the_center_line_is_centered():
    view = _rows(_title()).move({1}, 700, 0, middle_x=True)
    assert view.title.row_styles == {1: TitleRowStyle(align="center")}


def test_alignment_of_a_group_and_of_single_rows():
    view = _rows(_title(place=_place("top", "center")))
    assert view.align({1}, "right").title.row_styles == {1: TitleRowStyle(align="right")}
    group = view.align({1}, "right").align({0, 1, 2, 3, 4}, "left")
    assert group.place(0).line_alignments == ["left"] and not group.title.row_styles


def test_numbers_belong_to_the_group_or_to_the_rows():
    view = _rows(_title())
    every = {0, 1, 2, 3, 4}
    assert view.distance(every, "x") == 50 and view.distance({1}, "x") == 0
    assert view.set_distance({1}, "y", 8).title.row_styles == {1: TitleRowStyle(offset_y=8)}
    assert view.set_distance(every, "y", 8).place(0).line_y_margin_px == 8
    assert view.set_gap({1}, 30).gaps({1})[0] == 30 and view.set_gap({1}, 30).gaps({2})[0] == 10
    assert view.set_gap({1}, 30).set_gap(every, 20).gaps({1})[0] == 20
    assert view.set_scale(every, 80).title.scale_pct == 80
    assert view.set_scale({1}, 80).resize({1, 2}, .5).title.row_styles == {
        1: TitleRowStyle(scale_pct=40), 2: TitleRowStyle(scale_pct=50)}
    spaced = view.set_spacing({1}, 7)
    assert spaced.title.row_styles == {1: TitleRowStyle(letter_spacing_px=7)} and spaced.spacings({0, 1})[1] == 7
    assert spaced.set_spacing({1}, view.spacings({1})[0]).title == view.title  # Follows the title again.


def test_font_sizes_stand_in_for_a_missing_picture():
    title = _title("A\nB", rows={1: TitleRowStyle(scale_pct=50)}, font_size_px=80, stroke_width_px=4, scheme_name=None)
    style = _style(title, custom_style_schemes={})
    assert TitleRows(style, title, TRACK, SIZE).heights == {0: 84, 1: 42}


# ---------------------------------------------------------------------- scene


def _scheme(color="#FFFFFF", **changes):
    state = KaraokeColorState(**{name: PaintFill(color=color) for name in ("text", "stroke", "stroke2", "shadow", "glow")})
    return SubtitleStyleScheme(font_family="Arial", font_family_latin=None, font_size_px=80, font_weight=400,
                               stroke_width_px=4, karaoke_colors=KaraokeColors(before=state, after=state), **changes)


def test_a_plain_title_is_described_as_before():
    title = _title("A\nB", custom_windows=[TitleTimeWindow(0, 1000)])
    ir = title_to_ir(TRACK, _style(title), overlay=title)
    assert not {"groups", "row_gaps", "row_boxes", "row_styles"} & set(ir) and not ir["role_styles"]


def test_a_row_keeps_its_roles_in_another_size():
    title = _title("AB\nCD\nEF", scheme_name="base", scale_pct=50, char_role_labels=[[], ["other", None], ["other", "other"]],
                   rows={1: TitleRowStyle(scale_pct=50, letter_spacing_px=8)})
    style = _style(title, custom_style_schemes={"base": _scheme(), "other": _scheme("#00FF00", latin_font_size_px=40)})
    ir = title_to_ir(TRACK, style, overlay=title)
    looks = [[ir["role_styles"].get(label) for label in row] for row in ir["resolved_role_labels"]]
    assert looks[0] == [None, None]
    character, rest = looks[1]
    assert (character["fill"]["color"], character["font_size_px"], character["latin_font_size_px"]) == ("#00FF00", 20, 10)
    assert (rest["fill"]["color"], rest["font_size_px"], rest["stroke_width_px"]) == ("#FFFFFF", 20, 1)
    assert character["letter_spacing_px"] == rest["letter_spacing_px"] != ir["letter_spacing_px"]
    assert looks[2][0]["fill"]["color"] == "#00FF00" and looks[2][0]["font_size_px"] == 40
    assert ir["row_boxes"] == [[40, 2], [20, 1], [40, 2]]


def test_a_row_changes_the_symbol_in_front_of_it():
    symbol = GuideSymbol(kind="vector", count=2, role_labels=["other"], path_commands=(("M", 0, 0), ("L", 9, 9)))
    title = replace(_title("AB", rows={0: TitleRowStyle(scale_pct=50)}, scheme_name="base"), guide_symbols={0: symbol})
    style = _style(title, custom_style_schemes={"base": _scheme(), "other": _scheme("#00FF00")})
    ir = title_to_ir(TRACK, style, overlay=title)
    if not ir["guide_symbols"]:
        pytest.skip("the symbol has no outline")
    labels = ir["guide_symbols"][0][1]["role_labels"]
    assert [ir["role_styles"][label]["fill"]["color"] for label in labels] == ["#00FF00", "#FFFFFF"]
    assert {ir["role_styles"][label]["font_size_px"] for label in labels} == {40}


def _picture(binary, title, target="raster"):
    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
    from test_subtitle_skia_resolved import ir_for
    from test_subtitle_skia_ruby_groups import configure

    track, style = sample()
    schemes = {**style.custom_style_schemes, "red": replace(_scheme("#FF0000"), font_size_px=40)}
    ir = ir_for(binary, (track, replace(style, title_overlays=[title], custom_style_schemes=schemes)))
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, ir)
        frames, _ = collect(process, [1700])
    return ir, frames[0]


def _drawn(binary, rows, text="Skia\nTitle\nRow"):
    _, style = sample()
    title = replace(solid_title(style), text_template=text, font_size_px=40, custom_windows=[TitleTimeWindow(1500, 5000, 0, 0)],
                    own_layout=_place(margin=20), layout_index=None)
    return with_title_rows(title, rows)


def _boxes(ir):
    return [(line["cells"][0]["baseline_y"], line["cells"][0]["origin_x"])
            for line in ir["skia_titles"][0]["source"]["skia_layout"]["lines"]]


def test_rows_are_drawn_where_their_group_is(binary):
    plain, _ = _picture(binary, _drawn(binary, {}))
    title = _drawn(binary, {
        1: TitleRowStyle(gap_px=30, offset_x=12), 2: TitleRowStyle(place=_place("bottom", "right", 20), scale_pct=50)})
    ir, frame = _picture(binary, replace(title, char_role_labels=[[], [], ["red"] * 3]))
    before, after = _boxes(plain), _boxes(ir)
    assert after[0] == before[0]
    assert after[1][0] == pytest.approx(before[1][0] + 20) and after[1][1] == pytest.approx(before[1][1] + 12)
    assert after[2][0] > 320 and after[2][1] > 560
    pixels = np.frombuffer(frame, np.uint8).reshape(360, 640, 4)
    red = (pixels[..., 0] > 200) & (pixels[..., 1] < 60) & (pixels[..., 3] > 200)
    rows, columns = np.nonzero(red)
    assert len(rows) and rows.min() > 300 and columns.min() > 540


@pytest.mark.parametrize("effect", ["fade", "slide_in"])
def test_rows_are_placed_alike_with_and_without_an_animation(binary, effect):
    rows = {1: TitleRowStyle(scale_pct=150, align="right"), 2: TitleRowStyle(place=_place("center", "center"), offset_y=9)}
    still = _boxes(_picture(binary, _drawn(binary, rows))[0])
    moving = replace(_drawn(binary, rows), entry_effect=effect, custom_windows=[TitleTimeWindow(1000, 5000, 300, 0)])
    assert _boxes(_picture(binary, moving)[0]) == still


def test_margins_and_gaps_count_from_the_boxes_the_renderer_uses(binary):
    from krok_helper.subtitle_render.frontend.properties.titles.picture import sprites, titles_clip
    from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks
    from krok_helper.subtitle_render.native.skia_thumbnails import SkiaThumbnailRenderer

    _, style = sample()
    title = _drawn(binary, {1: TitleRowStyle(align="right", scale_pct=50), 2: TitleRowStyle(align="center", gap_px=9)})
    clip = titles_clip(style, [], TRACK, (640, 360), 640, rows=title)
    list(iter_prepare_skia_fallbacks(clip.track, clip.style, ()))
    renderer = SkiaThumbnailRenderer(binary)
    try:
        loop = renderer.render(clip)
    finally:
        renderer.close()
    view = TitleRows(style, title, TRACK, (640, 360), loop.title_row_sizes)
    place, frames = view.place(0), [view.frame(row) for row in range(3)]
    assert (frames[0].left(), frames[0].top()) == (place.horizontal_margin_px, place.line_y_margin_px)
    assert frames[1].right() == 640 - place.horizontal_margin_px
    assert frames[2].center().x() == 320 and frames[2].top() - frames[1].bottom() == 9
    for frame, sprite in zip(frames, sprites(loop, (640, 360)), strict=True):
        assert frame.adjusted(-2, -2, 2, 2).contains(sprite.ink) and sprite.ink.width() > frame.width() * .8


def test_the_editor_gets_a_picture_of_every_row(binary, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.titles.picture import sprites, titles_clip
    from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks
    from krok_helper.subtitle_render.native.skia_thumbnails import SkiaThumbnailRenderer

    _, style = sample()
    title = _drawn(binary, {1: TitleRowStyle(scale_pct=50), 3: TitleRowStyle(place=_place("bottom"))}, "Skia\nTitle\n\nRow")
    other = replace(_drawn(binary, {}, "Other"), name="Other")
    renderer = SkiaThumbnailRenderer(binary)
    try:
        loops = []
        for titles, rows in (([other, title], None), ([other], title)):
            clip = titles_clip(style, titles, TRACK, (640, 360), 640, rows=rows)
            for _ in iter_prepare_skia_fallbacks(clip.track, clip.style, ()):
                pass
            loops.append(renderer.render(clip))
    finally:
        renderer.close()
    (_, whole), (_, first, second, blank, last) = (sprites(loop, (640, 360)) for loop in loops)
    assert blank is None and not loops[0].title_row_sizes
    assert [height for _, height in loops[1].title_row_sizes] == pytest.approx((45, 22, 45, 45))  # With the outline
    assert first.ink.united(second.ink).united(last.ink) == whole.ink
    assert first.ink.bottom() < second.ink.top() < last.ink.top()
