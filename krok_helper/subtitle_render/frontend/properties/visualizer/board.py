"""音频可视化视图：画面在左，四个元件的设置在右，窄了就上下排；也可以换成整屏动画。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSizeF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from ....domain.audio_visualizer import (
    MODE_ELEMENTS, MODE_SCENE, AudioVisualizerConfig, new_visualizer_config, with_edited_song,
)
from ....domain.models import Style
from ....domain.player_scenes import PLAYER_THEMES, player_elements
from ....domain.visualizer_elements import (
    ELEMENT_COVER, ELEMENT_PROGRESS, ELEMENT_SPECTRUM, ELEMENT_TITLE, VISUALIZER_ELEMENTS, VisualizerElements,
    PLAYER_COVERS, cover_aspect, fitted, with_spectrum_style,
)
from ....engine.layout.line.style import line_layout_index
from ....engine.value_signature import value_signature
from ...widgets.theme import palette, themed
from ..controls.effect_fields import EffectSection
from ..controls.layout import SideBySide, plain_property_card
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot
from ..controls.widgets import PillSelector, ToggleSwitch, style_pills
from ..layout_preview import BackgroundStill, page_clip, preview_pages
from ..pages.background import TWO_COLUMNS
from ..text import bind
from ..titles.board import TitleContext
from ..titles.settings import small_button
from .canvas import Frame, Picture
from .clips import THUMB_SIZE, PictureLine, centered, element_clip, picture_width, player_clip, style_clip
from .colors import FOLLOWING, follow_background, frame_pixels
from .library import PlayerLibrary, SpectrumLibrary
from .players import PlayerGallery
from .settings import CoverSettings, ProgressSettings, SpectrumSettings, TitleSettings
from .stage import ElementTabs, VisualizerStage
from .styles import StyleEntry, StyleStrip

COLOR_MOMENTS = 30_000, 5_000, 0
"""视频背景从这些时刻里第一个有画面的取颜色；固定下来，同一个视频总是同样的颜色。"""
_BESIDE_SHARE, _ABOVE_SHARE, _ENLARGED_SHARE = .65, .4, .8
"""画面最多占可见高度的多少：设置在右边时，设置在下面时，在放大的窗口里。"""
_SETTINGS_ROOM = 150


class VisualizerBoard(QWidget):
    edited = pyqtSignal(object)  # The settings after a change by the user.
    themePicked = pyqtSignal(object, str)  # One edit including the player and its background.
    recolored = pyqtSignal(object)  # The same settings in the colors of a new background.
    coverBrowseRequested = pyqtSignal()
    audioRequested = pyqtSignal()
    undoRequested = pyqtSignal()
    redoRequested = pyqtSignal()
    canvasHidden = pyqtSignal()  # Switched off, or changed to a full-screen animation.

    def __init__(self, host: Any, parent: QWidget | None = None, *, scene_editor: Callable[[], Any]) -> None:
        super().__init__(parent)
        self._host = host
        self._make_scene_editor = scene_editor
        self.scene_editor = None
        self._fresh = True
        self._unplaced = False
        self.config = new_visualizer_config()
        self.current = ELEMENT_SPECTRUM
        self.context = TitleContext()
        self.context_provider: Callable[[], TitleContext] | None = None
        self.style_provider: Callable[[], Style] | None = None
        self.lyrics_provider: Callable[[int], Any] | None = None
        self._size = 1920, 1080
        self._has_audio = False
        self._trial: VisualizerElements | None = None  # While a value is being dragged.
        self._recolor_later = False
        self._pixels: tuple | None = None
        self._enlarged = False
        self._watched_area: QScrollArea | None = None
        self._redraw = QTimer(self, interval=40, singleShot=True)
        self._redraw.timeout.connect(self._draw)
        self._reload = QTimer(self, interval=0, singleShot=True)
        self._reload.timeout.connect(self._read_context)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.heading = self._build_heading()  # The page shows it above, next to its views.
        root.addWidget(self._build_no_audio())
        self.elements_view = self._build_elements()
        root.addWidget(self.elements_view)
        self._scene_slot = QVBoxLayout()
        root.addLayout(self._scene_slot)
        self.stage = VisualizerStage(self)
        self._stage_slot.installEventFilter(self)
        self._behind = BackgroundStill(self)
        self._behind.ready.connect(self._background_ready)
        canvas = self.stage.canvas
        self._slots = {name: SkiaThumbnailSlot(canvas) for name in VISUALIZER_ELEMENTS}
        self._lyric_slot = SkiaThumbnailSlot(canvas)
        self.line = PictureLine(self)
        for slot in (*self._slots.values(), self._lyric_slot):
            self.line.serve(slot)
        self._connect()
        self._show()

    # ------------------------------------------------------------------ widgets

    def _build_heading(self) -> QWidget:
        heading = QWidget(self)
        row = QHBoxLayout(heading)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.enabled = ToggleSwitch(heading)
        bind(self.enabled.setAccessibleName, "音频可视化")
        row.addWidget(self.enabled)
        self.mode = PillSelector(((MODE_ELEMENTS, "自由摆放"), (MODE_SCENE, "整屏动画")), heading)
        row.addWidget(self.mode, 1)
        return heading

    def _build_no_audio(self) -> QWidget:
        self.no_audio, layout = plain_property_card(self)
        layout.setContentsMargins(12, 8, 12, 8)
        warning = QHBoxLayout()
        layout.addLayout(warning)
        text = self.audio_hint = QLabel(self.no_audio)
        text.setWordWrap(True)
        themed(text, lambda: f"color: {palette().text_secondary}; font-size: 9.5pt;")
        warning.addWidget(text, 1)
        self.audio_button = small_button("添加音频…", self.audioRequested.emit, self.no_audio)
        warning.addWidget(self.audio_button)
        self.set_audio(False)
        style_pills(self.audio_button)
        return self.no_audio

    def _build_elements(self) -> SideBySide:
        picture, view = QWidget(self), QWidget(self)
        column = QVBoxLayout(picture)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        self._stage_slot = QWidget(picture)
        column.addWidget(self._stage_slot)
        self.players = PlayerGallery(picture)
        self.player_library = PlayerLibrary(self)
        column.addWidget(self.players)
        column.addStretch(1)
        column = QVBoxLayout(view)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        self.tabs = ElementTabs(view)
        column.addWidget(self.tabs)
        self.settings = {
            ELEMENT_SPECTRUM: SpectrumSettings(self._host, view), ELEMENT_PROGRESS: ProgressSettings(self._host, view),
            ELEMENT_COVER: CoverSettings(self._host, view), ELEMENT_TITLE: TitleSettings(self._host, view),
        }
        self.style_card = EffectSection("频谱样式", view)
        self.styles = StyleStrip(self.style_card)
        self.style_card.content_layout.setContentsMargins(12, 10, 12, 10)
        self.style_card.content_layout.addWidget(self.styles)
        self.library = SpectrumLibrary(self)
        column.addWidget(self.style_card)
        for section in self.settings.values():
            section.header.parentWidget().hide()  # The tabs above say which element this is.
            section.content_layout.setContentsMargins(14, 4, 14, 6)
            column.addWidget(section)
        column.addStretch(1)
        return SideBySide(picture, view, self, **TWO_COLUMNS)

    def _connect(self) -> None:
        self.enabled.toggled.connect(lambda on: self._edit(enabled=bool(on)))
        self.mode.changed.connect(self._change_mode)
        self.tabs.picked.connect(self.select)
        self.tabs.toggled.connect(self._toggle_element)
        self.players.picked.connect(self._pick_player)
        self.players.opened.connect(self._redraw.start)
        self.styles.picked.connect(self._pick_style)
        for name, section in self.settings.items():
            section.changed.connect(lambda values, final, key=name: self._change(key, values, final))
            section.songChanged.connect(lambda values: self._edit(**values))
            section.followToggled.connect(self._set_follow)
            section.sizeReset.connect(self._reset_size)
        self.settings[ELEMENT_COVER].browseRequested.connect(self.coverBrowseRequested)
        canvas = self.stage.canvas
        canvas.picked.connect(self.select)
        canvas.changed.connect(self._drag)
        canvas.opened.connect(self._open)
        self.stage.undoRequested.connect(self.undoRequested)
        self.stage.redoRequested.connect(self.redoRequested)
        self.stage.lyricsToggled.connect(lambda _on: self._draw())

    # ------------------------------------------------------------------ model

    @property
    def elements(self) -> VisualizerElements:
        return self.config.elements

    def set_config(self, config: AudioVisualizerConfig | None) -> None:
        """Show the settings of the project without reporting them."""
        self.settings[ELEMENT_TITLE].discard_pending()
        if self.scene_editor is not None:
            self.scene_editor.discard_pending()
        self._recolor_later, self._trial = False, None
        self._fresh = config is None
        self.config = (config or new_visualizer_config(self._aspect())).normalized()
        self._unplaced = self.config.mode == MODE_SCENE and self.elements == VisualizerElements()
        self._show()

    def set_audio(self, available: bool, *, video: bool = False) -> None:
        self._has_audio = available
        if not available:
            bind(self.audio_hint.setText, "视频没有音轨，请换用带声音的视频或关闭可视化。" if video
                 else "请先添加音频，或在导出前关闭可视化。")
            bind(self.audio_button.setText, "查看背景" if video else "添加音频…")
        self.no_audio.setVisible(self.config.enabled and not available)

    def set_output_size(self, size) -> None:
        if tuple(size) == self._size:
            return
        self._size = tuple(size)
        if self._fresh:
            self.config = new_visualizer_config(self._aspect())
        self.stage.canvas.set_output(self._size)
        self._pixels = None
        self._fit_stage()
        self._show()

    def _change_mode(self, mode: str) -> None:
        self.flush()
        # Older full-screen projects have no placement of their own.
        if mode == MODE_ELEMENTS and self._unplaced:
            self._unplaced = False
            self._edit(mode=mode, elements=player_elements(aspect=self._aspect(), base=self.elements))
        else:
            self._edit(mode=mode)

    def _edit(self, *, theme="", **changes) -> None:
        config = with_edited_song(self.config, replace(self.config, **changes).normalized())
        if config == self.config and not theme:
            return
        self._fresh = False
        self.config = self._followed(config)
        self._show()
        if theme:
            self.themePicked.emit(self.config, theme)
        else:
            self.edited.emit(self.config)

    def _change(self, name: str, values: dict[str, Any], final: bool) -> None:
        if final:
            self._trial = None
            self._edit_element(name, values)
        else:
            self._trial = replace(self.elements, **{name: replace(getattr(self.elements, name), **values)})
        self.stage.canvas.show_elements(self.current, self._trial or self.elements)
        if not self._redraw.isActive():
            self._redraw.start()

    def _edit_element(self, name: str, values: dict[str, Any]) -> None:
        before = getattr(self.elements, name)
        part = replace(before, **values)
        if name == ELEMENT_SPECTRUM and part.layout != before.layout:
            part = fitted(part, self._aspect())
        if name == ELEMENT_PROGRESS and part.controls != before.controls:
            # Keep the track itself in place when showing or hiding the icons below it.
            height = min(.5, before.height * 3) if part.controls else max(.01, before.height / 3)
            part = replace(part, height=height, y=before.y + (height - before.height) / 2)
        if name == ELEMENT_COVER and part.shape != before.shape:
            width = part.height * cover_aspect(part.shape) / self._aspect()
            scale = min(1., max(.9, before.width) / width)
            part = replace(part, width=width * scale, height=part.height * scale)
        elements = replace(self.elements, **{name: part})
        if any(field in values for field in FOLLOWING.get(name, ())):
            elements = replace(elements, follow_background=False)
        self._edit(elements=elements)

    def _aspect(self) -> float:
        return self._size[0] / max(self._size[1], 1)

    def _toggle_element(self, name: str, on: bool) -> None:
        self.current = name
        self._edit_element(name, {"enabled": on})
        self._show()

    def _pick_player(self, scene: str) -> None:
        self.flush()
        if scene.startswith("user:") and not self.player_library.resolve(scene):
            return
        self.player_library.last_choice = scene
        config = self._player_config(scene)
        if not getattr(config.elements, self.current).enabled:
            self.current = next((name for name in VISUALIZER_ELEMENTS if getattr(config.elements, name).enabled),
                                ELEMENT_SPECTRUM)
        self._edit(enabled=True, mode=MODE_ELEMENTS, elements=config.elements, theme=scene if scene in PLAYER_THEMES else "",
                   info_font=config.info_font, info_bold=config.info_bold)
        self.player_library.sync()

    def _player_config(self, key):
        item = self.player_library.resolve(key)
        if item is not None:
            return self.player_library.applied(item)
        config = replace(self.config, elements=player_elements(key, self._aspect(), self.elements))
        return PLAYER_THEMES[key].apply(config) if key in PLAYER_THEMES else config

    def _pick_style(self, entry: StyleEntry) -> None:
        """A style says how the spectrum looks, so choosing one also shows it."""
        self.current = ELEMENT_SPECTRUM
        self.library.last_choice = entry.key
        spectrum = with_spectrum_style(self.elements.spectrum, entry.values,
                                       colors=not self.elements.follow_background, aspect=self._aspect())
        self._edit(enabled=True, mode=MODE_ELEMENTS,
                   elements=replace(self.elements, spectrum=replace(spectrum, enabled=True)))
        self.styles.set_chosen(self._chosen_style())

    def _reset_size(self) -> None:
        part = getattr(self.elements, self.current)
        if self.current == ELEMENT_SPECTRUM:
            wanted = fitted(part, self._aspect())
        else:
            wanted = type(part)()
        values = {"width": wanted.width, "height": wanted.height}
        if self.current == ELEMENT_PROGRESS and part.controls:
            values["height"] *= 3
        if self.current == ELEMENT_COVER:
            ratio = cover_aspect(part.shape) / self._aspect()
            values["height"] = min(wanted.height, .9 / ratio)
            values["width"] = values["height"] * ratio
        self._edit_element(self.current, values)

    def _set_follow(self, on: bool) -> None:
        self._edit(elements=replace(self.elements, follow_background=on))

    def flush(self) -> None:
        self.settings[ELEMENT_TITLE].flush()
        if self.scene_editor is not None:
            self.scene_editor.flush()

    def select(self, name: str) -> None:
        if name != self.current:
            self.settings[ELEMENT_TITLE].flush()
            self.current = name
            self._show()

    def _open(self, name: str) -> None:
        self.select(name)
        if name == ELEMENT_COVER:
            self.coverBrowseRequested.emit()
        elif name == ELEMENT_TITLE:
            self.settings[ELEMENT_TITLE].edit_text()

    def _drag(self, name: str, values: dict[str, float], final: bool) -> None:
        if final:
            self._edit_element(name, values)
        else:
            self._show_settings(replace(getattr(self.elements, name), **values))

    # ------------------------------------------------------------------ showing

    def _show(self) -> None:
        config, free = self.config, self.config.mode == MODE_ELEMENTS
        self.enabled.blockSignals(True)
        self.enabled.setChecked(config.enabled)
        self.enabled.blockSignals(False)
        self.mode.set_current(config.mode)
        self.no_audio.setVisible(config.enabled and not self._has_audio)
        self.elements_view.setVisible(free)
        shown = free and config.enabled
        for widget in (self._stage_slot, self.stage, self.tabs):
            widget.setVisible(shown)
        for name, section in self.settings.items():
            section.setVisible(shown and name == self.current)
        self.style_card.setVisible(not config.enabled or self.current == ELEMENT_SPECTRUM)
        self.library.save_button.setEnabled(shown)
        self.library.export_button.setEnabled(shown)
        self._show_scene(not free)
        self.player_library.sync()
        self.tabs.show_elements(self.current, config.elements)
        self.stage.canvas.show_elements(self.current, config.elements)
        self.styles.set_chosen(self._chosen_style())
        self._show_settings(getattr(config.elements, self.current))
        self._place_stage()
        self._redraw.start()
        if not shown:
            self.canvasHidden.emit()

    def _chosen_style(self) -> str:
        return self.library.chosen() if self.config.enabled else ""

    def _show_settings(self, part) -> None:
        section = self.settings[self.current]
        section.show_part(part, follow=self.elements.follow_background, size=self._size)
        section.show_song(self.config)

    def _show_scene(self, shown: bool) -> None:
        if shown and self.scene_editor is None:
            self.scene_editor = self._make_scene_editor()
            # Its switch is the one at the top of this page.
            self.scene_editor.section.header.parentWidget().hide()
            self.scene_editor.section.content_layout.setContentsMargins(12, 12, 12, 12)
            self._scene_slot.addWidget(self.scene_editor.section)
        if self.scene_editor is not None:
            self.scene_editor.section.setVisible(shown)
            if shown and self.scene_editor.config != self.config:
                self.scene_editor.set_config(self.config)

    def scene_edited(self, config: AudioVisualizerConfig) -> None:
        """The full-screen editor reports to the panel itself."""
        if config != self.config:
            self._fresh = False
            self.config = config
            self._show()

    # ------------------------------------------------------------------ pictures

    def _watched(self) -> bool:
        return self.isVisible() and self.config.enabled and self.config.mode == MODE_ELEMENTS

    def refresh_context(self) -> None:
        """The lyrics, the background or the length changed. A hidden page reads them when it is shown."""
        if self.isVisible():
            self._reload.start()

    def _read_context(self) -> None:
        if self.current == ELEMENT_TITLE:
            self.settings[ELEMENT_TITLE].show_song(self.config)
        self._redraw.start()
        if self.context_provider is None:
            return
        self.context = self.context_provider()
        source = self.context.background
        if source != self._behind.source:
            self._pixels = None
        self._behind.set_source(source, self.context.ffmpeg_dir)

    def _draw(self) -> None:
        if not self.isVisible():
            return
        if self.config.mode != MODE_ELEMENTS:
            return
        self._show_background()
        if self.players.strip.isVisible():
            self.players.strip.show_pictures(self._player_picture)
        if self.styles.isVisible():
            elements = self.elements
            if not self.config.enabled and elements.follow_background:
                # Show the colors a click will apply, without changing the project.
                pixels = self._background_pixels()
                if pixels is not None:
                    elements = follow_background(elements, pixels)
            self.styles.show_pictures(lambda entry: style_clip(
                elements.spectrum, entry.values, colors=not elements.follow_background))
        if not self._watched():
            return
        style = self.style_provider() if self.style_provider is not None else Style()
        canvas = self.stage.canvas
        pixels = canvas.screen()[0].width() * canvas.devicePixelRatioF()
        wanted = []
        config = replace(self.config, elements=self._trial or self.elements)
        for name in sorted(VISUALIZER_ELEMENTS, key=lambda name: name != self.current):
            part = getattr(config.elements, name)
            visible = name != ELEMENT_COVER or self.config.cover_image or part.shape in PLAYER_COVERS
            needed = (part.enabled or name == self.current) and visible
            if not needed:
                self._slots[name].clear()
                canvas.set_picture(name, None)
                continue
            key, build = element_clip(config, name, style, self._size,
                                      picture_width(pixels, moving=name == ELEMENT_SPECTRUM), self.context.duration_ms)
            wanted.append((self._slots[name], key, build, partial(
                self._picture_ready, name, Frame.of(centered(part, self._size), self._size))))
        clip = self._lyric_clip(style)
        if clip is None:
            self._lyric_slot.clear()
            canvas.set_lyrics(None)
        else:
            wanted.append((self._lyric_slot, ("visualizer lyrics", value_signature(clip)), lambda: clip,
                           self._lyrics_ready))
        self.line.ask(wanted)

    def _player_picture(self, entry: StyleEntry):
        config = self._player_config(entry.key)
        elements = config.elements
        if elements.follow_background:
            pixels = self._background_pixels()
            if pixels is not None:
                elements = follow_background(elements, pixels)
        style = self.style_provider() if self.style_provider is not None else Style()
        source = self._behind.source
        if theme := PLAYER_THEMES.get(entry.key):
            source = theme.background(source)
        return player_clip(replace(config, elements=elements), style, self._size, source)

    def _picture_ready(self, name: str, frame: Frame) -> None:
        self.stage.canvas.set_picture(name, Picture(self._slots[name].loop, frame))

    def _lyric_clip(self, style):
        """The page at the playhead, in the layout its first line uses."""
        source = self.lyrics_provider(0) if self.stage.lyrics.isChecked() and self.lyrics_provider else None
        if source is None or source.track is None:
            return None
        started = [line for line in source.track.lines if line.chars and not line.is_blank]
        if not started:
            return None
        line = next((line for line in reversed(started) if line.chars[0].start_ms <= source.time_ms), started[0])
        index = line_layout_index(style, line)
        layout = style.layouts[index - 1] if index else style.default_layout
        pages, current = preview_pages(replace(source, layout_index=index), style, len(layout.line_alignments))
        if not pages:
            return None
        canvas = self.stage.canvas
        return page_clip(source.track, pages[current], style, layout, self._size,
                         picture_width(canvas.screen()[0].width() * canvas.devicePixelRatioF(), moving=False))

    def _lyrics_ready(self) -> None:
        loop = self._lyric_slot.loop
        image = QImage(*loop.pixel_size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.drawImage(*loop.origin, loop.images[-1])
        painter.end()
        self.stage.canvas.set_lyrics(image, [QRectF(*row.rect) for row in loop.rows])

    # ------------------------------------------------------------------ background and colors

    def _show_background(self) -> None:
        moment = self.context.playhead_ms - self.context.lead_in_ms
        source = self._behind.source
        self.stage.canvas.set_media(source if self.stage.isVisible() else None, moment)
        # The gallery and automatic palette use a stable still, even while the board plays a GIF.
        shown = self._behind.at(0 if source and source.is_gif else moment)
        if shown is None:
            return
        if not source or not source.is_gif or not self.stage.isVisible():
            self.stage.canvas.set_background(*shown)
        if self.players.strip.isVisible():
            self.players.strip.set_backdrop(self._backdrop(*shown, whole=True))
            if source is None or source.kind == "solid":
                for card in self.players.strip.cards:
                    if theme := PLAYER_THEMES.get(card.entry.key):
                        card.backdrop = self._backdrop(theme.background(source).color, None, False, whole=True)
        self.styles.set_backdrop(self._backdrop(*shown, whole=False))

    def _backdrop(self, color, image, cover, *, whole: bool) -> QPixmap:
        """The whole picture for a player, the region behind the spectrum for a style."""
        width, height = THUMB_SIZE[0] * 2, THUMB_SIZE[1] * 2
        if whole:
            height = max(1, round(width / self._aspect()))
        pixmap = QPixmap(width, height)
        pixmap.fill(QColor(color))
        if image is None or image.isNull():
            return pixmap
        across, down = self._size
        mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding if cover else Qt.AspectRatioMode.KeepAspectRatio
        target = QRectF(QPointF(), QSizeF(image.size()).scaled(QSizeF(across, down), mode))
        target.moveCenter(QPointF(across / 2, down / 2))
        part = QRectF(0, 0, across, down)
        if not whole:
            spectrum = self.elements.spectrum
            part = QRectF(0, 0, across * .5, across * .5 * height / width)
            part.moveCenter(QPointF(spectrum.x * across, spectrum.y * down))
            part.moveLeft(min(max(part.left(), 0), across - part.width()))
            part.moveTop(min(max(part.top(), 0), down - part.height()))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(width / part.width(), height / part.height())
        painter.translate(-part.topLeft())
        painter.drawImage(target, image)
        painter.end()
        return pixmap

    def _background_pixels(self):
        """The background the colors are taken from, or ``None`` while the video is decoded."""
        source = self._behind.source
        moving = source is not None and source.kind in ("video", "image_sequence")
        key = value_signature(source), self._size
        if self._pixels is not None and self._pixels[0] == key:
            return self._pixels[1]
        for moment in COLOR_MOMENTS if moving else (0,):
            shown = self._behind.at(moment)
            if shown is None:
                return None
            color, image, cover = shown
            if not moving or image is not None and not image.isNull():
                break
        self._pixels = key, frame_pixels(self._size, color, image, cover)
        return self._pixels[1]

    def _followed(self, config: AudioVisualizerConfig) -> AudioVisualizerConfig:
        """The same settings with the colors of the background, if they follow it."""
        self._recolor_later = False
        if not (config.enabled and config.mode == MODE_ELEMENTS and config.elements.follow_background):
            return config
        if self.context_provider is not None and self._behind.source is None:
            self._read_context()
        pixels = self._background_pixels()
        if pixels is None:
            self._recolor_later = True
            return config
        return replace(config, elements=follow_background(config.elements, pixels))

    def background_changed(self) -> None:
        """The user chose another background. Works while the page is hidden."""
        following = self.config.enabled and self.config.mode == MODE_ELEMENTS and self.elements.follow_background
        if self.isVisible() or following:
            self._read_context()
        if following:
            self._recolor()

    def _recolor(self) -> None:
        config = self._followed(self.config)
        if config != self.config:
            self.config = config
            self._show()
            self.recolored.emit(config)

    def _background_ready(self) -> None:
        if self._recolor_later:
            self._recolor()
        if self.isVisible():
            self._redraw.start()

    # ------------------------------------------------------------------ layout

    def _fit_stage(self) -> None:
        area, beside = self._scroll_area(), self.elements_view.beside
        room = area.viewport().height() if area is not None else 600
        share = _ENLARGED_SHARE if self._enlarged else _BESIDE_SHARE if beside else _ABOVE_SHARE
        self._stage_slot.setFixedHeight(self.stage.height_for(self._stage_slot.width(), round(room * share)))
        self.players.set_roomy(beside)

    def _scroll_area(self) -> QScrollArea | None:
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        return parent

    def set_enlarged(self, on: bool) -> None:
        """The larger window borrows this board and hands it back."""
        self._enlarged = on
        self.stage.expand.setVisible(not on)
        self._fit_stage()
        self._place_stage()

    def _follow_scroll(self) -> None:
        area, before = self._scroll_area(), self._watched_area
        if area is before:
            return
        if before is not None and not sip.isdeleted(before):
            before.verticalScrollBar().valueChanged.disconnect(self._place_stage)
            before.viewport().removeEventFilter(self)
        self._watched_area = area
        if area is not None:
            area.verticalScrollBar().valueChanged.connect(self._place_stage)
            area.viewport().installEventFilter(self)

    def _place_stage(self, *_args) -> None:
        """Scrolling down keeps the picture at the top, so every change can be seen."""
        slot = self._stage_slot
        origin = slot.mapTo(self, QPoint(0, 0))
        top, height = origin.y(), slot.height()
        area = self._scroll_area()
        if area is not None:
            passed = -self.mapTo(area.viewport(), QPoint(0, 0)).y() - top
            below = area.viewport().height() - height
            if passed > 0 and below >= (0 if self.elements_view.beside else _SETTINGS_ROOM):
                top = min(top + passed, max(self.height() - height, top))
        self.stage.setGeometry(origin.x(), top, slot.width(), height)
        self.stage.raise_()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.library.refresh()
        self.player_library.refresh()
        self._follow_scroll()
        self._read_context()
        self._redraw.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._redraw.stop()
        self.stage.canvas.set_media(None, 0)
        if not self._recolor_later:
            self._behind.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_stage()
        self._place_stage()
        self._redraw.start()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            if event.type() == QEvent.Type.Resize:
                self._fit_stage()
                self._redraw.start()
            self._place_stage()
        return super().eventFilter(watched, event)


__all__ = ["VisualizerBoard"]
