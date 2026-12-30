from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from krok_helper.subtitle_render.domain.background import (
    IMAGE_EFFECT_PRESETS,
    IMAGE_MOTION_PRESETS,
    IMAGE_SEQUENCE_FPS_PRESETS,
    IMAGE_SEQUENCE_PRESETS,
    BackgroundMotion,
    BackgroundSource,
    ImagePlacement,
    background_sequence_frame_index,
    background_sequence_frame_path,
    infer_image_sequence_pattern,
    normalize_sequence_fps,
)


def test_image_placement_fits_before_zoom_and_offset():
    placement = ImagePlacement(scale_pct=75, offset_x_px=5, offset_y_px=-7)
    assert placement.rect(320, 180, 400, 300, cover=True) == (45, -7, 240, 180)
    assert placement.rect(320, 180, 400, 300, cover=False) == (75, 15, 180, 135)
    assert ImagePlacement.from_dict(None) == ImagePlacement()
    assert ImagePlacement.from_dict({"scale_pct": 0, "opacity_pct": -2, "offset_x_px": "invalid",
                                     "base_color": "not-a-color"}) == ImagePlacement(10, 0)
    assert ImagePlacement.from_dict({"scale_pct": 400}).scale_pct == 300
    assert ImagePlacement.from_dict({"rotation_deg": -400, "blur_px": 500, "frost_pct": 101}) == (
        ImagePlacement(rotation_deg=-180, blur_px=100, frost_pct=100)
    )
    assert ImagePlacement.from_dict({"rotation_deg": True, "blur_px": "3", "frost_pct": -1}) == ImagePlacement()


def test_background_color_defaults_and_bounds():
    assert ImagePlacement.from_dict({
        "brightness_pct": True, "contrast_pct": "0", "saturation_pct": None,
        "overlay_color": "#12345678", "gradient_color": "red", "gradient_direction": ["up"],
    }) == ImagePlacement()
    assert ImagePlacement.from_dict({
        "brightness_pct": -300, "contrast_pct": -5, "saturation_pct": 270,
        "vignette_pct": 120, "vignette_range_pct": 0, "overlay_pct": -10,
        "gradient_pct": 107, "gradient_range_pct": 500,
    }) == ImagePlacement(brightness_pct=-100, contrast_pct=0, saturation_pct=200,
                         vignette_pct=100, vignette_range_pct=1, gradient_pct=100, gradient_range_pct=100)
    inactive = ImagePlacement(gradient_direction="left", gradient_color="#1428ca", overlay_color="#ffeebb",
                              gradient_range_pct=25, vignette_range_pct=15)
    assert ImagePlacement.from_dict(inactive.to_dict()) == inactive
    assert not inactive.has_effects
    for key in ("brightness_pct", "contrast_pct", "saturation_pct", "vignette_pct", "overlay_pct", "gradient_pct"):
        assert replace(inactive, **{key: 30}).has_effects


@pytest.mark.parametrize("key", IMAGE_EFFECT_PRESETS)
def test_background_presets_replace_effects_but_keep_framing_and_save_as_values(key):
    framing = dict(scale_pct=130, offset_x_px=-20, offset_y_px=15, opacity_pct=70,
                   base_color="#123456", rotation_deg=16)
    custom = ImagePlacement(**framing, brightness_pct=-50, frost_pct=29, gradient_pct=5,
                            gradient_direction="left", overlay_color="#314159")
    assert custom.preset_key is None
    applied = custom.with_preset(key)
    assert applied == replace(IMAGE_EFFECT_PRESETS[key], **framing)
    assert applied.preset_key == key
    assert applied.with_preset("original") == ImagePlacement(**framing)
    assert applied.with_preset("dream") == custom.with_preset("dream")
    saved = applied.to_dict()
    assert "preset" not in saved and "preset_key" not in saved
    assert ImagePlacement.from_dict(saved) == applied


def test_still_and_gif_effects_are_opt_in_and_bounded():
    values = dict(bloom_pct=38, grain_pct=12, light_leak_pct=40, breath_pct=2, drift_pct=3, light_flow_pct=55)
    placement = ImagePlacement.from_dict(values)
    assert placement.animated and placement.has_atmosphere and placement.to_dict() == values
    assert ImagePlacement.from_dict({k: -10 for k in values}) == ImagePlacement()
    assert ImagePlacement.from_dict({k: True for k in values}) == ImagePlacement()
    assert ImagePlacement.from_dict({k: 300 for k in values}) == ImagePlacement(
        bloom_pct=100, grain_pct=100, light_leak_pct=100, breath_pct=12, drift_pct=10, light_flow_pct=160)
    for path in ("bg.png", "loop.GIF"):
        src = BackgroundSource(kind="image", path=path, image_placement=placement)
        assert src.has_image_animation and src.has_image_effects and src.has_timed_image
    for kind in ("video", "image_sequence", "solid"):
        src = BackgroundSource(kind=kind, image_placement=placement)
        assert not src.has_image_effects and not src.has_image_animation
    assert replace(placement, blur_px=5).for_source("image_sequence") == ImagePlacement(blur_px=5)


def test_photo_styles_and_camera_presets_combine_without_restyling_existing_projects():
    framing = ImagePlacement(scale_pct=128, offset_y_px=-20, rotation_deg=12, opacity_pct=84, base_color="#224467")
    assert IMAGE_SEQUENCE_PRESETS.keys() == IMAGE_EFFECT_PRESETS.keys()
    assert IMAGE_SEQUENCE_PRESETS.keys().isdisjoint(IMAGE_MOTION_PRESETS)
    for name, classic in IMAGE_SEQUENCE_PRESETS.items():
        original_data = classic.to_dict()
        assert ImagePlacement.from_dict(original_data).to_dict() == original_data
        sequence = framing.with_preset(name, kind="image_sequence")
        assert sequence.preset_for_source("image_sequence") == name
        assert not sequence.has_atmosphere and not sequence.animated
        assert sequence.with_preset("wander", kind="image_sequence") == sequence
        if name == "original":
            continue
        style = framing.with_preset(name)
        assert style.has_atmosphere and not style.animated
        for motion in IMAGE_MOTION_PRESETS:
            mixed = style.with_preset(motion)
            assert mixed == framing.with_preset(motion).with_preset(name)
            assert (mixed.preset_key, mixed.motion_preset_key) == (name, motion)
            assert ImagePlacement.from_dict(mixed.to_dict()) == mixed
            assert mixed.with_preset("still") == style
            assert mixed.with_preset("original") == framing
    manual = replace(framing, breath_pct=12, drift_pct=10, light_flow_pct=160)
    assert manual.motion_preset_key is None
    assert manual.with_preset("dream").with_preset("mono") == manual.with_preset("mono")
    assert manual.with_preset("mono").light_flow_pct == 160


def test_media_options_survive_project_save_and_do_not_reappear_after_reset():
    from krok_helper.subtitle_render.project.session import SubtitleProjectDocument

    solid = BackgroundMotion("snow", scenery="alpine")
    image = BackgroundSource(kind="image", path="photo.png", motion=solid)
    doc = SubtitleProjectDocument(background_source=image)
    options = dict(screen={}, selected_scheme_key="", output={})
    old = doc.to_project_data(**options)["background"]
    assert "media_motion" not in old and "image_placement" not in old
    assert image.active_motion is None
    design = image.with_motion(BackgroundMotion("maple", 70, 125, "cosmos"))
    assert design.active_motion == BackgroundMotion("maple", 70, 125)
    assert replace(design, kind="solid").active_motion == solid
    doc.background_source = replace(design, image_placement=ImagePlacement(
        165, 0, -20, 10, "#132435", -33, 14, 50, brightness_pct=-20, contrast_pct=112,
        saturation_pct=50, vignette_pct=75, vignette_range_pct=60, overlay_pct=28,
        overlay_color="#3456af", gradient_pct=45, gradient_color="#4567ba",
        gradient_direction="up", gradient_range_pct=40))
    saved = doc.to_project_data(**options)
    assert BackgroundMotion.from_dict(saved["background"]["media_motion"]) == design.active_motion
    assert ImagePlacement.from_dict(saved["background"]["image_placement"]) == doc.background_source.image_placement
    doc.remember_project_data(saved)
    doc.background_source = replace(image, image_placement=ImagePlacement(opacity_pct=20))
    changed = doc.to_project_data(**options)["background"]
    assert changed["image_placement"] == {"opacity_pct": 20}
    assert "media_motion" not in changed
    doc.background_source = image
    assert doc.to_project_data(**options)["background"] == old


def test_background_sequence_contract_resolves_frame_number(tmp_path: Path) -> None:
    source = BackgroundSource(
        kind="image_sequence",
        path=str(tmp_path / "frame_%04d.png"),
        source_fps=60,
        sequence_start_number=1,
    )

    assert background_sequence_frame_path(source, 500) == tmp_path / "frame_0031.png"
    loop = replace(source, sequence_frame_count=3)
    assert background_sequence_frame_path(loop, 500) == tmp_path / "frame_0001.png"
    assert background_sequence_frame_path(loop, 517) == tmp_path / "frame_0002.png"


@pytest.mark.parametrize(
    ("fps", "t_ms", "expected_index"),
    [
        (0.5, 1999, 0),
        (0.5, 2000, 1),
        (float(Fraction(1, 30)), 29999, 0),
        (float(Fraction(1, 30)), 30000, 1),
        (float(Fraction(1, 30)), 89999, 2),
        (23.976, 125000, 2997),
        (29.97, 10000, 299),
        (60, 500, 30),
    ],
)
def test_background_sequence_frame_index_is_exact_for_fractional_fps(
    fps: float, t_ms: int, expected_index: int
) -> None:
    source = BackgroundSource(kind="image_sequence", path="f_%04d.png", source_fps=fps)

    assert background_sequence_frame_index(source, t_ms) == expected_index


def test_background_sequence_frame_path_keeps_start_number_for_slow_fps(
    tmp_path: Path,
) -> None:
    source = BackgroundSource(
        kind="image_sequence",
        path=str(tmp_path / "frame_%04d.png"),
        source_fps=0.5,
        sequence_start_number=1,
    )

    assert background_sequence_frame_path(source, 1999) == tmp_path / "frame_0001.png"
    assert background_sequence_frame_path(source, 2000) == tmp_path / "frame_0002.png"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (24, 24),
        (24.0, 24),
        (0.5, 0.5),
        ("0.5", 0.5),
        ("23.976", 23.976),
        (59.94, 59.94),
        (float(Fraction(1, 30)), float(Fraction(1, 30))),
        (-1, 60),
        (0, 60),
        (None, 60),
        ("invalid", 60),
        (float("nan"), 60),
        (float("inf"), 60),
    ],
)
def test_normalize_sequence_fps(value: object, expected: float) -> None:
    assert normalize_sequence_fps(value) == expected


def test_normalize_sequence_fps_honors_custom_fallback() -> None:
    assert normalize_sequence_fps(None, fallback=30) == 30
    assert normalize_sequence_fps("bad", fallback=29.97) == 29.97


def test_normalize_sequence_fps_returns_int_for_whole_values() -> None:
    normalized = normalize_sequence_fps("24")

    assert normalized == 24
    assert isinstance(normalized, int)
    assert isinstance(normalize_sequence_fps(29.97), float)


def test_sequence_fps_presets_cover_slow_and_ntsc_rates() -> None:
    assert 0.5 in IMAGE_SEQUENCE_FPS_PRESETS
    assert 23.976 in IMAGE_SEQUENCE_FPS_PRESETS
    assert 29.97 in IMAGE_SEQUENCE_FPS_PRESETS
    assert 59.94 in IMAGE_SEQUENCE_FPS_PRESETS
    assert 60 in IMAGE_SEQUENCE_FPS_PRESETS
    assert 120 in IMAGE_SEQUENCE_FPS_PRESETS
    assert all(normalize_sequence_fps(fps) == fps for fps in IMAGE_SEQUENCE_FPS_PRESETS)


def test_background_sequence_contract_infers_pattern_and_start(tmp_path: Path) -> None:
    source = tmp_path / "frame_0042.png"

    assert infer_image_sequence_pattern(source) == (
        tmp_path / "frame_%04d.png",
        42,
    )


def test_models_keeps_background_compatibility_exports() -> None:
    from krok_helper.subtitle_render import models

    assert models.BackgroundSource is BackgroundSource
    assert models.Background is BackgroundSource
    assert models.background_sequence_frame_path is background_sequence_frame_path
    assert models.infer_image_sequence_pattern is infer_image_sequence_pattern
