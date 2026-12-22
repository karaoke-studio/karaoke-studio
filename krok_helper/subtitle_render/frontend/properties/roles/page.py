"""Role-property page composition isolated from the property panel host."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QWidget
from qfluentwidgets import CheckBox, PushButton

from krok_helper.subtitle_render.frontend.properties.pages.registry import finish_construction, section_steps
from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    DynamicStackedWidget,
)
from krok_helper.subtitle_render.frontend.properties.controls.layout import (
    inline_property_section,
    property_section,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.properties.controls.widgets import FolderTabPanel
from ..text import bind, caption


class RolePropertyPageBuilder:
    """Compose role navigation, preview, color and font sub-sections."""

    def __init__(
        self,
        host: Any,
        *,
        plain_card_factory: Callable[..., Any],
        role_header_factory: Callable[..., Any],
        font_preview_factory: Callable[..., Any],
        property_pair_factory: Callable[..., Any],
        editor_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._host = host
        self._plain_card_factory = plain_card_factory
        self._role_header_factory = role_header_factory
        self._font_preview_factory = font_preview_factory
        self._property_pair_factory = property_pair_factory
        self._editor_factory = editor_factory

    def make_font_color_section(self, *, incremental: bool = False):
        steps = self._make_font_color_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_font_color_section_steps(self):
        host = self._host
        section, layout = self._plain_card_factory()
        host._scheme_section = section
        if not getattr(host, "_appearance_only", False):
            role_navigation = host._make_scheme_navigation(section)
            layout.addWidget(role_navigation, 0, Qt.AlignmentFlag.AlignLeft)
            # Project loading needs the scheme selector before the editor.
            yield

        row = self._property_pair_factory(section)
        row.set_spacing(6)
        host._font_color_row = row
        host._color_section = yield from section_steps(host._make_color_section(parent=row, inline=True))
        yield
        if not getattr(host, "_appearance_only", False):
            host._font_preview_requested = True
            host._font_preview_widget = self._font_preview_factory(
                host._color_section
            )
            color_layout = host._color_section.layout()
            if color_layout is not None:
                color_layout.addWidget(host._font_preview_widget)
        host._font_section = yield from section_steps(host._make_font_section(parent=row, inline=True))
        yield
        for child in (host._color_section, host._font_section):
            child.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred,
            )

        divider = QFrame(row)
        divider.setObjectName("SubtitlePropertyInnerDivider")
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFixedWidth(1)
        divider.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Expanding,
        )
        themed(
            divider,
            lambda: (
                "QFrame#SubtitlePropertyInnerDivider { "
                f"background: {palette().card_border}; "
                "border: 0; "
                "}"
            ),
        )
        if self._editor_factory and not host._appearance_only:
            host._role_editor = self._editor_factory(host, row)
            row.set_widgets(host._role_editor, divider, host._role_editor.inspector)
        else:
            # The lower-reading dialog edits a single appearance without role navigation.
            row.set_widgets(host._color_section, divider, host._font_section)
        layout.addWidget(row)
        return section

    def make_font_section(
        self,
        parent: QWidget | None = None,
        *,
        inline: bool = False, incremental: bool = False,
    ):
        steps = self._make_font_section_steps(parent, inline=inline)
        return steps if incremental else finish_construction(steps)

    def _make_font_section_steps(
        self,
        parent: QWidget | None = None,
        *,
        inline: bool = False,
    ):
        host = self._host
        section, layout = (
            inline_property_section("字体", parent)
            if inline
            else property_section("字体")
        )
        host._font_tab_panel = FolderTabPanel(
            (("japanese", "日文"), ("latin", "英数")),
            (("main", "主文字"), ("ruby", "注音")),
            section,
        )
        host._font_tab_stack = DynamicStackedWidget(host._font_tab_panel)
        host._font_stroke_controls = {}
        host._font_controls = {}
        host._font_size_follow_checks = {}
        host._font_weight_follow_checks = {}
        host._font_italic_checks = {}
        font_pages = []
        for subject, script in (
            ("main", "japanese"),
            ("main", "latin"),
            ("ruby", "japanese"),
            ("ruby", "latin"),
        ):
            page = host._make_font_settings_page(
                subject,
                script,
                host._font_tab_stack,
            )
            host._font_tab_stack.addWidget(page)
            font_pages.append(page)
            yield
        for page in font_pages:
            page_layout = page.layout()
            if page_layout is not None:
                page_layout.activate()
        # 四个字体页行数不同（日文 3 行、英数 6 行），用 DynamicStackedWidget 按当前页
        # 报告高度，避免日文页被英数页撑高；同时锁定最宽最小宽度，切 tab 时两侧分栏
        # 比例与断点不跳变。
        max_page_width = max(
            (page.minimumSizeHint().width() for page in font_pages),
            default=0,
        )
        if max_page_width > 0:
            host._font_tab_stack.set_stable_width(max_page_width)
        host._font_tab_panel.content_layout.addWidget(host._font_tab_stack)
        host._font_tab_panel.leftChanged.connect(host._on_font_script_changed)
        host._font_tab_panel.rightChanged.connect(
            lambda _key: host._sync_font_settings_page()
        )
        layout.addWidget(host._font_tab_panel)

        # 斜体勾选框已按字体槽纳入上方四个页面（日文-主文字为主组，其余三槽
        # 与描边 2 同一套三态跟随），不再放在卡片底部。
        host._ruby_anchor_check = caption(CheckBox("参与注音高度计算", section))
        bind(host._ruby_anchor_check.setToolTip, "该角色的注音参与高度计算")
        host._ruby_anchor_check.toggled.connect(
            lambda checked: host._update_style(affects_ruby_anchor=checked)
        )
        # 按钮独占一行、右对齐（卡片右下角）。不能塞进上面的复选框行：
        # ResponsivePropertyPair 按两张卡片 sizeHint 宽度之和判定是否并排，
        # 文字按钮的最小宽度会显著抬高字体卡的横向宽度，非最大化窗口下
        # 会把颜色卡和字体卡提前挤成上下堆叠。
        host._apply_font_to_roles_button = caption(PushButton("应用到其他角色", section))
        bind(host._apply_font_to_roles_button.setToolTip, "把当前方案的字体设置（主文字/注音 × 日文/英数）应用到其他角色。")
        host._apply_font_to_roles_button.setCursor(Qt.CursorShape.PointingHandCursor)
        host._apply_font_to_roles_button.clicked.connect(
            lambda _checked=False: host._on_apply_font_to_roles_requested()
        )
        flags_row = QHBoxLayout()
        flags_row.setContentsMargins(0, 0, 0, 0)
        flags_row.setSpacing(12)
        flags_row.addWidget(host._ruby_anchor_check)
        flags_row.addStretch(1)
        layout.addLayout(flags_row)
        apply_row = QHBoxLayout()
        apply_row.setContentsMargins(0, 0, 0, 0)
        apply_row.addStretch(1)
        apply_row.addWidget(host._apply_font_to_roles_button)
        layout.addLayout(apply_row)
        return section
