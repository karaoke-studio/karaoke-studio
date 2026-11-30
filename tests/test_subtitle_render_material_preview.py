from __future__ import annotations

import numpy as np
import pytest
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QFont, QImage, QPainterPath

from krok_helper.subtitle_render.domain.paint import MATERIAL_KINDS, STATIC_MATERIAL_KINDS, PaintFill
from krok_helper.subtitle_render.engine.render.effects.fills import (
    brush_for_fill,
    fill_is_alpha,
    material_brush_override,
)
from krok_helper.subtitle_render.serialization.paint import paint_fill_from_dict, paint_fill_to_dict
from krok_helper.subtitle_render.frontend.properties.controls.material_preview import (
    glass_field,
    glass_sigma,
    material_brush,
    material_params,
    render_material_image,
    representative_time_s,
)

BOUNDS = QRectF(10.0, 20.0, 120.0, 60.0)
TEXTURED_KINDS = ("crumpled_foil", "satin", "flowing_ice", "lava_embers", "water_surface")


def _pixels(image: QImage) -> np.ndarray:
    ptr = image.constBits()
    ptr.setsize(image.sizeInBytes())
    return np.frombuffer(ptr, np.uint8).reshape(image.height(), image.bytesPerLine())[:, : image.width() * 4].copy()


def _render(kind: str, time_s: float, *, speed: int = 40, color: str = "#FFE699") -> np.ndarray:
    fill = PaintFill(mode="material", color=color, material_kind=kind, material_speed_pct=speed)
    return _pixels(render_material_image(material_params(fill), bounds=BOUNDS, area=BOUNDS, time_s=time_s))


def test_params_clamp_like_native_projection() -> None:
    fill = PaintFill(mode="material", color="#80102030", material_kind="bogus",
                     material_speed_pct=900, material_scale_pct=1)
    params = material_params(fill)
    assert params.kind == "chrome"
    assert params.rgba == (16, 32, 48, 128)
    assert params.speed == 2.0
    assert params.scale == 0.25


def test_four_materials_are_distinct_and_opaque() -> None:
    frames = {kind: _render(kind, 1.1) for kind in ("chrome", "iridescent", "halftone", "sparkle")}
    for kind, frame in frames.items():
        assert (frame.reshape(-1, 4)[:, 3] == 255).all(), kind
    kinds = list(frames)
    for i, left in enumerate(kinds):
        for right in kinds[i + 1:]:
            assert not np.array_equal(frames[left], frames[right]), (left, right)


def test_speed_zero_freezes_all_but_sparkle() -> None:
    for kind in ("chrome", "iridescent", "halftone"):
        assert np.array_equal(_render(kind, 0.3, speed=0), _render(kind, 2.7, speed=0)), kind
    # The native shader keeps a minimum twinkle rate (max(u_speed, 0.25)).
    assert not np.array_equal(_render("sparkle", 0.3, speed=0), _render("sparkle", 2.7, speed=0))


def test_representative_chrome_frame_parks_sheen_inside_ink() -> None:
    params = material_params(PaintFill(mode="material", material_kind="chrome", material_speed_pct=40))
    t = representative_time_s(params)
    x = t * 0.38 * params.speed + 0.15
    assert abs((x - np.floor(x)) * 1.6 - 0.3 - 0.4) < 1e-9


@pytest.mark.parametrize("kind", TEXTURED_KINDS)
def test_textured_materials_reuse_parameters_freeze_and_preserve_alpha(kind) -> None:
    from dataclasses import replace

    fill = PaintFill(mode="material", color="#806A82BD", material_kind=kind,
                     material_speed_pct=120, material_scale_pct=150)
    payload = paint_fill_to_dict(fill)
    assert "material_size_pct" not in payload and "material_spot_color" not in payload
    restored = paint_fill_from_dict(payload)
    assert restored.material_kind == kind
    assert material_params(restored) == material_params(fill)
    params = material_params(fill)
    def frame(params, t, bounds=BOUNDS, px_scale=1):
        return _pixels(render_material_image(params, bounds=bounds, area=bounds,
                                              time_s=t, px_scale=px_scale)).reshape(-1, 4)
    early, late = frame(params, .3), frame(params, 2.7)
    assert (early[:, 3] == 128).all()
    assert (early[:, :3] <= early[:, 3:4]).all()  # Premultiplied transparency.
    assert np.array_equal(early, late) == (kind in STATIC_MATERIAL_KINDS)
    frozen = replace(params, speed=0)
    assert np.array_equal(frame(frozen, .3), frame(frozen, 20))
    assert not np.array_equal(early, frame(replace(params, scale=.5), .3))
    assert not np.array_equal(early, frame(replace(params, rgba=(210, 90, 30, 128)), .3))
    # Canvas translation must not move patterns inside a line/glyph's own bounds.
    translated = BOUNDS.translated(137, 91)
    assert np.array_equal(early, frame(params, .3, translated))


@pytest.mark.parametrize("kind", ["crumpled_foil"])
def test_static_surface_ignores_stored_speed_and_reuses_preview_texture(kind) -> None:
    from dataclasses import replace

    fill = PaintFill(mode="material", material_kind=kind, material_speed_pct=0)
    fast = replace(fill, material_speed_pct=200)
    assert material_params(fill) == material_params(fast)
    assert material_brush(fill, BOUNDS, time_s=.3).textureImage().cacheKey() == material_brush(
        fast, BOUNDS, time_s=20).textureImage().cacheKey()
    assert np.array_equal(_render(kind, .3, speed=0), _render(kind, 20, speed=200))


def test_removed_watercolor_projects_keep_the_authored_solid_color() -> None:
    restored = paint_fill_from_dict({"mode": "material", "material_kind": "watercolor", "color": "#806A82BD"})
    assert "watercolor" not in MATERIAL_KINDS
    assert restored.mode == "solid" and restored.color == "#806A82BD"
    assert "material_kind" not in paint_fill_to_dict(restored)


def test_old_ice_frost_projects_load_as_flowing_ice() -> None:
    fill = paint_fill_from_dict({"mode": "material", "material_kind": "ice_frost", "color": "#7DD3FC",
                                 "material_speed_pct": 85, "material_scale_pct": 135})
    assert fill.material_kind == "flowing_ice" and fill.color == "#7DD3FC"
    assert fill.material_speed_pct == 85 and fill.material_scale_pct == 135
    assert "ice_frost" not in MATERIAL_KINDS


@pytest.mark.parametrize("color,equal_channels,dominant", [
    ("#0000FF", (0, 1), 2), ("#00FF00", (0, 2), 1), ("#FF0000", (1, 2), 0),
    ("#00FFFF", (1, 2), 2), ("#FFFFFF", (0, 2), 0),
])
def test_lava_keeps_authored_hue_without_warm_color_contamination(color, equal_channels, dominant):
    fill = PaintFill(mode="material", color=color, material_kind="lava_embers")
    image = render_material_image(material_params(fill), bounds=BOUNDS, area=BOUNDS, time_s=1.1)
    pixels = _pixels(image.convertToFormat(QImage.Format.Format_RGBA8888)).reshape(-1, 4).astype(int)
    a, b = equal_channels
    assert abs(pixels[:, a] - pixels[:, b]).max() <= 1
    assert pixels[:, dominant].max() > 120
    assert (pixels[:, dominant:dominant + 1] >= pixels[:, :3] - 1).all()


def test_flowing_ice_keeps_opaque_icy_edges_and_animated_interior(qapp):
    path = _glyph()
    area = QRectF(0, 0, 120, 110)
    fill = PaintFill(mode="material", color="#268DDC", material_kind="flowing_ice")
    params = material_params(fill)
    field = glass_field([[path]], area)
    def render(t, glass):
        return _pixels(render_material_image(params, bounds=path.boundingRect(), area=area,
                        time_s=t, glass=glass)).reshape(110, 120, 4)
    shaped, flat = render(.5, field), render(.5, None)
    rim = (field.height > .5) & (field.height < .8)
    assert rim.any()
    assert shaped[..., :3][rim].mean() > flat[..., :3][rim].mean() + 8
    assert (shaped[..., 3] == 255).all()
    assert not np.array_equal(shaped, render(4, field))


def test_water_surface_glints_keep_their_own_clock():
    # Both frames have the same wave phase. The clock difference should be
    # visible only in the sparse points on the crests.
    slow = _render("water_surface", .9, speed=40, color="#38BCE6").reshape(-1, 4)
    fast = _render("water_surface", .3, speed=120, color="#38BCE6").reshape(-1, 4)
    delta = np.abs(slow.astype(int) - fast).max(axis=1)
    assert delta.max() > 8
    assert (delta > 1).mean() < .05


def test_water_surface_height_map_lights_the_upper_edge_and_preserves_alpha(qapp):
    path = QPainterPath()
    path.addRect(BOUNDS)
    area = BOUNDS.adjusted(-16, -16, 16, 16)
    params = material_params(PaintFill(mode="material", color="#8038BCE6", material_kind="water_surface"))
    field = glass_field([[path]], area)

    def render(glass):
        return _pixels(render_material_image(params, bounds=BOUNDS, area=area, time_s=0,
                                             glass=glass)).reshape(92, 152, 4)

    shaped, flat = render(field), render(None)
    assert (shaped[..., 3] == 128).all()
    delta = shaped[..., :3].astype(int) - flat[..., :3]
    assert delta[16:20, 30:122].mean() > 4
    assert delta[72:76, 30:122].mean() < -2


def test_bundled_ice_repeats_continuously_without_reflecting_the_picture():
    from krok_helper.subtitle_render.frontend.properties.controls.material_preview import _ice_texture, _sample_ice

    texture = _ice_texture()
    assert min(texture.shape) >= 512 and not texture.flags.writeable
    points = np.linspace(.21, .79, 30)
    assert np.allclose(_sample_ice(points, points), _sample_ice(points + 1, points + 1))
    assert not np.allclose(_sample_ice(points, points), _sample_ice(-points, points))
    assert abs(_sample_ice(points, points * 0 + 1e-8) - _sample_ice(points, points * 0 + 1 - 1e-8)).max() < 1e-4
    assert abs(_sample_ice(points * 0 + 1e-8, points) - _sample_ice(points * 0 + 1 - 1e-8, points)).max() < 1e-4


def test_inverse_grunge_swaps_ink_and_marks_without_changing_coverage() -> None:
    black = _render("inverse_grunge", 0.3, color="#000000").reshape(-1, 4)
    white = _render("inverse_grunge", 2.7, speed=200, color="#FFFFFF").reshape(-1, 4)
    assert np.max(np.abs(black[:, :3].astype(int) + white[:, :3].astype(int) - 255)) <= 1
    assert (black[:, 3] == 255).all() and (white[:, 3] == 255).all()
    # Mostly intact ink, with visible clusters and fine scars rather than uniform noise.
    assert .05 < (black[:, 0] > 127).mean() < .35
    assert (black[:, 0] < 8).mean() > .5
    assert np.array_equal(_render("inverse_grunge", 0.3), _render("inverse_grunge", 20, speed=200))
    fill = PaintFill(mode="material", material_kind="inverse_grunge")
    assert material_brush(fill, BOUNDS, time_s=.3).textureImage().cacheKey() == material_brush(
        fill, BOUNDS, time_s=20).textureImage().cacheKey()


def test_inverse_grunge_persists_density_and_preserves_authored_alpha() -> None:
    from dataclasses import replace

    fill = PaintFill(mode="material", color="#80102030", material_kind="inverse_grunge",
                     material_scale_pct=160, material_size_pct=175)
    restored = paint_fill_from_dict(paint_fill_to_dict(fill))
    assert restored.material_kind == "inverse_grunge"
    assert material_params(restored) == material_params(fill)
    params = material_params(restored)
    image = render_material_image(params, bounds=BOUNDS, area=BOUNDS, time_s=1).convertToFormat(QImage.Format.Format_RGBA8888)
    pixels = _pixels(image).reshape(-1, 4)
    assert (pixels[:, 3] == 128).all()
    denser = render_material_image(replace(params, scale=2.5), bounds=BOUNDS, area=BOUNDS, time_s=1)
    assert not np.array_equal(_pixels(image), _pixels(denser))
    legacy = paint_fill_from_dict({"mode": "material", "material_kind": "inverse_grunge", "material_scale_pct": 160})
    assert legacy.material_size_pct == 100 and legacy.material_scale_pct == 160


def test_inverse_grunge_size_and_density_change_different_properties() -> None:
    from dataclasses import replace

    area = QRectF(0, 0, 360, 240)
    base = PaintFill(mode="material", color="#000000", material_kind="inverse_grunge", material_scale_pct=25)
    def texture(fill):
        image = render_material_image(material_params(fill), bounds=area, area=area, time_s=0)
        return _pixels(image.convertToFormat(QImage.Format.Format_RGBA8888)).reshape(240, 360, 4)[..., 0]
    def components(image):
        remaining = image > 127
        areas = []
        for y, x in zip(*np.nonzero(remaining)):
            if not remaining[y, x]:
                continue
            todo, count = [(y, x)], 0
            remaining[y, x] = False
            while todo:
                yy, xx = todo.pop()
                count += 1
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        ny, nx = yy + dy, xx + dx
                        if 0 <= ny < 240 and 0 <= nx < 360 and remaining[ny, nx]:
                            remaining[ny, nx] = False
                            todo.append((ny, nx))
            areas.append(count)
        return np.array(areas)
    sparse = texture(base)
    larger = texture(replace(base, material_size_pct=150))
    denser = texture(replace(base, material_scale_pct=100))
    sparse_marks, denser_marks = components(sparse), components(denser)
    # Whole noise clusters grow with size. Their smallest pores become visible
    # at larger sizes, so connected pixel components are not a cluster count.
    assert 1.7 < larger.sum() / sparse.sum() < 2.9
    assert len(denser_marks) > len(sparse_marks) * 2.5
    assert (sparse <= denser).all()
    # Density retains the existing texture byte-for-byte outside newly overlapping clusters.
    assert (sparse[sparse > 8] == denser[sparse > 8]).mean() > .85
    # Natural wear contains tiny pores and much larger broken patches.
    assert np.quantile(sparse_marks, .95) / np.median(sparse_marks) > 8


def test_inverse_grunge_custom_spot_color_and_alpha_share_the_fixed_mask() -> None:
    from dataclasses import replace
    from krok_helper.subtitle_render.engine.render.effects.fills import fill_signature
    from krok_helper.subtitle_render.engine.render.skia_lower_ir import _material_payload

    automatic = PaintFill(mode="material", color="#FF7C12", material_kind="inverse_grunge")
    explicit = replace(automatic, material_spot_color="#804080FF")
    assert "material_spot_color" not in paint_fill_to_dict(automatic)
    assert paint_fill_from_dict(paint_fill_to_dict(explicit)).material_spot_color == "#804080FF"
    assert fill_signature(automatic) != fill_signature(explicit)
    assert _material_payload(explicit)["material_spot_color"] == [64, 128, 255, 128]
    with material_brush_override(lambda f, rect: material_brush(f, rect)):
        assert fill_is_alpha(explicit) and not fill_is_alpha(automatic)
    mask = _render("inverse_grunge", 0.3, color="#000000").reshape(-1, 4)[:, :1] / 255.0
    image = render_material_image(material_params(explicit), bounds=BOUNDS, area=BOUNDS, time_s=9)
    pixels = _pixels(image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)).reshape(-1, 4)
    # Memory is RGBA after conversion; compare premultiplied RGB and independently mixed alpha.
    base, spot = np.array([255, 124, 18]), np.array([64, 128, 255])
    expected = base * (1 - mask) + spot * (128 / 255) * mask
    assert np.abs(pixels[:, :3].astype(int) - expected).max() <= 2
    assert np.abs(pixels[:, 3:4].astype(int) - (255 * (1 - mask) + 128 * mask)).max() <= 1


def test_production_brush_keeps_solid_fallback_without_override() -> None:
    fill = PaintFill(mode="material", color="#3D434D", material_kind="halftone")
    assert brush_for_fill(fill, BOUNDS).textureImage().isNull()
    with material_brush_override(lambda f, rect: material_brush(f, rect)):
        assert not brush_for_fill(fill, BOUNDS).textureImage().isNull()
        # Non-material fills are untouched by the override.
        solid = PaintFill(mode="solid", color="#3D434D")
        assert brush_for_fill(solid, BOUNDS).textureImage().isNull()
    assert brush_for_fill(fill, BOUNDS).textureImage().isNull()


def _glyph() -> QPainterPath:
    font = QFont()
    font.setPixelSize(64)
    font.setBold(True)
    path = QPainterPath()
    path.addText(20.0, 80.0, font, "H")
    return path


def _glass(kind: str, path: QPainterPath | None) -> np.ndarray:
    fill = PaintFill(mode="material", color="#7DD3FC", material_kind=kind)
    area = QRectF(0.0, 0.0, 120.0, 110.0)
    field = glass_field([[path]], area) if path is not None else None
    image = render_material_image(material_params(fill), bounds=area, area=area, time_s=0.5, glass=field)
    return _pixels(image).reshape(image.height(), image.width(), 4)


def test_glass_kinds_round_trip_and_clamp_like_native() -> None:
    for kind in ("liquid_glass", "frosted_glass"):
        fill = PaintFill(mode="material", color="#7DD3FC", material_kind=kind)
        assert paint_fill_from_dict(paint_fill_to_dict(fill)).material_kind == kind
        assert material_params(fill).kind == kind


def test_glass_body_is_translucent_with_denser_bevel() -> None:
    path = _glyph()
    assert glass_sigma([path]) > 0.75
    for kind, clear in (("liquid_glass", 0.30), ("frosted_glass", 0.62)):
        alpha = _glass(kind, path)[..., 3] / 255.0
        # Inside a wide stem: the flat plateau, close to the material's clear alpha.
        inner = alpha[40:70, 30:34]
        assert abs(float(np.median(inner)) - clear) < 0.12, kind
        # The bevel collects Fresnel and rim light: much more opaque.
        assert alpha.max() > 0.85, kind
    liquid = _glass("liquid_glass", path)[..., 3]
    frosted = _glass("frosted_glass", path)[..., 3]
    assert np.median(liquid) < np.median(frosted)


def test_glass_without_outline_has_no_bevel() -> None:
    # Frosted glass has no surface waves, so without an outline it is uniform.
    flat = _glass("frosted_glass", None)
    assert np.ptp(flat[..., 3]) <= 2
    # Liquid glass still ripples, but stays near its clear alpha with no rim.
    liquid = _glass("liquid_glass", None)[..., 3] / 255.0
    assert abs(float(np.median(liquid)) - 0.30) < 0.08


def test_glass_counts_as_translucent_only_while_a_preview_draws_it() -> None:
    glass = PaintFill(mode="material", color="#FFFFFF", material_kind="liquid_glass")
    chrome = PaintFill(mode="material", color="#FFFFFF", material_kind="chrome")
    assert not fill_is_alpha(glass)
    with material_brush_override(lambda f, rect: material_brush(f, rect)):
        assert fill_is_alpha(glass)
        assert not fill_is_alpha(chrome)
    assert not fill_is_alpha(glass)
