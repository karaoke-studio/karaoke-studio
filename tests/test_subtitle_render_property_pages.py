"""Contracts for the property-panel page registry."""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.properties.pages import registry
from krok_helper.subtitle_render.frontend.properties.pages.registry import (
    PROPERTY_PAGE_DEFINITIONS,
    PROPERTY_PAGE_SPECS,
    build_property_pages,
    property_page_index,
)


def test_property_page_registry_preserves_navigation_order_and_labels() -> None:
    assert PROPERTY_PAGE_SPECS == (
        ("font", "角色"),
        ("layout", "布局"),
        ("timing", "时间"),
        ("effects", "特效"),
        ("title", "标题"),
        ("background", "背景/音频"),
        ("rolls", "前黑/后黑"),
    )
    assert len({item.route_key for item in PROPERTY_PAGE_DEFINITIONS}) == len(
        PROPERTY_PAGE_DEFINITIONS
    )


def test_property_page_registry_builds_each_host_page_once_in_order(monkeypatch) -> None:
    calls: list[str] = []

    class Layout:
        def addWidget(self, widget) -> None:
            calls.append(f"widget:{widget}")

        def addStretch(self, stretch: int) -> None:
            calls.append(f"stretch:{stretch}")

    class Views:
        def __init__(self, parent) -> None:
            pass

        def add(self, key: str, widget) -> None:
            calls.append(f"{key}:{widget}")

    monkeypatch.setattr(registry, "BackgroundViews", Views)

    class Host:
        def __getattr__(self, name: str):
            if name.startswith("_make_"):
                return lambda *_: calls.append(name) or name
            raise AttributeError(name)

    host = Host()
    page_number = 0

    def scroll_page():
        nonlocal page_number
        page_number += 1
        return f"page:{page_number}", Layout()

    def section_pair(left, right):
        calls.append(f"pair:{left}:{right}")
        return f"pair:{left}:{right}"

    pages = build_property_pages(
        host,
        scroll_page_factory=scroll_page,
        section_pair_factory=section_pair,
    )

    assert pages == tuple(f"page:{index}" for index in range(1, 8))
    assert calls.count("stretch:1") == 7
    assert calls.index("_make_animation_section") < calls.index("_make_lit_section")
    # 标题页自多标题列表改造后由单一入口 _make_title_page 构建。
    assert calls.index("_make_title_page") < calls.index(
        "_make_background_source_section"
    )
    assert calls.index("_make_background_source_section") < calls.index(
        "_make_screen_size_section"
    )
    # 布局页：当前布局在前，整个工程的设置单独一张卡片。
    assert calls.index("_make_layout_section") < calls.index("_make_layout_project_section")
    assert host._role_section == host._font_color_section


def test_property_page_registry_resolves_routes_without_leaking_traversal() -> None:
    assert property_page_index("font") == 0
    assert property_page_index("background") == 5
    assert property_page_index("rolls") == 6
    assert property_page_index("missing") is None
