"""Schema-aware merging for forward-compatible subtitle data."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import fields
from typing import Any, Optional

from ..domain.background import ImagePlacement


AUTHORITATIVE_MAPPING_PATHS = frozenset(
    {
        ("style", "custom_style_schemes"),
        ("style", "singer_style_overrides"),
        ("style", "default_layout_by_row_count"),
        ("extra_subtitle_sources", "[]", "hidden_lines"),
        ("audio_visualizer", "elements", "timings"),
    }
)


def merge_extensible_value(
    source: Any,
    current: Any,
    *,
    path: tuple[str, ...],
) -> Any:
    """Merge unknown nested fields without reviving removed user-owned entries."""

    if isinstance(source, dict) and isinstance(current, dict):
        if path in AUTHORITATIVE_MAPPING_PATHS or path[-2:] == (
            "line_inline_guide_symbols", "[]"
        ):
            merged: dict[Any, Any] = {}
        else:
            merged = deepcopy(source)
        if path == ("audio_visualizer", "elements"):
            for key in ("images", "order", "timings"):
                if key not in current:
                    merged.pop(key, None)
        if path == ("background",):
            # Omitted defaults are resets, including switching an effect off.
            for key in ("motion", "media_motion", "image_placement"):
                if key not in current:
                    merged.pop(key, None)
        if path == ("background", "image_placement"):
            for field in fields(ImagePlacement):
                merged.pop(field.name, None)
        if path == ("extra_subtitle_sources", "[]"):
            # A removed source selection is owned state, not a future extension.
            # Replacing a grouped slot with a whole file must not revive it.
            for key in (
                "source_line_group", "sug_source_id", "sug_axis_singer_ids",
                "display_timing", "hidden_lines",
            ):
                merged.pop(key, None)
        if "gradient_stops" in current:
            # The editable route belongs to the current stops; a paint written
            # without one must not inherit the route of the gradient it replaced.
            merged.pop("gradient_path", None)
        for key, current_value in current.items():
            source_value = source.get(key)
            if isinstance(current_value, (dict, list)) and isinstance(
                source_value, type(current_value)
            ):
                merged[key] = merge_extensible_value(
                    source_value,
                    current_value,
                    path=(*path, str(key)),
                )
            else:
                merged[key] = deepcopy(current_value)
        return merged

    if isinstance(source, list) and isinstance(current, list):
        used_source_indices: set[int] = set()
        merged_items: list[Any] = []
        for index, current_value in enumerate(current):
            source_index = _matching_source_list_index(
                source,
                current_value,
                path=path,
                fallback=index,
                used=used_source_indices,
            )
            if source_index is None:
                merged_items.append(deepcopy(current_value))
                continue
            used_source_indices.add(source_index)
            source_value = source[source_index]
            if isinstance(current_value, (dict, list)) and isinstance(
                source_value, type(current_value)
            ):
                merged_items.append(
                    merge_extensible_value(
                        source_value,
                        current_value,
                        path=(*path, "[]"),
                    )
                )
            else:
                merged_items.append(deepcopy(current_value))
        return merged_items

    return deepcopy(current)


def _matching_source_list_index(
    source: list[Any],
    current_value: Any,
    *,
    path: tuple[str, ...],
    fallback: int,
    used: set[int],
) -> Optional[int]:
    identity_key = None
    if path == ("style", "layouts"):
        identity_key = "layout_id"
    elif path == ("extra_subtitle_sources",):
        identity_key = "path"
    elif path == ("style_presets",):
        identity_key = "id"
    elif path == ("audio_visualizer", "elements", "images"):
        identity_key = "key"
    if identity_key and isinstance(current_value, dict):
        identity = str(current_value.get(identity_key) or "").strip()
        if identity:
            for index, source_value in enumerate(source):
                if index in used or not isinstance(source_value, dict):
                    continue
                if str(source_value.get(identity_key) or "").strip() == identity:
                    if path == ("extra_subtitle_sources",) and (
                        source_value.get("source_line_group") != current_value.get("source_line_group")
                        or source_value.get("sug_source_id") != current_value.get("sug_source_id")
                    ):
                        continue
                    return index
    if path == ("audio_visualizer", "elements", "images"):
        return None  # A new layer can occupy the old index after a deletion.
    if 0 <= fallback < len(source) and fallback not in used:
        if path == ("extra_subtitle_sources",) and any(
            isinstance(item, dict) and item.get("sug_source_id") is not None
            for item in (source[fallback], current_value)
        ):
            # A different output can occupy the same position after a SUG split or reorder.
            return None
        return fallback
    return None
