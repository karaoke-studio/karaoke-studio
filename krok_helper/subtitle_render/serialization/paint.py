"""Persistence codec for backend-neutral paint domain values."""

from __future__ import annotations

import math
from typing import Optional

from krok_helper.subtitle_render.domain.gradient_path import MAX_ANCHORS, MAX_PATH_POINTS, rgba
from krok_helper.subtitle_render.domain.color import linear_rgba
from krok_helper.subtitle_render.domain.paint import (
    MATERIAL_KINDS,
    GradientPath,
    KaraokeColors,
    KaraokeColorState,
    PaintFill,
    _paint_fill,
)


def karaoke_colors_to_dict(colors: KaraokeColors) -> dict:
    return {
        "before": karaoke_color_state_to_dict(colors.before),
        "after": karaoke_color_state_to_dict(colors.after),
    }


def karaoke_colors_from_dict(payload: object) -> Optional[KaraokeColors]:
    if not isinstance(payload, dict):
        return None
    return KaraokeColors(
        before=karaoke_color_state_from_dict(payload.get("before")),
        after=karaoke_color_state_from_dict(payload.get("after")),
    )


def karaoke_color_state_to_dict(state: KaraokeColorState) -> dict:
    result = {
        "text": paint_fill_to_dict(state.text),
        "stroke": paint_fill_to_dict(state.stroke),
        "stroke2": paint_fill_to_dict(state.stroke2),
        "shadow": paint_fill_to_dict(state.shadow),
    }
    if state.glow is not None:
        result["glow"] = paint_fill_to_dict(state.glow)
    return result


def karaoke_color_state_from_dict(payload: object) -> KaraokeColorState:
    if not isinstance(payload, dict):
        return KaraokeColorState()
    return KaraokeColorState(
        text=paint_fill_from_dict(payload.get("text")),
        stroke=paint_fill_from_dict(payload.get("stroke"), fallback="#222222"),
        stroke2=paint_fill_from_dict(payload.get("stroke2"), fallback="#000000"),
        shadow=paint_fill_from_dict(payload.get("shadow"), fallback="#000000"),
        glow=paint_fill_from_dict(payload["glow"], fallback="#000000") if isinstance(payload.get("glow"), dict) else None,
    )


def paint_fill_to_dict(fill: PaintFill) -> dict:
    result = {
        "mode": fill.mode,
        "color": fill.color,
        "start_color": fill.start_color,
        "end_color": fill.end_color,
        "gradient_stops": list(fill.gradient_stops),
        "split_top_color": fill.split_top_color,
        "split_bottom_color": fill.split_bottom_color,
        "split_position_pct": fill.split_position_pct,
        "split_stops": list(fill.split_stops),
        "image_path": fill.image_path,
        "image_scale_pct": fill.image_scale_pct,
        # 显式保存范围，手选整行后重开工程也能恢复。
        "gradient_space": fill.gradient_space,
    }
    if fill.gradient_angle_deg is not None:
        result["gradient_angle_deg"] = round(float(fill.gradient_angle_deg) % 360.0, 3)
    if fill.radial_center_x_pct != 50.0:
        result["radial_center_x_pct"] = round(float(fill.radial_center_x_pct), 3)
    if fill.radial_center_y_pct != 50.0:
        result["radial_center_y_pct"] = round(float(fill.radial_center_y_pct), 3)
    if fill.radial_radius_x_pct != 50.0:
        result["radial_radius_x_pct"] = round(float(fill.radial_radius_x_pct), 3)
    if fill.radial_radius_y_pct != 50.0:
        result["radial_radius_y_pct"] = round(float(fill.radial_radius_y_pct), 3)
    if fill.radial_rotation_deg:
        result["radial_rotation_deg"] = round(float(fill.radial_rotation_deg), 3) % 360.0
    if fill.mode == "material" or fill.material_kind != "chrome":
        result["material_kind"] = fill.material_kind
    if fill.mode == "material" or fill.material_speed_pct != 40:
        result["material_speed_pct"] = int(fill.material_speed_pct)
    if fill.mode == "material" or fill.material_scale_pct != 100:
        result["material_scale_pct"] = int(fill.material_scale_pct)
    if fill.material_spot_color is not None:
        result["material_spot_color"] = fill.material_spot_color
    if fill.material_kind == "inverse_grunge" or fill.material_size_pct != 100:
        result["material_size_pct"] = int(fill.material_size_pct)
    if fill.gradient_path is not None:
        route = fill.gradient_path
        result["gradient_path"] = {
            "version": 1,
            "points": list(route.points),
            "start_pct": route.start_pct,
            "end_pct": route.end_pct,
        }
        if route.anchors:
            result["gradient_path"]["anchors"] = list(route.anchors)
        if route.route_mode is not None:
            result["gradient_path"]["route_mode"] = route.route_mode
        if route.waypoint_ids:
            result["gradient_path"]["waypoint_ids"] = list(route.waypoint_ids)
    return result


def gradient_path_from_dict(payload: object) -> Optional[GradientPath]:
    """Reject invalid editing metadata without losing its rendered gradient."""
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return None
    points = payload.get("points")
    if not isinstance(points, list) or not 2 <= len(points) <= MAX_PATH_POINTS:
        return None
    try:
        start, end = float(payload["start_pct"]), float(payload["end_pct"])
        if not (0 <= start < end <= 100):
            return None
        clean = []
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                return None
            x, y = float(point[0]), float(point[1])
            if not math.isfinite(x) or not math.isfinite(y) or math.hypot(x, y) > 1.000001:
                return None
            clean.append((x, y))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    anchors = []
    raw_anchors = payload.get("anchors", [])
    try:
        if not isinstance(raw_anchors, list) or len(raw_anchors) > MAX_ANCHORS:
            return None
        for item in raw_anchors:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                return None
            index, color = item
            if (type(index) is not int or not 0 <= index < len(clean)
                    or not isinstance(color, str) or not (color.startswith("#") or linear_rgba(color) is not None)):
                return None
            rgba(color)
            if anchors and index <= anchors[-1][0]:
                return None
            anchors.append((index, color))
    except (TypeError, ValueError, OverflowError):
        return None
    if anchors and (len(anchors) < 2 or anchors[0][0] != 0 or anchors[-1][0] != len(clean) - 1):
        return None
    mode = payload.get("route_mode")
    if mode not in (None, "short", "long"):
        return None
    ids = payload.get("waypoint_ids", [])
    if (not isinstance(ids, list) or any(type(i) is not int or i < 1 for i in ids)
            or len(set(ids)) != len(ids) or (ids and len(ids) != len(anchors) - 2)):
        return None
    return GradientPath(clean, start, end, anchors, mode, ids)


def paint_fill_from_dict(payload: object, *, fallback: str = "#FFFFFF") -> PaintFill:
    if not isinstance(payload, dict):
        return _paint_fill(fallback)
    default = _paint_fill(fallback)
    mode = str(payload.get("mode", default.mode))
    if mode not in {
        "solid",
        "gradient_horizontal",
        "gradient_vertical",
        "gradient_radial",
        "split_vertical",
        "image",
        "material",
    }:
        mode = default.mode
    color = str(payload.get("color", default.color))
    start_color = str(payload.get("start_color", color))
    end_color = str(payload.get("end_color", color))
    stops = payload.get("gradient_stops", [(0, start_color), (100, end_color)])
    split_top_color = str(payload.get("split_top_color", start_color))
    split_bottom_color = str(payload.get("split_bottom_color", end_color))
    split_position_pct = _gradient_stop_position(
        payload.get("split_position_pct"), 50
    )
    split_stops_payload = payload.get("split_stops")
    if not split_stops_payload:
        split_stops_payload = [
            (0, split_top_color),
            (split_position_pct, split_bottom_color),
            (100, split_bottom_color),
        ]

    def _angle(key: str) -> Optional[float]:
        try:
            value = float(payload.get(key))
        except (TypeError, ValueError, OverflowError):
            return None
        return round(value % 360.0, 3) if math.isfinite(value) else None

    # 材质沿用旧版纹理范围；渐变缺字段时跟随画笔的单字默认值。
    missing_space = "line" if mode == "material" else default.gradient_space
    raw_space = str(payload.get("gradient_space", missing_space))
    gradient_space = raw_space if raw_space in {"line", "canvas", "glyph"} else "line"

    def _clamped_pct(key: str, default_value: float, low: float, high: float) -> float:
        raw = payload.get(key)
        if raw is None:
            return default_value
        try:
            parsed = float(raw)
        except (TypeError, ValueError):
            return default_value
        if not math.isfinite(parsed):
            return default_value
        return max(low, min(high, parsed))

    raw_material_kind = str(payload.get("material_kind", "chrome"))
    if raw_material_kind == "ice_frost":
        raw_material_kind = "flowing_ice"
    # The removed watercolor fill retains its authored base color in saved projects.
    if mode == "material" and raw_material_kind == "watercolor":
        mode = "solid"
    material_kind = (
        raw_material_kind
        if raw_material_kind in MATERIAL_KINDS
        else "chrome"
    )
    material_speed_pct = max(
        0, min(_int_value(payload.get("material_speed_pct"), 40), 200)
    )
    material_scale_pct = max(
        25, min(_int_value(payload.get("material_scale_pct"), 100), 300)
    )

    return PaintFill(
        mode=mode,  # type: ignore[arg-type]
        color=color,
        start_color=start_color,
        end_color=end_color,
        gradient_stops=_gradient_stops_from_payload(stops, start_color, end_color),
        gradient_path=gradient_path_from_dict(payload.get("gradient_path")),
        split_top_color=split_top_color,
        split_bottom_color=split_bottom_color,
        split_position_pct=split_position_pct,
        split_stops=_gradient_stops_from_payload(
            split_stops_payload, split_top_color, split_bottom_color
        ),
        image_path=str(payload.get("image_path", "")),
        image_scale_pct=max(
            1, min(_int_value(payload.get("image_scale_pct"), 100), 1000)
        ),
        gradient_angle_deg=_angle("gradient_angle_deg"),
        radial_rotation_deg=(_angle("radial_rotation_deg") or 0.0) % 360.0,
        gradient_space=gradient_space,  # type: ignore[arg-type]
        radial_center_x_pct=_clamped_pct("radial_center_x_pct", 50.0, -50.0, 150.0),
        radial_center_y_pct=_clamped_pct("radial_center_y_pct", 50.0, -50.0, 150.0),
        radial_radius_x_pct=_clamped_pct("radial_radius_x_pct", 50.0, 1.0, 200.0),
        radial_radius_y_pct=_clamped_pct("radial_radius_y_pct", 50.0, 1.0, 200.0),
        material_kind=material_kind,
        material_speed_pct=material_speed_pct,
        material_scale_pct=material_scale_pct,
        material_size_pct=max(25, min(_int_value(payload.get("material_size_pct"), 100), 300)),
        material_spot_color=(payload["material_spot_color"]
                             if isinstance(payload.get("material_spot_color"), str)
                             and payload["material_spot_color"] else None),
    )


def _gradient_stops_from_payload(
    payload: object,
    start_color: str,
    end_color: str,
) -> list[tuple[float, str]]:
    if not isinstance(payload, list):
        return [(0, start_color), (100, end_color)]
    result: list[tuple[float, str]] = []
    for item in payload:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        result.append((_gradient_stop_position(item[0], 0), str(item[1])))
    if not result:
        return [(0, start_color), (100, end_color)]
    positions = {position for position, _color in result}
    if 0 not in positions:
        result.append((0, start_color))
    if 100 not in positions:
        result.append((100, end_color))
    # Stable sorting preserves source order for equal-position color bands.
    return sorted(result, key=lambda item: item[0])


def _gradient_stop_position(value: object, fallback: float) -> float:
    try:
        position = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        position = fallback
    if not math.isfinite(position):
        position = fallback
    position = max(0.0, min(100.0, position))
    # Keep old integer projects byte-stable while retaining imported fractions.
    return int(position) if position.is_integer() else position


def _int_value(value: object, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback
