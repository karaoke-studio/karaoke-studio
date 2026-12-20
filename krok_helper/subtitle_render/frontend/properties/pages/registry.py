"""Stable registry for subtitle property-panel pages."""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PropertyPageDefinition:
    """Navigation identity and host builder contract for one property page."""

    route_key: str
    label: str
    builder: Callable[[Any, Callable[[], Any], Callable[[Any, Any], Any]], Any]

    @property
    def builder_name(self) -> str:
        return self.builder.__name__


def finish_construction(steps: Generator):
    """Synchronous callers consume the same steps as idle prewarming."""
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def section_steps(section):
    """Small/custom section factories may return their widget immediately."""
    if isinstance(section, Generator):
        return (yield from section)
    return section


def _build_role_page(host: Any, scroll_page: Callable, _section_pair: Callable) -> Any:
    scroll, layout = scroll_page()
    host._font_color_section = yield from section_steps(host._make_font_color_section())
    host._role_section = host._font_color_section
    layout.addWidget(host._font_color_section)
    layout.addStretch(1)
    yield
    return scroll


def _build_layout_page(
    host: Any,
    scroll_page: Callable,
    section_pair: Callable,
) -> Any:
    scroll, layout = scroll_page()
    layout.addWidget(host._make_row_structure_section())
    yield
    host._ruby_section = host._make_ruby_section()
    layout.addWidget(
        section_pair(host._ruby_section, host._make_vertical_layout_section())
    )
    yield
    viewport = host._make_viewport_section()
    viewport.set_expanded(False)
    layout.addWidget(viewport)
    layout.addStretch(1)
    yield
    return scroll


def _build_timing_page(host: Any, scroll_page: Callable, _section_pair: Callable) -> Any:
    scroll, layout = scroll_page()
    layout.addWidget(host._make_timing_section())
    yield
    layout.addWidget(host._make_overlap_section())
    layout.addStretch(1)
    yield
    return scroll


def _build_effects_page(host: Any, scroll_page: Callable, _section_pair: Callable) -> Any:
    scroll, layout = scroll_page()
    layout.addWidget(host._make_effect_preset_bar())
    animation = yield from section_steps(host._make_animation_section())
    layout.addWidget(animation)
    yield
    layout.addWidget(host._make_scanline_section())
    yield
    layout.addWidget(host._make_particle_section())
    yield
    layout.addWidget(host._make_post_filter_section())
    yield
    volume = yield from section_steps(host._make_volume_section())
    layout.addWidget(volume)
    yield
    lit = yield from section_steps(host._make_lit_section())
    layout.addWidget(lit)
    yield
    # 行背景带排在音量柱/指示灯之后（2026-10-23 用户口径）。
    line_band = yield from section_steps(host._make_line_band_section())
    layout.addWidget(line_band)
    layout.addStretch(1)
    return scroll


def _build_title_page(host: Any, scroll_page: Callable, _section_pair: Callable) -> Any:
    scroll, layout = scroll_page()
    title = yield from section_steps(host._make_title_page())
    layout.addWidget(title)
    layout.addStretch(1)
    yield
    return scroll


def _build_background_page(
    host: Any,
    scroll_page: Callable,
    _section_pair: Callable,
) -> Any:
    scroll, layout = scroll_page()
    layout.addWidget(host._make_background_source_section())
    yield
    layout.addWidget(host._make_audio_visualizer_section())
    yield
    layout.addWidget(host._make_screen_size_section())
    layout.addStretch(1)
    yield
    return scroll


def _build_rolls_page(
    host: Any,
    scroll_page: Callable,
    _section_pair: Callable,
) -> Any:
    scroll, layout = scroll_page()
    rolls = yield from section_steps(host._make_rolls_section())
    layout.addWidget(rolls)
    layout.addStretch(1)
    yield
    return scroll


PROPERTY_PAGE_DEFINITIONS = (
    PropertyPageDefinition("font", "角色", _build_role_page),
    PropertyPageDefinition("layout", "布局", _build_layout_page),
    PropertyPageDefinition("timing", "时间", _build_timing_page),
    PropertyPageDefinition("effects", "特效", _build_effects_page),
    PropertyPageDefinition("title", "标题", _build_title_page),
    PropertyPageDefinition("background", "背景/音频", _build_background_page),
    PropertyPageDefinition("rolls", "前黑/后黑", _build_rolls_page),
)

PROPERTY_PAGE_SPECS = tuple(
    (definition.route_key, definition.label)
    for definition in PROPERTY_PAGE_DEFINITIONS
)


def iter_property_pages(
    host: Any,
    *,
    scroll_page_factory: Callable[[], Any],
    section_pair_factory: Callable[[Any, Any], Any],
    deferred: dict[str, Generator] | None = None,
) -> Generator[None, None, tuple[Any, ...]]:
    """Yield between sections while keeping the unfinished pages private."""
    pages = []
    for definition in PROPERTY_PAGE_DEFINITIONS:
        route = definition.route_key
        # The output controls read screen settings even for an empty project.
        if deferred is not None and route != "background":
            # Keep the final scroll area in the stack, so neither the route
            # nor the parent of partially constructed controls ever changes.
            slot = scroll_page_factory()
            steps = definition.builder(host, lambda slot=slot: slot, section_pair_factory)
            if route == "font":
                next(steps)  # Role navigation is used even by a hidden editor.
            deferred[route] = steps
            pages.append(slot[0])
            continue
        page = yield from definition.builder(host, scroll_page_factory, section_pair_factory)
        pages.append(page)
    return tuple(pages)


def build_property_pages(
    host: Any,
    *,
    scroll_page_factory: Callable[[], Any],
    section_pair_factory: Callable[[Any, Any], Any],
) -> tuple[Any, ...]:
    """Build registered pages through the current host implementation boundary."""
    steps = iter_property_pages(
        host, scroll_page_factory=scroll_page_factory,
        section_pair_factory=section_pair_factory,
    )
    return finish_construction(steps)


def property_page_index(route_key: str) -> int | None:
    """Resolve a navigation route without exposing registry traversal to callers."""
    for index, definition in enumerate(PROPERTY_PAGE_DEFINITIONS):
        if definition.route_key == route_key:
            return index
    return None
