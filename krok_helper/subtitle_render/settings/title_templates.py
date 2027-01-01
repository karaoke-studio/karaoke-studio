"""Titles the user saved for other projects: text, place, size, look and time."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace

from krok_helper.subtitle_render.domain.models import (
    TITLE_GLOBAL_SCHEME,
    TITLE_SCHEME_NAME,
    Style,
    SubtitleStyleScheme,
    TitleOverlay,
    TitleTimeWindow,
    rescale_scheme_font_sizes,
    subtitle_style_scheme_from_dict,
    subtitle_style_scheme_to_dict,
    title_overlay_from_dict,
    title_overlay_to_dict,
)
from krok_helper.subtitle_render.domain.title_rows import scale_title_rows
from krok_helper.subtitle_render.engine.style.title_semantics import resolve_title_timing, title_place

from .layout_presets import rescale_preset_layout

TITLE_TEMPLATES_SETTINGS_KEY = "title_templates"
"""字幕渲染设置命名空间里保存标题模板的键（多实例共享，偏好重置保留）。"""

_END_TOLERANCE_MS = 200


@dataclass(frozen=True)
class TitleTemplate:
    name: str
    title: TitleOverlay
    height: int  # Output height its pixels belong to.
    total_ms: int = 0  # Length of the song it was saved from.
    scheme: SubtitleStyleScheme | None = None


def capture_title(style: Style, title: TitleOverlay, name: str, total_ms: int) -> TitleTemplate:
    """Copy a title without anything that belongs to this song or project only."""
    title = resolve_title_timing(style, title)
    kept = replace(
        title, name=name, enabled=True, char_role_labels=[], guide_symbols={}, inline_guide_symbols={},
        title_id="", time_source_id=None, purpose="template", layout_index=None, own_layout=title_place(style, title),
    )
    return TitleTemplate(name, kept, style.layout_reference_height, total_ms,
                         deepcopy(style.custom_style_schemes.get(title.scheme_name)) if title.scheme_name else None)


def apply_template(style: Style, template: TitleTemplate, total_ms: int) -> tuple[Style, TitleOverlay]:
    """Return the title for this project, and the style with its color scheme if that was missing."""
    height = style.layout_reference_height

    def scaled(value: int) -> int:
        return int(height * value / template.height)

    title = replace(
        deepcopy(template.title),
        own_layout=rescale_preset_layout(template.title.own_layout, template.height, height),
        row_styles=scale_title_rows(
            template.title.row_styles, scaled, lambda place: rescale_preset_layout(place, template.height, height)),
    )
    if title.show_mode == "custom":
        title = replace(title, custom_windows=_fit_windows(title.custom_windows, template.total_ms, total_ms))
    name = title.scheme_name
    if name and name not in (TITLE_SCHEME_NAME, TITLE_GLOBAL_SCHEME) and name not in style.custom_style_schemes:
        if template.scheme is None:
            title = replace(title, scheme_name=None)
        else:
            scheme = rescale_scheme_font_sizes(deepcopy(template.scheme), template.height, height)
            style = replace(style, custom_style_schemes={**style.custom_style_schemes, name: scheme})
    return style, title


def _fit_windows(windows, saved_total: int, total: int) -> list[TitleTimeWindow]:
    """A segment that ran to the end of its song runs to the end of this one."""
    if not saved_total or not total:
        return list(windows)
    fitted = []
    for window in windows:
        end = total if abs(window.end_ms - saved_total) <= _END_TOLERANCE_MS else min(window.end_ms, total)
        if end > window.begin_ms:
            fitted.append(replace(window, end_ms=end))
    return fitted


def _to_row(template: TitleTemplate) -> dict:
    row = {"name": template.name, "height": template.height, "total_ms": template.total_ms,
           "title": title_overlay_to_dict(template.title)}
    if template.scheme is not None:
        row["scheme"] = subtitle_style_scheme_to_dict(template.scheme)
    return row


def _positive(value, default: int) -> int:
    return int(value) if isinstance(value, (int, float)) and value > 0 else default


def templates_from_rows(rows: object) -> list[TitleTemplate]:
    found = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or not isinstance(row.get("title"), dict):
            continue
        name = str(row.get("name") or "").strip()
        title = title_overlay_from_dict(row["title"])
        if not name or title is None or title.own_layout is None:
            continue
        scheme = row.get("scheme")
        found.append(TitleTemplate(
            name, title, _positive(row.get("height"), 1080), _positive(row.get("total_ms"), 0),
            subtitle_style_scheme_from_dict(scheme) if isinstance(scheme, dict) else None))
    return found


def with_template(rows: object, template: TitleTemplate) -> list[dict]:
    """Add a template, or replace the one with the same name."""
    kept = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    for index, row in enumerate(kept):
        if row.get("name") == template.name:
            kept[index] = _to_row(template)
            return kept
    return [*kept, _to_row(template)]


def without_template(rows: object, name: str) -> list[dict]:
    kept = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    return [row for row in kept if row.get("name") != name]


class InMemoryTitleTemplates:
    """Templates of a panel without a settings file."""

    def __init__(self) -> None:
        self._rows: list[dict] = []

    def load(self) -> list[TitleTemplate]:
        return templates_from_rows(self._rows)

    def update(self, change: Callable[[object], list[dict]]) -> list[TitleTemplate]:
        self._rows = change(deepcopy(self._rows))
        return self.load()


class SettingsTitleTemplates:
    """Templates in the settings file. Every change starts from what is on disk."""

    def __init__(self, settings_store) -> None:
        self._settings = settings_store

    def load(self) -> list[TitleTemplate]:
        try:
            data = self._settings.load()
        except Exception:  # noqa: BLE001 - an unreadable settings file has no templates
            return []
        return templates_from_rows(data.get(TITLE_TEMPLATES_SETTINGS_KEY))

    def update(self, change: Callable[[object], list[dict]]) -> list[TitleTemplate]:
        return templates_from_rows(self._settings.update_field(TITLE_TEMPLATES_SETTINGS_KEY, change))


__all__ = ["InMemoryTitleTemplates", "SettingsTitleTemplates", "TITLE_TEMPLATES_SETTINGS_KEY", "TitleTemplate",
           "apply_template", "capture_title", "templates_from_rows", "with_template", "without_template"]
