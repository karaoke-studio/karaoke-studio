"""Stable registry for subtitle property-panel pages."""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

from .background import BackgroundViews


@dataclass(frozen=True)
class PropertyPageDefinition:
    """Navigation identity and host builder contract for one property page."""

    route_key: str
    label: str
    builder: Callable[[Any, Callable[[], Any], Callable[[Any, Any], Any]], Any]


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


def _build_layout_page(host: Any, scroll_page: Callable, _section_pair: Callable) -> Any:
    scroll, layout = scroll_page()
    layout.addWidget(host._make_layout_section())
    yield
    layout.addWidget(host._make_layout_project_section())
    layout.addStretch(1)
    yield
    return scroll


def _build_timing_page(host: Any, scroll_page: Callable, _section_pair: Callable) -> Any:
    scroll, layout = scroll_page()
    for section in host._make_timing_sections():
        layout.addWidget(section)
        yield
    layout.addStretch(1)
    return scroll


def _build_effects_page(host: Any, scroll_page: Callable, _section_pair: Callable) -> Any:
    scroll, layout = scroll_page()
    presets = host._make_effect_preset_bar()
    layout.addWidget(presets)
    for make_section in (
        host._make_animation_section, host._make_post_filter_section,
        host._make_volume_section, host._make_lit_section, host._make_line_band_section,
    ):
        yield from section_steps(make_section())
        yield
    # 各特效的先后与上下关系由演出轨表示，这里一次装齐。
    board = host._make_effect_board()
    # 全局特效预设不含角色动效，编辑角色时隐藏保存和应用入口。
    board.scope_bar.scopeChanged.connect(lambda scope: presets.setVisible(scope != "role"))
    layout.addWidget(board)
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
    views = BackgroundViews(scroll)
    host._background_views = views
    layout.addWidget(views)
    views.add("media", host._make_background_source_section())
    yield
    views.add("media", host._make_audio_source_section())
    yield
    views.add("media", host._make_screen_size_section())
    yield
    views.add("visualizer", host._make_visualizer_board(views))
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
