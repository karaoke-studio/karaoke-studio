from __future__ import annotations

import numpy as np
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QFont, QImage, QPainterPath

from krok_helper.subtitle_render.domain.paint import PaintFill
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
