"""可以自由摆放的可视化元件：保存、场景描述与 Skia 绘制。"""

from __future__ import annotations

import os
from dataclasses import fields, replace
from pathlib import Path

import numpy as np
import pytest

from krok_helper.errors import ProcessingError
from krok_helper.subtitle_render.domain.audio_visualizer import (
    ELEMENT_ANALYSIS,
    MODE_ELEMENTS,
    MODE_SCENE,
    AudioVisualizerConfig,
    audio_visualizer_from_dict,
    audio_visualizer_to_dict,
    new_visualizer_config,
    with_song_details,
)
from krok_helper.subtitle_render.domain.background import MOTION_KINDS, SCENERY_COLORS, BackgroundMotion, BackgroundSource
from krok_helper.subtitle_render.domain.models import Style, TimingTrack
from krok_helper.subtitle_render.domain.player_scenes import PLAYER_SCENES, player_elements, player_scene_of
from krok_helper.subtitle_render.domain.visualizer_elements import (
    COVER_SHAPES,
    PLAYER_COVERS,
    SPINNING_COVERS,
    cover_aspect,
    PROGRESS_MARKERS,
    SPECTRUM_DIRECTIONS,
    SPECTRUM_LAYOUTS,
    SPECTRUM_SHAPES,
    SPECTRUM_STYLES,
    VISUALIZER_ELEMENTS,
    CoverElement,
    ProgressElement,
    SpectrumElement,
    TitleElement,
    VisualizerElements,
    elements_from_dict,
    fitted,
    frequency_range_of,
    spectrum_style_of,
    with_spectrum_style,
)
from krok_helper.subtitle_render.engine.visualizer.cache import load_or_analyze
from krok_helper.subtitle_render.engine.visualizer.scene import (
    VisualizerScene,
    config_for_background,
    prepare_visualizer_scene,
    song_info,
)

WIDTH, HEIGHT = 480, 270
NOTHING = VisualizerElements(
    spectrum=SpectrumElement(enabled=False), progress=ProgressElement(enabled=False),
    cover=CoverElement(enabled=False), title=TitleElement(enabled=False), follow_background=False)


# --------------------------------------------------------------------------- 保存


def test_old_projects_keep_their_full_picture_and_new_ones_start_with_elements() -> None:
    saved = audio_visualizer_to_dict(AudioVisualizerConfig(enabled=True, preset="dot_wave"))
    del saved["mode"], saved["elements"]
    assert audio_visualizer_from_dict(saved).mode == MODE_SCENE
    assert new_visualizer_config().mode == MODE_ELEMENTS and not new_visualizer_config().enabled


@pytest.mark.parametrize("aspect", [16 / 9, 4 / 3, 1.0, 9 / 16, 21 / 9])
@pytest.mark.parametrize("scene", PLAYER_SCENES)
def test_player_scenes_fit_above_the_lyrics_and_save_as_editable_parts(scene, aspect):
    parts = player_elements(scene, aspect)
    assert player_scene_of(parts, aspect) == scene
    config = replace(new_visualizer_config(aspect), elements=parts, enabled=True)
    saved = audio_visualizer_to_dict(config)
    assert audio_visualizer_from_dict(saved) == config
    assert config.analysis_params() == ELEMENT_ANALYSIS
    for name in VISUALIZER_ELEMENTS:
        part = getattr(parts, name)
        if part.enabled:
            assert part.width / 2 <= part.x <= 1 - part.width / 2
            assert part.height / 2 <= part.y <= .68 - part.height / 2
    if parts.cover.enabled:
        assert parts.cover.width * aspect == pytest.approx(parts.cover.height * cover_aspect(parts.cover.shape), abs=2e-5)
    if scene == "orbit":
        assert parts.spectrum.width * aspect == pytest.approx(parts.spectrum.height, abs=2e-5)
        assert parts.spectrum.height * .62 > parts.cover.height
    if scene == "sleeve":
        assert parts == new_visualizer_config(aspect).elements
        if aspect >= 1.3:
            assert parts.cover.x + parts.cover.width / 2 < parts.title.x - parts.title.width / 2
        else:
            assert parts.cover.y + parts.cover.height / 2 < parts.title.y - parts.title.height / 2


@pytest.mark.parametrize("scene", ["hanami", "fireflies", "snow"])
def test_previous_player_layouts_still_reflow_without_gallery_cards(scene):
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle

    parts = player_elements(scene, 16 / 9)
    assert scene not in PLAYER_SCENES and player_scene_of(parts, 16 / 9) == scene
    item = PlayerStyle.capture("Earlier", AudioVisualizerConfig(elements=parts), 16 / 9)
    assert PlayerStyle.parse(item.row()).placed(9 / 16) == player_elements(scene, 9 / 16)


def test_each_player_preserves_the_roles_colors_and_audio_response():
    custom = VisualizerElements(
        title=TitleElement(scheme_name="夜色", char_role_labels=(("橙", None), ("蓝",))),
        spectrum=SpectrumElement(gain=1.7, low_hz=120., color_a="#ABCDEF", color_b="#EDCBA0"),
        progress=ProgressElement(color_played="#FF7722"), follow_background=False)
    for key in PLAYER_SCENES:
        parts = player_elements(key, base=custom)
        assert not parts.follow_background
        assert parts.title.scheme_name == "夜色" and parts.title.char_role_labels == custom.title.char_role_labels
        assert parts.spectrum.gain == 1.7 and parts.spectrum.low_hz == 120.
        assert (parts.spectrum.color_a, parts.spectrum.color_b) == ("#ABCDEF", "#EDCBA0")
        assert parts.progress.color_played == "#FF7722"
        assert player_scene_of(parts, 16 / 9) == key
        assert not player_scene_of(replace(parts, spectrum=replace(parts.spectrum, x=.23)), 16 / 9)


def test_every_element_setting_survives_saving() -> None:
    from krok_helper.subtitle_render.domain.player_title import clean_player_title

    look = clean_player_title({"font_family": "Arial", "paints": {"text": {"color": "#EE2266"}}})
    elements = VisualizerElements(
        spectrum=SpectrumElement(False, 0.1, 0.9, 0.3, 0.2, 45.0, "dot", "ring", "in", 33, 0.7, 0.2, 1.5, 0.1,
                                 "left", 100.0, 900.0, 0.8, "tall", "#010203", "#040506", 0.5, 0.4, 0.3, "#070809"),
        progress=ProgressElement(False, 0.2, 0.3, 0.6, 0.1, "star", "remaining", 0.6, "#0A0B0C", "#0D0E0F", 0.7, True),
        cover=CoverElement(True, 0.4, 0.5, 0.2, 0.3, "rounded", False, 0.6, "#101112", 0.8,
                           brightness=1.2, shadow_strength=.6, shadow_blur=37, shadow_offset=20),
        title=TitleElement(False, 0.6, 0.7, 0.5, 0.2, "right", "合唱", (("合唱", None), ()), 0.9, scene_style=look),
        follow_background=False,
    )
    defaults = VisualizerElements()
    for name in VISUALIZER_ELEMENTS:  # the sample above has to cover every field
        part, plain = getattr(elements, name), getattr(defaults, name)
        assert all(getattr(part, spec.name) != getattr(plain, spec.name) for spec in fields(part)), name
    config = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS, elements=elements)
    assert audio_visualizer_from_dict(audio_visualizer_to_dict(config)) == config.normalized()
    assert config.normalized().elements == elements


def test_damaged_element_settings_fall_back_one_by_one() -> None:
    elements = elements_from_dict({
        "spectrum": {"x": "a", "width": 99, "count": float("nan"), "shape": "cube", "color_a": "red",
                     "low_hz": 5000, "high_hz": 100, "enabled": "yes", "taper": True, "thickness": 0.8},
        "progress": 7, "title": {"align": "middle", "y": -3}, "follow_background": "no",
    })
    plain = VisualizerElements()
    assert elements.progress == plain.progress and elements.cover == plain.cover
    spectrum = elements.spectrum
    assert (spectrum.x, spectrum.count, spectrum.shape, spectrum.color_a) == (0.5, 96, "pill", plain.spectrum.color_a)
    assert spectrum.width == 1.5 and spectrum.enabled and spectrum.taper == plain.spectrum.taper
    assert spectrum.thickness == 0.8 and spectrum.high_hz == 2 * spectrum.low_hz == 10_000
    assert elements.title.align == "center" and elements.title.y == 0.0
    assert elements_from_dict(None) == plain and elements_from_dict([1]) == plain


def test_old_cover_and_out_of_range_adjustments() -> None:
    legacy = {"enabled": True, "shape": "sleeve", "opacity": .65}
    before = CoverElement(enabled=True, shape="sleeve", opacity=.65)
    assert elements_from_dict({"cover": legacy}).cover == before
    adjusted = dict(legacy, brightness=3, shadow_strength=-1, shadow_blur=float("inf"), shadow_offset=101)
    assert elements_from_dict({"cover": adjusted}).cover == replace(before, brightness=2., shadow_offset=100)


def test_song_name_is_filled_in_when_the_elements_first_show_it() -> None:
    off = new_visualizer_config()
    on = replace(off, enabled=True)
    assert with_song_details(None, on, "歌名", "歌手").song_title == "歌名"
    assert with_song_details(on, on, "歌名", "歌手") == on  # cleared by hand: stays empty
    hidden = replace(on, elements=replace(on.elements, title=TitleElement(enabled=False)))
    assert with_song_details(off, hidden, "歌名", "歌手") == hidden


# --------------------------------------------------------------------------- 样式


@pytest.mark.parametrize("key", SPECTRUM_STYLES)
def test_styles_change_the_shape_but_not_the_place(key) -> None:
    before = SpectrumElement(x=0.7, y=0.2, color_a="#123456", gain=1.7, shape="bar", count=9, layout="line")
    after = with_spectrum_style(before, SPECTRUM_STYLES[key])
    assert spectrum_style_of(after) == key and spectrum_style_of(before) == ""
    assert (after.x, after.y, after.color_a, after.gain) == (0.7, 0.2, "#123456", 1.7)
    if after.layout == "line":
        assert (after.width, after.height) == (before.width, before.height)


def test_style_colors_are_left_out_while_the_background_decides_them() -> None:
    mine = dict(SPECTRUM_STYLES["thin"], color_a="#111111", x=0.1, enabled=False)
    before = SpectrumElement(color_a="#999999")
    assert with_spectrum_style(before, mine, colors=False).color_a == "#999999"
    changed = with_spectrum_style(before, mine)
    assert changed.color_a == "#111111" and changed.x == before.x and changed.enabled


@pytest.mark.parametrize("aspect", [16 / 9, 1.0, 9 / 16])
def test_rings_stay_round_in_every_picture(aspect) -> None:
    ring = fitted(SpectrumElement(layout="ring"), aspect)
    assert ring.width * aspect == pytest.approx(ring.height, rel=1e-3) and ring.width <= 0.9


def test_frequency_choices_are_recognised() -> None:
    assert frequency_range_of(SpectrumElement()) == "all"
    assert frequency_range_of(SpectrumElement(low_hz=30.0, high_hz=250.0)) == "bass"
    assert frequency_range_of(SpectrumElement(low_hz=31.0)) == "custom"


# --------------------------------------------------------------------------- 场景描述


def _features(tmp_path: Path, frequency: float = 220.0, seconds: float = 4.0):
    """前一秒无声，然后是一个音，最后一秒又无声。"""
    rate = 48_000
    t = np.arange(int(seconds * rate)) / rate
    samples = np.where((t >= 1.0) & (t < seconds - 1.0), 0.6 * np.sin(2 * np.pi * frequency * t), 0.0)
    audio = tmp_path / f"tone-{frequency}.wav"
    audio.write_bytes(repr(frequency).encode())
    return load_or_analyze(audio, ELEMENT_ANALYSIS, decoder=lambda _path, _rate: samples.astype(np.float32),
                           cache_dir=tmp_path / "cache")


def _config(elements: VisualizerElements, **changes) -> AudioVisualizerConfig:
    return AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS, elements=elements, **changes).normalized()


def _ir(tmp_path: Path, elements: VisualizerElements, *, frequency: float = 220.0, end_ms: int | None = None,
        **changes) -> dict:
    features = _features(tmp_path, frequency)
    return VisualizerScene(_config(elements, **changes), features, 0, end_ms or features.duration_ms).to_ir()


def test_layer_settings_roundtrip_and_old_defaults(tmp_path):
    from krok_helper.subtitle_render.domain.visualizer_elements import DEFAULT_ORDER, ImageElement
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming

    old = audio_visualizer_to_dict(_config(VisualizerElements()))
    assert not {"images", "timings", "order"}.intersection(old["elements"])
    restored = audio_visualizer_from_dict(old).elements
    assert restored.order == DEFAULT_ORDER == ("title", "spectrum", "progress", "cover")
    assert restored.timing("title").fade_in_ms == 250
    assert restored.timing("progress").fade_out_ms == 350
    picture = ImageElement(path=str(tmp_path / "图.png"), rotation=-42., opacity=.5, shadow_strength=.8)
    copy = picture.copied()
    parts = restored.insert(picture, 2).insert(copy)
    parts = parts.with_timing(copy.key, LayerTiming(show_mode="custom", custom_windows=((0, 400, 0, 10),)))
    saved = audio_visualizer_to_dict(_config(parts))
    assert audio_visualizer_from_dict(saved).elements == parts
    assert parts.remove_image(copy.key) == restored.insert(picture, 2)
    saved["elements"]["order"] = ["removed", None, "progress", "progress", [], picture.key]
    saved["elements"]["images"].append(saved["elements"]["images"][0])
    fixed = audio_visualizer_from_dict(saved).elements
    assert fixed.order == ("progress", picture.key, "title", "spectrum", "cover", copy.key)
    assert len(fixed.images) == 2


def test_layer_times_follow_audio_zero_with_roll_and_clip_at_audio_end(tmp_path):
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming

    parts = VisualizerElements().with_timing("progress", LayerTiming(
        show_mode="head_tail", head_offset_ms=100, duration_ms=500, tail_duration_ms=800, tail_offset_ms=50,
        fade_in_ms=25, tail_fade_in_ms=40))
    parts = parts.with_timing("spectrum", LayerTiming(
        show_mode="custom", custom_windows=((0, 600, 0, 0), (3000, 5000, 80, 0), (5100, 5300, 0, 0))))
    ir = VisualizerScene(_config(parts), _features(tmp_path), 900, 4900).to_ir()
    assert (ir["start_ms"], ir["end_ms"]) == (900, 4900)
    progress, spectrum = ir["elements"]["layers"]
    assert [list(w.values()) for w in progress["windows"]] == [[1000, 1500, 25, 350], [4050, 4850, 40, 350]]
    assert [list(w.values()) for w in spectrum["windows"]] == [[900, 1500, 0, 0], [3900, 4900, 80, 0]]


def test_no_spectrum_setting_needs_a_new_analysis() -> None:
    plain = _config(VisualizerElements()).analysis_params()
    changed = _config(replace(NOTHING, spectrum=SpectrumElement(
        count=200, low_hz=900.0, high_hz=2000.0, smoothing=1.0, shape="area")), attack_ms=500).analysis_params()
    assert plain == changed == ELEMENT_ANALYSIS


def test_scene_lists_only_what_is_switched_on(tmp_path) -> None:
    ir = _ir(tmp_path, replace(NOTHING, spectrum=SpectrumElement()), cover_image="gone.png")
    assert ir["preset"] == "elements" and list(ir["elements"]) == ["spectrum"]
    assert "enabled" not in ir["elements"]["spectrum"]
    assert "cover_image" not in ir and "song_info" not in ir and "variant" not in ir
    with_cover = _ir(tmp_path, replace(NOTHING, cover=CoverElement(enabled=True)), cover_image="c.png")
    assert with_cover["cover_image"] == "c.png"


def test_a_missing_cover_matters_only_while_it_is_shown(tmp_path) -> None:
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")
    options = dict(start_ms=0, decoder=lambda _path, rate: np.zeros(rate, np.float32), cache_dir=tmp_path / "cache")
    assert prepare_visualizer_scene(_config(NOTHING, cover_image="gone.png"), audio, **options) is not None
    with pytest.raises(ProcessingError):
        prepare_visualizer_scene(
            _config(replace(NOTHING, cover=CoverElement(enabled=True)), cover_image="gone.png"), audio, **options)


def test_words_are_prepared_for_the_title_and_the_clock() -> None:
    names = dict(song_title="歌名", song_artist="歌手")
    assert song_info(_config(NOTHING, **names)) is None
    assert song_info(_config(replace(NOTHING, title=TitleElement()), **names))["title"] == "歌名"
    clock = song_info(_config(replace(NOTHING, progress=ProgressElement()), **names))
    assert (clock["title"], clock["artist"]) == ("", "")
    assert song_info(_config(replace(NOTHING, progress=ProgressElement(time="none")), **names)) is None


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
@pytest.mark.parametrize("kind", [kind for kind in MOTION_KINDS if kind != "none"])
def test_background_motion_is_seekable_and_needs_neither_audio_nor_lyrics(render, target, kind):
    from krok_helper.subtitle_render.engine.visualizer.scene import with_background_motion

    source = BackgroundSource(motion=BackgroundMotion(kind, 85, 125))
    scene = with_background_motion(None, source, start_ms=250, end_ms=3500)
    assert "features" not in scene
    before, still, later, after = render(scene, [249, 250, 1800, 3500], target)
    assert not _alpha(before).any() and not _alpha(after).any()
    assert _alpha(still).any() and not np.array_equal(still, later)
    assert np.array_equal(render(scene, [250], target)[0], still)
    assert not scene["background_motion"]["landscape"]


@pytest.mark.parametrize("medium", ["image", "image_sequence", "video"])
@pytest.mark.parametrize("design", [BackgroundMotion("rain"), BackgroundMotion(scenery="cosmos"),
                                   BackgroundMotion("sakura", scenery="washi")])
def test_media_keeps_the_design_dormant(medium, design):
    from krok_helper.subtitle_render.engine.visualizer.scene import with_background_motion

    source = BackgroundSource(kind=medium, motion=design)
    original = {"preset": "elements"}
    assert source.motion == design and source.active_motion is None
    assert source.with_motion(BackgroundMotion()) is source
    assert with_background_motion(None, source) is None
    assert with_background_motion(original, source) is original
    assert replace(source, kind="solid").active_motion == design


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
@pytest.mark.parametrize("scenery", SCENERY_COLORS)
def test_scenery_can_stand_still_or_mix_with_a_different_effect(render, target, scenery):
    from krok_helper.subtitle_render.engine.visualizer.scene import with_background_motion

    source = BackgroundSource(motion=BackgroundMotion(scenery=scenery))
    still = with_background_motion(None, source)
    assert still["background_motion"]["landscape"]
    first, second = render(still, [0, 2050], target)
    assert np.array_equal(first, second) and _alpha(first).any()
    mixed = with_background_motion(None, replace(source, motion=replace(source.motion, kind="rain")))
    a, b = render(mixed, [0, 2050], target)
    assert not np.array_equal(a, first) and not np.array_equal(a, b)


def test_old_hanami_effect_loads_as_a_pair_and_new_pairs_round_trip():
    from krok_helper.subtitle_render.project.store import background_payload

    legacy = BackgroundMotion.from_dict({"kind": "hanami", "density": 75, "speed": 145})
    assert legacy == BackgroundMotion("sakura", 75, 145, "hanami")
    for scenery in ("none", *SCENERY_COLORS):
        for kind in MOTION_KINDS:
            value = BackgroundMotion(kind, scenery=scenery)
            payload = background_payload(kind="solid", motion=value)
            assert BackgroundMotion.from_dict(payload.get("motion")) == value
    assert BackgroundMotion.from_dict({"scenery": [], "kind": "rain"}).kind == "rain"
    assert BackgroundMotion.from_dict({"scenery": "wetland", "kind": "new"}).scenery == "wetland"


@pytest.mark.real_skia
def test_motion_and_player_clocks_are_independent(render, tmp_path):
    from krok_helper.subtitle_render.engine.visualizer.scene import with_background_motion

    original = _ir(tmp_path, replace(NOTHING, spectrum=SpectrumElement()))
    assert with_background_motion(original, BackgroundSource()) is original
    scene = with_background_motion(original, BackgroundSource(motion=BackgroundMotion("sakura")), end_ms=1000)
    first, last = render(original, [500, 2000])
    early, late = render(scene, [500, 2000])
    assert not np.array_equal(first, early)
    assert np.array_equal(last, late) and _alpha(late).any()


def test_elements_stay_on_any_background() -> None:
    config = _config(VisualizerElements())
    assert config_for_background(config, BackgroundSource(kind="image", path="a.png")) is config


# --------------------------------------------------------------------------- 绘制


@pytest.fixture(scope="module")
def render():
    """画出给定的时刻。启动和关闭渲染器都不快，整份测试共用。"""
    path = os.environ.get("KROK_TEST_SKIA_SIDECAR")
    if not path:
        pytest.skip("Set KROK_TEST_SKIA_SIDECAR to the Skia sidecar executable")
    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess, SkiaSelection
    from test_subtitle_skia_protocol import collect

    assert Path(path).is_file()
    app = QApplication.instance() or QApplication([])
    hardware = os.environ.get("KROK_SUBTITLE_SKIA_REQUIRE_HARDWARE", "1") != "0"
    processes: dict[str, SkiaRendererProcess] = {}

    def draw(ir, times, target="raster", style=None, dpr=1):
        if target not in processes:
            processes[target] = SkiaRendererProcess(path, selection=SkiaSelection(target, "none", hardware)).__enter__()
        processes[target].configure(TimingTrack(), style or Style(), width=WIDTH, height=HEIGHT, fps=60,
                                    duration_ms=4_000, dpr=dpr, audio_visualizer=ir)
        return collect(processes[target], list(times))[0]

    yield draw
    for process in processes.values():
        process.__exit__(None, None, None)
    del app


def _alpha(frame) -> np.ndarray:
    return frame[..., 3]


def _extent(mask) -> tuple[int, int, int, int]:
    rows, columns = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    return int(columns[0]), int(rows[0]), int(columns[-1]) + 1, int(rows[-1]) + 1


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
@pytest.mark.parametrize("layout", SPECTRUM_LAYOUTS)
@pytest.mark.parametrize("shape", SPECTRUM_SHAPES)
def test_every_spectrum_moves_with_the_music_inside_its_box(render, tmp_path, shape, layout, target) -> None:
    scenes = [fitted(SpectrumElement(shape=shape, layout=layout, direction=direction, count=48, x=0.6, y=0.4,
                                     color_a="#FF0000", color_b="#FF0000", smoothing=0.2, minimum=0.0))
              for direction in SPECTRUM_DIRECTIONS]
    for spectrum in scenes:
        quiet, loud = (_alpha(frame) for frame in render(
            _ir(tmp_path, replace(NOTHING, spectrum=spectrum)), [500, 2_000], target))
        assert loud.astype(int).sum() > quiet.astype(int).sum() * 1.05
        left, top, right, bottom = _extent(loud > 32)
        slack = 4  # line widths and round ends
        assert left >= (spectrum.x - spectrum.width / 2) * WIDTH - slack
        assert right <= (spectrum.x + spectrum.width / 2) * WIDTH + slack
        assert top >= (spectrum.y - spectrum.height / 2) * HEIGHT - slack
        assert bottom <= (spectrum.y + spectrum.height / 2) * HEIGHT + slack


@pytest.mark.real_skia
def test_spectrum_paints_its_own_colors_without_lighting_up(render, tmp_path) -> None:
    spectrum = SpectrumElement(shape="bar", width=0.8, height=0.5, count=8, thickness=1.0, taper=0.0,
                               color_a="#800000", color_b="#000080", minimum=0.5)
    frame = render(_ir(tmp_path, replace(NOTHING, spectrum=spectrum)), [2_000])[0]
    solid = _alpha(frame) == 255
    assert solid.any() and frame[..., :3][solid].max() <= 129  # bars side by side never add up
    left, _top, right, _bottom = _extent(solid)
    row = frame[HEIGHT // 2]
    assert row[left + 3, 0] > 100 > row[left + 3, 2] and row[right - 4, 2] > 100 > row[right - 4, 0]


@pytest.mark.real_skia
@pytest.mark.parametrize(("bass", "side"), [("left", 0), ("right", 1)])
def test_a_low_note_stands_where_the_bass_is(render, tmp_path, bass, side) -> None:
    spectrum = SpectrumElement(bass=bass, width=1.0, height=0.6, taper=0.0, minimum=0.0, smoothing=0.0)
    alpha = _alpha(render(_ir(tmp_path, replace(NOTHING, spectrum=spectrum), frequency=80.0), [2_000])[0])
    tall = (alpha > 64).sum(axis=0)
    halves = tall[:WIDTH // 2].max(), tall[WIDTH // 2:].max()
    assert halves[side] > halves[1 - side] * 3


@pytest.mark.real_skia
def test_only_the_chosen_frequencies_are_shown(render, tmp_path) -> None:
    def height(**choice):
        spectrum = SpectrumElement(minimum=0.0, height=0.6, smoothing=0.0, **choice)
        alpha = _alpha(render(_ir(tmp_path, replace(NOTHING, spectrum=spectrum), frequency=2_000.0),
                               [2_000])[0])
        return int((alpha > 64).sum(axis=0).max())
    assert height() > 40 and height(low_hz=30.0, high_hz=250.0) < 12


@pytest.mark.real_skia
def test_smoothing_lets_the_level_fall_slowly_and_needs_no_history(render, tmp_path) -> None:
    def after_the_note(smoothing):
        spectrum = SpectrumElement(smoothing=smoothing, height=0.6, minimum=0.0)
        ir = _ir(tmp_path, replace(NOTHING, spectrum=spectrum))
        played = render(ir, [2_900, 3_000, 3_150, 3_300])
        alone = render(ir, [3_300])
        np.testing.assert_array_equal(played[-1], alone[0])
        return int((_alpha(alone[0]) > 64).sum())
    assert after_the_note(1.0) > after_the_note(0.0) * 2


@pytest.mark.real_skia
@pytest.mark.parametrize("marker", PROGRESS_MARKERS)
def test_progress_fills_up_with_the_song(render, tmp_path, marker) -> None:
    progress = ProgressElement(y=0.5, width=0.9, height=0.2, marker=marker, color_played="#FF0000",
                               color_rest="#0000FF")
    ir = _ir(tmp_path, replace(NOTHING, progress=progress))
    early, late = render(ir, [1_000, 3_000])
    red = [(frame[..., 0] > 200) & (frame[..., 2] < 60) & (frame[..., 3] > 200) for frame in (early, late)]
    assert _extent(red[1])[2] > _extent(red[0])[2] + 100
    clock = [(frame[..., 2] > 200) & (frame[..., 0] < 60) & (frame[..., 3] > 200) for frame in (early, late)]
    for side in (np.s_[:, :75], np.s_[:, -75:]):
        assert clock[0][side].sum() > 40
    assert (clock[0][:, :75] != clock[1][:, :75]).any()  # the time runs
    assert (clock[0][:, -75:] == clock[1][:, -75:]).all()  # the length does not


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_transport_icons_are_optional_and_inside_the_progress_box(render, tmp_path, target):
    progress = ProgressElement(x=.5, y=.5, width=.6, height=.21, controls=True, time="none")
    ir = _ir(tmp_path, replace(NOTHING, progress=progress))
    icons = _alpha(render(ir, [1200], target)[0])
    assert icons[141:162, 220:260].max() == 255
    assert icons[164:].max() == 0 and icons[:105].max() == 0
    del ir["elements"]["progress"]["controls"]  # Existing projects draw just the line.
    plain = _alpha(render(ir, [1200], target)[0])
    assert plain[142:, 220:260].max() == 0 and plain[133:137, 220:260].max() > 30


@pytest.mark.real_skia
def test_progress_without_times_spans_the_whole_box(render, tmp_path) -> None:
    progress = ProgressElement(y=0.5, width=0.5, height=0.1, time="none", marker="none")
    alpha = _alpha(render(_ir(tmp_path, replace(NOTHING, progress=progress)), [2_000])[0])
    left, _top, right, _bottom = _extent(alpha > 32)
    assert left == pytest.approx(WIDTH * 0.25, abs=2) and right == pytest.approx(WIDTH * 0.75, abs=2)


@pytest.fixture
def cover_file(qapp, tmp_path) -> str:
    from PyQt6.QtGui import QColor, QImage

    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(QColor("#00FF00"))
    for x in range(40):  # left half blue
        for y in range(40):
            image.setPixelColor(x, y, QColor("#0000FF"))
    assert image.save(str(tmp_path / "cover.png"))
    return str(tmp_path / "cover.png")


@pytest.mark.real_skia
@pytest.mark.parametrize("shape", ["circle", "rounded", "square"])
def test_cover_keeps_its_shape_and_only_a_circle_turns(render, tmp_path, cover_file, shape) -> None:
    cover = CoverElement(enabled=True, x=0.25, y=0.5, width=0.3, height=0.5, shape=shape, border=0.0)
    ir = _ir(tmp_path, replace(NOTHING, cover=cover), cover_image=cover_file)
    first, later = render(ir, [500, 3_500])
    left, top, right, bottom = _extent(_alpha(first) > 128)
    assert right - left == pytest.approx(HEIGHT * 0.5, abs=2) and bottom - top == pytest.approx(HEIGHT * 0.5, abs=2)
    corner = _alpha(first)[top + 2, left + 2] > 128
    assert corner == (shape == "square")
    assert (first != later).any() == (shape == "circle")


@pytest.mark.real_skia
@pytest.mark.parametrize("shape", PLAYER_COVERS)
@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_player_artwork_needs_no_file_and_accepts_a_replacement(render, tmp_path, cover_file, shape, target):
    height = min(.6, .9 * WIDTH / HEIGHT / cover_aspect(shape))
    cover = CoverElement(enabled=True, shape=shape, x=.5, y=.5, height=height,
                         width=height * cover_aspect(shape) * HEIGHT / WIDTH)
    elements = replace(NOTHING, cover=cover)
    ir = _ir(tmp_path, elements)
    assert "cover_image" not in ir
    first, later = render(ir, [600, 2140], target)
    left, top, right, bottom = _extent(_alpha(first) > 128)
    assert left == pytest.approx((1 - cover.width) * WIDTH / 2, abs=3)
    assert right == pytest.approx((1 + cover.width) * WIDTH / 2, abs=3)
    assert top == pytest.approx((1 - height) * HEIGHT / 2, abs=9)
    assert bottom == pytest.approx((1 + height) * HEIGHT / 2, abs=2)
    assert (first != later).any() == (shape in SPINNING_COVERS)
    if shape == "sleeve":  # The paper stays upright while the record turns behind it.
        assert np.array_equal(first[:, left:left + 155], later[:, left:left + 155])
    replacement = render(dict(ir, cover_image=cover_file), [600], target)[0]
    # Folds shade the printed photo on the fan. Both halves must remain visible.
    high, low = (195, 48) if shape == "fan" else (245, 5)
    for channel in (1, 2):
        visible = ((replacement[..., channel] > high) & (replacement[..., 0] < low)
                   & (replacement[..., 3 - channel] < low))
        assert visible.sum() > 100


@pytest.mark.real_skia
@pytest.mark.parametrize("shape", PLAYER_COVERS)
def test_player_can_stop_the_record_and_fade_every_layer_together(render, tmp_path, shape):
    cover = CoverElement(enabled=True, x=.5, y=.5, width=.6, height=.6, shape=shape,
                         opacity=.5, border=.3, spin=False)
    early, late = render(_ir(tmp_path, replace(NOTHING, cover=cover)), [600, 2400])
    # The amount of tape on each cassette spool tracks play position even with rotation off.
    if shape != "cassette":
        assert np.array_equal(early, late)
    assert 126 <= _alpha(early).max() <= 129


@pytest.mark.real_skia
@pytest.mark.parametrize("shape", COVER_SHAPES)
@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_shadow_follows_the_rendered_cover_silhouette(render, tmp_path, cover_file, shape, target):
    # An unblurred shadow should reproduce the whole silhouette, including rims and moving parts.
    # At a height of 120px, 60 design units move it down by exactly 18px.
    cover = CoverElement(enabled=True, x=.5, y=.5, height=120 / HEIGHT, width=120 * cover_aspect(shape) / WIDTH,
                         shape=shape, border=.3, shadow_blur=0, shadow_offset=60)

    def frame(part):
        ir = _ir(tmp_path, replace(NOTHING, cover=part), cover_image=cover_file)
        return render(ir, [1600], target)[0].astype(float)

    art = frame(cover)
    shaded = frame(replace(cover, brightness=.5, shadow_strength=.8))
    a = _alpha(art)
    expected = a + .8 * np.roll(a, 18, axis=0) * (1 - a / 255)
    assert (expected > a + 100).sum() > 100
    # Allow for subpixel antialiasing when rendering into a bounded layer.
    assert np.abs(_alpha(shaded) - expected)[expected > 0].mean() < 1
    assert np.count_nonzero((_alpha(shaded) > 100) != (expected > 100)) < 50
    opaque = a == 255
    assert np.abs(shaded[opaque, :3] - art[opaque, :3] * .5).mean() < 1


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
@pytest.mark.parametrize("layer", ["cover", "image"])
def test_shadow_uses_image_alpha_and_fades_with_the_cover(render, tmp_path, qapp, target, layer):
    from PyQt6.QtGui import QColor, QImage
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming

    # A transparent gap through the middle of the picture must remain open.
    image = QImage(120, 120, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#407090"))
    for x in range(40, 80):
        for y in range(120):
            image.setPixelColor(x, y, QColor("transparent"))
    path = tmp_path / "gap.png"
    assert image.save(str(path))
    art = dict(width=120 / WIDTH, height=120 / HEIGHT,
               brightness=1.5, shadow_strength=.8, shadow_blur=20, shadow_offset=40)
    if layer == "cover":
        cover = CoverElement(enabled=True, x=.5, y=.5, shape="square", **art)
        ir = _ir(tmp_path, replace(NOTHING, cover=cover), cover_image=str(path))
        description = ir["elements"]["cover"]
    else:
        picture = ImageElement(path=str(path), **art)
        ir = _ir(tmp_path, NOTHING.insert(picture).with_timing(picture.key, LayerTiming()))
        description = ir["elements"]["layers"][0]
    fading, full = render(ir, [175, 1600], target)
    assert tuple(full[135, 200]) == pytest.approx((96, 168, 216, 255), abs=1)
    assert _alpha(full)[:, 240].max() <= 1
    assert 180 < _alpha(full)[201, 200] <= 205
    assert 5 < _alpha(full)[211, 200] < 60
    assert np.abs(_alpha(fading) - .5 * _alpha(full)).max() <= 1
    description["opacity"] = .5
    half = render(ir, [1600], target)[0]
    assert np.array_equal(half, fading)


@pytest.mark.real_skia
def test_cover_border_hides_the_edge_of_the_picture(render, tmp_path, cover_file) -> None:
    cover = CoverElement(enabled=True, x=0.5, y=0.5, width=0.4, height=0.6, spin=False, border=1.0,
                         border_color="#FF0000")
    frame = render(_ir(tmp_path, replace(NOTHING, cover=cover), cover_image=cover_file), [2_000])[0]
    row = frame[HEIGHT // 2]
    left = int(np.flatnonzero(row[:, 3])[0])
    assert row[left:left + 8, 0].min() > 200 and row[left:left + 8, 1:3].max() < 60


@pytest.mark.real_skia
def test_song_name_is_aligned_and_never_wider_than_its_box(render, tmp_path) -> None:
    def extent(align, title):
        element = TitleElement(x=0.5, y=0.5, width=0.5, height=0.3, align=align)
        frame = render(_ir(tmp_path, replace(NOTHING, title=element), song_title=title), [2_000])[0]
        return _extent(_alpha(frame) > 64)
    left, right = extent("left", "Song"), extent("right", "Song")
    assert left[0] == pytest.approx(WIDTH * 0.25, abs=6) and right[2] == pytest.approx(WIDTH * 0.75, abs=6)
    long = extent("center", "A very long song title that cannot fit " * 3)
    assert long[0] >= WIDTH * 0.25 - 2 and long[2] <= WIDTH * 0.75 + 2


@pytest.mark.real_skia
@pytest.mark.parametrize(("element", "key", "value"), [
    ("spectrum", "shape", "cube"), ("spectrum", "paint", "rainbow"), ("progress", "marker", "cat"),
    ("cover", "shape", "oval"), ("title", "align", "top"),
])
def test_sidecar_reports_values_it_does_not_know(render, tmp_path, element, key, value) -> None:
    from krok_helper.subtitle_render.native.skia_backend import SkiaSidecarOutdatedError

    ir = _ir(tmp_path, VisualizerElements(cover=CoverElement(enabled=True)))
    if element == "title":  # Pre-role input remains readable by the sidecar.
        ir["elements"]["title"] = {"x": .5, "y": .5, "width": .4, "height": .2, "color": "#FF0000"}
    ir["elements"][element][key] = value
    with pytest.raises(SkiaSidecarOutdatedError):
        render(ir, [2_000])


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_ordered_layers_occlude_role_text_and_obey_half_open_windows(render, tmp_path, cover_file, target):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming

    title = TitleElement(y=.5, width=.4, height=.3, scheme_name="red")
    style = Style(custom_style_schemes={"red": SubtitleStyleScheme(
        base_color="#FF0000", stroke_width_px=0, font_family="Arial", font_size_px=50)})
    background = ImageElement(path=cover_file, width=1., height=1., brightness=.5)
    overlay = replace(background.copied(), width=.8, height=.8, brightness=1., rotation=180.)
    base = replace(NOTHING, title=title).insert(background, 1).insert(overlay)
    parts = base.with_timing(overlay.key, LayerTiming(
        show_mode="custom", custom_windows=((1000, 1500, 0, 0), (2000, 3000, 400, 0))))
    ir = _ir(tmp_path, parts, song_title="HH")
    before, over, end, halfway, again = render(ir, [999, 1000, 1500, 2200, 1000], target, style)
    assert (before[..., 0] > 200).any() and (end[..., 0] > 200).any()
    assert not (over[..., 0] > 30).any()  # The title is behind the image, never drawn twice.
    x, y = WIDTH // 4, HEIGHT // 2
    assert before[y, x, 2] == pytest.approx(128, abs=2) and over[y, x, 1] >= 250
    assert halfway[y, x, 1] == pytest.approx(128, abs=2)
    assert halfway[y, x, 2] == pytest.approx(64, abs=2)
    assert np.array_equal(again, over)


@pytest.mark.real_skia
def test_progress_can_cover_spectrum_without_restarting_its_clock(render, tmp_path):
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming

    progress = ProgressElement(y=.5, height=.2, width=.8, thickness=1., time="none", marker="none",
                               color_played="#FF0000", color_rest="#0000FF")
    spectrum = SpectrumElement(y=.5, width=.8, shape="bar", thickness=1., minimum=.5, paint="solid",
                               color_a="#00FF00", color_b="#00FF00")
    base = replace(NOTHING, progress=progress, spectrum=spectrum)
    ordered = replace(base, order=("progress", "spectrum", "cover", "title"))
    timed = ordered.with_timing("progress", LayerTiming(show_mode="head", head_offset_ms=2000, duration_ms=1000,
                                                      fade_in_ms=0, fade_out_ms=0))
    legacy = render(_ir(tmp_path, base), [2500])[0]
    frames = render(_ir(tmp_path, timed), [1999, 2000, 2500, 3000])
    x, y = WIDTH // 3, HEIGHT // 2
    for image in [legacy, frames[0], frames[-1]]:
        assert image[y, x, 1] > 230
    for image in frames[1:3]:
        assert image[y, x, 0] > 230
    assert np.array_equal(render(_ir(tmp_path, ordered), [2500])[0], frames[2])


@pytest.mark.real_skia
def test_preview_moves_an_element_without_compiling_the_words_again(render, tmp_path) -> None:
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming
    from krok_helper.subtitle_render.native.skia_incremental import _visualizer_update

    class Base:
        visualizer = _ir(tmp_path, VisualizerElements(), song_title="Song")
        compiled_song_info = {"compiled": True}

    moved = _ir(tmp_path, VisualizerElements(spectrum=SpectrumElement(x=0.2)), song_title="Song")
    reusable, description = _visualizer_update(Base, moved)
    assert reusable and description["song_info"]["compiled"] and description["elements"]["spectrum"]["x"] == 0.2
    renamed = _ir(tmp_path, VisualizerElements(), song_title="Other")
    assert _visualizer_update(Base, renamed) == (False, None)
    layered = VisualizerElements().with_timing("title", LayerTiming(show_mode="tail"))
    placed = _ir(tmp_path, layered, song_title="Song")
    assert _visualizer_update(Base, placed) == (False, None)  # Move the compiled title into the layer stack.
    Base.visualizer = placed
    timed = _ir(tmp_path, layered.with_timing("title", LayerTiming(show_mode="head")), song_title="Song")
    reusable, description = _visualizer_update(Base, timed)
    assert reusable and description["elements"]["layers"] == timed["elements"]["layers"]
    assert _visualizer_update(Base, moved) == (False, None)  # Undo restores the original title placement.


@pytest.mark.real_skia
def test_disabling_the_added_picture_keeps_the_same_render_as_a_legacy_project(render, tmp_path):
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement

    parts = VisualizerElements()
    layered = parts.insert(ImageElement(enabled=False, path="unavailable.png"))
    for times in ([0, 125, 250, 350, 1200], [3690, 3875, 3999]):
        legacy = render(_ir(tmp_path, parts, song_title="Song"), times)
        current = render(_ir(tmp_path, layered, song_title="Song"), times)
        for before, after in zip(legacy, current, strict=True):
            assert np.array_equal(before, after)


@pytest.mark.real_skia
@pytest.mark.parametrize("target", ["raster", "gpu"])
def test_song_uses_title_roles_and_does_not_draw_a_second_copy(render, tmp_path, target):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    style = Style(custom_style_schemes={
        name: SubtitleStyleScheme(base_color=color, stroke_width_px=0, font_family="Arial", font_size_px=50)
        for name, color in (("red", "#FF0000"), ("green", "#00FF00"))
    })
    part = TitleElement(x=.5, y=.5, width=.65, height=.35, scheme_name="red",
                        char_role_labels=((None, "green"), ()))
    ir = _ir(tmp_path, replace(NOTHING, title=part), song_title="HH", song_artist="HH")
    ir["start_ms"], ir["end_ms"] = 1000, 3000
    before, shown, after = render(ir, [500, 2000, 3500], target, style)
    assert not before[..., 3].any() and not after[..., 3].any()
    red = (shown[..., 0] > 200) & (shown[..., 1] < 30) & (shown[..., 3] > 150)
    green = (shown[..., 1] > 200) & (shown[..., 0] < 30) & (shown[..., 3] > 150)
    assert red[:HEIGHT//2, :WIDTH//2].any() and green[:HEIGHT//2, WIDTH//2:].any()
    assert red[HEIGHT//2 + 10:].any() and not green[HEIGHT//2 + 10:].any()


@pytest.mark.real_skia
def test_shared_scene_preserves_the_title_without_replacing_destination_roles(render, tmp_path):
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle
    from krok_helper.subtitle_render.domain.audio_visualizer import audio_visualizer_from_dict, audio_visualizer_to_dict
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    old = Style(custom_style_schemes={
        "lead": SubtitleStyleScheme(font_family="Arial", font_size_px=50, stroke_width_px=0, base_color="#FF0000")
    })
    new = Style(custom_style_schemes={
        "lead": SubtitleStyleScheme(font_family="Arial", font_size_px=40, stroke_width_px=2, base_color="#00FF00")
    })
    source = _config(replace(NOTHING, title=TitleElement(scheme_name="lead")), song_title="old")
    item = PlayerStyle.capture("Layout", source, 16 / 9, old)
    path = tmp_path / "scene.json"
    path.write_bytes(item.encode())
    restored = PlayerStyle.load_file(path).apply(_config(NOTHING, song_title="Hi"), 16 / 9, new)
    assert not restored.elements.title.scheme_name and restored.elements.title.scene_style
    assert new.custom_style_schemes["lead"].base_color == "#00FF00"
    assert restored == audio_visualizer_from_dict(audio_visualizer_to_dict(restored))
    before = render(_ir(tmp_path, source.elements, song_title="Hi"), [1500], style=old)[0]
    after = render(_ir(tmp_path, restored.elements, song_title="Hi"), [1500], style=new)[0]
    assert _alpha(before).any() and np.array_equal(before, after)


def test_song_roles_follow_text_rename_delete_and_project_round_trip():
    from krok_helper.subtitle_render.domain.audio_visualizer import remap_song_roles, with_edited_song

    part = TitleElement(scheme_name="A", char_role_labels=(("B", None), ("A",)))
    old = _config(replace(NOTHING, title=part), song_title="AB", song_artist="C")
    edited = with_edited_song(old, replace(old, song_title="1AB", song_artist="CD"))
    assert edited.elements.title.char_role_labels == ((None, "B", None), ("A", "A"))
    updated = remap_song_roles(edited, {"A": "C", "B": None})
    assert updated.elements.title.scheme_name == "C"
    assert updated.elements.title.char_role_labels == ((None, None, None), ("C", "C"))
    assert audio_visualizer_from_dict(audio_visualizer_to_dict(updated)) == updated


@pytest.mark.real_skia
def test_song_box_position_scales_with_the_preview(render, tmp_path):
    title = TitleElement(x=.65, y=.35, width=.5, height=.14)
    scene = _ir(tmp_path, replace(NOTHING, title=title), song_title="Example", song_artist="AB")
    for dpr in (.5, 1, 2):
        frame = render(scene, [2000], dpr=dpr)[0]
        left, top, right, bottom = _extent(_alpha(frame) > 64)
        assert (top + bottom) / 2 == pytest.approx(HEIGHT * title.y * dpr, abs=4 * dpr)
        assert (left + right) / 2 == pytest.approx(WIDTH * title.x * dpr, abs=4 * dpr)


@pytest.mark.real_skia
def test_artist_only_compiles_in_a_worker_and_drops_with_the_visualizer(qapp, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.engine.visualizer.song_info import iter_prepare_song_info
    from krok_helper.subtitle_render.native.skia_font_preparation import iter_prepare_skia_fallbacks
    from krok_helper.subtitle_render.native.skia_incremental import SkiaSceneCompiler
    from krok_helper.subtitle_render.native.skia_scene import prepare_skia_scene_ir

    binary = os.environ.get("KROK_TEST_SKIA_SIDECAR")
    if not binary:
        pytest.skip("Set KROK_TEST_SKIA_SIDECAR to the Skia sidecar executable")
    track = TimingTrack()
    style = Style(custom_style_schemes={"solo": SubtitleStyleScheme(font_family="Georgia", base_color="#FF0000")})
    part = TitleElement(char_role_labels=((), ("solo", None)))
    ir = _ir(tmp_path, VisualizerElements(title=part), song_artist="A歌")
    list(iter_prepare_skia_fallbacks(track, style))
    list(iter_prepare_song_info(ir["song_info"], style))
    compiler = SkiaSceneCompiler()
    with ThreadPoolExecutor(1) as pool:
        def prepare(scene):
            return pool.submit(compiler.prepare, track, style, executable=binary, full_compile=prepare_skia_scene_ir,
                               width=WIDTH, height=HEIGHT, duration_ms=4000, fps=60, audio_visualizer=scene).result()

        built = prepare(ir)
        title, = built["skia_titles"]
        assert title["placement"] and title["source"]["track"]["lines"][0]["chars"][0]["text"] == "A"
        assert not built["audio_visualizer"]["song_info"]["artist"]
        compiler.accept(built["skia_resource_id"])
        removed = prepare(None)
        assert not removed.get("skia_update") and not removed.get("skia_titles")
