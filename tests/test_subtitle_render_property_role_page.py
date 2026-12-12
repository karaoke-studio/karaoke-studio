"""Focused composition contracts for the subtitle role-property page."""

from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    DynamicStackedWidget,
)
from krok_helper.subtitle_render.frontend.properties.roles.page import (
    RolePropertyPageBuilder,
)


class _Container(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.parts = None
        self.spacing = None

    def set_widgets(self, *widgets) -> None:
        self.parts = widgets

    def set_spacing(self, spacing: int) -> None:
        # 真实宿主给的是 ResponsivePropertyPair（有 set_spacing）；桩只需记账。
        self.spacing = spacing


class _Host:
    def __init__(self) -> None:
        self.updates = []
        self.font_script_changes = []
        self.font_page_syncs = 0
        self.apply_font_requests = 0

    def _make_scheme_navigation(self, parent):
        return QWidget(parent)

    def _make_color_section(self, parent=None, *, inline=False):
        assert inline
        return QWidget(parent)

    def _make_font_section(self, parent=None, *, inline=False):
        assert inline
        return QWidget(parent)

    def _make_font_settings_page(self, subject, script, parent):
        page = QWidget(parent)
        page.setObjectName(f"{subject}:{script}")
        return page

    def _on_font_script_changed(self, script):
        self.font_script_changes.append(script)

    def _sync_font_settings_page(self):
        self.font_page_syncs += 1

    def _on_apply_font_to_roles_requested(self):
        self.apply_font_requests += 1

    def _update_style(self, **changes):
        self.updates.append(changes)


def _plain_card():
    card = QWidget()
    return card, QVBoxLayout(card)


def test_role_builder_preserves_composition_order_and_contracts(qapp) -> None:
    host = _Host()
    section = RolePropertyPageBuilder(
        host,
        plain_card_factory=_plain_card,
        role_header_factory=_Container,
        font_preview_factory=QWidget,
        property_pair_factory=_Container,
    ).make_font_color_section()

    assert section is host._scheme_section
    assert host._font_preview_requested is True
    assert host._font_preview_widget.parentWidget() is host._color_section
    assert host._font_color_row.parts[0] is host._color_section
    assert host._font_color_row.parts[2] is host._font_section
    assert host._font_color_row.spacing == 6
    divider = host._font_color_row.parts[1]
    assert divider.objectName() == "SubtitlePropertyInnerDivider"
    assert divider.width() == 1


def test_role_font_builder_preserves_page_order_and_flags(qapp) -> None:
    host = _Host()
    builder = RolePropertyPageBuilder(
        host,
        plain_card_factory=_plain_card,
        role_header_factory=_Container,
        font_preview_factory=QWidget,
        property_pair_factory=_Container,
    )
    section = builder.make_font_section()

    assert section.header.text() == "字体"
    assert isinstance(host._font_tab_stack, DynamicStackedWidget)
    assert host._font_tab_stack.count() == 4
    assert [host._font_tab_stack.widget(i).objectName() for i in range(4)] == [
        "main:japanese",
        "main:latin",
        "ruby:japanese",
        "ruby:latin",
    ]
    assert host._font_stroke_controls == {}
    assert host._font_controls == {}
    assert host._font_size_follow_checks == {}
    assert host._ruby_anchor_check.toolTip() == "该角色的注音参与高度计算"


def test_role_font_builder_routes_role_flags(qapp) -> None:
    host = _Host()
    builder = RolePropertyPageBuilder(
        host,
        plain_card_factory=_plain_card,
        role_header_factory=_Container,
        font_preview_factory=QWidget,
        property_pair_factory=_Container,
    )
    # Keep the parent alive while exercising its child controls.
    section = builder.make_font_section()
    assert section.isAncestorOf(host._ruby_anchor_check)

    # 斜体勾选框已按槽下沉到字体页面（见 roles/font.py），卡片底部只剩
    # 参与注音高度计算；页面构造在 fake host 里被跳过，这里只验底部旗标。
    assert not hasattr(host, "_italic_check")
    host._ruby_anchor_check.setChecked(True)
    host._apply_font_to_roles_button.click()

    assert host.updates == [
        {"affects_ruby_anchor": True},
    ]
    assert host.apply_font_requests == 1
