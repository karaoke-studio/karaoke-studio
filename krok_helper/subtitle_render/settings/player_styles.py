"""Player templates retain overlay artwork, never the song text, cover or per-letter assignments."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from pathlib import Path, PureWindowsPath

from ..domain.audio_visualizer import AudioVisualizerConfig
from ..domain.models import TITLE_SCHEME_NAME, before_stroke_style
from ..domain.player_scenes import PLAYER_SCENES, player_elements, player_scene_of
from ..domain.player_title import title_appearance
from ..domain.visualizer_elements import VisualizerElements, elements_from_dict, elements_to_dict
from .visualizer_styles import NamedStyle, NamedStyles, style_name

PLAYER_STYLES_SETTINGS_KEY = "player_styles"
_HIDDEN_SCENES = "hidden_player_scenes"


def _appearance(style, role):
    from ..engine.style.style_semantics import effective_karaoke_colors, style_for_role

    merged = before_stroke_style(style_for_role(style, role or TITLE_SCHEME_NAME))
    return title_appearance(merged, effective_karaoke_colors(merged).before)


def _same_values(saved, clean):
    """Reject missing, unknown and coerced fields, including bool used as a number."""
    if isinstance(clean, dict):
        return (isinstance(saved, dict) and saved.keys() == clean.keys()
                and all(_same_values(saved[k], v) for k, v in clean.items()))
    return (type(saved) is type(clean) or type(saved) is int and type(clean) is float) and saved == clean


@dataclass(frozen=True)
class PlayerStyle(NamedStyle):
    format_id = "lin-k.player"
    max_bytes = 4 * 1024 * 1024  # Multiple pictures and per-layer time intervals.
    name: str
    elements: VisualizerElements
    aspect: float
    info_font: str
    info_bold: bool

    @classmethod
    def capture(cls, name: str, config: AudioVisualizerConfig, aspect: float, style=None):
        config = config.normalized()
        parts = config.elements
        look = parts.title.scene_style
        if look is None and style is not None:
            look = _appearance(style, parts.title.scheme_name)
        parts = replace(parts, title=replace(parts.title, char_role_labels=(), scene_style=look))
        if type(aspect) not in (float, int) or not isfinite(aspect) or not .01 <= aspect <= 100:
            raise ValueError("aspect")
        return cls(style_name(name), parts, float(aspect), config.info_font, config.info_bold)

    def row(self):
        parts = elements_to_dict(self.elements)
        del parts["title"]["char_role_labels"]
        return {"name": self.name, "aspect": self.aspect, "elements": parts,
                "info_font": self.info_font, "info_bold": self.info_bold}

    def encode(self) -> bytes:
        # Local library entries retain their artwork. Shared JSON refers only to adjacent files.
        images = tuple(replace(p, path=Path(p.path).name) for p in self.elements.images)
        return NamedStyle.encode(replace(self, elements=replace(self.elements, images=images)))

    @classmethod
    def load_file(cls, path: Path):
        item = super().load_file(path)
        images = []
        for image in item.elements.images:
            name = image.path
            if (name != PureWindowsPath(name).name or ":" in name or
                    Path(name).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp")):
                raise ValueError("image")
            images.append(replace(image, path=str(path.parent / name)))
        return replace(item, elements=replace(item.elements, images=tuple(images)))

    @classmethod
    def parse(cls, row):
        if not isinstance(row, dict):
            raise ValueError("style")
        config = AudioVisualizerConfig(elements=elements_from_dict(row.get("elements")),
                                       info_font=row.get("info_font"), info_bold=row.get("info_bold"))
        item = cls.capture(row.get("name"), config, row.get("aspect"))
        fields = item.row()
        # Older v1 players predate the four cover adjustments. Keep the rest of the schema strict.
        parts = row.get("elements")
        cover = parts.get("cover") if isinstance(parts, dict) else None
        effects = ("brightness", "shadow_strength", "shadow_blur", "shadow_offset")
        if isinstance(cover, dict) and not any(key in cover for key in effects):
            for key in effects:
                del fields["elements"]["cover"][key]
        if not _same_values({k: v for k, v in row.items() if k not in ("format", "version")}, fields):
            raise ValueError("fields")
        return item

    def placed(self, aspect: float) -> VisualizerElements:
        """Reflow intact presets. Keep manually placed centers and avoid stretching round objects."""
        parts = self.elements
        if self.aspect == aspect:
            return parts
        def fit(part):
            width = part.width * self.aspect / aspect
            # A side-aligned jacket must not be cut off when a wide layout is
            # imported on a narrow screen. Respect deliberate overhangs.
            room = 2 * min(part.x, 1 - part.x)
            scale = min(1., max(min(.9, room), part.width) / width)
            return replace(part, width=width * scale, height=part.height * scale)

        parts = replace(parts, images=tuple(fit(p) if p.lock_aspect else p for p in parts.images))
        scene = player_scene_of(parts, self.aspect)
        if scene:
            return player_elements(scene, aspect, parts)
        spectrum = parts.spectrum if parts.spectrum.layout == "line" else fit(parts.spectrum)
        return replace(parts, spectrum=spectrum, cover=fit(parts.cover)).normalized()

    def apply(self, current: AudioVisualizerConfig, aspect: float, style) -> AudioVisualizerConfig:
        parts = self.placed(aspect)
        if not parts.images and current.elements.images:
            # Applying an older template must not discard project-specific artwork.
            builtin = iter(parts.order)
            keys = {p.key for p in current.elements.images}
            order = tuple(k if k in keys else next(builtin) for k in current.elements.order)
            times = tuple(pair for pair in current.elements.timings if pair[0] in keys)
            parts = replace(parts, order=order, images=current.elements.images,
                            timings=tuple(sorted(parts.timings + times)))
        song = current.elements.title
        scheme = parts.title.scheme_name
        look = parts.title.scene_style
        if look:
            if (not scheme or scheme in style.custom_style_schemes) and look == _appearance(style, scheme):
                look = None  # Keep following an identical project role.
            else:
                scheme = None
        elif scheme and scheme not in style.custom_style_schemes:
            scheme = song.scheme_name
        title = replace(parts.title, char_role_labels=song.char_role_labels, scheme_name=scheme, scene_style=look)
        return replace(current, elements=replace(parts, title=title), info_font=self.info_font, info_bold=self.info_bold)


class PlayerStyles(NamedStyles):
    def __init__(self, store=None):
        super().__init__(PlayerStyle, PLAYER_STYLES_SETTINGS_KEY, store)
        self._hidden = []

    def hidden(self) -> set[str]:
        rows = self._store.load().get(_HIDDEN_SCENES) if self._store is not None else self._hidden
        return {key for key in PLAYER_SCENES if key in rows} if isinstance(rows, list) else set()

    def hide(self, key: str | None) -> None:
        """Hide a built-in in the picker only. None restores the original list."""
        def apply(rows):
            if key is None:
                return []
            current = rows if isinstance(rows, list) else []
            return [scene for scene in PLAYER_SCENES if scene == key or scene in current]

        if self._store is None:
            self._hidden = apply(self._hidden)
        else:
            self._store.update_field(_HIDDEN_SCENES, apply)
