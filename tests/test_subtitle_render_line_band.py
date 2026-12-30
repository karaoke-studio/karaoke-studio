# -*- coding: utf-8 -*-
"""行背景带（三段式背景条）：几何、预设解析、绘制与 GPU 回落判定。"""

from __future__ import annotations

import os
from dataclasses import replace


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QColor, QImage  # noqa: E402

from krok_helper.subtitle_render.domain.band_presets import (  # noqa: E402
    BAND_PRESETS,
    band_preset,
    default_tint_for,
    preset_id_for_image,
    resolve_band_image,
)
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    Style,
    TimingChar,
    TimingLine,
    TimingTrack,
)


def _style(**overrides) -> Style:
    base = dict(
        font_size_px=48,
        line_band_enabled=True,
        line_band_image="preset:plain_round",
        line_band_fill_mode="three_slice",
        line_band_cap_left_px=64,
        line_band_cap_right_px=64,
        line_band_pad_top_px=10,
        line_band_pad_bottom_px=12,
        line_band_pad_left_px=30,
        line_band_pad_right_px=40,
    )
    base.update(overrides)
    return Style(**base)


def _blank(w: int = 640, h: int = 360) -> QImage:
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor("#101010"))
    return img


def _track() -> TimingTrack:
    line = TimingLine(
        chars=[TimingChar(text="あい", start_ms=1000)], end_ms=2500
    )
    return TimingTrack(lines=[line])


# ------------------------------------------------------------------ presets
def test_every_preset_resolves_to_an_existing_asset():
    for preset in BAND_PRESETS:
        assert preset.preset_id
        assert preset.image_spec == "preset:" + preset.preset_id
        path = resolve_band_image(preset.image_spec)
        assert path is not None and path.is_file(), preset.preset_id
        # 静态预设是 PNG，动图预设是循环 animated WebP。
        assert path.suffix.lower() in {".png", ".webp"}, preset.preset_id


def test_preset_lookup_and_tint_metadata():
    assert band_preset("nope") is None
    assert preset_id_for_image("preset:stars") == "stars"
    assert preset_id_for_image("C:/x/y.png") is None
    # 只有可调色预设带默认色，其余为空串。
    assert default_tint_for("preset:diagonal") == "#3EC6E0"
    assert default_tint_for("preset:plain_round") == "#2B3A55"
    assert default_tint_for("preset:bubbles") == ""
    assert band_preset("staff_scroll").tintable is False
    plain = band_preset("plain_round")
    assert plain is not None
    assert (
        plain.pad_top_px,
        plain.pad_bottom_px,
        plain.pad_left_px,
        plain.pad_right_px,
    ) == (50, 50, 50, 50)


def test_only_staff_preset_ships_note_variants():
    """五线谱带静态/动态/无音符三种变体；其余预设没有变体。"""
    from krok_helper.subtitle_render.domain.band_presets import (
        resolve_band_dynamic_only_image,
        resolve_band_no_notes_image,
        resolve_band_static_image,
    )

    for preset in BAND_PRESETS:
        is_staff = preset.preset_id == "staff_scroll"
        assert preset.has_note_variants == is_staff
        if is_staff:
            for path in (
                preset.static_path,
                preset.dynamic_only_path,
                preset.no_notes_path,
            ):
                assert path is not None and path.is_file()
            assert resolve_band_static_image(preset.image_spec) == preset.static_path
            assert (
                resolve_band_dynamic_only_image(preset.image_spec)
                == preset.dynamic_only_path
            )
            assert resolve_band_no_notes_image(preset.image_spec) == preset.no_notes_path
        else:
            assert resolve_band_static_image(preset.image_spec) is None
            assert resolve_band_dynamic_only_image(preset.image_spec) is None
            assert resolve_band_no_notes_image(preset.image_spec) is None


# ------------------------------------------------------------- persistence
BAND_FIELDS = (
    "line_band_enabled",
    "line_band_image",
    "line_band_dynamic_notes_enabled",
    "line_band_static_notes_enabled",
    "line_band_fill_mode",
    "line_band_cap_left_px",
    "line_band_cap_right_px",
    "line_band_mid_mode",
    "line_band_pad_top_px",
    "line_band_pad_bottom_px",
    "line_band_pad_left_px",
    "line_band_pad_right_px",
    "line_band_include_ruby",
    "line_band_offset_y_px",
    "line_band_scale_pct",
    "line_band_opacity_pct",
    "line_band_tint",
    "line_band_tint_strength_pct",
)


def test_preset_middle_tiles_wrap_without_a_visible_seam():
    """中段瓦片必须首尾相接：拼接处的列差不能明显大于内部相邻列差。

    预设素材一旦不可循环，平铺时每个块边界都会出现一条竖线——这是 2026-10-23
    用户实测反馈的「每个预设拼接痕迹都很明显」。渲染端已改成一次取样预拼条，
    这里守住素材本身的自洽性。
    """
    import numpy as np

    for preset in BAND_PRESETS:
        # 只有默认「三段式」的预设才靠中段平铺：花纹类预设默认「裁切（覆盖）」，
        # 整图等比覆盖不平铺，素材不需要自我循环（用户口径 2026-10-24）。
        if preset.default_fill_mode != "three_slice" or preset.default_mid_mode == "stretch":
            continue
        image = QImage(str(preset.path)).convertToFormat(
            QImage.Format.Format_RGBA8888
        )
        bits = image.constBits()
        bits.setsize(image.sizeInBytes())
        pixels = np.frombuffer(bytes(bits), dtype=np.uint8).reshape(
            image.height(), image.bytesPerLine() // 4, 4
        )[:, : image.width(), :].astype(np.float32)
        left = preset.cap_left_px
        right = preset.cap_right_px
        tile = pixels[:, left : image.width() - right, :]
        seam = float(np.abs(tile[:, 0, :] - tile[:, -1, :]).mean())
        interior = float(np.abs(np.diff(tile, axis=1)).mean())
        assert seam <= max(interior * 8.0, 12.0), (
            f"{preset.preset_id}: 中段首尾列差 {seam:.2f} 远大于内部 "
            f"{interior:.2f}，平铺会出现明显竖缝"
        )


def _transparent_pixels(image: QImage) -> int:
    import numpy as np

    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    alpha = np.frombuffer(bytes(bits), dtype=np.uint8).reshape(
        image.height(), image.bytesPerLine() // 4, 4
    )[:, : image.width(), 3]
    return int((alpha < 255).sum())


def _translucent_pixels(image: QImage) -> int:
    import numpy as np

    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    alpha = np.frombuffer(bytes(bits), dtype=np.uint8).reshape(
        image.height(), image.bytesPerLine() // 4, 4
    )[:, : image.width(), 3]
    return int(((alpha > 0) & (alpha < 255)).sum())


def test_band_fields_survive_project_roundtrip():
    from krok_helper.subtitle_render.domain.models import (
        style_from_dict,
        style_to_dict,
    )

    style = _style(
        line_band_fill_mode="cover",
        line_band_mid_mode="stretch",
        line_band_dynamic_notes_enabled=False,
        line_band_static_notes_enabled=False,
        line_band_include_ruby=True,
        line_band_offset_y_px=-7,
        line_band_scale_pct=147,
        line_band_opacity_pct=42,
        line_band_tint="#123456",
        line_band_tint_strength_pct=61,
    )
    restored = style_from_dict(style_to_dict(style))
    for name in BAND_FIELDS:
        assert getattr(restored, name) == getattr(style, name), name


def test_band_scale_loads_old_projects_and_clamps_invalid_values():
    from krok_helper.subtitle_render.domain.models import style_from_dict

    assert style_from_dict({}).line_band_scale_pct == 100
    for value, expected in [(0, 10), (380, 300), ("135", 135), ("bad", 100), (None, 100)]:
        assert style_from_dict({"line_band_scale_pct": value}).line_band_scale_pct == expected


def test_band_width_edits_only_invalidate_layout_when_reserved():
    from krok_helper.subtitle_render.engine.value_signature import lyric_layout_style_signature
    from krok_helper.subtitle_render.frontend.main_window import _paint_only_style_delta

    for reserve in (False, True):
        style = _style(include_band_in_line_width=reserve)
        for changes in (dict(line_band_enabled=False), dict(line_band_image=""),
                        dict(line_band_scale_pct=157), dict(line_band_pad_left_px=17),
                        dict(line_band_pad_right_px=110)):
            edited = replace(style, **changes)
            assert _paint_only_style_delta(style, edited) is not reserve
            assert _paint_only_style_delta(edited, style) is not reserve
            assert (lyric_layout_style_signature(style) != lyric_layout_style_signature(edited)) is reserve
        paint = replace(style, line_band_opacity_pct=31, line_band_pad_top_px=28, line_band_offset_y_px=5)
        assert _paint_only_style_delta(style, paint)
        assert lyric_layout_style_signature(style) == lyric_layout_style_signature(paint)


def test_project_omits_reset_band_scale_without_reviving_preserved_value(tmp_path):
    from krok_helper.subtitle_render.domain.models import style_from_dict
    from krok_helper.subtitle_render.project.session import SubtitleProjectDocument
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    path = tmp_path / "band.yurika"
    doc = SubtitleProjectDocument(style=_style(line_band_scale_pct=165, line_band_opacity_pct=35))
    options = dict(screen={}, selected_scheme_key="", output={})
    save_render_project(path, doc.to_project_data(**options))
    saved = load_render_project(path)
    restored = style_from_dict(saved["style"])
    assert (restored.line_band_scale_pct, restored.line_band_opacity_pct) == (165, 35)
    doc.remember_project_data(saved)
    doc.style = _style()
    save_render_project(path, doc.to_project_data(**options))
    reset = load_render_project(path)
    assert "line_band_scale_pct" not in reset["style"]
    assert style_from_dict(reset["style"]).line_band_scale_pct == 100


def test_band_effect_preset_restores_scale_and_opacity():
    from krok_helper.subtitle_render.settings.effect_presets import (
        EffectPreset, apply_effect_blocks, capture_effect_blocks,
    )

    blocks = capture_effect_blocks(_style(line_band_scale_pct=100, line_band_opacity_pct=45), ["line_band"])
    preset = EffectPreset(name="band", blocks=blocks)
    changes = apply_effect_blocks(_style(line_band_scale_pct=160), preset, ["line_band"], [])
    assert changes["line_band_scale_pct"] == 100
    assert changes["line_band_opacity_pct"] == 45


def test_invalid_band_enum_falls_back_to_defaults():
    from krok_helper.subtitle_render.domain.models import style_from_dict

    restored = style_from_dict(
        {"line_band_fill_mode": "bogus", "line_band_mid_mode": "bogus"}
    )
    assert restored.line_band_fill_mode == Style().line_band_fill_mode
    assert restored.line_band_mid_mode == Style().line_band_mid_mode

