"""风化与燃烧在工程和逐行覆盖中分别保留入场与退场方向。"""

from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict, style_with_line_animation
from krok_helper.subtitle_render.domain.timing import TimingLine
from krok_helper.subtitle_render.serialization.timing import (
    line_animation_override_from_dict, line_animation_override_to_dict,
)


def test_legacy_direction_defaults_and_old_wind_exit():
    """旧风向只作用于风化退场，两种入场仍向右，燃烧退场随书写轴。"""
    for saved in ({}, {"wind_entry_direction": [], "burn_exit_direction": "bad"}):
        global_style = style_from_dict(saved)
        assert global_style.wind_entry_direction == global_style.burn_entry_direction == "right"
        assert global_style.wind_exit_direction == global_style.burn_exit_direction == "writing"
    global_style = style_from_dict({"wind_exit_direction": "up"})
    old_row = {"entry_anim": "wind_dissolve", "exit_anim": "wind_dissolve", "wind_exit_direction": "left"}
    override = line_animation_override_from_dict(old_row)
    effective = style_with_line_animation(global_style, TimingLine(animation_override=override))
    assert global_style.wind_exit_direction == "up" and effective.wind_exit_direction == "left"
    assert effective.wind_entry_direction == effective.burn_entry_direction == "right"
    assert effective.burn_exit_direction == "writing"


def test_direction_fields_roundtrip_and_independent_row_inheritance():
    """一行只覆盖实际选过的方向，其他方向随全局，重新保存时不写继承键。"""
    directions = {"wind_entry_direction": "left", "wind_exit_direction": "up",
                  "burn_entry_direction": "down", "burn_exit_direction": "right"}
    global_style = style_from_dict(directions)
    stored = style_to_dict(global_style)
    assert {key: stored[key] for key in directions} == directions
    kinds = {"entry_anim": "burn_erosion", "exit_anim": "wind_dissolve"}
    for field in directions:
        override = line_animation_override_from_dict({**kinds, field: "writing"})
        stored_row = line_animation_override_to_dict(override)
        assert {key: stored_row[key] for key in directions if key in stored_row} == {field: "writing"}
        restored = line_animation_override_from_dict(stored_row)
        row_style = style_with_line_animation(global_style, TimingLine(animation_override=restored))
        assert {key: getattr(row_style, key) for key in directions} == {**directions, field: "writing"}
