"""Single-filter shorthands for tests written before post filters could stack.

The flat ``post_filter_*`` keywords edit the first filter of ``Style.post_filters``,
which is what those fields meant when a style held one filter.
"""

from dataclasses import replace

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride, PostFilterEntry

_FIELDS = {
    "post_filter_kind": "kind",
    "post_filter_trigger": "trigger",
    "post_filter_strength_pct": "strength_pct",
    "post_filter_param_pct": "param_pct",
    "post_filter_starburst_mode": "starburst_mode",
    "post_filter_turbulence_preset": "turbulence_preset",
}


def with_post_filter(style, **changes):
    """``dataclasses.replace`` that also accepts the single-filter fields."""
    flat = {_FIELDS[key]: changes.pop(key) for key in list(changes) if key in _FIELDS}
    if flat:
        entries = tuple(style.post_filters) or (PostFilterEntry(),)
        changes["post_filters"] = (replace(entries[0], **flat), *entries[1:])
    return replace(style, **changes)


def filter_style(**changes) -> Style:
    return with_post_filter(Style(), **changes)


def first_filter(style) -> PostFilterEntry:
    return style.post_filters[0] if style.post_filters else PostFilterEntry()


def line_filter(kind, trigger="always", strength_pct=50, param_pct=50,
                turbulence_preset="standard", starburst_mode="static") -> LinePostFilterOverride:
    """A per-line override holding one filter (argument order of the old single-filter override)."""
    return LinePostFilterOverride(filters=(PostFilterEntry(
        kind=kind, trigger=trigger, strength_pct=strength_pct, param_pct=param_pct,
        turbulence_preset=turbulence_preset, starburst_mode=starburst_mode,
    ),))


def edit_line_filter(override: LinePostFilterOverride, **changes) -> LinePostFilterOverride:
    """Change the first filter of a per-line override."""
    first, *rest = override.filters
    return LinePostFilterOverride(filters=(replace(first, **changes), *rest))
