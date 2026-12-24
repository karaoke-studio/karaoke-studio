"""Turning a gradient's hue keeps everything except the hue."""

import math

import pytest

from krok_helper.subtitle_render.domain.color import linear_rgba
from krok_helper.subtitle_render.domain.gradient_path import anchor_route, bake_path, rgba
from krok_helper.subtitle_render.domain.hue_shift import shift_gradient_hue, shift_hue
from krok_helper.subtitle_render.serialization.paint import paint_fill_from_dict, paint_fill_to_dict
from krok_helper.subtitle_render.domain.paint import PaintFill


@pytest.mark.parametrize("color, degrees, expected", [
    ("#FF0000", 60, "#FFFF00"),
    ("#E60026", 60, "#E6C000"),
    ("#FF8A8A", 60, "#FFFF8A"),
    ("#80E60026", 60, "#80E6C000"),
    ("#FF0000", -120, "#0000FF"),
    ("#123456", 360, "#123456"),
])
def test_hex_hue_turns_with_saturation_value_and_alpha_kept(color, degrees, expected):
    assert shift_hue(color, degrees) == expected


@pytest.mark.parametrize("color", ["#FFFFFF", "#000000", "#40808080", "linear(2.0,2.0,2.0,0.5)"])
def test_grays_are_never_tinted(color):
    assert shift_hue(color, 73) == color


def test_linear_color_keeps_its_brightness_beyond_white():
    turned = linear_rgba(shift_hue("linear(4.0,0.5,0.5,0.25)", 60))
    assert turned == pytest.approx((4.0, 4.0, 0.5, 0.25))


def test_a_gradient_holding_a_linear_color_turns_as_one():
    stops, _ = shift_gradient_hue([(0, "#C2003A"), (100, "linear(3.0,0.2,0.1,1.0)")], 60)
    assert stops[0][1].startswith("#") and stops[1][1].startswith("linear(")
    assert stops[0][1] == shift_hue("#C2003A", 60, linear=True) != shift_hue("#C2003A", 60)


def test_drawn_route_turns_with_its_stops_and_survives_saving():
    route = anchor_route(["#C2003A", "#FF8A3D", "#FFD1D8"])
    stops = bake_path(route, route.anchors[0][1], route.anchors[-1][1])
    turned, turned_route = shift_gradient_hue(stops, 60, route)
    assert [p for p, _ in turned] == [p for p, _ in stops]
    assert [i for i, _ in turned_route.anchors] == [i for i, _ in route.anchors]
    # The route still describes the stops: same end colors, same picture when baked again.
    assert (turned[0][1], turned[-1][1]) == (turned_route.anchors[0][1], turned_route.anchors[-1][1])

    def at(items, position):
        for (a, first), (b, last) in zip(items, items[1:]):
            if a <= position <= b:
                t = (position - a) / (b - a)
                return [x + (y - x) * t for x, y in zip(rgba(first), rgba(last))]

    baked = bake_path(turned_route, turned[0][1], turned[-1][1])
    assert max(abs(x - y) for i in range(101) for x, y in zip(at(turned, i), at(baked, i))) <= 4
    fill = PaintFill(mode="gradient_horizontal", gradient_stops=turned, gradient_path=turned_route)
    assert paint_fill_from_dict(paint_fill_to_dict(fill)).gradient_path == turned_route


def test_route_points_stay_on_the_disk_and_zero_changes_nothing():
    route = anchor_route(["#FF0000", "#00FF00"])
    stops = bake_path(route, "#FF0000", "#00FF00")
    assert shift_gradient_hue(stops, 0, route) == (stops, route)
    for degrees in range(-180, 181, 17):
        _, turned = shift_gradient_hue(stops, degrees, route)
        assert all(math.hypot(*p) <= 1.000001 for p in turned.points)
