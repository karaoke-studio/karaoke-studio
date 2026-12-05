from __future__ import annotations

import numpy as np
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QFont, QImage, QPainterPath

from krok_helper.subtitle_render.domain.paint import MATERIAL_KINDS
from krok_helper.subtitle_render.serialization.paint import paint_fill_from_dict, paint_fill_to_dict

BOUNDS = QRectF(10.0, 20.0, 120.0, 60.0)
TEXTURED_KINDS = ("crumpled_foil", "satin", "flowing_ice", "lava_embers", "water_surface")


def _pixels(image: QImage) -> np.ndarray:
    ptr = image.constBits()
    ptr.setsize(image.sizeInBytes())
    return np.frombuffer(ptr, np.uint8).reshape(image.height(), image.bytesPerLine())[:, : image.width() * 4].copy()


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


def _glyph() -> QPainterPath:
    font = QFont()
    font.setPixelSize(64)
    font.setBold(True)
    path = QPainterPath()
    path.addText(20.0, 80.0, font, "H")
    return path


