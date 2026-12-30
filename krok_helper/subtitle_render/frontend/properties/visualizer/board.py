"""音频可视化视图：画面在左，图层和设置在右，窄了就上下排；也可以换成整屏动画。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSizeF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QImageReader, QPainter, QPixmap
from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from ....domain.audio_visualizer import (
    MODE_ELEMENTS, MODE_SCENE, AudioVisualizerConfig, new_visualizer_config, with_edited_song,
)
from ....domain.models import Style
from ....domain.player_scenes import PLAYER_THEMES, player_elements
from ....domain.visualizer_elements import (
    ELEMENT_COVER, ELEMENT_PROGRESS, ELEMENT_SPECTRUM, ELEMENT_TITLE, VISUALIZER_ELEMENTS, VisualizerElements,
    ImageElement, PLAYER_COVERS, cover_aspect, fitted, with_spectrum_style,
)
from ....engine.value_signature import value_signature
from ...dialogs.fluent_dialogs import fluent_error
from ...widgets.theme import palette, themed
from ..controls.effect_fields import EffectSection
from ..controls.layout import SideBySide, plain_property_card
from ..controls.skia_thumbnail_service import SkiaThumbnailSlot
from ..controls.widgets import PillSelector, ToggleSwitch, style_pills
from ..layout_preview import BackgroundStill
from ..pages.background import TWO_COLUMNS
from ..text import bind, t
from ..titles.board import TitleContext
from ..titles.settings import small_button
from .backdrop import BackdropControls
from .canvas import Frame, Picture
from .clips import THUMB_SIZE, PictureLine, centered, element_clip, picture_width, player_clip, style_clip
from .colors import FOLLOWING, follow_background, frame_pixels, scene_inks
from .layer_time import LayerTime
from .library import PlayerLibrary, SpectrumLibrary
from .players import PlayerGallery
from .settings import CoverSettings, ImageSettings, ProgressSettings, SpectrumSettings, TitleSettings
from .stage import ElementTabs, VisualizerStage
from .styles import StyleEntry, StyleStrip

COLOR_MOMENTS = 30_000, 5_000, 0
"""视频背景从这些时刻里第一个有画面的取颜色；固定下来，同一个视频总是同样的颜色。"""
_BESIDE_SHARE, _ABOVE_SHARE, _ENLARGED_SHARE = .65, .4, .8
"""画面最多占可见高度的多少：设置在右边时，设置在下面时，在放大的窗口里。"""
_SETTINGS_ROOM = 150


class VisualizerBoard(QWidget):
    edited = pyqtSignal(object)  # The settings after a change by the user.
    recolored = pyqtSignal(object)  # The same settings in the colors of a new background.
    coverBrowseRequested = pyqtSignal()
    audioRequested = pyqtSignal()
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
        self._scene_design = QVBoxLayout()
        root.addLayout(self._scene_design)
        self._scene_slot = QVBoxLayout()
        root.addLayout(self._scene_slot)
        self.stage = VisualizerStage(self)
        self._stage_slot.installEventFilter(self)
        self._behind = BackgroundStill(self)
        self._behind.ready.connect(self._background_ready)
        self._slots: dict[str, SkiaThumbnailSlot] = {}
        self.line = PictureLine(self)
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
        self._player_design = QVBoxLayout()
        column.addLayout(self._player_design)
        self.backdrop = BackdropControls(picture)
        self._player_design.addWidget(self.backdrop)
        self.players = PlayerGallery(picture)
        self.player_library = PlayerLibrary(self)
        column.addWidget(self.players)
        column.addStretch(1)
        column = QVBoxLayout(view)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        self.tabs = ElementTabs(view)
        column.addWidget(self.tabs)
        self.time = LayerTime(view)
        self.time.hide()
        column.addWidget(self.time)
        self.settings = {
            ELEMENT_SPECTRUM: SpectrumSettings(self._host, view), ELEMENT_PROGRESS: ProgressSettings(self._host, view),
            ELEMENT_COVER: CoverSettings(self._host, view), ELEMENT_TITLE: TitleSettings(self._host, view),
            "image": ImageSettings(self._host, view),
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
        self.tabs.moved.connect(self._move_layer)
        self.tabs.timingRequested.connect(self._toggle_time)
        self.tabs.insertRequested.connect(self._browse_images)
        self.tabs.deleteRequested.connect(self._delete_image)
        self.time.changed.connect(lambda key, time: self._edit(elements=self.elements.with_timing(key, time)))
        self.players.picked.connect(self._pick_player)
        self.players.opened.connect(self._redraw.start)
        self.styles.picked.connect(self._pick_style)
        for name, section in self.settings.items():
            section.changed.connect(lambda values, final, key=name: self._change(
                self.current if key == "image" else key, values, final))
            section.songChanged.connect(lambda values: self._edit(**values))
            section.followToggled.connect(self._set_follow)
            section.sizeReset.connect(self._reset_size)
        self.settings[ELEMENT_COVER].browseRequested.connect(self.coverBrowseRequested)
        self.settings["image"].browseRequested.connect(lambda: self._browse_images(self.current))
        self.settings["image"].duplicateRequested.connect(self._duplicate_image)
        canvas = self.stage.canvas
        canvas.picked.connect(self.select)
        canvas.changed.connect(self._drag)
        canvas.opened.connect(self._open)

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
            bind(self.audio_hint.setText, "视频没有音轨，请添加独立音频或关闭可视化。" if video
                 else "请先添加音频，或在导出前关闭可视化。")
            bind(self.audio_button.setText, "添加音频…")
        self.no_audio.setVisible(self.config.enabled and not available)

    def set_output_size(self, size) -> None:
        if tuple(size) == self._size:
            return
        self._size = tuple(size)
        if self._fresh:
            self.config = new_visualizer_config(self._aspect())
        self.stage.canvas.set_output(self._size)
        self.backdrop.output_size = self._size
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

    def _edit(self, **changes) -> None:
        config = with_edited_song(self.config, replace(self.config, **changes).normalized())
        if config == self.config:
            return
        self._fresh = False
        self.config = self._followed(config)
        self._show()
        self.edited.emit(self.config)

    def activate(self) -> None:
        """Turn the visualizer on with the current settings (used by the empty-state shortcut)."""
        self._edit(enabled=True)

    def _change(self, name: str, values: dict[str, Any], final: bool) -> None:
        if final:
            self._trial = None
            self._edit_element(name, values)
        else:
            self._trial = self.elements.with_part(name, replace(self.elements.part(name), **values))
        self.stage.canvas.show_elements(self.current, self._trial or self.elements)
        if not self._redraw.isActive():
            self._redraw.start()

    def _edit_element(self, name: str, values: dict[str, Any]) -> None:
        before = self.elements.part(name)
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
        elements = self.elements.with_part(name, part)
        if any(field in values for field in FOLLOWING.get(name, ())):
            elements = replace(elements, follow_background=False)
        self._edit(elements=elements)

    def _aspect(self) -> float:
        return self._size[0] / max(self._size[1], 1)

    def _toggle_element(self, name: str, on: bool) -> None:
        self.flush()
        self.current = name
        self._edit_element(name, {"enabled": on})

    def _move_layer(self, name, index):
        self.flush()
        order = list(self.elements.order)
        order.remove(name)
        order.insert(index, name)
        self.current = name
        self._edit(elements=replace(self.elements, order=tuple(order)))

    def _toggle_time(self, name):
        opening = name != self.current or self.time.isHidden()
        self.select(name)
        self.time.setVisible(opening)
        self._show()

    def _image_size(self, path, width=None):
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if not reader.canRead() or size.isEmpty() or max(size.width(), size.height()) > 16384:
            return None
        if reader.transformation().value & 4:  # A quarter turn in the image metadata.
            size.transpose()
        w, h = size.width() / self._size[0], size.height() / self._size[1]
        scale = min(1., 1. / max(w, h)) if width is None else min(width / w, 4. / max(w, h))
        return dict(width=w * scale, height=h * scale)

    def _browse_images(self, key=None):
        self.flush()
        types = t("图片 (*.png *.jpg *.jpeg *.webp)")
        if key:
            old = self.elements.part(key)
            path, _ = QFileDialog.getOpenFileName(self, t("替换图片…"), str(Path(old.path).parent), types)
            paths = [path] if path else []
        else:
            paths, _ = QFileDialog.getOpenFileNames(self, t("插入图片"), "", types)
        if not paths:
            return
        parts = self.elements
        for path in reversed(paths):
            size = self._image_size(path, old.width if key else None)
            if not size:
                fluent_error(self, t("插入图片"), t("无法读取图片或图片过大：{path}", path=path))
                return
            if key:
                self._edit_element(key, dict(path=path, **(size if old.lock_aspect else {})))
                return
            image = ImageElement(path=path, **size)
            parts = parts.insert(image)
        self.current = parts.order[0]
        self._edit(elements=parts)

    def _duplicate_image(self):
        self.flush()
        key = self.current
        copy = self.elements.part(key).copied()
        elements = self.elements.insert(copy, self.elements.order.index(key))
        self.current = copy.key
        self._edit(elements=elements.with_timing(copy.key, elements.timing(key)))

    def _delete_image(self, key):
        self.flush()
        elements = self.elements.remove_image(key)
        if self.current == key:
            self.current = elements.order[min(self.elements.order.index(key), len(elements.order) - 1)]
        self._edit(elements=elements)

    def _pick_player(self, scene: str) -> None:
        self.flush()
        if scene.startswith("user:") and not self.player_library.resolve(scene):
            return
        self.player_library.last_choice = scene
        config = self._player_config(scene)
        if self.current not in config.elements.order or not config.elements.part(self.current).enabled:
            self.current = next((name for name in VISUALIZER_ELEMENTS if getattr(config.elements, name).enabled),
                                ELEMENT_SPECTRUM)
        self._edit(enabled=True, mode=MODE_ELEMENTS, elements=config.elements,
                   info_font=config.info_font, info_bold=config.info_bold)
        self.player_library.sync()

    def _player_config(self, key):
        item = self.player_library.resolve(key)
        if item is not None:
            return self.player_library.applied(item)
        config = replace(self.config, elements=player_elements(key, self._aspect(), self.elements))
        theme = PLAYER_THEMES.get(key)
        if theme is None:
            return config
        return scene_inks(theme, config.elements, self._background_pixels()).apply(config)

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
        part = self.elements.part(self.current)
        if isinstance(part, ImageElement):
            if size := self._image_size(part.path):
                self._edit_element(self.current, size)
            return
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
        elif name not in VISUALIZER_ELEMENTS:
            self._browse_images(name)

    def _drag(self, name: str, values: dict[str, float], final: bool) -> None:
        if final:
            self._edit_element(name, values)
        else:
            if name in self.elements.order:
                self._show_settings(replace(self.elements.part(name), **values))

    # ------------------------------------------------------------------ showing

    def _show(self) -> None:
        config, free = self.config, self.config.mode == MODE_ELEMENTS
        if self.current not in self.elements.order:
            self.current = self.elements.order[0]
        self._sync_slots()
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
            section.setVisible(shown and name == self._section_key())
        self.style_card.setVisible(not config.enabled or self.current == ELEMENT_SPECTRUM)
        self.library.save_button.setEnabled(shown)
        self.library.export_button.setEnabled(shown)
        self._show_scene(not free)
        self.player_library.sync()
        if not shown:
            self.time.hide()
        self.tabs.show_elements(self.current, config.elements, not self.time.isHidden())
        self._sync_time()
        self.stage.canvas.show_elements(self.current, config.elements)
        self.styles.set_chosen(self._chosen_style())
        self._show_settings(config.elements.part(self.current))
        self._place_stage()
        self._redraw.start()
        if not shown:
            self.canvasHidden.emit()

    def _chosen_style(self) -> str:
        return self.library.chosen() if self.config.enabled else ""

    def _section_key(self):
        return self.current if self.current in VISUALIZER_ELEMENTS else "image"

    def _sync_time(self):
        if not self.time.isHidden():
            self.time.show_layer(self.current, self.elements.timing(self.current),
                                 self.context.duration_ms - self.context.lead_in_ms)

    def _show_settings(self, part) -> None:
        section = self.settings[self._section_key()]
        section.show_part(part, follow=self.elements.follow_background, size=self._size)
        section.show_song(self.config)

    def set_background_source(self, source) -> None:
        self.backdrop.set_source(source)
        if self.scene_editor is not None:
            self.scene_editor.allow_preset_background(self.backdrop.allows_preset_background)

    def _show_scene(self, shown: bool) -> None:
        # One set of background controls, shared by both visualizer modes.
        slot = self._scene_design if shown else self._player_design
        if slot.indexOf(self.backdrop) < 0:
            slot.addWidget(self.backdrop)
            self.backdrop.show()
        if shown and self.scene_editor is None:
            self.scene_editor = self._make_scene_editor()
            self.scene_editor.allow_preset_background(self.backdrop.allows_preset_background)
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
        """The background or the length changed. A hidden page reads them when it is shown."""
        if self.isVisible():
            self._reload.start()

    def _read_context(self) -> None:
        if self.current == ELEMENT_TITLE:
            self.settings[ELEMENT_TITLE].show_song(self.config)
        self._redraw.start()
        if self.context_provider is None:
            return
        self.context = self.context_provider()
        self._sync_time()
        source = self.context.background
        if source != self._behind.source:
            self._pixels = None
        self._behind.set_source(source, self.context.ffmpeg_dir)

    def _sync_slots(self):
        canvas = self.stage.canvas
        removed = self._slots.keys() - set(self.elements.order)
        for name in removed:
            slot = self._slots.pop(name)
            self.line.discard(slot)
            slot.clear()
            slot.deleteLater()
            canvas.set_picture(name, None)
        for name in self.elements.order:
            if name not in self._slots:
                self._slots[name] = SkiaThumbnailSlot(canvas)
                self.line.serve(self._slots[name])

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
        for name in sorted(config.elements.order, key=lambda name: name != self.current):
            part = config.elements.part(name)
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
        self.line.ask(wanted)

    def _player_picture(self, entry: StyleEntry):
        config = self._player_config(entry.key)
        elements = config.elements
        if elements.follow_background:
            pixels = self._background_pixels()
            if pixels is not None:
                elements = follow_background(elements, pixels)
        style = self.style_provider() if self.style_provider is not None else Style()
        return player_clip(replace(config, elements=elements), style, self._size, self._behind.source)

    def _picture_ready(self, name: str, frame: Frame) -> None:
        self.stage.canvas.set_picture(name, Picture(self._slots[name].loop, frame))

    # ------------------------------------------------------------------ background and colors

    def _show_background(self) -> None:
        moment = self.context.playhead_ms - self.context.lead_in_ms
        source = self._behind.source
        self.stage.canvas.set_media(source if self.stage.isVisible() else None, moment)
        # Keep the palette stable while the canvas animates the photo or GIF.
        animated = source and (source.is_gif or source.has_image_animation)
        shown = self._behind.at(0 if animated else moment, self._size)
        if shown is None:
            return
        if not animated or not self.stage.isVisible():
            self.stage.canvas.set_background(*shown)
        if self.players.strip.isVisible():
            self.players.strip.set_backdrop(self._backdrop(*shown, whole=True))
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
            shown = self._behind.at(moment, self._size)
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
