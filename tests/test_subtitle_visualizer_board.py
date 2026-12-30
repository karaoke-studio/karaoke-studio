"""背景/音频页的音频可视化视图：画布、设置、跟随背景的颜色、撤销。"""
from __future__ import annotations

from collections import deque
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent
from PyQt6.QtTest import QTest

from krok_helper.subtitle_render.domain.audio_visualizer import MODE_ELEMENTS, MODE_SCENE, AudioVisualizerConfig
from krok_helper.subtitle_render.domain.models import BackgroundSource
from krok_helper.subtitle_render.domain.player_scenes import PLAYER_SCENES, player_scene_of
from krok_helper.subtitle_render.domain.visualizer_elements import (
    SPECTRUM_STYLES, SpectrumElement, VisualizerElements, spectrum_style_of,
)
from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.frontend.properties.titles.board import TitleContext
from krok_helper.subtitle_render.frontend.properties.visualizer.canvas import ElementCanvas, snap
from krok_helper.subtitle_render.frontend.properties.visualizer.clips import PictureLine, element_clip, style_clip
from krok_helper.subtitle_render.frontend.properties.visualizer.colors import background_hues, follow_background, frame_pixels

_LEFT, _NONE = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier


def _mouse(widget, kind, point, modifiers=_NONE) -> None:
    button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else _LEFT
    buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else _LEFT
    event = QMouseEvent(kind, QPointF(point), QPointF(widget.mapToGlobal(QPointF(point))), button, buttons, modifiers)
    getattr(widget, {QEvent.Type.MouseButtonPress: "mousePressEvent", QEvent.Type.MouseMove: "mouseMoveEvent",
                     QEvent.Type.MouseButtonRelease: "mouseReleaseEvent"}[kind])(event)


def _pull(canvas, start, *points, modifiers=_NONE, release=True) -> None:
    _mouse(canvas, QEvent.Type.MouseButtonPress, start)
    for point in points:
        _mouse(canvas, QEvent.Type.MouseMove, point, modifiers)
    if release:
        _mouse(canvas, QEvent.Type.MouseButtonRelease, points[-1], modifiers)


@pytest.fixture
def canvas(qapp):
    widget = ElementCanvas()
    widget.resize(960, 540)  # Half of the output size.
    widget.show_elements("spectrum", VisualizerElements())
    changes = []
    widget.changed.connect(lambda name, values, final: changes.append((name, values, final)))
    yield widget, changes
    widget.deleteLater()


def _at(canvas, name, across=0, down=0) -> QPointF:
    rect, scale = canvas.screen()
    return rect.topLeft() + canvas.frame(name).corner(across, down) * scale


def test_dragging_moves_the_element_and_reports_the_end_once(canvas) -> None:
    widget, changes = canvas
    start = _at(widget, "spectrum")
    _pull(widget, start, start + QPointF(60, 20), start + QPointF(100, -90), modifiers=Qt.KeyboardModifier.AltModifier)
    assert [final for _name, _values, final in changes] == [False, False, True]
    values = changes[-1][1]
    assert values["x"] == pytest.approx(.5 + 200 / 1920) and values["y"] == pytest.approx(.5 - 180 / 1080)
    before = VisualizerElements().spectrum
    assert values["width"] == pytest.approx(before.width) and values["height"] == pytest.approx(before.height)


def test_a_click_is_not_a_change(canvas) -> None:
    widget, changes = canvas
    start = _at(widget, "spectrum")
    _pull(widget, start, start + QPointF(1, 1))
    assert changes == []


def test_clicking_another_element_picks_it(canvas) -> None:
    widget, _changes = canvas
    picked = []
    widget.picked.connect(picked.append)
    _pull(widget, _at(widget, "progress"), _at(widget, "progress"))
    assert picked == ["progress"]


@pytest.mark.parametrize("angle", (0, 30))
def test_a_corner_resizes_against_the_opposite_corner(canvas, angle) -> None:
    widget, changes = canvas
    elements = VisualizerElements()
    widget.show_elements("spectrum", replace(elements, spectrum=replace(elements.spectrum, rotation=float(angle))))
    fixed = widget.frame("spectrum").corner(-1, -1)
    corner = _at(widget, "spectrum", 1, 1)
    _pull(widget, corner, corner + QPointF(40, 30))
    values = changes[-1][1]
    widget.show_elements("spectrum", replace(elements, spectrum=replace(
        elements.spectrum, rotation=float(angle), **values)))
    after = widget.frame("spectrum")
    assert (after.corner(-1, -1) - fixed).manhattanLength() < .01
    assert values["width"] > elements.spectrum.width


def test_rings_keep_their_shape(canvas) -> None:
    widget, changes = canvas
    elements = VisualizerElements()
    ring = replace(elements.spectrum, layout="ring", width=.2025, height=.36)
    widget.show_elements("spectrum", replace(elements, spectrum=ring))
    corner = _at(widget, "spectrum", 1, 1)
    _pull(widget, corner, corner + QPointF(90, 10))
    values = changes[-1][1]
    assert values["width"] > ring.width
    assert values["width"] / values["height"] == pytest.approx(ring.width / ring.height)


def test_escape_gives_up_a_drag(canvas) -> None:
    widget, changes = canvas
    start = _at(widget, "spectrum")
    _pull(widget, start, start + QPointF(80, 0), release=False)
    widget.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, _NONE))
    _mouse(widget, QEvent.Type.MouseButtonRelease, start + QPointF(80, 0))
    assert changes[-1][2] is False and changes[-1][1]["x"] == .5
    assert widget.frame("spectrum").center.x() == 960


def test_arrow_keys_move_by_pixels(canvas) -> None:
    widget, changes = canvas
    widget.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, _NONE))
    widget.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.ShiftModifier))
    assert changes[0][1]["x"] == pytest.approx(.5 + 1 / 1920) and changes[0][2]
    assert changes[1][1]["y"] == pytest.approx(.5 - 10 / 1080)


def test_dragging_snaps_to_the_middle_and_to_other_elements() -> None:
    box, size = QRectF(900, 700, 100, 40), (1920, 1080)
    dx, dy, x, y = snap(box, 6, 3, size, [], 14)
    assert (dx, x) == (10, 960) and (dy, y) == (3, None)
    dx, _dy, x, _y = snap(box, 300, 0, size, [QRectF(1205, 100, 50, 50)], 14)
    assert dx == 305 and x == 1205


# ---------------------------------------------------------------------- colors


def _image(color: str) -> QImage:
    image = QImage(320, 180, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return image


def _luminance(color) -> float:
    def linear(value):
        return value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4
    color = QColor(color)
    return .2126 * linear(color.redF()) + .7152 * linear(color.greenF()) + .0722 * linear(color.blueF())


def _contrast(first, second) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + .05) / (low + .05)


@pytest.mark.parametrize("background", ("#F6EFE4", "#101420", "#808080", "#D8475E", "#2B6CB0", "#FFFFFF", "#000000"))
def test_colors_can_be_told_from_any_background(background) -> None:
    pixels = frame_pixels((1920, 1080), QColor(background), None)
    elements = follow_background(VisualizerElements(), pixels)
    for color in (elements.spectrum.color_a, elements.spectrum.color_b, elements.progress.color_played,
                  elements.progress.color_rest):
        assert _contrast(color, background) >= 2.5, color
    assert elements == follow_background(elements, pixels)  # Following twice changes nothing.


def test_colors_take_the_hues_of_the_background() -> None:
    image = _image("#F4EFE8")
    for x in range(60):
        for y in range(180):
            image.setPixelColor(x, y, QColor("#C43A52"))
            image.setPixelColor(319 - x, y, QColor("#6A4BC0"))
    pixels = frame_pixels((1920, 1080), QColor("black"), image, True)
    hues = sorted(background_hues(pixels))
    assert any(abs(hue - 254) < 25 for hue in hues) and any(min(hue, 360 - hue) < 25 for hue in hues)


# ---------------------------------------------------------------------- pictures


def test_moving_an_element_needs_no_new_picture() -> None:
    from krok_helper.subtitle_render.domain.models import Style

    config = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS)
    moved = replace(config, elements=replace(config.elements, spectrum=replace(config.elements.spectrum, x=.3)))
    wider = replace(config, elements=replace(config.elements, spectrum=replace(config.elements.spectrum, width=.6)))
    first, second, third = (element_clip(value, "spectrum", Style(), (1920, 1080), 640, 200_000)[0]
                            for value in (config, moved, wider))
    assert first == second != third


def test_style_pictures_do_not_depend_on_what_a_style_sets() -> None:
    spectrum = SpectrumElement()
    values = SPECTRUM_STYLES["segment"]
    first = style_clip(spectrum, values, colors=False)[0]
    assert first == style_clip(replace(spectrum, count=20, x=.2, width=.9), values, colors=False)[0]
    assert first != style_clip(replace(spectrum, color_a="#00FF00"), values, colors=False)[0]


def test_pictures_are_asked_for_one_after_another(qapp) -> None:
    from PyQt6.QtCore import QObject, pyqtSignal

    class Slot(QObject):
        settled = pyqtSignal()

        def __init__(self):
            super().__init__()
            self.key, self.loading, self.ready = None, False, False

        active = property(lambda self: self.ready or self.loading)

        def show(self, key, _build):
            self.key, self.loading, self.ready = key, True, False

        def finish(self, ready=True):
            self.loading, self.ready = False, ready
            self.settled.emit()

    owner = QObject()
    line, slots, shown = PictureLine(owner), [Slot(), Slot(), Slot()], []
    for slot in slots:
        line.serve(slot)
    line.ask((slot, index, None, lambda index=index: shown.append(index)) for index, slot in enumerate(slots))
    assert [slot.loading for slot in slots] == [True, False, False]
    slots[0].finish()
    assert [slot.loading for slot in slots] == [False, True, False] and shown == [0]
    slots[1].finish(ready=False)  # A failed picture does not hold up the others.
    slots[2].finish()
    assert shown == [0, 2] and not line.busy
    line.ask([(slots[0], 0, None, lambda: shown.append("again"))])
    assert shown == [0, 2]  # Already there.


# ---------------------------------------------------------------------- the page


@pytest.fixture
def page(qapp):
    panel = PropertyPanel()
    source = SimpleNamespace(value=BackgroundSource(kind="solid", color="#F4EFE8"))
    panel.set_visualizer_context_provider(lambda: TitleContext(
        duration_ms=200_000, playhead_ms=30_000, background=source.value))
    panel.set_audio_state("song.flac")
    panel.resize(520, 900)
    panel.show()
    panel.setCurrentIndex(property_page_index("background"))
    panel._background_views.show_view("visualizer")
    qapp.processEvents()
    board, edits, recolored = panel._visualizer_board, [], []
    board.edited.connect(edits.append)
    board.recolored.connect(recolored.append)
    yield SimpleNamespace(panel=panel, board=board, edits=edits, recolored=recolored, background=source)
    panel.close()
    panel.deleteLater()


def test_the_page_starts_with_the_media_and_keeps_the_visualizer_apart(qapp) -> None:
    panel = PropertyPanel()
    try:
        views = panel._background_views
        assert views.current() == "media"
        assert views._pages["media"].isVisibleTo(views) and not views._pages["visualizer"].isVisibleTo(views)
    finally:
        panel.deleteLater()


def test_styling_a_disabled_visualizer_previews_the_current_background(page) -> None:
    board = page.board
    board._draw()
    entry = board.styles.cards[0].entry
    preview = board.styles._pictures(entry)[0]
    assert not board.config.enabled and not page.edits and not page.recolored
    board.styles.cards[0].click()
    board._draw()
    assert board.styles._pictures(entry)[0] == preview
    board.select("cover")
    board.enabled.click()
    board.styles.cards[0].click()
    assert board.current == "spectrum"


def test_short_sound_uses_its_own_length_in_the_progress_preview():
    from krok_helper.subtitle_render.domain.models import Style

    config = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS)
    _, build = element_clip(config, "progress", Style(), (1920, 1080), 640, 12_000)
    clip = build()
    assert clip.duration_ms == 12_000 and clip.times_ms == (4200,)


def test_choosing_a_style_switches_the_visualizer_on(page) -> None:
    board = page.board
    assert not board.config.enabled and not board.stage.isVisible() and board.styles.isVisible()
    card = next(card for card in board.styles.cards if card.entry.key == "ring")
    card.click()
    assert len(page.edits) == 1 and board.config.enabled and board.config.mode == MODE_ELEMENTS
    spectrum = board.elements.spectrum
    assert spectrum_style_of(spectrum) == "ring" and card.isChecked()
    assert spectrum.width * 1920 == pytest.approx(spectrum.height * 1080)
    assert board.stage.isVisible() and board.settings["spectrum"].isVisible()


def _settle(qapp) -> None:
    for _ in range(4):
        qapp.processEvents()


def test_a_wide_page_puts_the_settings_beside_the_canvas(page, qapp) -> None:
    board, panel, views = page.board, page.panel, page.panel._background_views
    board.enabled.click()
    panel.resize(964, 575)
    _settle(qapp)
    view, canvas = board._scroll_area().viewport(), board.stage.canvas
    settings = board.settings["spectrum"]

    def left(widget) -> int:
        return widget.mapTo(board, widget.rect().topLeft()).x()

    assert left(settings) >= left(board.stage) + board.stage.width()
    assert left(board.players) == left(board.stage) and board.players.strip.isVisible()
    assert canvas.height() <= view.height() * .65 and canvas.width() / canvas.height() == pytest.approx(16 / 9, abs=.02)
    # The switch shares the row of the views and lines up with the settings.
    assert views._tools.y() == views.pills.y()
    assert board.enabled.mapTo(views, board.enabled.rect().topLeft()).x() == board.mapTo(
        views, board.rect().topLeft()).x() + left(settings)

    bar = board._scroll_area().verticalScrollBar()
    bar.setValue(bar.maximum())
    assert board.stage.mapTo(view, board.stage.rect().topLeft()).y() == 0
    assert board.stage.height() == board._stage_slot.height()
    views.show_view("media")
    assert not board.enabled.isVisible()


def test_a_narrow_page_keeps_the_canvas_low_above_the_settings(page, qapp) -> None:
    board, panel = page.board, page.panel
    board.enabled.click()
    panel.resize(690, 575)
    _settle(qapp)
    view, stage = board._scroll_area().viewport(), board.stage
    assert board.settings["spectrum"].mapTo(board, stage.rect().topLeft()).y() > stage.geometry().bottom()
    assert not board.players.strip.isVisible()
    assert stage.canvas.height() <= round(view.height() * .4)
    bar = board._scroll_area().verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    assert stage.mapTo(view, stage.rect().topLeft()).y() == 0
    assert view.height() - stage.height() >= 150  # Enough of the settings stays in sight.


def test_closing_the_scenes_is_remembered_when_the_width_changes(page, qapp) -> None:
    board, panel = page.board, page.panel
    board.enabled.click()
    panel.resize(964, 700)
    _settle(qapp)
    assert board.players.strip.isVisible()
    board.players.toggle.click()
    assert not board.players.strip.isVisible()
    for width in (600, 964):
        panel.resize(width, 700)
        _settle(qapp)
        assert board.elements_view.beside == (width == 964) and not board.players.strip.isVisible()


def test_the_larger_window_borrows_the_board_and_hands_it_back(page, qapp) -> None:
    board, panel, views = page.board, page.panel, page.panel._background_views
    board.enabled.click()
    panel.resize(964, 575)
    _settle(qapp)
    canvas, kept, asked = board.stage.canvas, board.config, []
    panel.undoRequested.connect(lambda: asked.append("undo"))
    on_page = canvas.size()
    board.stage.expand.click()
    editor = panel._visualizer_editor
    editor.resize(1280, 800)
    _settle(qapp)
    assert board.window() is editor and board.isVisible() and not board.stage.expand.isVisible()
    assert canvas.width() > on_page.width() and board.elements_view.beside
    assert editor.return_button.window() is panel.window() and editor.return_button.isVisible()
    editor.undoRequested.emit()
    assert asked == ["undo"]

    # The canvas follows the scroll bar of the window, and another view of the page leaves it alone.
    view, bar = board._scroll_area().viewport(), board._scroll_area().verticalScrollBar()
    editor.resize(900, 420)
    _settle(qapp)
    assert bar.maximum() > 0 and view.window() is editor
    bar.setValue(bar.maximum())
    assert board.stage.mapTo(view, board.stage.rect().topLeft()).y() == 0
    views.show_view("media")
    assert board.isVisible()
    views.show_view("visualizer")

    editor.return_button.click()
    _settle(qapp)
    assert panel._visualizer_editor is None and board.config is kept
    assert board.window() is panel.window() and board.isVisible() and board.stage.expand.isVisible()
    assert canvas.size() == on_page and board._watched_area is board._scroll_area()


@pytest.mark.parametrize("leave", ["off", "scene", "project", "audio"])
def test_the_larger_window_closes_when_there_is_nothing_to_place(page, qapp, leave) -> None:
    board, panel = page.board, page.panel
    board.enabled.click()
    board.stage.expand.click()
    _settle(qapp)
    assert board.window() is panel._visualizer_editor
    if leave == "off":
        board.enabled.click()
    elif leave == "scene":
        board.mode.changed.emit(MODE_SCENE)
    elif leave == "project":
        panel.set_project_generation(10)
    else:
        board.audioRequested.emit()
    _settle(qapp)
    assert panel._visualizer_editor is None and board.window() is panel.window()


def test_player_gallery_applies_one_edit_and_matches_the_thumbnail(page):
    board, panel = page.board, page.panel
    panel.set_output_size(1080, 1920)
    gallery = board.players
    assert not board.config.enabled and gallery.strip.isVisible()
    assert [card.entry.key for card in gallery.strip.cards] == list(PLAYER_SCENES)
    assert player_scene_of(board.elements, 9 / 16) == "sleeve"
    board._draw()
    card = gallery.strip.cards[2]
    _, build = gallery.strip._pictures(card.entry)
    shown = build().audio_visualizer
    assert not page.edits and not page.recolored
    card.click()
    assert len(page.edits) == 1 and not gallery.strip.isVisible()
    assert board.config.enabled and board.config.song_title == board.config.song_artist == ""
    assert player_scene_of(board.elements, 9 / 16) == "tape"
    assert shown["elements"]["cover"]["shape"] == board.elements.cover.shape == "cassette"
    assert shown["elements"]["spectrum"]["color_a"] == board.elements.spectrum.color_a
    gallery.forward.click()
    assert player_scene_of(board.elements, 9 / 16) == "postcard"
    gallery.back.click()
    assert player_scene_of(board.elements, 9 / 16) == "tape"
    gallery.toggle.click()
    assert gallery.strip.isVisible() and card.isChecked()
    assert len(page.edits) == 3
    board._edit_element("title", {"x": .42})
    assert not any(item.isChecked() for item in gallery.strip.cards)


@pytest.mark.parametrize("key,shape,ink", [
    ("reel", "reel", "#FFF2D8"),
    ("arcade", "arcade", "#FAE7FF"),
    ("fan", "fan", "#FFE4CD"),
])
def test_theme_card_uses_current_backdrop_and_keeps_song_details(page, key, shape, ink):
    from krok_helper.subtitle_render.domain.background import BackgroundMotion
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle
    from krok_helper.subtitle_render.domain.models import Style

    board = page.board
    board._edit(song_title="Song", song_artist="Artist", cover_image="cover.png")
    board._edit_element("title", {"char_role_labels": (("role",),)})
    board._draw()
    card = next(card for card in board.players.strip.cards if card.entry.key == key)
    assert card.backdrop.toImage().pixelColor(0, 0).name() == page.background.value.color.lower()
    _, build = board._player_picture(card.entry)
    picture = build().audio_visualizer
    assert "background_motion" not in picture
    assert picture["elements"]["cover"]["shape"] == shape
    page.background.value = BackgroundSource(motion=BackgroundMotion("rain", scenery="city"))
    board.background_changed()
    _, themed = board._player_picture(card.entry)
    background = themed().audio_visualizer["background_motion"]
    assert background["scenery"] == "city" and background["kind"] == "rain"
    page.edits.clear()
    card.click()
    config = board.config
    assert page.edits == [config] and card.isChecked()
    assert (config.song_title, config.song_artist, config.cover_image) == ("Song", "Artist", "cover.png")
    assert config.elements.title.char_role_labels == (("role",),)
    assert config.elements.title.scene_style["paints"]["text"]["color"] == ink
    assert themed().audio_visualizer["elements"]["spectrum"]["color_a"] == config.elements.spectrum.color_a
    portable = PlayerStyle.capture("Mix", config, 16 / 9, Style())
    assert PlayerStyle.parse(portable.row()) == portable
    assert player_scene_of(portable.placed(9 / 16), 9 / 16) == key
    board._edit_element("progress", {"y": .82})
    assert not card.isChecked()


def test_custom_layout_is_preserved_across_modes_and_loaded_as_saved(page):
    board = page.board
    legacy = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS)
    board.set_config(legacy)
    board.mode.changed.emit(MODE_SCENE)
    board.mode.changed.emit(MODE_ELEMENTS)
    # The old layout stays in place. Its automatic colors still follow the background.
    pixels = frame_pixels((1920, 1080), page.background.value.color)
    assert board.config == replace(legacy, elements=follow_background(legacy.elements, pixels))
    board.set_config(None)
    board.enabled.click()
    board._edit_element("progress", {"y": .76, "color_played": "#112233"})
    board._edit_element("cover", {"shape": "rounded", "enabled": False})
    custom = board.config
    board.mode.changed.emit(MODE_SCENE)
    board.mode.changed.emit(MODE_ELEMENTS)
    assert board.config == custom
    page.edits.clear()
    board.set_config(None)
    board.set_config(custom)
    assert board.config == custom and not page.edits
    assert board.players.note.text() == "自定义布局"


def test_cover_selector_uses_the_artwork_ratio_and_shows_the_picked_file(page, monkeypatch):
    from krok_helper import localization

    board = page.board
    board._edit(enabled=True, song_title="AB", song_artist="CD", cover_image="角色.png")
    board.select("cover")
    settings = board.settings["cover"]
    settings.shape.setCurrentIndex(settings.shape.findData("cassette"))
    cover = board.elements.cover
    assert cover.shape == "cassette" and cover.width * 1920 == pytest.approx(cover.height * 1080 * 1.58, abs=.02)
    board._reset_size()
    cover = board.elements.cover
    assert cover.width * 1920 == pytest.approx(cover.height * 1080 * 1.58, abs=.02)
    board.players.select_group("device")
    board.players.back.click()
    assert board.config.cover_image == "角色.png" and settings.file.text() == "角色.png"
    assert board.config.song_title == "AB" and board.config.song_artist == "CD"
    page.edits.clear()
    for language in ("en_US", "ja_JP", "zh_CN"):
        catalog = None if language == "zh_CN" else localization.load_catalog(language)
        monkeypatch.setattr(localization, "_catalog", catalog)
        localization.refresh_bound_text(page.panel)
        assert settings.file.text() == "角色.png" and settings.shape.currentData() == "arcade"
        assert board.players.groups.current() == "device"
    assert not page.edits
    settings.remove.click()
    assert board.config.cover_image == "" and settings.file.text() == "使用内置图案"


def test_cover_adjustments_preview_and_commit_with_translated_controls(page, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.controls.inputs import CanvasSliderSpinBox

    board = page.board
    board.enabled.click()
    board.select("cover")
    section = board.settings["cover"]
    sliders = {s.accessibleName(): s for s in section.findChildren(CanvasSliderSpinBox)}
    brightness, strength = sliders["封面明度"], sliders["阴影强度"]
    blur, offset = sliders["阴影模糊"], sliders["阴影偏移"]
    assert [s.value() for s in (brightness, strength, blur, offset)] == [100, 0, 25, 8]
    assert brightness.slider_range() == (0, 200)
    assert all(s.slider_range() == (0, 100) for s in (strength, blur, offset))
    assert brightness.isVisible() and strength.isVisible() and not blur.isVisible()
    section.more.button.click()
    assert blur.isVisible() and offset.isVisible()
    page.edits.clear()
    strength.dragged.emit(40)
    assert board.stage.canvas.parts["cover"].shadow_strength == .4 and not page.edits
    for slider, value in zip((strength, brightness, blur, offset), (55, 85, 32, 17)):
        slider.setValue(value)
    cover = board.elements.cover
    assert len(page.edits) == 4
    assert (cover.brightness, cover.opacity, cover.shadow_strength, cover.shadow_blur, cover.shadow_offset) == (
        .85, 1., .55, 32, 17)
    for language, label in (("en_US", "Shadow strength"), ("ja_JP", "影の濃さ"), ("zh_CN", "阴影强度")):
        catalog = None if language == "zh_CN" else localization.load_catalog(language)
        monkeypatch.setattr(localization, "_catalog", catalog)
        localization.refresh_bound_text(page.panel)
        assert strength.accessibleName() == label
        assert board.elements.cover == cover and len(page.edits) == 4


def test_cover_clip_keeps_shadow_in_frame_and_rotates_cutouts():
    from krok_helper.subtitle_render.domain.audio_visualizer import new_visualizer_config
    from krok_helper.subtitle_render.domain.models import Style
    from krok_helper.subtitle_render.frontend.properties.visualizer.clips import cover_period

    config = new_visualizer_config()
    part = replace(config.elements.cover, shape="circle", x=.3, y=.4, width=.45, height=.8, spin=True,
                   brightness=.85, shadow_strength=.6, shadow_blur=35, shadow_offset=60)
    config = replace(config, elements=replace(config.elements, cover=part), cover_image="art.png")
    key, build = element_clip(config, "cover", Style(), (1920, 1080), 640, 200_000)
    clip = build()
    shown = clip.audio_visualizer["elements"]["cover"]
    assert (shown["x"], shown["y"]) == (.3, .4)
    assert (shown["brightness"], shown["shadow_strength"], shown["shadow_blur"], shown["shadow_offset"]) == (
        .85, .6, 35, 60)
    assert cover_period(part) == 18_000 and len(clip.times_ms) > 1
    changed = replace(config, elements=replace(config.elements, cover=replace(part, shadow_blur=30)))
    assert element_clip(changed, "cover", Style(), (1920, 1080), 640, 200_000)[0] != key


def test_transport_toggle_keeps_the_track_at_the_same_height_and_position(page):
    board = page.board
    board.enabled.click()
    board.select("progress")
    original = board.elements.progress
    assert original.controls
    board.settings["progress"].changed.emit({"controls": False}, True)
    plain = board.elements.progress
    assert plain.y == pytest.approx(original.y - original.height / 3)
    assert plain.height == pytest.approx(original.height / 3)
    board.settings["progress"].changed.emit({"controls": True}, True)
    assert board.elements.progress == original


def test_each_element_has_its_own_switch_and_settings(page) -> None:
    board = page.board
    board.enabled.click()
    assert board.elements.cover.enabled and board.elements.cover.shape == "sleeve"
    board.tabs.tabs["cover"].switch.click()
    assert not board.elements.cover.enabled
    board.tabs.tabs["cover"].switch.click()
    assert board.elements.cover.enabled and board.current == "cover"
    assert board.settings["cover"].isVisible() and not board.settings["spectrum"].isVisible()
    assert not board.style_card.isVisible()
    board.tabs.tabs["spectrum"].clicked.emit()
    assert board.settings["spectrum"].isVisible() and board.elements.cover.enabled


def test_transparent_areas_of_overlay_leave_underlying_layers_editable(canvas):
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement
    from krok_helper.subtitle_render.frontend.properties.visualizer.canvas import Picture

    widget, _ = canvas
    image = ImageElement(path="logo.png", width=.5, height=.5, rotation=180.)
    widget.show_elements(image.key, VisualizerElements().insert(image))
    frame = QImage(40, 20, QImage.Format.Format_ARGB32)
    frame.fill(QColor("transparent"))
    frame.setPixelColor(20, 10, QColor("red"))
    loop = SimpleNamespace(images=(frame,), pixel_size=(128, 72), origin=(44, 26))
    widget.set_picture(image.key, Picture(loop, widget.frame(image.key)))
    at = _at(widget, "spectrum")
    assert widget._hit(at) == image.key
    assert widget._hit(at + QPointF(32, 0)) == "spectrum"


def test_layer_list_drag_and_keyboard_update_stacking_and_hit_order(page, qapp):
    board = page.board
    board.set_config(AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS))
    board._edit_element("progress", {"y": .5})
    qapp.processEvents()
    canvas, tabs = board.stage.canvas, board.tabs.tabs
    page.edits.clear()
    at = _at(canvas, "spectrum")
    assert canvas._hit(at) == "spectrum"
    row = tabs["progress"]
    start = QPointF(row.handle.geometry().center())
    _pull(row, start, start - QPointF(0, tabs["spectrum"].height()))
    assert len(page.edits) == 1
    assert board.elements.order == ("title", "progress", "spectrum", "cover")
    assert canvas._hit(at) == "progress"
    QTest.keyClick(row, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
    assert canvas._hit(at) == "spectrum" and len(page.edits) == 2


def test_image_layers_and_timing_are_independent_and_localized(page, tmp_path, qapp, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.visualizer.board import QFileDialog
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle

    board = page.board
    board.enabled.click()
    files = [str(tmp_path / name) for name in ("上移.png", "Logo.png")]
    image = QImage(200, 100, QImage.Format.Format_ARGB32)
    image.fill(QColor("#80335577"))
    for path in files:
        assert image.save(path)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: (files, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (files[1], ""))
    page.edits.clear()
    board.tabs.insert.click()
    qapp.processEvents()
    first, second = board.elements.order[:2]
    assert len(page.edits) == 1 and board.current == first
    a, b = map(board.elements.part, (first, second))
    assert [a.path, b.path] == files
    assert a.width * 1920 == pytest.approx(a.height * 1080 * 2, abs=.03)
    assert board.settings["image"].isVisible()
    board.tabs.tabs[first].timing.click()
    time = board.time
    assert time.isVisible() and time.layer == first
    time.mode.setCurrentIndex(time.mode.findData("custom"))
    time.begin.setValue(2_000)
    time.end.setValue(6_000)
    time.entry.setValue(650)
    time.exit.setValue(300)
    assert board.elements.timing(first).custom_windows == ((2000, 6000, 650, 300),)
    time.add.click()
    assert len(board.elements.timing(first).custom_windows) == 2
    time.remove.click()
    assert len(board.elements.timing(first).custom_windows) == 1
    board.settings["image"].changed.emit({"brightness": .55, "shadow_strength": .7, "rotation": 35.}, True)
    board.settings["image"].duplicate.click()
    copy = board.current
    assert copy not in (first, second) and board.elements.timing(copy) == board.elements.timing(first)
    board.settings["image"].browse.click()
    assert board.elements.part(copy).path == files[1] and board.elements.part(first).path == files[0]
    assert board.elements.part(copy).brightness == .55 and board.elements.part(second) == b
    board.tabs.tabs[copy].delete.click()
    assert copy not in board.elements.order and copy not in board._slots
    assert board.current == first and time.layer == first and time.entry.value() == 650
    saved = PlayerStyle.capture("Layers", board.config, 16 / 9)
    path = tmp_path / "scene.json"
    path.write_bytes(saved.encode())
    assert str(tmp_path) not in path.read_text("utf8")
    assert PlayerStyle.load_file(path).elements == saved.elements
    page.edits.clear()
    before = board.config
    for locale, label in (("en_US", "＋ Add images"), ("ja_JP", "＋ 画像を追加"), ("zh_CN", "＋ 插入图片")):
        monkeypatch.setattr(localization, "_catalog", None if locale == "zh_CN" else localization.load_catalog(locale))
        localization.refresh_bound_text(page.panel)
        qapp.processEvents()
        assert board.tabs.insert.text() == label
        assert board.tabs.tabs[first].accessibleName() == "上移.png"
        assert board.config == before and not page.edits


def test_player_export_copies_layer_art_once_and_protects_names(page, tmp_path, monkeypatch):
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement
    from krok_helper.subtitle_render.frontend.properties.visualizer import library
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle

    paths = []
    for color in ("#ff0000", "#0000ff"):
        source = tmp_path / color / "logo.png"
        source.parent.mkdir()
        image = QImage(20, 10, QImage.Format.Format_ARGB32)
        image.fill(QColor(color))
        assert image.save(str(source))
        paths.append(str(source))
    dest = tmp_path / "player.json"
    neighbor = tmp_path / "logo.png"
    neighbor.write_bytes(b"original")
    board = page.board
    parts = board.elements
    for path in [*paths, paths[0]]:
        parts = parts.insert(ImageElement(path=path))
    board._edit(elements=parts)
    monkeypatch.setattr(library.QFileDialog, "getSaveFileName", lambda *_: (str(dest), ""))
    errors = []
    monkeypatch.setattr(library, "fluent_error", lambda *args: errors.append(args))
    for _ in range(2):
        board.player_library.export_current()
        assert not errors
        saved = PlayerStyle.load_file(dest)
        a, b, c = saved.elements.images
        assert a.path == c.path != b.path
        assert saved.elements.order == parts.order
        assert QImage(a.path).pixelColor(0, 0) == QColor("red")
        assert QImage(b.path).pixelColor(0, 0) == QColor("blue")
        assert neighbor.read_bytes() == b"original" and len(list(tmp_path.glob("*.png"))) == 3
        assert board.elements == parts


def test_a_drag_on_the_canvas_is_one_edit_and_updates_the_numbers(page, qapp) -> None:
    board = page.board
    board.enabled.click()
    qapp.processEvents()
    page.edits.clear()
    canvas = board.stage.canvas
    before_x = board.elements.spectrum.x
    start = _at(canvas, "spectrum")
    _pull(canvas, start, start + QPointF(40, 0), start + QPointF(80, 0), modifiers=Qt.KeyboardModifier.AltModifier,
          release=False)
    assert page.edits == []
    _mouse(canvas, QEvent.Type.MouseButtonRelease, start + QPointF(80, 0))
    assert len(page.edits) == 1
    assert page.edits[0].elements.spectrum.x == pytest.approx(before_x + 80 / canvas.screen()[1] / 1920, abs=2 / 1920)


def test_dragging_a_slider_shows_the_value_and_edits_once(page) -> None:
    board = page.board
    board.enabled.click()
    page.edits.clear()
    section = board.settings["spectrum"]
    section.changed.emit({"count": 40}, False)
    section.changed.emit({"count": 50}, False)
    assert page.edits == [] and board.stage.canvas.parts["spectrum"].count == 50
    section.changed.emit({"count": 60}, True)
    assert [config.elements.spectrum.count for config in page.edits] == [60]
    assert board.stage.canvas.parts["spectrum"].count == 60


def test_colors_follow_a_new_background_until_the_user_picks_one(page) -> None:
    board = page.board
    board.enabled.click()
    light = board.elements.spectrum.color_a
    page.edits.clear()
    page.background.value = BackgroundSource(kind="solid", color="#0B1020")
    page.panel.follow_visualizer_background()
    assert page.edits == [] and len(page.recolored) == 1  # Not a step of its own.
    dark = board.elements.spectrum.color_a
    assert _contrast(dark, "#0B1020") > 2.5 and _luminance(dark) > _luminance(light)
    board.settings["spectrum"].changed.emit({"color_a": "#12AB34"}, True)
    assert board.elements.spectrum.color_a == "#12AB34" and not board.elements.follow_background
    page.background.value = BackgroundSource(kind="solid", color="#F4EFE8")
    page.panel.follow_visualizer_background()
    assert board.elements.spectrum.color_a == "#12AB34" and len(page.recolored) == 1


def test_opening_a_project_keeps_its_colors(page) -> None:
    elements = VisualizerElements()
    elements = replace(elements, spectrum=replace(elements.spectrum, color_a="#ABCDEF"))
    config = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS, elements=elements)
    page.panel.set_audio_visualizer_state(config)
    assert page.board.elements.spectrum.color_a == "#ABCDEF"
    assert page.edits == [] and page.recolored == []


def test_a_project_with_an_animation_opens_in_its_own_editor(page) -> None:
    board = page.board
    assert board.scene_editor is None
    page.panel.set_audio_visualizer_state(AudioVisualizerConfig(enabled=True, preset="hud_radar", mode=MODE_SCENE))
    editor = board.scene_editor
    assert editor.section.isVisible() and not board.elements_view.isVisible()
    assert editor.config.preset == "hud_radar"
    changed = []
    page.panel.audioVisualizerChanged.connect(changed.append)
    editor._update(intensity=.5)
    QTest.keyClicks(editor._title_edit, "New")
    board.mode.changed.emit(MODE_ELEMENTS)
    assert changed[-1].mode == MODE_ELEMENTS and changed[-1].preset == "hud_radar"
    assert changed[-1].elements.cover.shape == "sleeve"
    assert changed[-1].intensity == .5 and changed[-1].song_title == "New"
    assert board.elements_view.isVisible() and not editor.section.isVisible()


def test_full_screen_preset_yields_to_the_background_without_overwriting_preferences(page):
    from krok_helper.subtitle_render.domain.background import BackgroundMotion

    panel, board = page.panel, page.board
    custom = BackgroundSource(motion=BackgroundMotion(scenery="ink"))
    panel.set_background_state(custom)
    config = AudioVisualizerConfig(enabled=True, mode=MODE_SCENE, show_background=True)
    panel.set_audio_visualizer_state(config)
    editor = board.scene_editor
    check = editor._background_check
    assert board.backdrop.isVisible() and not check.isEnabled() and not check.isChecked()
    for source in [BackgroundSource(), BackgroundSource(kind="image", path="test.png"), custom, BackgroundSource()]:
        panel.set_background_state(source)
        assert check.isEnabled() == check.isChecked() == (source == BackgroundSource())
        assert editor.config.show_background and not page.edits
    check.click()
    assert not editor.config.show_background
    panel.set_background_state(custom)
    panel.set_background_state(BackgroundSource())
    assert check.isEnabled() and not check.isChecked()


def test_free_placement_only_requests_player_elements(page, monkeypatch):
    from PyQt6.QtWidgets import QAbstractButton

    panel, board = page.panel, page.board
    panel.set_audio_visualizer_state(AudioVisualizerConfig(enabled=True, mode=MODE_SCENE))
    assert board.backdrop.isVisible()
    QTest.mouseClick(board.mode._buttons[MODE_ELEMENTS], _LEFT)
    assert board.stage.isVisible() and board.backdrop.isVisible()
    assert set(board.stage.findChildren(QAbstractButton)) == {board.stage.play, board.stage.expand}
    consulted, requests = [], []
    panel.set_layout_source_provider(lambda index: consulted.append(index))
    monkeypatch.setattr(board.line, "ask", requests.extend)
    board._draw()
    assert not consulted and requests
    assert all(slot in board._slots.values() for slot, *_ in requests)
    assert all(not build().track.lines for _, _, build, _ in requests)


@pytest.mark.parametrize("kind", ["video", "image", "image_sequence"])
def test_media_allows_motion_and_keeps_scenery_for_solid_color(page, kind):
    from krok_helper.subtitle_render.domain.background import BackgroundMotion

    panel, board = page.panel, page.board
    assert not hasattr(panel._background_page_builder, "scenery")
    panel.set_background_state(BackgroundSource(kind=kind, motion=BackgroundMotion("bokeh", scenery="paper")))
    card = board.backdrop
    assert card.options.isVisible() and card.switch.isVisible()
    assert not card.scenery.isVisible() and card.motion.isVisible()
    assert card.motion.currentData() == "none" and not card.density.isVisible()
    changes, choices = [], []
    panel.backgroundMotionChanged.connect(changes.append)
    panel.backgroundBrowseRequested.connect(choices.append)
    card.motion.setCurrentIndex(card.motion.findData("rain"))
    assert card.density.isVisible() and card.speed.isVisible()
    card.density.setValue(125)
    card.speed.setValue(75)
    assert changes[-1] == BackgroundMotion("rain", 125, 75)
    changes.clear()
    card.switch.click()
    assert choices == ["solid"] and not changes
    panel.set_background_state(BackgroundSource(motion=BackgroundMotion("bokeh", scenery="paper")))
    assert card.options.isVisible() and not card.notice.isVisible()
    assert card.scenery.isVisible()
    assert card.motion.currentData() == "bokeh" and card.scenery.currentData() == "paper"
    assert not changes and not page.edits


def test_grouped_design_filters_and_hover_are_read_only(page, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.domain.background import BackgroundMotion

    panel, card = page.panel, page.board.backdrop
    changes = []
    panel.backgroundMotionChanged.connect(changes.append)
    source = BackgroundSource(color="#101120", motion=BackgroundMotion("rain", 75, 155, "cosmos"))
    panel.set_background_state(source)
    for locale, name, tab in [("en_US", "Orbital Sky", "Night"), ("ja_JP", "深宇宙・惑星環", "夜景"),
                              ("zh_CN", "深空 · 星环", "夜色")]:
        catalog = None if locale == "zh_CN" else localization.load_catalog(locale)
        monkeypatch.setattr(localization, "_catalog", catalog)
        localization.refresh_bound_text(panel)
        assert card.scenery.currentText() == name and card.motion.currentData() == "rain"
        assert card.speed.value() == 155 and card.density.value() == 75
        for combo, group, items, expected in [
            (card.scenery, "夜色", ["city", "cosmos", "synth"], replace(source.motion, scenery="city")),
            (card.motion, "微光", ["fireflies", "lanterns", "bokeh"], replace(source.motion, kind="fireflies")),
        ]:
            menu = combo.build_preview_menu()
            try:
                buttons = menu.tab_strip.buttons()
                if combo is card.scenery:
                    assert buttons[group].text() == tab
                assert menu.row_item_data(0) == "none"
                buttons[group].click()
                rows = [r for r in range(menu.view.count()) if not menu.view.item(r).isHidden()]
                assert [menu.row_item_data(r) for r in rows] == items
                popover = menu.preview_for_row(rows[0])
                assert popover.canvas._frames.source == replace(source, motion=expected)
                buttons["all"].click()
                assert not popover.isVisible() and not menu.view.item(0).isHidden()
            finally:
                menu.close()
                menu.deleteLater()
    assert not changes and not page.edits


def test_song_text_is_taken_over_after_typing(page, qapp) -> None:
    board = page.board
    board.enabled.click()
    board.select("title")
    page.edits.clear()
    edit = board.settings["title"].edits["song_title"]
    QTest.keyClicks(edit, "Song ")
    assert page.edits == []
    QTest.qWait(board.settings["title"]._typing.interval() + 150)
    assert page.edits[-1].song_title == "Song"
    assert edit.text() == "Song "
    QTest.keyClicks(edit, "Info")
    board.flush()
    assert page.edits[-1].song_title == "Song Info"
    QTest.keyClicks(edit, "Old")
    page.panel.set_audio_visualizer_state(replace(board.config, song_title="Next project"))
    board.flush()
    assert board.config.song_title == edit.text() == "Next project"
    assert len(page.edits) == 2


def test_missing_audio_is_said_and_leads_to_the_audio_setting(page) -> None:
    board = page.board
    board.enabled.click()
    assert not board.no_audio.isVisible()
    page.panel.set_audio_state(None)
    assert board.no_audio.isVisible()
    assert board.audio_button.text() == "添加音频…"
    page.panel.set_background_state(BackgroundSource(kind="video", path="silent.mp4"))
    page.panel.set_audio_state(None)
    assert "没有音轨" in board.audio_hint.text()
    assert board.audio_button.text() == "添加音频…"
    board.audio_button.click()
    assert page.panel._background_views.current() == "media"


def test_switching_the_language_changes_nothing(page, monkeypatch) -> None:
    from krok_helper import localization
    from krok_helper.localization import refresh_bound_text

    board = page.board
    board.enabled.click()
    page.edits.clear()
    before = board.config
    monkeypatch.setattr(localization, "_catalog", localization.load_catalog("en_US"))
    refresh_bound_text(page.panel)
    assert board.tabs.tabs["spectrum"].label.text() == "Spectrum"
    assert board.styles.cards[0].entry.label == "Thin bars"
    assert board.players.strip.cards[0].entry.label == "Sunset LP" and board.players.note.text() == "Sunset LP"
    assert board.config == before and page.edits == []


# ---------------------------------------------------------------------- undo


def _history_host(config):
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow as Window

    host = SimpleNamespace(
        _undo_stack=[], _redo_stack=deque(), _project_document=SimpleNamespace(audio_visualizer=config),
        _timing_track=None, _style_diff_paths=Window._style_diff_paths, _loading_project=False,
        _STYLE_UNDO_MERGE_WINDOW_S=Window._STYLE_UNDO_MERGE_WINDOW_S, states=[],
        _mark_project_dirty=lambda: None, _refresh_audio_visualizer=lambda: None)
    host._property_panel = SimpleNamespace(
        set_audio_visualizer_state=host.states.append, follow_visualizer_background=lambda: None)
    for name in ("_on_panel_audio_visualizer_changed", "_record_visualizer_undo", "_apply_audio_visualizer",
                 "_restore_visualizer", "_follow_visualizer_background"):
        setattr(host, name, getattr(Window, name).__get__(host))
    return host


def test_visualizer_edits_can_be_undone() -> None:
    from krok_helper.subtitle_render.frontend.editor.edit_history import redo_edit, undo_edit

    first = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS)
    host = _history_host(None)
    host._on_panel_audio_visualizer_changed(first)
    moved = [replace(first, elements=replace(first.elements, spectrum=replace(first.elements.spectrum, x=x)))
             for x in (.51, .52, .53)]
    for config in moved:
        host._on_panel_audio_visualizer_changed(config)
    assert len(host._undo_stack) == 2  # Quick changes of the same number are one step.
    undo_edit(host._undo_stack, host._redo_stack, host)
    assert host._project_document.audio_visualizer == first and host.states[-1] == first
    undo_edit(host._undo_stack, host._redo_stack, host)
    assert host._project_document.audio_visualizer is None
    redo_edit(host._undo_stack, host._redo_stack, host)
    redo_edit(host._undo_stack, host._redo_stack, host)
    assert host._project_document.audio_visualizer == moved[-1]


def test_image_insertion_reordering_and_removal_undo_as_separate_steps():
    from krok_helper.subtitle_render.domain.visualizer_elements import ImageElement
    from krok_helper.subtitle_render.domain.visualizer_timing import LayerTiming
    from krok_helper.subtitle_render.frontend.editor.edit_history import redo_edit, undo_edit

    base = AudioVisualizerConfig(enabled=True, mode=MODE_ELEMENTS)
    host = _history_host(base)
    image = ImageElement(path="plate.png")
    added = base.elements.insert(image)
    timed = added.with_timing(image.key, LayerTiming(show_mode="tail"))
    moved = replace(timed, order=(*timed.order[1:], image.key))
    again = replace(moved, order=(*moved.order[:1], image.key, *moved.order[1:-1]))
    states = [base.elements, added, timed, moved, again, again.remove_image(image.key)]
    for elements in states[1:]:
        host._on_panel_audio_visualizer_changed(replace(base, elements=elements))
    for elements in reversed(states[:-1]):
        undo_edit(host._undo_stack, host._redo_stack, host)
        assert host._project_document.audio_visualizer.elements == elements
    for elements in states[1:]:
        redo_edit(host._undo_stack, host._redo_stack, host)
        assert host._project_document.audio_visualizer.elements == elements


def test_song_name_uses_the_project_roles_even_without_lyrics(page, monkeypatch):
    from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme
    from krok_helper.subtitle_render.frontend.editor import lyrics_list

    page.panel.set_style(Style(custom_style_schemes={"上移": SubtitleStyleScheme()}))
    board = page.board
    board._edit(enabled=True, song_title="AB", song_artist="CD")
    board.select("title")
    section = board.settings["title"]
    section.scheme.setCurrentIndex(section.scheme.findData("上移"))
    assert board.elements.title.scheme_name == "上移"
    assert not hasattr(board.elements.title, "color")
    assert section._follow is None

    def assign_second_character(dialog):
        assert dialog._replace_symbol_button.isHidden()
        assert [btn.property("roleLabel") for btn in dialog._role_buttons] == ["", "上移"]
        chips = dialog._chips
        QTest.mouseClick(chips, _LEFT, pos=chips._chip_rect(1).center().toPoint())
        dialog._role_buttons[1].click()
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(lyrics_list._CharRoleDialog, "exec", assign_second_character)
    section._pick_chars(1)
    assert board.elements.title.char_role_labels == ((), (None, "上移"))
    before = board.elements.title
    page.background.value = BackgroundSource(kind="solid", color="#223344")
    page.panel.follow_visualizer_background()
    assert board.elements.title == before


def test_media_page_uses_the_actual_source_and_keeps_names_when_translated(page, monkeypatch):
    from pathlib import Path
    from krok_helper import localization
    from krok_helper.models import MediaInfo

    panel = page.panel
    media = panel._background_page_builder
    panel._background_views.show_view("media")
    movie = Path("sample.mp4")
    info = MediaInfo(movie, 293.0, 1, 1, 0, video_width=1920, video_height=1080, video_fps=60)
    panel.set_media_info(info, info, None)
    panel.set_background_state(BackgroundSource(kind="video", path=str(movie)))
    panel.set_audio_state(movie)
    assert media.details.toolTip() == "1920 × 1080   ·   60 fps   ·   4:53"
    assert not media.browse_audio.isHidden() and media.remove_audio.isHidden()
    assert media.audio_name.toolTip() == "使用视频自带的声音"
    assert not page.board.no_audio.isVisible()
    panel.set_audio_state(Path("添加音频.wav"))
    assert media.browse_audio.isVisible() and media.remove_audio.isVisible()
    assert media.audio_name.toolTip() == "添加音频.wav"
    panel.set_media_info(None, None, None)
    panel.set_background_state(BackgroundSource(kind="image", path="上移.png"))
    panel.set_audio_state(Path("添加音频.wav"))
    assert media.browse_audio.isVisible() and media.remove_audio.isVisible()
    for language in ("en_US", "ja_JP", "zh_CN"):
        monkeypatch.setattr(localization, "_catalog", None if language == "zh_CN" else localization.load_catalog(language))
        localization.refresh_bound_text(panel)
        assert media.name.toolTip() == "上移.png" and media.audio_name.toolTip() == "添加音频.wav"
        assert panel._background_kind_pill.current() == "image"
    assert page.edits == []


def test_background_inspector_folds_and_resets_each_group_independently(page, qapp):
    from krok_helper.subtitle_render.domain.background import ImagePlacement

    panel = page.panel
    panel._background_views.show_view("media")
    builder = panel._background_page_builder
    color, effects, masks = builder.image_color, builder.image_effects, builder.image_masks
    controls = builder.placement_controls
    source = BackgroundSource(kind="image", image_fit="contain", image_placement=ImagePlacement(
        scale_pct=115, offset_x_px=-24, base_color="#312123", vignette_range_pct=100))
    changes = []
    panel.imagePlacementChanged.connect(changes.append)
    panel.imagePlacementChanged.connect(lambda p: panel.set_background_state(replace(source, image_placement=p)))
    panel.set_background_state(source)
    qapp.processEvents()
    assert {key for key, control in controls.items() if control.isVisibleTo(panel)} == {
        "scale_pct", "rotation_deg", "offset_x_px", "offset_y_px", "opacity_pct"}
    assert all(not group.button.isChecked() for group in (color, effects, masks))
    assert not effects.indicator.isVisibleTo(panel) and "暗角" in effects.summary.text()
    QTest.keyClick(effects.button, Qt.Key.Key_Space)
    masks.button.click()
    assert builder.vignette_hint.isVisibleTo(panel) and not controls["vignette_range_pct"].isVisibleTo(panel)
    assert not builder.gradient_direction.isVisibleTo(panel) and not controls["gradient_range_pct"].isVisibleTo(panel)
    assert not changes

    controls["vignette_pct"].setValue(85)
    controls["gradient_pct"].setValue(47)
    assert not builder.vignette_hint.isVisibleTo(panel) and controls["vignette_range_pct"].isVisibleTo(panel)
    assert controls["vignette_range_pct"].value() == 100
    assert builder.gradient_direction.isVisibleTo(panel) and controls["gradient_range_pct"].isVisibleTo(panel)
    effects.button.click()
    assert effects.indicator.isVisibleTo(panel) and "85%" in effects.summary.text()
    assert masks.button.isChecked() and len(changes) == 2

    color.button.click()
    controls["brightness_pct"].setValue(-31)
    controls["saturation_pct"].setValue(0)
    builder.image_colors["overlay_color"].colorEntered.emit("#123456")
    builder.gradient_direction.setCurrentIndex(builder.gradient_direction.findData("left"))
    assert len(changes) == 6
    effects.reset.click()
    assert not effects.button.isChecked() and effects.reset.isHidden()
    assert changes[-1] == replace(source.image_placement, brightness_pct=-31, saturation_pct=0,
                                  vignette_range_pct=70, overlay_color="#123456",
                                  gradient_pct=47, gradient_direction="left")
    color.reset.click()
    assert changes[-1].brightness_pct == 0 and changes[-1].saturation_pct == 100
    assert changes[-1].gradient_direction == "left" and masks.button.isChecked()
    masks.reset.click()
    assert len(changes) == 9 and changes[-1] == replace(source.image_placement, vignette_range_pct=70)
    assert builder._source.image_fit == "contain" and masks.button.isChecked()
    assert not builder.gradient_direction.isVisibleTo(panel)
    assert all(group.indicator.isHidden() and group.reset.isHidden() for group in (color, effects, masks))


def test_atmosphere_and_motion_are_image_only_and_reset_independently(page, qapp, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.domain.background import ImagePlacement

    panel = page.panel
    panel._background_views.show_view("media")
    builder = panel._background_page_builder
    groups = builder.image_atmosphere, builder.image_animation
    for kind in ("video", "solid", "image_sequence"):
        panel.set_background_state(BackgroundSource(kind=kind))
        for group in groups:
            assert group.isHidden() and group.divider.isHidden()
    base = ImagePlacement(rotation_deg=18, brightness_pct=-25, gradient_pct=32)
    source = BackgroundSource(kind="image", image_placement=base)
    panel.set_background_state(source)
    edits = []
    panel.imagePlacementChanged.connect(edits.append)
    panel.imagePlacementChanged.connect(lambda p: panel.set_background_state(replace(source, image_placement=p)))
    for group in groups:
        assert not group.isHidden() and not group.button.isChecked()
        group.button.click()
    values = dict(bloom_pct=50, grain_pct=20, light_leak_pct=45, breath_pct=2, drift_pct=3, light_flow_pct=55)
    for key, value in values.items():
        builder.placement_controls[key].setValue(value)
    assert edits[-1] == replace(base, **values)
    for lang, names in (
        ("en_US", ("Atmosphere", "Image motion")),
        ("ja_JP", ("雰囲気", "画像の動き")),
        ("zh_CN", ("氛围效果", "动态效果")),
    ):
        monkeypatch.setattr(localization, "_catalog", None if lang == "zh_CN" else localization.load_catalog(lang))
        localization.refresh_bound_text(panel)
        _settle(qapp)
        assert tuple(group.name.text() for group in groups) == names
        assert all(group.button.isChecked() and not group.reset.isHidden() for group in groups)
        assert all(builder.placement_controls[key].value() == value for key, value in values.items())
        assert all(builder.placement_controls[key].toolTip() for key in values)
    assert len(edits) == 6
    builder.image_atmosphere.reset.click()
    assert edits[-1] == replace(base, breath_pct=2, drift_pct=3, light_flow_pct=55)
    builder.image_animation.reset.click()
    assert edits[-1] == base and len(edits) == 8


def test_background_preset_preview_is_temporary_and_click_commits_once(page, qtbot, qapp):
    from PyQt6.QtGui import QEnterEvent
    from krok_helper.subtitle_render.domain.background import BackgroundMotion, ImagePlacement

    panel = page.panel
    panel._background_views.show_view("media")
    builder = panel._background_page_builder
    buttons = builder.image_presets.buttons
    initial = ImagePlacement(rotation_deg=-10, opacity_pct=80, gradient_pct=49)
    source = BackgroundSource(kind="image_sequence", image_fit="contain", source_fps=24,
                              image_placement=initial, media_motion=BackgroundMotion("snow"))
    panel.set_background_state(source)
    _settle(qapp)
    previews, edits = [], []
    panel.backgroundPreviewRequested.connect(previews.append)
    panel.imagePlacementChanged.connect(edits.append)
    panel.imagePlacementChanged.connect(lambda p: panel.set_background_state(replace(source, image_placement=p)))

    def hover(key):
        qapp.sendEvent(buttons[key], QEnterEvent(QPointF(), QPointF(), QPointF()))

    def leave(key):
        qapp.sendEvent(buttons[key], QEvent(QEvent.Type.Leave))

    hover("mono")
    leave("mono")
    hover("album")
    candidate = replace(source, image_placement=initial.with_preset("album", kind="image_sequence"))
    assert not candidate.image_placement.has_atmosphere and not candidate.image_placement.animated
    qtbot.waitUntil(lambda: bool(previews))
    assert previews == [candidate] and not edits and builder._source == source
    assert builder.placement_controls["gradient_pct"].value() == 49
    leave("album")
    assert previews == [candidate, source] and not edits
    hover("album")
    qtbot.waitUntil(lambda: len(previews) == 3)
    buttons["album"].click()
    leave("album")
    assert previews == [candidate, source, candidate] and edits == [candidate.image_placement]
    assert builder._source == candidate and buttons["album"].isChecked()
    hover("original")
    qtbot.waitUntil(lambda: len(previews) == 4)
    assert previews[-1].image_placement == initial.with_preset("original")
    panel._background_views.show_view("visualizer")
    assert previews[-1] == candidate
    panel._background_views.show_view("media")
    hover("dream")
    panel.set_background_state(BackgroundSource(kind="video"))
    qtbot.wait(320)
    assert builder.image_group.isHidden() and len(previews) == 5 and len(edits) == 1


def test_motion_presets_preview_and_edit_only_camera_controls(page, qtbot, qapp):
    from PyQt6.QtGui import QEnterEvent
    from krok_helper.subtitle_render.domain.background import IMAGE_MOTION_PRESETS, ImagePlacement

    panel = page.panel
    panel._background_views.show_view("media")
    builder = panel._background_page_builder
    buttons = builder.motion_presets.buttons
    assert buttons.keys() == IMAGE_MOTION_PRESETS.keys()
    style = ImagePlacement(scale_pct=127, offset_x_px=18).with_preset("cinema")
    source = BackgroundSource(kind="image", image_fit="contain", image_placement=style)
    panel.set_background_state(source)
    builder.image_animation.button.click()
    _settle(qapp)
    assert buttons["still"].isChecked() and builder.image_presets.buttons["cinema"].isChecked()
    previews, edits = [], []
    panel.backgroundPreviewRequested.connect(previews.append)
    panel.imagePlacementChanged.connect(edits.append)
    panel.imagePlacementChanged.connect(lambda p: panel.set_background_state(replace(source, image_placement=p)))
    qapp.sendEvent(buttons["wander"], QEnterEvent(QPointF(), QPointF(), QPointF()))
    qtbot.waitUntil(lambda: bool(previews))
    assert previews[-1] == replace(source, image_placement=style.with_preset("wander"))
    assert not edits and buttons["still"].isChecked()
    qapp.sendEvent(buttons["wander"], QEvent(QEvent.Type.Leave))
    assert previews[-1] == source
    buttons["wander"].click()
    buttons["wander"].click()
    assert edits == [style.with_preset("wander")] and buttons["wander"].isChecked()
    assert builder.image_presets.buttons["cinema"].isChecked()
    builder.image_presets.buttons["dream"].click()
    assert buttons["wander"].isChecked() and edits[-1] == style.with_preset("dream").with_preset("wander")
    for key, high in (("breath_pct", 12), ("drift_pct", 10), ("light_flow_pct", 160)):
        control = builder.placement_controls[key]
        assert control.maximum() == high
        control.setValue(high)
        assert getattr(edits[-1], key) == high
    assert not any(button.isChecked() for button in buttons.values())
    assert builder.image_presets.buttons["dream"].isChecked()
    buttons["still"].click()
    assert edits[-1] == style.with_preset("dream")
    panel.set_background_state(BackgroundSource(kind="image_sequence"))
    assert not builder.motion_presets.isVisibleTo(panel)


def test_background_preset_layout_and_selection_follow_the_settings(page, qapp, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.domain.background import IMAGE_EFFECT_PRESETS

    panel = page.panel
    panel._background_views.show_view("media")
    builder = panel._background_page_builder
    buttons = builder.image_presets.buttons
    motion = builder.motion_presets.buttons
    assert buttons.keys() == IMAGE_EFFECT_PRESETS.keys()
    placement = IMAGE_EFFECT_PRESETS["cinema"].with_preset("wander")
    panel.set_background_state(BackgroundSource(kind="image", image_placement=placement))
    builder.image_animation.button.click()
    edits = []
    panel.imagePlacementChanged.connect(edits.append)
    for language, name, hint, selected, width in (
        ("en_US", "Cinema", "cool tint", "Wander", 410),
        ("ja_JP", "シネマ", "寒色", "光と動き", 520),
        ("zh_CN", "电影感", "冷色调", "光影漫游", 960),
    ):
        monkeypatch.setattr(localization, "_catalog", None if language == "zh_CN" else localization.load_catalog(language))
        localization.refresh_bound_text(panel)
        panel.resize(width, 900)
        _settle(qapp)
        assert [b.text() for b in buttons.values() if b.isChecked()] == [name]
        assert [b.text() for b in motion.values() if b.isChecked()] == [selected]
        assert hint in buttons["cinema"].toolTip() and hint in buttons["cinema"].accessibleDescription()
        for row in (buttons, motion):
            assert all(b.isVisibleTo(panel) and b.width() >= b.minimumSizeHint().width() for b in row.values())
            assert (len({b.y() for b in row.values()}) == 1) == (width == 960)
    assert not edits


def test_background_effects_retranslate_without_editing_the_image(page, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.domain.background import ImagePlacement

    panel = page.panel
    panel._background_views.show_view("media")
    builder = panel._background_page_builder
    fields = builder.placement_controls
    edits = []
    panel.imagePlacementChanged.connect(edits.append)
    settings = ImagePlacement(
        rotation_deg=-51, blur_px=21, frost_pct=74, brightness_pct=-27, contrast_pct=125,
        saturation_pct=67, vignette_pct=43, overlay_pct=30, gradient_pct=80, gradient_direction="up",
        overlay_color="#057abb", gradient_color="#4534ed")
    panel.set_background_state(BackgroundSource(kind="image", image_placement=settings))
    builder.image_effects.button.click()
    controls = [fields[key] for key in ("rotation_deg", "blur_px", "frost_pct", "brightness_pct",
                                        "contrast_pct", "saturation_pct", "vignette_pct", "overlay_pct", "gradient_pct")]
    for language, direction, labels in (
        ("en_US", "Up", ["Rotation", "Gaussian blur", "Frosted glass", "Brightness", "Contrast", "Saturation",
                         "Vignette level", "Color overlay", "Gradient overlay"]),
        ("ja_JP", "上", ["回転", "ガウスぼかし", "すりガラス効果", "明るさ", "コントラスト", "彩度",
                         "周辺減光の強さ", "単色マスク", "グラデーション"]),
        ("zh_CN", "向上", ["旋转", "高斯模糊", "磨砂效果", "亮度", "对比度", "饱和度", "暗角强度", "颜色蒙版", "渐变蒙版"]),
    ):
        monkeypatch.setattr(localization, "_catalog", None if language == "zh_CN" else localization.load_catalog(language))
        localization.refresh_bound_text(panel)
        assert [control.accessibleName() for control in controls] == labels
        assert all(control.value() == getattr(settings, key) for key, control in fields.items())
        assert all(button.color.lower() == getattr(settings, key) for key, button in builder.image_colors.items())
        assert builder.gradient_direction.currentData() == "up"
        assert builder.gradient_direction.currentText() == direction
        assert builder.image_effects.button.isChecked() and not builder.image_masks.button.isChecked()
        assert labels[3] in builder.image_color.summary.text() and "-27%" in builder.image_color.summary.text()
        assert "43%" in builder.image_effects.button.accessibleDescription()
        assert "80%" in builder.image_masks.summary.text()
        assert builder.image_masks.reset.toolTip() == builder.image_masks.reset.accessibleName()
        assert all(control.toolTip() for control in controls)
    assert edits == []


def test_style_library_saves_imports_and_exports_only_spectrum_settings(page, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.frontend.properties.visualizer import library
    from krok_helper.subtitle_render.settings.spectrum_styles import SpectrumStyle

    board = page.board
    board.enabled.click()
    board._edit_element("spectrum", {"count": 61, "color_a": "#EE9900", "gain": 2.1, "x": .6})
    board._edit(song_title="private", cover_image="private.png")
    path = tmp_path / "spectrum.json"
    monkeypatch.setattr(library, "fluent_get_text", lambda *_args: ("上移", True))
    monkeypatch.setattr(library.QFileDialog, "getSaveFileName", lambda *_args: (str(path), ""))
    monkeypatch.setattr(library.QFileDialog, "getOpenFileName", lambda *_args: (str(path), ""))
    monkeypatch.setattr(library, "fluent_question", lambda *args, **kwargs: True)
    page.edits.clear()
    board._draw()
    board.library.save_button.click()
    card = board.styles.cards[-1]
    assert card.backdrop is not None and card.backdrop is board.styles.cards[0].backdrop
    assert card.entry.label == "上移" and card.isChecked()
    board.library.export_button.click()
    assert "private" not in path.read_text("utf-8")
    item = SpectrumStyle.load_file(path)
    assert item.name == "上移" and "x" not in item.values and "enabled" not in item.values
    board.library.delete("上移")
    assert not board.library.saved and not page.edits
    board._edit_element("spectrum", {"count": 102, "x": .15, "color_a": "#224466"})
    board.library.import_button.click()
    assert board.elements.spectrum.count == 102
    board.styles.cards[-1].click()
    assert board.elements.spectrum.count == 61 and board.elements.spectrum.color_a == "#EE9900"
    assert board.elements.spectrum.gain == 2.1 and board.elements.spectrum.x == .15
    assert board.config.song_title == "private"
    board._set_follow(True)
    assert board.elements.spectrum.color_a != "#EE9900" and board.styles.cards[-1].isChecked()


def test_named_player_is_portable_and_applies_in_one_edit(page, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.frontend.properties.visualizer import library
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle

    board = page.board
    board.players.strip.cards[0].click()
    board._edit_element("spectrum", {"x": .345, "count": 135, "color_a": "#991133"})
    board._edit_element("cover", {"spin": False, "y": .312})
    board._edit_element("title", {"x": .59, "char_role_labels": (("private",),)})
    board._edit_element("progress", {"marker": "flower", "controls": False})
    board._edit(song_title="private", song_artist="private", cover_image="private.png", info_font="Arial")
    settings = board.elements
    path = tmp_path / "player.json"
    monkeypatch.setattr(library, "fluent_get_text", lambda *_: ("上移", True))
    monkeypatch.setattr(library.QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    monkeypatch.setattr(library.QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    monkeypatch.setattr(library, "fluent_question", lambda *args, **kwargs: True)
    errors = []
    monkeypatch.setattr(library, "fluent_error", lambda *args: errors.append(args))
    page.edits.clear()
    saved = board.player_library
    saved.save_button.click()
    card = board.players.strip.cards[-1]
    assert card.entry.label == "上移" and card.isChecked() and card.isVisible()
    saved.export_button.click()
    assert "private" not in path.read_text("utf8")
    assert PlayerStyle.load_file(path) == saved.saved[0]
    assert board.players.groups.current() == "user" and card.delete_button.isVisible()
    QTest.mouseClick(card.delete_button, _LEFT)
    assert not errors and not saved.saved and not page.edits
    board._pick_player("orbit")
    board._edit(song_title="next", song_artist="new", cover_image="new.png", info_font="Verdana")
    board._edit_element("title", {"char_role_labels": (("new",),)})
    page.edits.clear()
    saved.import_button.click()
    assert not errors and not page.edits
    assert board.elements.spectrum.layout == "ring"
    board.players.strip.cards[-1].click()
    assert len(page.edits) == 1 and board.config.info_font == "Arial"
    assert board.elements == replace(settings, title=replace(settings.title, char_role_labels=(("new",),)))
    assert (board.config.song_title, board.config.song_artist, board.config.cover_image) == ("next", "new", "new.png")
    board.library.import_button.click()
    assert len(errors) == 1 and not board.library.saved


def test_player_context_menu_finishes_its_click_before_the_delete_dialog(page, monkeypatch, qapp):
    from krok_helper.subtitle_render.frontend.properties.visualizer import library

    board = page.board
    board._pick_player("reel")
    saved = board.player_library
    saved._put(saved.capture("My reel"))
    card = board.players.strip.cards[0]
    page.edits.clear()
    prompts = []
    monkeypatch.setattr(library, "fluent_question", lambda *args, **kwargs: prompts.append(args) or True)

    def choose_delete(menu, pos):
        # RoundMenu closes and schedules its own deletion before the action runs.
        action = menu.menuActions()[-1]
        menu.close()
        action.trigger()

    monkeypatch.setattr(library.RoundMenu, "exec", choose_delete)
    card.customContextMenuRequested.emit(card.rect().center())
    assert not prompts and saved.saved
    qapp.processEvents()
    assert len(prompts) == 1 and not saved.saved and not page.edits


def test_scene_filters_hide_and_restore_without_applying_or_touching_the_song(page, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.visualizer import library
    from krok_helper.subtitle_render.domain.player_scenes import PLAYER_GROUPS

    board = page.board
    gallery, saved = board.players, board.player_library
    assert set(PLAYER_SCENES).isdisjoint(("hanami", "fireflies", "snow"))
    board._pick_player("radio")
    gallery.expand()
    original = board.config
    page.edits.clear()

    def group(key):
        gallery.groups._buttons[key].click()
        return [card.entry.key for card in gallery.strip.cards]

    assert group("device") == list(PLAYER_GROUPS["device"])
    card = gallery.strip.cards[1]
    assert card.isChecked() and card.entry.key == "radio"
    monkeypatch.setattr(library, "fluent_question", lambda *args, **kwargs: False)
    QTest.keyClick(card, Qt.Key.Key_Delete)
    assert not saved.store.hidden() and card.isChecked()
    monkeypatch.setattr(library, "fluent_question", lambda *args, **kwargs: True)
    QTest.keyClick(card, Qt.Key.Key_Delete)
    assert saved.store.hidden() == {"radio"}
    saved.refresh()
    assert "radio" not in group("all") and gallery.restore.isVisible()
    assert group("user") == [] and gallery.empty.isVisible()
    assert not gallery.back.isEnabled() and not gallery.forward.isEnabled()
    gallery._step(1)
    assert group("art") == list(PLAYER_GROUPS["art"])
    assert group("classic") == list(PLAYER_GROUPS["classic"])
    gallery.restore.click()
    assert not gallery.restore.isVisible() and gallery.groups.current() == "all"
    assert [card.entry.key for card in gallery.strip.cards if card.isChecked()] == ["radio"]

    for lang, label in (("en_US", "Midnight FM"), ("ja_JP", "深夜ラジオ"), ("zh_CN", "午夜电台")):
        monkeypatch.setattr(localization, "_catalog", localization.load_catalog(lang) if lang != "zh_CN" else None)
        localization.refresh_bound_text(page.panel)
        assert gallery.note.toolTip() == label  # The header may elide the text on a narrow screen.
        assert gallery.groups.current() == "all"
    assert board.config == original and not page.edits


def test_imported_look_can_be_replaced_by_a_project_role(page, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme, TITLE_SCHEME_NAME
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle

    board = page.board
    board.enabled.click()
    style = Style(custom_style_schemes={TITLE_SCHEME_NAME: SubtitleStyleScheme(font_family="Arial")})
    board.player_library._put(PlayerStyle.capture("上移", board.config, board._aspect(), style))
    board.players.strip.cards[-1].click()
    board.select("title")
    setting = board.settings["title"]
    assert setting.scheme.currentText() == "场景自带样式" and board.elements.title.scene_style
    page.edits.clear()
    for language in ("en_US", "ja_JP", "zh_CN"):
        monkeypatch.setattr(localization, "_catalog", localization.load_catalog(language) if language != "zh_CN" else None)
        localization.refresh_bound_text(page.panel)
        assert board.players.note.text() == "上移"
        assert board.elements.title.scene_style and not page.edits
    setting.scheme.setCurrentIndex(1)
    assert board.elements.title.scene_style is None and len(page.edits) == 1


def test_saved_players_validate_data_and_reflow_presets(tmp_path):
    import json
    from krok_helper.subtitle_render.domain.player_scenes import player_elements
    from krok_helper.subtitle_render.settings.player_styles import PlayerStyle, PlayerStyles

    data = {}
    def update_field(key, update):
        data[key] = update(data.get(key))
        return data[key]

    settings = SimpleNamespace(load=lambda: data, update_field=update_field)
    first, second = PlayerStyles(settings), PlayerStyles(settings)
    config = AudioVisualizerConfig(elements=player_elements("sleeve", 16 / 9))
    item = PlayerStyle.capture("One", config, 16 / 9)
    other = PlayerStyle.capture("Two", config, 16 / 9)
    legacy = item.row()
    for key in ("brightness", "shadow_strength", "shadow_blur", "shadow_offset"):
        del legacy["elements"]["cover"][key]
    assert PlayerStyle.parse(legacy) == item
    legacy["elements"]["cover"]["unknown"] = 1
    with pytest.raises(ValueError):
        PlayerStyle.parse(legacy)
    adjusted = replace(item, elements=replace(item.elements, cover=replace(
        item.elements.cover, brightness=.82, shadow_strength=.76, shadow_offset=20, shadow_blur=35)))
    imported = PlayerStyle.parse(adjusted.row())
    assert imported == adjusted and imported.placed(9 / 16).cover.shadow_strength == .76
    first.update(item.name, item)
    second.update(other.name, other)
    assert first.load() == [item, other]
    first.hide("arcade")
    second.hide("radio")
    assert first.hidden() == second.hidden() == {"arcade", "radio"}
    first.hide(None)
    assert not second.hidden() and second.load() == [item, other]
    assert item.placed(9 / 16) == player_elements("sleeve", 9 / 16)
    custom = replace(config.elements, cover=replace(config.elements.cover, x=.24))
    cover = PlayerStyle.capture("Side", replace(config, elements=custom), 16 / 9).placed(9 / 16).cover
    assert cover.x == .24 and cover.width / 2 <= cover.x
    assert cover.width * 9 / 16 == pytest.approx(cover.height * 1.46, abs=.0001)
    first.update(item.name, None)
    assert second.load() == [other]
    path = tmp_path / "broken.json"
    for field, bad in (("aspect", 0), ("aspect", True), ("name", []), ("info_bold", 1),
                       ("elements", []), ("cover_image", "x.png"), ("version", 2)):
        path.write_text(json.dumps({**json.loads(item.encode()), field: bad}), encoding="utf8")
        with pytest.raises(ValueError):
            PlayerStyle.load_file(path)


def test_saved_spectra_survive_other_windows_and_reject_invalid_files(tmp_path):
    import json
    from krok_helper.subtitle_render.settings.spectrum_styles import (
        SPECTRUM_STYLES_SETTINGS_KEY, SpectrumStyle, SpectrumStyles,
    )

    data = {}
    def update_field(key, update):
        data[key] = update(data.get(key))
        return data[key]

    settings = SimpleNamespace(load=lambda: data, update_field=update_field)
    first, second = SpectrumStyles(settings), SpectrumStyles(settings)
    one = SpectrumStyle.capture("One", SpectrumElement())
    two = SpectrumStyle.capture("Two", SpectrumElement(thickness=.3))
    first.update(one.name, one)
    second.update(two.name, two)
    assert first.load() == [one, two]
    first.update(one.name, None)
    assert second.load() == [two] and SPECTRUM_STYLES_SETTINGS_KEY in data
    broken = tmp_path / "broken.json"
    for value in ("unknown", 40.2, None, True, -1, {}, []):
        row = json.loads(one.encode())
        row["values"]["count"] = value
        broken.write_text(json.dumps(row), encoding="utf-8")
        with pytest.raises(ValueError):
            SpectrumStyle.load_file(broken)


def test_style_role_remapping_undo_restores_visualizer_in_the_same_step():
    from krok_helper.subtitle_render.frontend.editor.edit_history import undo_edit, redo_edit
    from krok_helper.subtitle_render.domain.audio_visualizer import remap_song_roles
    from krok_helper.subtitle_render.domain.visualizer_elements import TitleElement

    old = AudioVisualizerConfig(elements=VisualizerElements(title=TitleElement(scheme_name="A")))
    new = remap_song_roles(old, {"A": "B"})
    host = _history_host(new)
    host._restore_style_and_tracks = lambda *_: True
    host._undo_stack.append(("style_tracks", {}, {}, (), (), (), old, new))
    undo_edit(host._undo_stack, host._redo_stack, host)
    assert host.states[-1] == old and not host._undo_stack
    redo_edit(host._undo_stack, host._redo_stack, host)
    assert host.states[-1] == new
