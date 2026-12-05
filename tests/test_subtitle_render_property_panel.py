"""Tests for A5/A6 subtitle style controls."""

from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt  # noqa: E402
from PyQt6.QtGui import (  # noqa: E402
    QColor,
    QContextMenuEvent,
    QCursor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QFocusEvent,
    QImage,
    QMouseEvent,
    QPainterPath,
    QRegion,
    QWheelEvent,
)
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QStackedWidget,
    QWidget,
)
from qfluentwidgets import (  # noqa: E402
    CheckBox,
    ComboBox,
    Dialog,
    EditableComboBox,
    FluentTitleBar,
    LineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SegmentedWidget,
    SpinBox,
    SubtitleLabel,
    TransparentToolButton,
)

from krok_helper.subtitle_render.frontend import main_window as mw  # noqa: E402
from krok_helper.subtitle_render.frontend.properties import property_panel as pp  # noqa: E402
from krok_helper.subtitle_render.frontend.properties import (  # noqa: E402
    color_controls as color_controls_module,
    preset_manager as preset_manager_module,
)
from krok_helper.subtitle_render.frontend.properties.roles import (  # noqa: E402
    fills as role_fills_module,
)
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (  # noqa: E402
    FluentIntInputDialog,
    FluentMessageDialog,
    FluentMultiChoiceDialog,
    FluentTextInputDialog,
)
from krok_helper.subtitle_render.frontend.properties.property_panel import (  # noqa: E402
    _ColorDialog,
    _LayoutSchematic,
    _SchematicBoard,
    _StylePresetDetailsDialog,
    ColorButton,
    PropertyPanel,
    ScreenColorPicker,
    StylePresetManagerDialog,
)
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role  # noqa: E402
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    BackgroundSource,
    KaraokeColors,
    KaraokeColorState,
    DEFAULT_LAYOUT_BY_ROW_COUNT,
    LyricsLayout,
    PaintFill,
    StylePreset,
    SubtitleStyleScheme,
    Style,
    TITLE_SCHEME_NAME,
    TimingChar,
    TimingLine,
    TimingTrack,
    TitleOverlay,
    TitleTimeWindow,
    effective_karaoke_animation,
    ensure_page_layout_defaults,
    paint_fill_from_dict,
    rescale_font_sizes,
    subtitle_style_scheme_to_dict,
    style_from_dict,
    style_to_dict,
)
from krok_helper.subtitle_render.engine.render.effects import (  # noqa: E402
    decoration_kind_for_state,
    glow_concentration_level,
    shadow_offset_x,
    shadow_offset_y,
)
from krok_helper.subtitle_render.n3.template_import import (  # noqa: E402
    N3TemplateBatchResult,
    N3TemplateLoadResult,
)
from krok_helper.subtitle_render.n3.font_catalog import N3FontCatalog  # noqa: E402
from krok_helper.subtitle_render.settings.property_controllers import (  # noqa: E402
    LayoutCatalogController,
    PropertyStyleController,
    RoleSchemeController,
    TitleOverlaysController,
)
from krok_helper.subtitle_render.settings.layout_presets import LayoutPreset  # noqa: E402
from krok_helper.subtitle_render.project.session import ExtraSubtitleSource  # noqa: E402


def test_font_preview_uses_public_style_preview_boundary() -> None:
    source_path = Path(
        "krok_helper/subtitle_render/frontend/properties/controls/font_preview.py"
    )
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported_modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert "krok_helper.subtitle_render.engine.style.style_preview" in imported_modules
    assert "krok_helper.subtitle_render.engine.painter" not in imported_modules


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    # This module creates many parentless panels/dialogs.  Leaving their Qt
    # objects alive until a later module starts pooled preview rendering can
    # make Windows destroy them from an unsafe teardown context.
    for widget in QApplication.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_lit_image_mode_round_trips_and_syncs_controls():
    style = Style(
        lit_enabled=True,
        lit_appearance_mode="custom",
        lit_style="image",
        lit_image_path="C:/sprites/lamp.png",
        lit_size=48,
    )
    restored = style_from_dict(style_to_dict(style))
    assert restored.lit_style == "image"
    assert restored.lit_image_path == "C:/sprites/lamp.png"

    panel = PropertyPanel()
    panel.set_style(style)
    assert panel._lit_style_combo.currentData() == "image"
    assert panel._lit_image_path_edit.text() == "C:/sprites/lamp.png"
    # 图片模式：图片行可用，矢量专属装饰停用，填充色（回退用）保留。
    assert panel._lit_image_path_edit.isEnabled()
    assert panel._lit_image_browse_btn.isEnabled()
    assert not panel._lit_stroke_width_spin.isEnabled()
    assert not panel._lit_stroke_soften_spin.isEnabled()
    assert not panel._lit_edge_brightness_spin.isEnabled()
    assert not panel._lit_shadow_check.isEnabled()
    assert panel._lit_fill_btn.isEnabled()

    panel.set_style(replace(style, lit_style="circle"))
    assert not panel._lit_image_path_edit.isEnabled()
    assert panel._lit_stroke_width_spin.isEnabled()
    assert panel._lit_shadow_check.isEnabled()
    panel.deleteLater()


def test_role_scheme_controller_owns_registry_and_scheme_defaults():
    controller = RoleSchemeController()
    controller.replace(["A", "", " B "])
    controller.merge(["A", "B", "C", " "])
    assert controller.names == ["A", " B ", "B", "C"]

    preset_scheme = SubtitleStyleScheme(fill_color="#123456")
    presets = {
        "only": StylePreset(name="A", scheme=preset_scheme, preset_id="only")
    }
    style, changed = controller.ensure_style_schemes(
        Style(),
        presets,
        lambda index: SubtitleStyleScheme(fill_color=f"#{index:06X}"),
    )
    assert changed is True
    assert style.custom_style_schemes["A"] == preset_scheme
    assert style.custom_style_schemes[" B "].fill_color == "#000001"
    assert style.custom_style_schemes["B"].fill_color == "#000002"
    assert style.custom_style_schemes["C"].fill_color == "#000003"

    controller.rename("B", "D")
    controller.remove(" B ")
    controller.add("E")
    assert controller.names == ["A", "D", "C", "E"]

    lifecycle = RoleSchemeController()
    lifecycle.replace(["A", "B"])
    role_style = Style(
        custom_style_schemes={
            "A": SubtitleStyleScheme(fill_color="#111111"),
            "B": SubtitleStyleScheme(fill_color="#222222"),
        }
    )
    renamed = replace(
        role_style,
        **lifecycle.rename_changes(
            role_style,
            "A",
            "Lead",
            SubtitleStyleScheme(fill_color="#FFFFFF"),
        ),
    )
    assert lifecycle.names == ["Lead", "B"]
    assert "A" not in renamed.custom_style_schemes
    assert renamed.custom_style_schemes["Lead"].fill_color == "#111111"
    deleted = replace(renamed, **lifecycle.delete_changes(renamed, "Lead"))
    assert lifecycle.names == ["B"]
    assert set(deleted.custom_style_schemes) == {"B"}

    add_changes, added_name = lifecycle.add_scheme_changes(
        deleted,
        "B",
        SubtitleStyleScheme(fill_color="#333333"),
    )
    added = replace(deleted, **add_changes)
    assert added_name == "B 2"
    assert lifecycle.names == ["B", "B 2"]
    imported = replace(
        added,
        **lifecycle.import_preset_changes(
            added,
            [
                StylePreset(name="B", scheme=SubtitleStyleScheme(fill_color="#AAAAAA")),
                StylePreset(name="C", scheme=SubtitleStyleScheme(fill_color="#444444")),
                StylePreset(name=TITLE_SCHEME_NAME),
            ],
            reserved_name=TITLE_SCHEME_NAME,
        ),
    )
    assert lifecycle.names == ["B", "B 2", "C"]
    assert imported.custom_style_schemes["B"].fill_color == "#222222"
    assert imported.custom_style_schemes["C"].fill_color == "#444444"
    applied = replace(
        imported,
        **lifecycle.apply_scheme_changes(
            imported,
            "B",
            SubtitleStyleScheme(fill_color="#555555"),
        ),
    )
    assert applied.custom_style_schemes["B"].fill_color == "#555555"


def test_add_role_reclaims_an_orphaned_scheme_of_the_same_name():
    """方案表里残留的同名孤儿方案不该把新建角色挤成「名字 2」。

    删除角色的旧实现可能只清了注册表、没清方案表（_update_style 被
    _syncing 挡掉）。用户随后输入同一个名字时，应当直接接管这份孤儿方案，
    否则「删除后再建同名角色」永远只能得到带序号的副本。
    """

    controller = RoleSchemeController()
    style = Style(
        custom_style_schemes={"初音": SubtitleStyleScheme(fill_color="#111111")}
    )

    changes, name = controller.add_scheme_changes(
        style, "初音", SubtitleStyleScheme(fill_color="#222222")
    )

    assert name == "初音"
    assert changes["custom_style_schemes"]["初音"].fill_color == "#222222"
    assert controller.names == ["初音"]

    # 已注册的角色仍然要避让（不能覆盖别人正在用的方案）。
    changes, name = controller.add_scheme_changes(
        replace(style, **changes), "初音", SubtitleStyleScheme()
    )
    assert name == "初音 2"


def test_ensure_style_schemes_rescales_named_preset_to_project_height():
    """按名物化角色方案时，预设库的基准高度值要换算到工程输出高度。"""

    controller = RoleSchemeController()
    controller.replace(["角色A"])
    preset = StylePreset(
        name="角色A",
        scheme=SubtitleStyleScheme(font_size_px=54, stroke_width_px=8),
        preset_id="pid",
    )
    style = replace(Style(), font_reference_height=720)

    result, changed = controller.ensure_style_schemes(
        style, {"pid": preset}, lambda index: SubtitleStyleScheme()
    )

    assert changed is True
    assert result.custom_style_schemes["角色A"].font_size_px == 36
    assert result.custom_style_schemes["角色A"].stroke_width_px == 5
    # 库内预设保持基准高度下的原值。
    assert preset.scheme.font_size_px == 54


def test_layout_catalog_controller_preserves_inheritance_and_title_references():
    controller = LayoutCatalogController()
    style = Style(
        letter_spacing_px=13,
        layouts=[
            LyricsLayout(name="A", letter_spacing_px=None),
            LyricsLayout(name="布局 3", letter_spacing_px=8),
        ],
        title_overlays=[TitleOverlay(layout_index=2)],
    )

    assert controller.resolved_values(style, 1)["letter_spacing_px"] == 13
    changes = controller.field_changes(style, 1, {"letter_spacing_px": 21})
    edited = replace(style, **changes)
    assert edited.letter_spacing_px == 13
    assert edited.layouts[0].letter_spacing_px == 21

    add_changes, selected = controller.add_changes(style, 1)
    added = replace(style, **add_changes)
    assert selected == 3
    assert added.layouts[-1].name == "布局 4"
    assert added.layouts[-1].letter_spacing_px == 13

    renamed = replace(
        style,
        **controller.rename_changes(style, 1, "重命名"),
    )
    assert renamed.layouts[0].name == "重命名"

    deleted = replace(style, **controller.delete_changes(style, 1))
    assert [layout.name for layout in deleted.layouts] == ["布局 3"]
    assert deleted.title_overlays
    assert deleted.title_overlays[0].layout_index == 1


def test_layout_catalog_controller_import_replaces_same_name_keeps_identity():
    controller = LayoutCatalogController()
    style = Style(
        layouts=[
            LyricsLayout(name="A", layout_id="proj-a", line_gap_px=10),
            LyricsLayout(name="B", layout_id="proj-b", line_gap_px=20),
        ],
    )
    incoming = LyricsLayout(name="A", layout_id="lib-a", line_gap_px=99)

    changes, selected = controller.import_changes(style, incoming)
    imported = replace(style, **changes)

    # 同名替换：内容更新、工程侧 layout_id 保留（页面/标题按 id 引用不断）。
    assert selected == 1
    assert [layout.layout_id for layout in imported.layouts] == [
        "proj-a",
        "proj-b",
    ]
    assert imported.layouts[0].line_gap_px == 99
    assert imported.layouts[0].name == "A"


def test_layout_catalog_controller_import_appends_avoiding_id_and_name():
    controller = LayoutCatalogController()
    style = Style(
        layouts=[LyricsLayout(name="占用", layout_id="lib-x", line_gap_px=1)],
    )
    incoming = LyricsLayout(name="库藏", layout_id="lib-x", line_gap_px=42)

    changes, selected = controller.import_changes(style, incoming)
    imported = replace(style, **changes)

    # 异名追加：id 冲突改发新 id，不覆盖既有条目。
    assert selected == 2
    assert [layout.name for layout in imported.layouts] == ["占用", "库藏"]
    placed_ids = [layout.layout_id for layout in imported.layouts]
    assert placed_ids[0] != placed_ids[1]
    assert placed_ids[1] != "lib-x"
    # 载入不触碰隐藏清单（落位 id 非出厂 id）。
    assert "hidden_builtin_layout_ids" not in changes


def test_layout_catalog_controller_import_restores_hidden_builtin():
    controller = LayoutCatalogController()
    style = replace(
        Style(),
        layouts=[
            layout
            for layout in Style().layouts
            if layout.layout_id != "builtin-3"
        ],
        hidden_builtin_layout_ids=["builtin-3"],
    )
    # 预设库出厂件（id 未被工程占用）：载入即恢复被删预设。
    incoming = LyricsLayout(
        name="3 行布局", layout_id="builtin-3", line_gap_px=61
    )

    changes, selected = controller.import_changes(style, incoming)
    imported = ensure_page_layout_defaults(replace(style, **changes))

    assert selected == len(style.layouts) + 1
    assert "hidden_builtin_layout_ids" in changes
    assert "builtin-3" not in imported.hidden_builtin_layout_ids
    assert any(
        layout.layout_id == "builtin-3" and layout.line_gap_px == 61
        for layout in imported.layouts
    )
    # ensure 幂等：不会因为隐藏清单已清而重复补种。
    assert [
        (layout.layout_id, layout.line_gap_px) for layout in imported.layouts
    ] == [
        (layout.layout_id, layout.line_gap_px)
        for layout in ensure_page_layout_defaults(imported).layouts
    ]


def test_title_overlay_controller_migrates_roles_and_normalizes_mode():
    controller = TitleOverlaysController()
    style = Style(
        title_overlays=[TitleOverlay(
            text_template="AB",
            char_role_labels=[["A角色", "B角色"]],
            show_mode="head",
        )])

    edited = controller.update(
        style,
        0,
        {"text_template": "ACB", "show_mode": "invalid"},
    )

    assert edited.title_overlays
    assert edited.title_overlays[0].text_template == "ACB"
    assert edited.title_overlays[0].char_role_labels == [["A角色", None, "B角色"]]
    assert edited.title_overlays[0].show_mode == "whole"
    assert controller.current(Style()) == TitleOverlay()


def test_new_title_time_segment_uses_remembered_fades(qapp):
    """「＋ 添加时间段」的淡入淡出沿用应用偏好记忆，不再退回 500/500。"""
    panel = PropertyPanel()
    panel.set_title_window_fade_provider(lambda: (800, 700))
    panel.set_style(Style(title_overlays=[TitleOverlay(
        show_mode="custom",
        fade_in_ms=250,
        fade_out_ms=180,
        custom_windows=[TitleTimeWindow(0, 60_000)],
    )]))

    panel._on_title_card_window_added(0)

    windows = panel._style.title_overlays[0].custom_windows
    assert len(windows) == 2
    assert (windows[1].fade_in_ms, windows[1].fade_out_ms) == (800, 700)


def test_new_title_time_segment_falls_back_to_entry_fades(qapp):
    """未注入记忆（测试/独立使用面板）时回落条目自身的淡入淡出值。"""
    panel = PropertyPanel()
    panel.set_style(Style(title_overlays=[TitleOverlay(
        show_mode="custom",
        fade_in_ms=250,
        fade_out_ms=180,
        custom_windows=[TitleTimeWindow(0, 60_000)],
    )]))

    panel._on_title_card_window_added(0)

    windows = panel._style.title_overlays[0].custom_windows
    assert len(windows) == 2
    assert (windows[1].fade_in_ms, windows[1].fade_out_ms) == (250, 180)


def test_property_style_controller_routes_and_normalizes_edits():
    controller = PropertyStyleController()
    global_result = controller.update(
        Style(),
        {
            "line_y_position": "invalid",
            "row1_align": "invalid",
            "viewport_align": "invalid",
            "entry_anim": "invalid",
            "lit_transition_mode": "invalid",
        },
        force_global=True,
    )
    assert global_result.style.line_y_position == "bottom"
    assert global_result.style.row1_align == "left"
    assert global_result.style.viewport_align == "center"
    assert global_result.style.entry_anim == "none"
    assert global_result.style.lit_transition_mode == "fade"
    assert global_result.changed_fields == {
        "line_y_position",
        "row1_align",
        "viewport_align",
        "entry_anim",
        "lit_transition_mode",
    }

    role_result = controller.update(
        Style(font_size_px=72),
        {"font_size_px": 54, "n3_font_inheritance": True},
        role_name="Lead",
        scheme_factory=lambda: SubtitleStyleScheme(),
    )
    assert role_result.style.font_size_px == 72
    assert role_result.style.custom_style_schemes["Lead"].font_size_px == 54
    assert role_result.style.custom_style_schemes["Lead"].n3_font_inheritance is True
    assert role_result.changed_fields == {"custom_style_schemes"}

    global_scheme_only = controller.update(
        role_result.style,
        {"n3_font_inheritance": True},
        force_global=True,
    )
    assert global_scheme_only.style == role_result.style
    assert not global_scheme_only.changed_fields


def test_property_style_controller_resolves_role_inheritance_and_legacy_colors():
    controller = PropertyStyleController()
    global_colors = KaraokeColors()
    style = Style(
        font_size_px=72,
        font_family_latin="Global Latin",
        karaoke_colors=global_colors,
        ruby_karaoke_colors=global_colors,
        custom_style_schemes={
            "Lead": SubtitleStyleScheme(
                font_size_px=54,
                base_color="#123456",
            ),
            "N3": SubtitleStyleScheme(n3_font_inheritance=True),
        },
    )

    assert controller.value(style, "Lead", "font_size_px") == 54
    assert controller.value(style, "Lead", "italic") is style.italic
    assert controller.own_value(style, "Lead", "italic") is None
    assert controller.value(style, "Lead", "karaoke_colors") is None
    assert controller.value(style, "Lead", "ruby_karaoke_colors") is None
    assert controller.value(style, "N3", "font_family_latin") is None
    assert controller.value(style, None, "font_family_latin") == "Global Latin"

    snapshot = controller.snapshot(style, "Lead")
    assert snapshot.font_size_px == 54
    assert snapshot.font_family_latin is None
    assert snapshot.karaoke_colors is not None
    assert snapshot.karaoke_colors.before.text.color == "#123456"
    assert snapshot.n3_font_inheritance is False
    assert controller.changes_from_scheme(
        SubtitleStyleScheme(font_size_px=48, italic=None)
    ) == {"font_size_px": 48}


def test_changes_from_n3_scheme_clears_child_slots_for_follow_main():
    """N3 方案应用到全局时，子槽的 None（方案内 fallback）要落成“跟随主文字”。"""
    controller = PropertyStyleController()
    scheme = SubtitleStyleScheme(
        n3_font_inheritance=True,
        font_size_px=90,
        latin_stroke2_enabled=None,
        ruby_stroke2_enabled=None,
        ruby_latin_stroke2_enabled=None,
        ruby_stroke_width_px=None,
    )

    changes = controller.changes_from_scheme(scheme)

    assert changes["font_size_px"] == 90
    assert changes["latin_stroke2_enabled"] is None
    assert changes["ruby_stroke2_enabled"] is None
    assert changes["ruby_latin_stroke2_enabled"] is None
    assert changes["ruby_stroke_width_px"] is None
    # 非 N3 方案的空槽仍然表示“不动全局值”。
    assert "ruby_stroke2_enabled" not in controller.changes_from_scheme(
        SubtitleStyleScheme(ruby_stroke2_enabled=None)
    )


def test_scheme_snapshot_and_apply_never_own_layout_character_typography():
    """字间距 / 空格宽度 / 咬合 / 注音间距属布局域，方案快照与应用都不携带。

    这两处一旦携带，应用预设到「全局默认」就会连带改掉默认布局和所有继承
    全局的布局，表现为「布局的字符排版被改回默认值」。
    """
    controller = PropertyStyleController()
    style = Style(
        letter_spacing_px=25,
        space_width_percent=33,
        allow_biting=True,
        ruby_gap_px=9,
    )

    snapshot = controller.snapshot(style, None)
    assert snapshot.letter_spacing_px is None
    assert snapshot.space_width_percent is None
    assert snapshot.allow_biting is None
    assert snapshot.ruby_gap_px is None

    # 旧预设（或 N3 模板）里即使还存着这些值，应用时也必须被丢弃。
    changes = controller.changes_from_scheme(
        SubtitleStyleScheme(
            font_size_px=48,
            letter_spacing_px=0,
            space_width_percent=20,
            allow_biting=False,
            ruby_gap_px=0,
        )
    )
    assert changes == {"font_size_px": 48}


def test_apply_preset_to_global_keeps_layout_character_typography(qapp):
    """「应用到当前目标」只改方案域外观，不能动布局的字符排版。"""

    panel = PropertyPanel()
    panel.set_style(
        replace(
            Style(),
            letter_spacing_px=25,
            space_width_percent=33,
            allow_biting=True,
            ruby_gap_px=9,
        )
    )

    panel._apply_preset_to_current_target(
        SubtitleStyleScheme(
            fill_color="#12ABCD",
            letter_spacing_px=0,
            space_width_percent=20,
            allow_biting=False,
            ruby_gap_px=0,
        )
    )

    style = panel.subtitle_style
    assert style.fill_color == "#12ABCD"
    assert style.letter_spacing_px == 25
    assert style.space_width_percent == 33
    assert style.allow_biting is True
    assert style.ruby_gap_px == 9
    # 回显与生效值同源：控件不能被预设值覆盖。
    assert panel._letter_spacing_spin.value() == 25
    assert panel._space_width_spin.value() == 33
    assert panel._allow_biting_check.isChecked()
    assert panel._ruby_gap_spin.value() == 9


def test_apply_preset_to_role_drops_layout_character_typography(qapp):
    """应用到角色：方案里不保留布局域槽位（否则会把旧值继续传播）。"""

    panel = PropertyPanel()
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")

    panel._apply_preset_to_current_target(
        SubtitleStyleScheme(
            fill_color="#FFCC00",
            letter_spacing_px=0,
            space_width_percent=20,
            allow_biting=False,
            ruby_gap_px=0,
        )
    )

    scheme = panel.subtitle_style.custom_style_schemes["A"]
    assert scheme.fill_color == "#FFCC00"
    assert scheme.letter_spacing_px is None
    assert scheme.space_width_percent is None
    assert scheme.allow_biting is None
    assert scheme.ruby_gap_px is None


def test_import_preset_as_role_drops_layout_character_typography(qapp):
    """「导入选中项为项目角色」导入的是角色外观，不带布局字符排版。"""

    panel = PropertyPanel()
    panel._import_preset_schemes(
        {
            "p1": StylePreset(
                name="导入角色",
                group="",
                scheme=SubtitleStyleScheme(
                    fill_color="#00AAEE",
                    letter_spacing_px=0,
                    space_width_percent=20,
                    allow_biting=False,
                    ruby_gap_px=0,
                ),
                preset_id="p1",
                reference_height=1080,
            )
        }
    )

    scheme = panel.subtitle_style.custom_style_schemes["导入角色"]
    assert scheme.fill_color == "#00AAEE"
    assert scheme.letter_spacing_px is None
    assert scheme.space_width_percent is None
    assert scheme.allow_biting is None
    assert scheme.ruby_gap_px is None


def test_property_panel_uses_fluent_checkboxes(qapp):
    panel = PropertyPanel()

    checkboxes = (
        panel._italic_check,
        panel._ruby_anchor_check,
        panel._ruby_colors_follow_main_check,
        panel._ruby_horizontal_gradient_with_main_check,
        panel._allow_biting_check,
        panel._lit_shadow_check,
        panel._vertical_check,
        panel._rtl_check,
        panel._allow_inter_page_line_overlap_check,
        panel._sync_entry_check,
        panel._sync_ending_check,
        panel._allow_animation_overlap_check,
        panel._auto_fill_section_time_check,
        panel._sync_each_page_check,
        panel._ruby_main_reading_units_check,
    )

    assert all(isinstance(checkbox, CheckBox) for checkbox in checkboxes)
    assert not panel._ruby_main_reading_units_check.isChecked()
    assert not panel._allow_inter_page_line_overlap_check.isChecked()
    assert not panel._allow_animation_overlap_check.isChecked()
    assert panel._auto_fill_section_time_check.isChecked()
    # 出厂默认只开同步入场；每句同步默认关，但父开关开着所以控件可用。
    assert not panel._sync_each_page_check.isChecked()
    assert panel._sync_each_page_check.isEnabled()
    assert panel._n3_style_row.indexOf(panel._ruby_main_reading_units_check) == 0
    assert panel._n3_style_row.indexOf(panel._allow_animation_overlap_check) == 1
    assert panel._n3_style_row.indexOf(panel._auto_fill_section_time_check) == 2
    tooltip_filters = [
        getattr(button, "_strange_uta_game_fluent_tooltip_filter", None)
        for button in (
            panel._sync_entry_check,
            panel._sync_ending_check,
            panel._sync_each_page_check,
            panel._ruby_main_reading_units_check,
            panel._allow_animation_overlap_check,
            panel._auto_fill_section_time_check,
        )
    ]
    assert all(item is not None for item in tooltip_filters)
    assert len({id(item) for item in tooltip_filters}) == len(tooltip_filters)
    overlap_tip = panel._allow_inter_page_line_overlap_check.toolTip()
    assert "不会截断任何走字区间" in overlap_tip
    assert "不会把非零入场动画自动压到时间设置中的" in overlap_tip
    assert "「入场动画保护时间」以下" in overlap_tip
    assert "动画时长或上屏时间由用户手工设定" in overlap_tip
    assert "非零退场动画自动压缩时至少保留" in overlap_tip
    assert "「出场动画保护时间」" in overlap_tip
    assert "不含注音、描边、阴影和发光的主文字字形" in overlap_tip
    assert "允许出入场动画重叠" in overlap_tip
    assert "不因页面排版变化而扩大碰撞时间" in overlap_tip
    assert "开启后不执行跨页时间压缩或空间避让" in overlap_tip
    # 「重叠设置」卡片：残余冲突胶囊（WorkspaceSwitcher）默认吃掉走字时长
    # 且可用，两档细节在胶囊 tooltip。
    assert panel._overlap_fallback_switch.currentRouteKey() == "displace"
    assert panel._overlap_fallback_switch.isEnabled() is True
    fallback_tip = panel._overlap_fallback_switch.toolTip()
    assert "抬升避让" in fallback_tip
    assert "吃掉走字时长" in fallback_tip
    assert "采用被重叠页面布局的行间距" in fallback_tip
    assert "放不下时改向反方向寻找" in fallback_tip
    assert "两边都放不下则保持原布局位置" in fallback_tip
    assert "保持位置直到本页播放完毕" in fallback_tip


def test_timing_scope_routes_secondary_edits_to_track_signal(qapp):
    panel = PropertyPanel()
    emitted: list[tuple[int, dict]] = []
    panel.trackTimingChanged.connect(
        lambda index, changes: emitted.append((index, dict(changes)))
    )
    global_emitted: list[Style] = []
    panel.styleChanged.connect(global_emitted.append)

    # 跟随副轴（默认）：卡片整体只读、显示主轴值、跟随开关未隐藏且勾选。
    panel.set_timing_context(["主字幕", "和声"], [True, True], [None, None])
    assert panel._timing_scope_combo.count() == 2
    assert panel._timing_scope_combo.itemText(1) == "和声"
    panel._timing_scope_combo.setCurrentIndex(1)
    assert not panel._line_lead_spin.isEnabled()
    assert not panel._sync_entry_check.isEnabled()
    assert not panel._section_ending_combo.isEnabled()
    assert not panel._timing_follow_check.isHidden()
    assert panel._timing_follow_check.isChecked() is True
    assert panel._line_lead_spin.value() == Style().line_lead_in_ms
    # 跟随态下的漏网编辑被整体忽略：不改道、也不泄漏进全局样式。
    panel._line_lead_spin.setValue(2_000)
    assert emitted == []
    assert global_emitted == []
    assert panel._style.line_lead_in_ms == Style().line_lead_in_ms

    # 关闭跟随：发标记信号，控件恢复可编辑。
    panel._timing_follow_check.setChecked(False)
    assert emitted == [(1, {"__follow_main__": False})]
    assert panel._line_lead_spin.isEnabled()
    panel._line_tail_spin.setValue(2_400)
    assert emitted[-1] == (1, {"line_tail_ms": 2_400})
    assert panel._style.line_tail_ms == Style().line_tail_ms
    assert len(global_emitted) == 0

    # 重新开启跟随：清空本地视图、回到只读并显示主轴值。
    panel._timing_follow_check.setChecked(True)
    assert emitted[-1] == (1, {"__follow_main__": True})
    assert not panel._line_lead_spin.isEnabled()
    assert panel._line_tail_spin.value() == Style().line_tail_ms


def test_timing_scope_custom_edits_leave_global_style_untouched(qapp):
    panel = PropertyPanel()
    emitted: list[tuple[int, dict]] = []
    panel.trackTimingChanged.connect(
        lambda index, changes: emitted.append((index, dict(changes)))
    )
    panel.set_timing_context(
        ["主字幕", "和声"], [True, False], [None, {"line_lead_in_ms": 1_500}]
    )
    panel._timing_scope_combo.setCurrentIndex(1)

    panel._line_tail_spin.setValue(2_400)
    panel._section_ending_combo.setCurrentIndex(1)

    assert emitted == [
        (1, {"line_tail_ms": 2_400}),
        (1, {"section_ending_mode": "clear"}),
    ]
    # 全局样式保持主轴值：副轴编辑不泄漏回全局。
    assert panel._style.line_tail_ms == Style().line_tail_ms
    assert panel._style.section_ending_mode == "hold"
    # 叠加视图随编辑更新。
    assert panel._line_tail_spin.value() == 2_400

    # 切回主轴 scope：走既有全局流。
    panel._timing_scope_combo.setCurrentIndex(0)
    assert panel._line_tail_spin.value() == Style().line_tail_ms
    panel._lane_gap_spin.setValue(444)
    assert panel._style.line_lane_gap_ms == 444
    assert emitted == [
        (1, {"line_tail_ms": 2_400}),
        (1, {"section_ending_mode": "clear"}),
    ]


def test_timing_scope_routes_overlap_settings_per_track(qapp):
    """防重叠开关与残余冲突策略随字幕轴编辑：副轴改道、主轴走全局。"""

    panel = PropertyPanel()
    emitted: list[tuple[int, dict]] = []
    panel.trackTimingChanged.connect(
        lambda index, changes: emitted.append((index, dict(changes)))
    )
    global_emitted: list[Style] = []
    panel.styleChanged.connect(global_emitted.append)

    # 跟随副轴（默认）：重叠控件只读、显示主轴值（关 + 吃掉走字时长）。
    panel.set_timing_context(["主字幕", "和声"], [True, True], [None, None])
    panel._timing_scope_combo.setCurrentIndex(1)
    assert not panel._allow_inter_page_line_overlap_check.isEnabled()
    assert not panel._overlap_fallback_switch.isEnabled()
    assert panel._allow_inter_page_line_overlap_check.isChecked() is False
    assert panel._overlap_fallback_switch.currentRouteKey() == "displace"

    # 非跟随副轴带覆盖值：开关回显轴值，勾选重叠后胶囊联动禁用。
    panel.set_timing_context(
        ["主字幕", "和声"],
        [True, False],
        [None, {"allow_inter_page_line_overlap": True, "overlap_fallback_mode": "displace"}],
    )
    assert panel._allow_inter_page_line_overlap_check.isEnabled()
    assert panel._allow_inter_page_line_overlap_check.isChecked() is True
    assert panel._overlap_fallback_switch.currentRouteKey() == "displace"
    assert not panel._overlap_fallback_switch.isEnabled()
    # 全局样式保持主轴值：副轴覆盖不泄漏回全局。
    assert panel._style.allow_inter_page_line_overlap is False
    assert panel._style.overlap_fallback_mode == "displace"

    # 副轴编辑改道 trackTimingChanged；取消重叠后胶囊恢复可用。
    panel._allow_inter_page_line_overlap_check.setChecked(False)
    assert emitted[-1] == (1, {"allow_inter_page_line_overlap": False})
    assert panel._overlap_fallback_switch.isEnabled()
    panel._overlap_fallback_switch._items["lift"].click()
    assert emitted[-1] == (1, {"overlap_fallback_mode": "lift"})
    assert global_emitted == []

    # 切回主轴：显示全局值，编辑走全局样式流。
    panel._timing_scope_combo.setCurrentIndex(0)
    assert panel._allow_inter_page_line_overlap_check.isChecked() is False
    assert panel._overlap_fallback_switch.currentRouteKey() == "displace"
    panel._allow_inter_page_line_overlap_check.setChecked(True)
    assert panel._style.allow_inter_page_line_overlap is True
    assert len(global_emitted) == 1


def test_timing_context_reset_clamps_stale_scope(qapp):
    """源列表缩短后 scope 越界自动重置主轴，杜绝写错轴。"""

    panel = PropertyPanel()
    emitted: list[tuple[int, dict]] = []
    panel.trackTimingChanged.connect(
        lambda index, changes: emitted.append((index, dict(changes)))
    )
    panel.set_timing_context(
        ["主字幕", "和声", "合唱"], [True, False, False], [None, {}, {}]
    )
    panel._timing_scope_combo.setCurrentIndex(2)
    assert panel._timing_scope_combo.currentIndex() == 2

    # 源被删到只剩一个：上下文重推，scope 钳回主轴。
    panel.set_timing_context(["主字幕", "和声"], [True, False], [None, {}])
    assert panel._timing_scope_combo.count() == 2
    assert panel._timing_scope_combo.currentIndex() == 0
    assert not panel._timing_follow_check.isVisibleTo(panel)
    assert panel._line_lead_spin.isEnabled()

    panel._line_lead_spin.setValue(3_000)
    assert panel._style.line_lead_in_ms == 3_000
    assert emitted == []


def test_sync_each_page_is_enabled_only_for_active_sync_parent(qapp):
    panel = PropertyPanel()
    # 本测试验证 enable 只跟随同步父开关，先显式归零。
    panel.set_style(Style(sync_entry=False, sync_ending=False, sync_each_page=False))

    assert not panel._sync_each_page_check.isEnabled()
    panel._sync_entry_check.setChecked(True)
    assert panel._sync_each_page_check.isEnabled()
    panel._sync_entry_check.setChecked(False)
    assert not panel._sync_each_page_check.isEnabled()
    panel._sync_ending_check.setChecked(True)
    assert panel._sync_each_page_check.isEnabled()


def test_property_panel_uses_fluent_form_controls(qapp):
    panel = PropertyPanel()
    # 标题控件住在卡片里：set_style 之后卡片才存在
    panel.set_style(Style())

    assert isinstance(panel._font_combo, ComboBox)
    assert isinstance(panel._font_latin_combo, ComboBox)
    assert isinstance(panel._title_cards[0].layout_combo, ComboBox)
    assert isinstance(panel._font_weight_combo, ComboBox)
    assert isinstance(panel._font_latin_weight_combo, ComboBox)
    assert isinstance(panel._font_size_spin, SpinBox)
    assert isinstance(panel._font_latin_size_spin, SpinBox)
    assert isinstance(panel._paint_image_path_edit, LineEdit)
    assert isinstance(panel._title_cards[0].text_edit, PlainTextEdit)
    assert isinstance(panel._pages[0], ScrollArea)
    # 角色卡片的操作收成单行紧凑图标按钮（下拉框吸收剩余宽度）
    assert isinstance(panel._add_scheme_button, TransparentToolButton)
    assert isinstance(panel._rename_role_button, TransparentToolButton)
    assert isinstance(panel._delete_role_button, TransparentToolButton)
    assert isinstance(panel._manage_presets_button, TransparentToolButton)
    assert isinstance(panel._save_scheme_button, TransparentToolButton)
    # 布局方案的管理操作同款收成紧凑图标按钮
    assert isinstance(panel._add_layout_btn, TransparentToolButton)
    assert isinstance(panel._rename_layout_btn, TransparentToolButton)
    assert isinstance(panel._delete_layout_btn, TransparentToolButton)
    assert isinstance(panel._save_layout_btn, TransparentToolButton)


@pytest.mark.parametrize(
    ("factory", "typed", "expected"),
    [
        (lambda: pp._spin(0, 10_000), "1234", 1234),
        (lambda: pp._double_spin(0.0, 100.0), "12.5", 12.5),
    ],
)
def test_numeric_property_typing_is_debounced(qapp, factory, typed, expected):
    spin = factory()
    spin.show()
    spin.lineEdit().setFocus()
    spin.lineEdit().selectAll()
    emitted = []
    spin.valueChanged.connect(emitted.append)

    QTest.keyClicks(spin.lineEdit(), typed)
    qapp.processEvents()

    assert emitted == []

    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    assert spin.value() == expected
    assert emitted == [expected]
    spin.close()


def test_cleared_numeric_field_is_not_refilled_by_debounce(qapp):
    """清空输入框后停顿一下，旧值不能自己长回来。"""
    spin = pp._spin(0, 10_000, suffix="px")
    spin.setValue(120)
    spin.show()
    spin.lineEdit().setFocus()
    spin.lineEdit().selectAll()

    QTest.keyClick(spin.lineEdit(), Qt.Key.Key_Delete)
    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    assert spin.lineEdit().text() == "px"

    QTest.keyClicks(spin.lineEdit(), "8")
    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    assert spin.lineEdit().text() == "8px"
    assert spin.value() == 8
    spin.close()


def test_below_minimum_typing_is_not_rewritten_mid_edit(qapp):
    """两位数删成一位数（暂时低于下限）时不能把文本改写成下限。"""
    spin = pp._spin(8, 200)
    spin.setValue(24)
    spin.show()
    spin.lineEdit().setFocus()
    spin.lineEdit().selectAll()

    QTest.keyClicks(spin.lineEdit(), "1")
    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    assert spin.lineEdit().text() == "1"
    assert spin.value() == 24  # 越界文本不提交，旧值仍在但不回写输入框

    QTest.keyClicks(spin.lineEdit(), "2")
    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    assert spin.lineEdit().text() == "12"
    assert spin.value() == 12
    spin.close()


@pytest.mark.parametrize(
    ("factory", "typed", "expected"),
    [
        (lambda: pp._spin(0, 10_000), "007", 7),
        (lambda: pp._double_spin(0.0, 100.0), "12.5", 12.5),
    ],
)
def test_debounced_commit_keeps_typed_text_and_caret(qapp, factory, typed, expected):
    """提交数值不能顺手规范化文本，否则光标会在输入途中跳走。"""
    spin = factory()
    spin.show()
    spin.lineEdit().setFocus()
    spin.lineEdit().selectAll()

    QTest.keyClicks(spin.lineEdit(), typed)
    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    assert spin.value() == expected
    assert spin.lineEdit().text() == typed
    assert spin.lineEdit().cursorPosition() == len(typed)
    spin.close()


def test_slow_typing_still_coalesces_into_one_commit(qapp):
    """连打判定要宽到覆盖正常打字的间隔，否则每个字符都要吃一次完整提交。"""
    spin = pp._spin(0, 10_000)
    spin.show()
    spin.lineEdit().setFocus()
    spin.lineEdit().selectAll()
    emitted: list[int] = []
    spin.valueChanged.connect(emitted.append)

    for char in "1234":
        QTest.keyClicks(spin.lineEdit(), char)
        QTest.qWait(int(pp.EDIT_COMMIT_DEBOUNCE_MS * 0.6))
        qapp.processEvents()
        assert emitted == []

    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    assert emitted == [1234]
    spin.close()


def test_numeric_field_normalises_text_once_editing_finishes(qapp):
    """失焦后照常收敛：半成品文本按 Qt 惯例回到上一个有效值。"""
    spin = pp._spin(8, 200)
    spin.setValue(24)
    spin.show()
    spin.lineEdit().setFocus()
    spin.lineEdit().selectAll()

    QTest.keyClicks(spin.lineEdit(), "3")
    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()
    assert spin.lineEdit().text() == "3"

    spin.clearFocus()
    qapp.processEvents()

    assert spin.value() == 24
    assert spin.lineEdit().text() == "24"
    spin.close()


def test_font_weight_menu_merges_presets_with_physical_weights(
    monkeypatch, qapp
):
    families = ("Demo Sans", "MyEmoji5", "Variable Font")
    available = {
        "Demo Sans": (400, 700),
        "MyEmoji5": (400,),
        "Variable Font": (100, 425, 700, 900),
    }
    monkeypatch.setattr(pp, "n3_font_families", lambda: families)
    monkeypatch.setattr(
        pp,
        "canonicalize_n3_font_family",
        lambda family: family if family in families else None,
    )
    monkeypatch.setattr(
        pp,
        "_available_font_weights",
        lambda family: available.get(family, pp._DEFAULT_FONT_WEIGHTS),
    )
    monkeypatch.setattr(
        pp,
        "physical_weight_styles",
        lambda family: ((425, "R"),) if family == "Variable Font" else (),
    )

    class _Plan:
        def __init__(self, mark):
            self.mark = mark

    marks = {
        ("Variable Font", 300): "就近",
        ("MyEmoji5", 700): "模拟",
    }
    monkeypatch.setattr(
        pp,
        "resolve_weight_plan",
        lambda family, weight: _Plan(marks.get((family, weight))),
    )
    panel = PropertyPanel()
    panel.set_style(Style(font_family="Variable Font", font_weight=900))

    # 标准预设 ∪ 真实字重（425 是命名实例，带实例名后缀）。
    assert [
        panel._font_weight_combo.itemData(index)
        for index in range(panel._font_weight_combo.count())
    ] == [100, 200, 300, 400, 425, 500, 600, 700, 800, 900]
    assert panel._font_weight_combo.itemText(0) == "极细 100"
    assert (
        panel._font_weight_combo.itemText(
            panel._font_weight_combo.findData(425)
        )
        == "字重 425 · R"
    )
    # 非原生档位带标注。
    assert (
        panel._font_weight_combo.itemText(
            panel._font_weight_combo.findData(300)
        )
        == "细体 300（就近）"
    )

    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._font_combo.setCurrentFont(QFont("MyEmoji5"))

    assert [
        panel._font_weight_combo.itemData(index)
        for index in range(panel._font_weight_combo.count())
    ] == [100, 200, 300, 400, 500, 600, 700, 800, 900]
    assert (
        panel._font_weight_combo.currentText() == "黑体 900（模拟）"
        or panel._font_weight_combo.itemText(
            panel._font_weight_combo.findData(700)
        )
        == "粗体 700（模拟）"
    )
    assert panel.subtitle_style.font_family == "MyEmoji5"
    assert panel.subtitle_style.font_weight == 900
    assert emitted[-1].font_weight == 900


def test_inherited_font_weight_menu_tracks_effective_parent_font(
    monkeypatch, qapp
):
    families = ("Demo Sans", "MyEmoji5")
    monkeypatch.setattr(pp, "n3_font_families", lambda: families)
    monkeypatch.setattr(
        pp,
        "canonicalize_n3_font_family",
        lambda family: family if family in families else None,
    )
    monkeypatch.setattr(
        pp,
        "_available_font_weights",
        lambda family: (400,) if family == "MyEmoji5" else (400, 700),
    )
    monkeypatch.setattr(pp, "physical_weight_styles", lambda family: ())

    class _Plan:
        def __init__(self, mark):
            self.mark = mark

    monkeypatch.setattr(
        pp,
        "resolve_weight_plan",
        lambda family, weight: _Plan("模拟" if family == "MyEmoji5" and weight >= 600 else None),
    )
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_family="Demo Sans",
            font_weight=700,
            font_family_latin=None,
            latin_font_weight=None,
        )
    )

    assert [
        panel._font_latin_weight_combo.itemData(index)
        for index in range(panel._font_latin_weight_combo.count())
    ] == [0, 100, 200, 300, 400, 500, 600, 700, 800, 900]
    assert panel._font_latin_weight_combo.currentData() == 0

    panel._font_combo.setCurrentFont(QFont("MyEmoji5"))

    assert [
        panel._font_latin_weight_combo.itemData(index)
        for index in range(panel._font_latin_weight_combo.count())
    ] == [0, 100, 200, 300, 400, 500, 600, 700, 800, 900]
    assert (
        panel._font_latin_weight_combo.itemText(
            panel._font_latin_weight_combo.findData(700)
        )
        == "粗体 700（模拟）"
    )
    assert panel._font_latin_weight_combo.currentData() == 0
    assert panel.subtitle_style.latin_font_weight is None


@pytest.mark.parametrize(
    ("factory", "value", "suffix", "expected"),
    (
        (lambda: pp._spin(0, 200, suffix=" px"), 75, "px", "75"),
        (
            lambda: pp._double_spin(0, 100, decimals=3, suffix=" %"),
            12.5,
            "%",
            "12.500",
        ),
    ),
)
def test_unit_spin_boxes_select_only_the_numeric_value(
    qapp, factory, value, suffix, expected
):
    spin = factory()
    spin.setValue(value)
    spin.show()
    editor = spin.lineEdit()
    editor.setFocus()

    QTest.keyClick(
        editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier
    )
    qapp.processEvents()

    assert editor.selectedText() == expected
    assert suffix not in editor.selectedText()


def test_unit_spin_box_keeps_mouse_selection_and_cursor_out_of_suffix(qapp):
    spin = pp._spin(0, 200, suffix=" px")
    spin.setValue(75)
    editor = spin.lineEdit()
    value_end = editor.text().index(" px")

    editor.setSelection(0, len(editor.text()))
    qapp.processEvents()
    assert editor.selectedText() == "75"

    editor.setSelection(value_end, len(" px"))
    qapp.processEvents()
    assert not editor.hasSelectedText()
    assert editor.cursorPosition() == value_end

    editor.setCursorPosition(len(editor.text()))
    qapp.processEvents()
    assert editor.cursorPosition() == value_end


def test_font_combo_uses_n3_catalog_and_never_appends_unknown(
    monkeypatch, qapp
):
    monkeypatch.setattr(
        pp, "n3_font_families", lambda: ("游明朝", "Comic Sans MS"), raising=False
    )
    monkeypatch.setattr(
        pp, "canonicalize_n3_font_family", lambda _name: None, raising=False
    )
    combo = pp._WheelFocusedFontComboBox()
    before = [combo.itemText(index) for index in range(combo.count())]

    combo.setCurrentFont(QFont("Missing Font"))

    assert [combo.itemText(index) for index in range(combo.count())] == before
    assert "Missing Font" not in before


def test_font_combo_selects_n3_canonical_name_for_saved_alias(monkeypatch, qapp):
    monkeypatch.setattr(
        pp, "n3_font_families", lambda: ("UD デジタル 教科書体 N-B",), raising=False
    )
    monkeypatch.setattr(
        pp,
        "canonicalize_n3_font_family",
        lambda name: (
            "UD デジタル 教科書体 N-B"
            if name == "UD Digi Kyokasho N-B"
            else name
        ),
        raising=False,
    )
    combo = pp._WheelFocusedFontComboBox()

    combo.setCurrentFont(QFont("UD Digi Kyokasho N-B"))

    assert combo.currentText() == "UD デジタル 教科書体 N-B"


def test_font_combo_retains_chinese_inheritance_entry(monkeypatch, qapp):
    monkeypatch.setattr(pp, "n3_font_families", lambda: ("游明朝",), raising=False)
    combo = pp._WheelFocusedFontComboBox()

    combo.enable_inheritance("跟随主文字（0）")

    assert combo.itemText(0) == "跟随主文字（0）"
    assert combo.itemText(1) == "游明朝"


class _FontMigrationSettingsProvider:
    def __init__(self, data: dict):
        self.data = dict(data)

    def load(self):
        return dict(self.data)

    def save(self, data):
        self.data = dict(data)


class _CountingSettingsProvider(_FontMigrationSettingsProvider):
    def __init__(self, data: dict):
        super().__init__(data)
        self.saves = 0

    def save(self, data):
        self.saves += 1
        super().save(data)


def test_app_settings_save_preserves_nested_future_fields_and_deletions(qapp):
    style_payload = style_to_dict(Style())
    style_payload["future_style"] = {"version": 3}
    style_payload["custom_style_schemes"][TITLE_SCHEME_NAME]["future_scheme"] = 4
    style_payload["layouts"][0]["future_layout"] = "keep"
    provider = _CountingSettingsProvider(
        {
            "future_root": True,
            "style": style_payload,
            "new_project_defaults": {
                "title_fades": {"fade_in_ms": 100, "future_fade": 5},
                "future_default": 6,
            },
            "subtitle_loading_defaults": {"rows_per_page": 2, "future_loading": 7},
            "style_presets": [
                {
                    "id": "preset-a",
                    "name": "预设 A",
                    "group": "",
                    "scheme": {
                        **subtitle_style_scheme_to_dict(SubtitleStyleScheme()),
                        "future_scheme": 8,
                    },
                    "source_type": "",
                    "source_data": {},
                    "future_preset": 9,
                }
            ],
            "auto_chorus": {"role": "副歌", "future_chorus": 10},
            "screen": {"width": 1920, "height": 1080, "fps": 60, "future_screen": 11},
            "auto_save": {"enabled": True, "interval_minutes": 5, "future_auto": 12},
            "backup": {"history_count": 5, "future_backup": 13},
            "output": {"future_output": 14},
        }
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    win._save_persisted_state()
    saved = provider.data

    assert saved["future_root"] is True
    assert saved["style"]["future_style"] == {"version": 3}
    assert saved["style"]["custom_style_schemes"][TITLE_SCHEME_NAME][
        "future_scheme"
    ] == 4
    assert saved["style"]["layouts"][0]["future_layout"] == "keep"
    assert saved["new_project_defaults"]["future_default"] == 6
    assert saved["new_project_defaults"]["title_fades"]["future_fade"] == 5
    assert saved["subtitle_loading_defaults"]["future_loading"] == 7
    assert saved["style_presets"][0]["future_preset"] == 9
    assert saved["style_presets"][0]["scheme"]["future_scheme"] == 8
    assert saved["auto_chorus"]["future_chorus"] == 10
    assert saved["screen"]["future_screen"] == 11
    assert saved["auto_save"]["future_auto"] == 12
    assert saved["backup"]["future_backup"] == 13
    assert saved["output"]["future_output"] == 14

    win._style_presets = {}
    win._save_persisted_state()
    assert provider.data["style_presets"] == []


def test_app_preference_save_is_deferred_off_the_edit_path(qapp):
    """样式提交不能同步落盘。

    一次 _save_persisted_state 要读一遍 settings.json、把整份 AppSettings 重新
    序列化再原子写回；挂在属性面板每次提交上，编辑手感直接被磁盘拖住。
    """
    provider = _CountingSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    baseline = provider.saves

    win._apply_style(
        replace(win._style, line_lead_in_ms=win._style.line_lead_in_ms + 40)
    )

    assert provider.saves == baseline
    assert win._persisted_state_dirty is True

    win._flush_persisted_state_save()

    assert provider.saves == baseline + 1
    assert win._persisted_state_dirty is False
    assert (
        style_from_dict(provider.data["style"]).line_lead_in_ms
        == win._style.line_lead_in_ms
    )

    # 已经写过就不再重复写。
    win._flush_persisted_state_save()
    assert provider.saves == baseline + 1


def test_pending_app_preferences_are_flushed_on_close(qapp):
    """欠着的偏好必须在关闭时补上，否则改完直接退出就丢了。"""
    provider = _CountingSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._apply_style(replace(win._style, line_gap_px=win._style.line_gap_px + 7))
    baseline = provider.saves

    win.close()

    assert provider.saves == baseline + 1
    # 布局标量改动只留在工程里；关闭时补写的是软件级默认的当前值。
    assert (
        style_from_dict(provider.data["style"]).line_gap_px
        == win._app_default_style.line_gap_px
    )


def test_style_edit_without_capacity_shrink_skips_track_snapshot(qapp):
    """不缩容的样式微调不该深拷贝全部轨道。

    深拷贝是 O(全部行 × 全部字符)，只有布局缩容重排才需要那份轨道撤销快照。
    """
    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._timing_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("一", 0)], end_ms=500),
            TimingLine(chars=[TimingChar("二", 500)], end_ms=1000),
        ]
    )

    real_deepcopy = mw.deepcopy
    calls: list[int] = []

    def counting_deepcopy(value):
        calls.append(1)
        return real_deepcopy(value)

    win._apply_style(replace(win._style, font_size_px=win._style.font_size_px + 4))
    mw.deepcopy = counting_deepcopy
    try:
        win._apply_style(
            replace(win._style, stroke_width_px=win._style.stroke_width_px + 1)
        )
    finally:
        mw.deepcopy = real_deepcopy

    assert calls == []
    assert win._undo_stack and win._undo_stack[-1][0] == "style"


def test_colour_only_edit_skips_window_and_margin_recompute(qapp):
    """纯改配色不该重算显示窗口和余白告警。

    两者只依赖时间轴、布局和字体；在真实工程上各要几百毫秒的界面线程时间
    （41+15 行、172 条注音：轨道窗口 599ms、余白检查 118ms），是改色时窗口
    卡住的主因。
    """
    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._timing_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("一", 0)], end_ms=500),
            TimingLine(chars=[TimingChar("二", 500)], end_ms=1000),
        ]
    )
    win._margin_check_timer.stop()
    win._tracks_window_refresh_timer.stop()

    # 纯上色：两个定时器都不该被启动。
    win._apply_style(replace(win._style, fill_color="#123456"))
    assert not win._margin_check_timer.isActive()
    assert not win._tracks_window_refresh_timer.isActive()

    # 方案内部换个颜色同样算纯上色。
    schemes = dict(win._style.custom_style_schemes)
    schemes[TITLE_SCHEME_NAME] = replace(
        schemes[TITLE_SCHEME_NAME], fill_color="#0F0F0F"
    )
    win._apply_style(replace(win._style, custom_style_schemes=schemes))
    assert not win._margin_check_timer.isActive()

    # 方案的装饰参数（装饰类型/阴影偏移/发光）也是纯上色：碰撞避让包络
    # 只测纯主字形 path（Ruby、描边、阴影、发光全部排除），装饰不反向
    # 影响排版。
    schemes = dict(win._style.custom_style_schemes)
    schemes[TITLE_SCHEME_NAME] = replace(
        schemes[TITLE_SCHEME_NAME],
        decoration_kind="shadow",
        shadow_offset_x=7,
        glow_after_radius_px=23,
    )
    win._apply_style(replace(win._style, custom_style_schemes=schemes))
    assert not win._margin_check_timer.isActive()
    assert not win._tracks_window_refresh_timer.isActive()

    # 影响几何的改动照旧重算。
    win._apply_style(replace(win._style, horizontal_margin_px=900))
    assert win._margin_check_timer.isActive()
    assert win._tracks_window_refresh_timer.isActive()


def test_lit_volume_visual_edits_skip_window_and_margin_recompute(qapp):
    """指示灯/音量柱的纯绘制参数不该重算显示窗口和余白告警。

    灯组是行首叠加层，大小/柱宽/闪烁/过渡/对齐/外观模式只在渲染期消费；
    时序字段（enabled 开关、duration/waiting/time_offset——signal_lead_in_ms
    的输入）仍会改显示窗口，必须照旧全量重算。
    """
    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._timing_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("一", 0)], end_ms=500),
            TimingLine(chars=[TimingChar("二", 500)], end_ms=1000),
        ]
    )
    win._margin_check_timer.stop()
    win._tracks_window_refresh_timer.stop()

    visual_changes = {
        "lit_style": "image",
        "lit_number": 6,
        "lit_size": 64,
        "lit_tracking": 4,
        "lit_offset_x": -40,
        "lit_offset_y": 10,
        "lit_stroke_width": 5,
        "lit_stroke_soften": 3,
        "lit_opacity_pct": 70,
        "lit_edge_brightness_pct": 30,
        "lit_shadow": False,
        "lit_transition_mode": "slide",
        "lit_transition_ratio_pct": 50,
        "lit_transition_angle_deg": 90,
        "lit_transition_distance": 30,
        "volume_appearance_mode": "auto",
        "volume_auto_size_ratio_pct": 60,
        "volume_auto_column_ratio_pct": 30,
        "volume_size": 96,
        "volume_offset_x": -20,
        "volume_offset_y": 8,
        "volume_column_width": 18,
        "volume_column_count": 6,
        "volume_column_spacing": 5,
        "volume_align": 2,
        "volume_ratio": 4.0,
        "volume_stroke_width": 4,
        "volume_opacity_pct": 85,
        "volume_flash_times": 5,
        "volume_flash_duration_ratio": 0.5,
        "volume_transition_ratio_pct": 45,
    }
    win._apply_style(replace(win._style, **visual_changes))
    assert not win._margin_check_timer.isActive()
    assert not win._tracks_window_refresh_timer.isActive()

    # 时序字段改显示窗口提前量 / 段首行信号窗口，照旧全量重算。
    for timing_change in (
        {"lit_enabled": True},
        {"volume_enabled": True},
        {"signals_duration_ms": 8000},
        {"lit_waiting_time_ms": 500},
        {"lit_time_offset_ms": -300},
        {"volume_duration_ms": 9000},
        {"volume_waiting_time_ms": 600},
        {"volume_time_offset_ms": -400},
    ):
        win._margin_check_timer.stop()
        win._tracks_window_refresh_timer.stop()
        win._apply_style(replace(win._style, **timing_change))
        assert win._margin_check_timer.isActive(), timing_change
        assert win._tracks_window_refresh_timer.isActive(), timing_change


def test_paint_only_scheme_whitelist_matches_layout_signature_exclusions() -> None:
    """主窗口 paint-only 方案白名单与布局签名剔除清单必须逐字段一致。

    只进 paint-only 不进签名剔除 → 跳过重算但签名失配、布局缓存照旧
    重建（白名单形同虚设）；只进签名剔除不进 paint-only → 预览仍走整轨
    全量重排（白跑）。装饰字段两边都含：碰撞包络只测纯主字形 path，
    装饰参数不影响排版。
    """
    from krok_helper.subtitle_render.engine.value_signature import (
        _LYRIC_LAYOUT_EXCLUDED_SCHEME_FIELDS,
    )

    assert mw._PAINT_ONLY_SCHEME_FIELDS == _LYRIC_LAYOUT_EXCLUDED_SCHEME_FIELDS


def test_paint_only_style_fields_subset_of_layout_signature_exclusions() -> None:
    """顶层 paint-only 白名单必须整体落在布局签名剔除清单内。

    同方案清单的一致性理由：只进 paint-only 不进签名剔除 → 主线程跳过
    窗口/余白重算，但预览布局签名仍失配、整轨重排照旧（跳过白跑）。
    反向不要求相等：签名剔除清单还含标题 / 渲染专属动画等字段，它们有
    各自的局部重排 scope，不是 paint-only。
    """

    from krok_helper.subtitle_render.engine.value_signature import (
        _LYRIC_LAYOUT_EXCLUDED_STYLE_FIELDS,
    )

    assert mw._PAINT_ONLY_STYLE_FIELDS <= _LYRIC_LAYOUT_EXCLUDED_STYLE_FIELDS


def test_live_scheme_edits_do_not_auto_save_as_app_defaults(qapp):
    initial_style = Style(
        fill_color="#111111",
        custom_style_schemes={
            TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#222222")
        },
    )
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(initial_style)}
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    win._apply_style(
        Style(
            fill_color="#333333",
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#444444"),
                "初音": SubtitleStyleScheme(fill_color="#555555"),
            },
        )
    )
    win._selected_scheme_key = "custom:初音"
    win._save_persisted_state()

    saved = style_from_dict(provider.data["style"])
    assert saved.fill_color == "#111111"
    assert saved.custom_style_schemes[TITLE_SCHEME_NAME].fill_color == "#222222"
    assert "初音" not in saved.custom_style_schemes
    assert provider.data["selected_scheme_key"] == "global"


def test_title_enabled_and_layout_are_remembered_without_leaking_project_text(qapp):
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(Style())}
    )

    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    current = Style(
        layouts=[LyricsLayout(name="用户标题布局")],
        title_overlays=[TitleOverlay(
            enabled=True,
            text_template="当前项目标题",
            layout_index=1,
        )],
    )
    win._apply_style(current)
    win._flush_persisted_state_save()

    assert "title_overlay" not in provider.data["style"]
    assert "title_overlays" not in provider.data["style"]
    defaults = provider.data["new_project_defaults"]
    # 这里断的是"标题的哪些习惯被记住了"，不是这个字典的完整形状 —— 后来又加了
    # title_fades（淡入淡出时长），再往里加东西也不该让这条无关的测试红。
    assert defaults["title_enabled"] is True
    assert defaults["title_layout_name"] == "用户标题布局"
    assert not any(
        "当前项目标题" in str(value) for value in defaults.values()
    ), defaults
    reloaded = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert reloaded._style.title_overlays
    assert reloaded._style.title_overlays[0].enabled is True
    assert reloaded._style.title_overlays[0].text_template == "{title} / {artist}"
    # 旧库（升级迁移时冻结的 legacy 布局目录）里没有「用户标题布局」：工作区
    # 种子按既有缺省回落出厂「タイトル左上」，但记忆的布局名不丢（随
    # new_project_defaults 落盘，物化新建工程时按名在预设库里解析）。
    title_index = int(reloaded._style.title_overlays[0].layout_index or 0)
    assert title_index == 1
    assert reloaded._style.layouts[title_index - 1].name == "タイトル左上"
    assert reloaded._new_project_title_layout_name == "用户标题布局"
    assert {
        layout.layout_id for layout in reloaded._style.layouts
    } >= {f"builtin-{rows}" for rows in (1, 3, 4, 5, 6, 7, 8)}
    project_style = style_from_dict(win._current_project_data()["style"])
    assert project_style.title_overlays
    assert project_style.title_overlays[0].enabled is True
    assert project_style.title_overlays[0].text_template == "当前项目标题"

    # Opening a project uses its own state and does not overwrite the user's
    # new-project preference merely because the project was loaded.
    reloaded._apply_project_data(
        {
            "style": style_to_dict(
                Style(title_overlays=[TitleOverlay(enabled=False, text_template="项目值")])
            )
        }
    )
    assert reloaded._style.title_overlays
    assert reloaded._style.title_overlays[0].enabled is False
    reloaded._project_dirty = False
    reloaded._new_project()
    assert reloaded._style.title_overlays
    assert reloaded._style.title_overlays[0].enabled is True
    assert reloaded._style.title_overlays[0].text_template == "{title} / {artist}"
    # 名字不在预设库里：标题回落目录中出厂「タイトル左上」的实际位置。
    new_title_index = int(reloaded._style.title_overlays[0].layout_index or 0)
    assert reloaded._style.layouts[new_title_index - 1].name == "タイトル左上"

    # 手动把同名布局存进预设库后，新建工程的标题按记忆名解析到它。
    reloaded._layout_presets = [
        *reloaded._layout_presets,
        LayoutPreset(
            layout=LyricsLayout(name="用户标题布局", line_y_position="top")
        ),
    ]
    reloaded._project_dirty = False
    reloaded._new_project()
    title_index = int(reloaded._style.title_overlays[0].layout_index or 0)
    assert title_index >= 1
    assert reloaded._style.layouts[title_index - 1].name == "用户标题布局"

    reloaded._apply_style(
        replace(
            reloaded._style,
            title_overlays=[
                replace(reloaded._style.title_overlays[0], enabled=False)
            ],
        )
    )
    reloaded._flush_persisted_state_save()
    disabled_reload = mw.SubtitleRenderWindow(
        embedded=True, settings_provider=provider
    )
    assert disabled_reload._style.title_overlays
    assert disabled_reload._style.title_overlays[0].enabled is False


def test_fresh_install_selects_builtin_title_top_left_layout(qapp):
    provider = _FontMigrationSettingsProvider({})

    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert win._app_default_style.layouts[0].name == "タイトル左上"
    assert win._app_default_style.layouts[0].layout_id == "title-default"
    assert win._style.title_overlays
    assert win._style.title_overlays[0].layout_index == 1
    card = win._property_panel._title_cards[0]
    assert card.layout_combo.currentData() == 1
    assert card.layout_combo.currentText() == "タイトル左上"


def test_builtin_scheme_defaults_are_saved_only_for_requested_target(qapp):
    initial_style = Style(
        fill_color="#111111",
        line_gap_px=21,
        layouts=[LyricsLayout(name="保留布局", line_gap_px=22)],
        custom_style_schemes={
            TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#222222")
        },
    )
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(initial_style)}
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._apply_style(
        Style(
            fill_color="#333333",
            line_gap_px=99,
            layouts=[LyricsLayout(name="项目布局", line_gap_px=98)],
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#444444"),
                "初音": SubtitleStyleScheme(fill_color="#555555"),
            },
        )
    )

    win._save_builtin_scheme_default("global")
    saved = style_from_dict(provider.data["style"])
    assert saved.fill_color == "#333333"
    # Layout edits stay in the project: neither the default-layout scalars nor
    # the catalog auto-persist into app defaults — 布局目录与预设库彻底解耦
    # （2026-10 口径），显式「保存到布局库」是唯一入库入口。装载端照旧把
    # 出厂预设补进应用样式，但工程内新建的「项目布局」不再混入。
    assert saved.line_gap_px == 21
    saved_gap_by_name = {
        layout.name: layout.line_gap_px for layout in saved.layouts
    }
    assert saved_gap_by_name["保留布局"] == 22
    assert "项目布局" not in saved_gap_by_name
    assert {
        layout.layout_id for layout in saved.layouts
    } >= {f"builtin-{rows}" for rows in (1, 3, 4, 5, 6, 7, 8)}
    assert saved.custom_style_schemes[TITLE_SCHEME_NAME].fill_color == "#222222"
    assert "初音" not in saved.custom_style_schemes

    win._save_builtin_scheme_default(f"custom:{TITLE_SCHEME_NAME}")
    saved = style_from_dict(provider.data["style"])
    assert saved.fill_color == "#333333"
    assert saved.custom_style_schemes[TITLE_SCHEME_NAME].fill_color == "#444444"
    assert "初音" not in saved.custom_style_schemes

    win._apply_style(
        replace(
            win._style,
            fill_color="#666666",
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#777777"),
                "镜音": SubtitleStyleScheme(fill_color="#888888"),
            },
        )
    )
    win._project_dirty = False
    win._new_project()
    assert win._style.fill_color == "#333333"
    assert win._style.custom_style_schemes[TITLE_SCHEME_NAME].fill_color == "#444444"
    assert "镜音" not in win._style.custom_style_schemes
    assert win._style.line_gap_px == 21
    new_project_names = [layout.name for layout in win._style.layouts]
    # 新建工程目录从预设库物化（升级迁移带入旧库条目 + 装载端补齐的出厂
    # 预设）；工程内新建、未手动入库的「项目布局」不再出现。
    assert new_project_names[0] == "保留布局"
    assert "项目布局" not in new_project_names


def test_opening_project_does_not_feed_layout_preset_library(qapp):
    provider = _FontMigrationSettingsProvider({})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    preset_names_before = [preset.layout.name for preset in win._layout_presets]
    app_names_before = [layout.name for layout in win._app_default_style.layouts]

    # 打开另一个工程：工程目录原样落位；预设库与应用默认目录都不动
    # （2026-10 口径：入库只经手动「保存到布局库」，打开工程不再自动积累）。
    win._apply_project_data(
        {
            "style": style_to_dict(
                Style(
                    layouts=[
                        LyricsLayout(name="工程B布局", line_gap_px=66),
                        LyricsLayout(name="我的布局", line_gap_px=77),
                    ]
                )
            ),
            "screen": {"width": 1920, "height": 1080, "fps": 60, "par": "1:1"},
        }
    )
    assert [preset.layout.name for preset in win._layout_presets] == (
        preset_names_before
    )
    assert [layout.name for layout in win._app_default_style.layouts] == (
        app_names_before
    )
    project_gap_by_name = {
        layout.name: layout.line_gap_px for layout in win._style.layouts
    }
    assert project_gap_by_name["工程B布局"] == 66
    assert project_gap_by_name["我的布局"] == 77


def test_layout_edits_stay_in_project_until_explicitly_saved(qapp):
    provider = _FontMigrationSettingsProvider({})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    # 1) 默认布局（「N 行布局（默认）」，Style 上的标量）在工程里改：
    #    只留在工程，软件级默认不受影响。
    scalar_gap_before = win._app_default_style.line_gap_px
    win._apply_style(replace(Style(), line_gap_px=123))
    assert win._style.line_gap_px == 123
    assert win._app_default_style.line_gap_px == scalar_gap_before

    # 2) 同名布局条目（出厂「3 行布局」）在工程里改：库中同名条目不动。
    #    （2 行没有命名预设——「2 行布局（默认）」就是上面的默认标量布局。）
    entry_before = deepcopy(
        next(
            layout
            for layout in win._app_default_style.layouts
            if layout.name == "3 行布局"
        )
    )
    win._apply_style(
        replace(
            Style(),
            line_gap_px=123,
            layouts=[replace(entry_before, line_gap_px=177)],
        )
    )
    entry_after = next(
        layout
        for layout in win._app_default_style.layouts
        if layout.name == "3 行布局"
    )
    assert entry_after == entry_before
    assert (
        next(
            layout
            for layout in win._style.layouts
            if layout.name == "3 行布局"
        ).line_gap_px
        == 177
    )

    # 3) 显式「保存到布局库」：同名条目按当前工程值入预设库并勾选默认加载。
    index = next(
        i
        for i, layout in enumerate(win._style.layouts, start=1)
        if layout.name == "3 行布局"
    )
    win._save_layout_default(index)
    saved_preset = next(
        preset
        for preset in win._layout_presets
        if preset.layout.name == "3 行布局"
    )
    assert saved_preset.layout.line_gap_px == 177
    assert saved_preset.default_load is True

    # 4) 默认布局标量同理：显式保存（index 0）才写入软件级默认。
    win._save_layout_default(0)
    assert win._app_default_style.line_gap_px == 123


def test_deleting_layout_in_project_keeps_preset_library_entry(qapp):
    provider = _FontMigrationSettingsProvider({})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._apply_style(
        replace(Style(), layouts=[LyricsLayout(name="我的布局", line_gap_px=55)])
    )
    # 预设库中已有同名条目（手动入库或升级迁移带入）。
    win._layout_presets = [
        *win._layout_presets,
        LayoutPreset(layout=LyricsLayout(name="我的布局", line_gap_px=55)),
    ]

    index = next(
        i
        for i, layout in enumerate(win._style.layouts, start=1)
        if layout.name == "我的布局"
    )
    layout_id = win._style.layouts[index - 1].layout_id
    win._apply_style(
        replace(
            win._style,
            **LayoutCatalogController().delete_changes(win._style, index),
        )
    )
    win._on_layout_deleted(index, "我的布局", layout_id)
    # 工程内删除与布局预设库解耦：库条目保留，删库只在布局库对话框里做。
    assert any(
        preset.layout.name == "我的布局" for preset in win._layout_presets
    )
    assert "我的布局" not in {
        layout.name for layout in win._style.layouts
    }

    # 删除出厂预设只动当前工程，应用侧与预设库都不受影响
    builtin_index = next(
        i
        for i, layout in enumerate(win._style.layouts, start=1)
        if layout.layout_id == "builtin-3"
    )
    win._apply_style(
        replace(
            win._style,
            **LayoutCatalogController().delete_changes(
                win._style, builtin_index
            ),
        )
    )
    win._on_layout_deleted(builtin_index, "3 行布局", "builtin-3")
    assert any(
        preset.layout.layout_id == "builtin-3"
        for preset in win._layout_presets
    )


def test_save_layout_default_wires_row_count_mapping(qapp):
    provider = _FontMigrationSettingsProvider({})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    # 默认布局存为 3 行 → 以后新建项目里 3 行页默认用 default 布局
    win._apply_style(
        replace(Style(), line_alignments=["left", "center", "right"])
    )
    win._save_layout_default(0)
    assert win._app_default_style.default_layout_by_row_count[3] == "default"

    # 命名布局按其行数接入映射
    win._apply_style(
        replace(
            win._style,
            layouts=[
                *win._style.layouts,
                LyricsLayout(
                    name="我的4行",
                    line_alignments=["left", "right", "left", "right"],
                    line_gap_px=44,
                ),
            ],
        )
    )
    index = next(
        i
        for i, layout in enumerate(win._style.layouts, start=1)
        if layout.name == "我的4行"
    )
    win._save_layout_default(index)
    saved_preset = next(
        preset
        for preset in win._layout_presets
        if preset.layout.name == "我的4行"
    )
    # 「按行数默认」随预设条目存储（default_for_rows），物化时接入映射。
    assert saved_preset.default_for_rows == 4
    win._project_dirty = False
    win._new_project()
    assert (
        win._style.default_layout_by_row_count[4]
        == saved_preset.layout.layout_id
    )


def test_builtin_font_defaults_are_normalized_to_app_reference_height(qapp, monkeypatch):
    initial_style = Style(
        font_size_px=100,
        stroke_width_px=15,
        font_reference_height=1080,
        custom_style_schemes={
            TITLE_SCHEME_NAME: SubtitleStyleScheme(
                font_size_px=40,
                stroke_width_px=5,
            )
        },
    )
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(initial_style)}
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    monkeypatch.setattr(mw.InfoBar, "success", lambda *args, **kwargs: None)
    win._apply_style(
        replace(
            win._style,
            font_size_px=200,
            stroke_width_px=30,
            font_reference_height=2160,
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(
                    font_size_px=80,
                    stroke_width_px=10,
                )
            },
        )
    )

    win._save_builtin_scheme_default("global")
    win._save_builtin_scheme_default(f"custom:{TITLE_SCHEME_NAME}")

    saved = style_from_dict(provider.data["style"])
    assert saved.font_reference_height == 1080
    assert saved.font_size_px == 100
    assert saved.stroke_width_px == 15
    assert saved.custom_style_schemes[TITLE_SCHEME_NAME].font_size_px == 40
    assert saved.custom_style_schemes[TITLE_SCHEME_NAME].stroke_width_px == 5


def test_current_style_is_resolved_for_fresh_workspace_height(qapp):
    """无视频/工程时启动工作区固定 1080p 基准。

    ``_load_persisted_state`` 刻意不采纳存档里的画布尺寸（e25ad2f4）：没有
    视频就没有真实画布，旧 4K 尺寸只在打开工程/载入视频时恢复，否则样式会
    在空白工作区被提前放大到 4K。这里同时锁住「样式仍按 1080 物化」，防止
    存档 4K 屏幕把启动样式悄悄灌成 200px。
    """
    app_default = Style(
        font_size_px=100,
        line_gap_px=90,
        font_reference_height=1080,
        layout_reference_height=1080,
    )
    provider = _FontMigrationSettingsProvider(
        {
            "style": style_to_dict(app_default),
            "screen": {
                "preset_key": "uhd_4k",
                "par": "1:1",
                "width": 3840,
                "height": 2160,
                "fps": 60,
            },
        }
    )

    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert (win._screen_settings.width, win._screen_settings.height) == (1920, 1080)
    assert win._app_default_style.font_size_px == 100
    assert win._app_default_style.font_reference_height == 1080
    assert win._style.font_size_px == 100
    assert win._style.font_reference_height == 1080
    assert win._style.line_gap_px == 90
    assert win._style.layout_reference_height == 1080


def test_layout_defaults_require_explicit_save_at_app_reference_height(
    qapp, monkeypatch
):
    initial_style = Style(
        line_gap_px=21,
        horizontal_margin_px=31,
        layouts=[
            LyricsLayout(name="副歌布局", line_y_margin_px=41),
            LyricsLayout(name="保留布局", line_y_margin_px=51),
        ],
        layout_reference_height=1080,
    )
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(initial_style)}
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    monkeypatch.setattr(mw.InfoBar, "success", lambda *args, **kwargs: None)
    project_style = replace(
        win._style,
        line_gap_px=70,
        horizontal_margin_px=80,
        upper_line_left_margin_px=80,
        lower_line_right_margin_px=80,
        layouts=[
            LyricsLayout(name="副歌布局", line_y_margin_px=72),
            LyricsLayout(name="项目新增", line_y_margin_px=60),
        ],
        layout_reference_height=720,
    )

    # 布局编辑只留在工程里：软件级标量默认与预设库都不自动跟随。
    win._apply_style(project_style)
    win._flush_persisted_state_save()
    saved = style_from_dict(provider.data["style"])
    assert saved.line_gap_px == 21
    assert saved.horizontal_margin_px == 31
    saved_margin_by_name = {
        layout.name: layout.line_y_margin_px for layout in saved.layouts
    }
    # 工程里新造的名字不再自动入任何库（2026-10 口径，入库须手动保存）；
    # 装载端 ensure 补进应用样式的出厂预设照旧保留。
    assert saved_margin_by_name["副歌布局"] == 41
    assert saved_margin_by_name["保留布局"] == 51
    assert "项目新增" not in saved_margin_by_name

    # 显式「保存到布局库」才落库，标量同样按 720→1080 等比归一。
    win._save_layout_default(0)
    saved = style_from_dict(provider.data["style"])
    assert saved.line_gap_px == 105
    assert saved.horizontal_margin_px == 120
    saved_margin_by_name = {
        layout.name: layout.line_y_margin_px for layout in saved.layouts
    }
    assert saved_margin_by_name["副歌布局"] == 41
    assert "项目新增" not in saved_margin_by_name

    win._project_dirty = False
    win._new_project()
    assert win._style.line_gap_px == 105
    new_names = [layout.name for layout in win._style.layouts]
    # 新建工程目录从预设库物化（升级迁移带入旧库条目 + ensure 补齐的出厂
    # 预设）；工程内新造、未手动入库的「项目新增」不出现。
    assert new_names[:2] == ["副歌布局", "保留布局"]
    assert "项目新增" not in new_names


@pytest.mark.parametrize("legacy_override", [False, True])
def test_assign_all_layout_only_affects_current_source(qapp, legacy_override):
    provider = _FontMigrationSettingsProvider(
        {
            "style": style_to_dict(Style()),
            "new_project_defaults": (
                {"layout_assignment": {"mode": "all", "layout_name": "3 行布局"}}
                if legacy_override else {}
            ),
        }
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert win._layout_assignment_preference is None
    assert "layout_assignment" not in provider.data.get("new_project_defaults", {})
    first_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("一", 0)], end_ms=500),
            TimingLine(chars=[TimingChar("二", 500)], end_ms=1000),
            TimingLine(chars=[TimingChar("三", 1000)], end_ms=1500),
            TimingLine(chars=[TimingChar("四", 1500)], end_ms=2000),
        ]
    )
    win._apply_timing_track(first_track, None)
    index = next(
        index for index, layout in enumerate(win._style.layouts, start=1)
        if layout.layout_id == "builtin-3"
    )

    win._on_layout_assign_all(index)
    win._save_persisted_state()

    assert [line.layout_index for line in first_track.lines] == [index] * 4
    pages = mw.resolve_page_plan(first_track, win._style).pages
    assert [(page.line_count, page.layout_id) for page in pages] == [
        (2, "builtin-3"), (2, "builtin-3")
    ]
    assert "layout_assignment" not in provider.data["new_project_defaults"]

    def assert_uses_two_row_defaults(window):
        next_track = TimingTrack(
            lines=[
                TimingLine(chars=[TimingChar(str(i), i * 1000)], end_ms=i * 1000 + 500)
                for i in range(4)
            ]
        )
        window._apply_timing_track(next_track, None)
        pages = mw.resolve_page_plan(next_track, window._style).pages
        assert [page.line_count for page in pages] == [2, 2]
        assert all(
            mw.layout_capacity(window._style, page.layout_id) == 2 for page in pages
        )

    # Neither subsequent imports, new projects, nor restarted windows inherit it.
    assert_uses_two_row_defaults(win)
    win._set_project_dirty(False)
    win._new_project()
    assert_uses_two_row_defaults(win)
    reloaded = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert_uses_two_row_defaults(reloaded)

    # Project loading bypasses the app preference; its saved row assignments
    # remain authoritative and are applied later by the project loader.
    project_track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("五", 0)], end_ms=500, layout_index=0)]
    )
    reloaded._loading_project = True
    try:
        reloaded._apply_timing_track(project_track, None)
    finally:
        reloaded._loading_project = False
    assert project_track.lines[0].layout_index == 0


def test_layout_assignment_document_command_preserves_undo_and_dirty_state(qapp):
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(Style(layouts=[LyricsLayout(name="常用布局")]))}
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._timing_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("一", 0)], end_ms=500),
            TimingLine(chars=[TimingChar("二", 500)], end_ms=1000),
        ]
    )
    win._set_project_dirty(False)

    win._on_layout_assign_all(1)

    assert [line.layout_index for line in win._timing_track.lines] == [1, 1]
    assert win._undo_stack[-1][0] == "track_snapshot"
    assert win._project_dirty is True

    win._undo_edit()
    assert [line.layout_index for line in win._timing_track.lines] == [0, 0]

    win._redo_edit()
    assert [line.layout_index for line in win._timing_track.lines] == [1, 1]


def _role_reference_window(provider_cls, tmp_path, role):
    """A window whose primary and extra tracks both reference ``role``."""

    provider = provider_cls({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    primary = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("主", 0, role_label=role)], end_ms=1_000
            )
        ]
    )
    chorus = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("和", 0, role_label=role)], end_ms=1_000
            )
        ]
    )
    win._timing_track = primary
    win._extra_sources = [
        ExtraSubtitleSource("和声", tmp_path / "chorus.lrc", chorus)
    ]
    win._property_panel.set_roles([role])
    return win, primary, chorus


def test_renaming_a_role_rewrites_every_reference(qapp, tmp_path):
    """改名必须连内容里的引用一起改，否则会留下一个查不到方案的幽灵角色。"""

    win, primary, chorus = _role_reference_window(
        _FontMigrationSettingsProvider, tmp_path, "角色方案A"
    )
    panel = win._property_panel

    changes = panel._role_controller.rename_changes(
        panel._style, "角色方案A", "角色方案A 1", panel._current_scheme_snapshot()
    )
    panel.roleReferencesRemapped.emit("角色方案A", "角色方案A 1")
    panel._update_style(**changes)

    assert primary.role_options == ["角色方案A 1"]
    assert chorus.role_options == ["角色方案A 1"]
    # 两个菜单的数据源必须一致——旧名不能再被内容反推出来。
    assert panel.role_names == ["角色方案A 1"]
    assert win._merged_role_options() == ["角色方案A 1"]


def test_deleting_a_role_returns_its_lines_to_the_default_style(qapp, tmp_path):
    win, primary, chorus = _role_reference_window(
        _FontMigrationSettingsProvider, tmp_path, "角色方案A"
    )
    panel = win._property_panel

    changes = panel._role_controller.delete_changes(panel._style, "角色方案A")
    panel.roleReferencesRemapped.emit("角色方案A", None)
    panel._update_style(**changes)

    assert primary.lines[0].chars[0].role_label is None
    assert chorus.lines[0].chars[0].role_label is None
    assert primary.role_options == []
    assert win._merged_role_options() == []


def test_deleting_a_role_refreshes_the_lyrics_role_column(qapp, tmp_path):
    """删除角色后，歌词表的「角色」列必须立刻回到默认，而不是留着旧名。

    角色引用就地改写后，歌词表原本只在 set_track 时重写文字；配色窄刷新
    只画色点。于是被删角色会继续显示在角色列里，看起来像还能选中。
    """

    win, primary, _chorus = _role_reference_window(
        _FontMigrationSettingsProvider, tmp_path, "角色方案A"
    )
    panel = win._property_panel
    win._lyrics_panel.set_track(primary)
    display_row = win._lyrics_panel._display_row_for_track_line(0)
    assert display_row is not None
    assert win._lyrics_panel._table.item(display_row, 1).text() == "角色方案A"

    panel._confirm_role_deletion = lambda name: ""
    panel._singer_combo.setCurrentIndex(
        panel._singer_combo.findData("custom:角色方案A")
    )
    panel._delete_current_role()

    role_item = win._lyrics_panel._table.item(display_row, 1)
    assert role_item.text() == "（默认）"
    assert role_item.data(Qt.ItemDataRole.UserRole) == ""
    assert win._lyrics_panel._role_options == []
    assert panel.role_names == []
    assert win._selected_scheme_key == "global"
    # 同名角色必须能原样重建，不能被残留方案挤成「角色方案A 2」。
    panel._add_custom_scheme("角色方案A")
    assert panel.role_names == ["角色方案A"]
    assert "角色方案A 2" not in panel.subtitle_style.custom_style_schemes


def test_role_remap_cleans_title_guides_and_out_of_range_label_cells():
    """标题旁路也要跟着清理：导唱符角色与越界残留格子都不能留旧名。"""

    from krok_helper.subtitle_render.domain.models import (
        remap_title_char_role_labels,
    )
    from krok_helper.subtitle_render.domain.timing import (
        GuideSymbol,
        guide_symbol_role_labels,
    )

    title = TitleOverlay(
        text_template="AB",
        # 第三行超出文字范围；渲染/编辑都看不到，却会被角色下拉反推出来。
        char_role_labels=[["角色方案A", "角色方案A"], ["角色方案A"], ["角色方案A"]],
        guide_symbols={
            0: GuideSymbol(count=2, role_labels=("角色方案A", "角色方案B"))
        },
        inline_guide_symbols={
            (0, 1): GuideSymbol(count=1, role_labels=("角色方案A",))
        },
    )

    remapped = remap_title_char_role_labels(title, {"角色方案A": None})

    assert remapped is not None
    assert remapped.char_role_labels == [[None, None]]
    assert [
        guide_symbol_role_labels(symbol)
        for symbol in remapped.guide_symbols.values()
    ] == [(None, "角色方案B")]
    assert [
        guide_symbol_role_labels(symbol)
        for symbol in remapped.inline_guide_symbols.values()
    ] == [(None,)]
    # 幂等：清干净后不再产生新的样式写入 / 撤销条目。
    assert remap_title_char_role_labels(remapped, {"角色方案A": None}) is None


def test_role_rename_and_its_references_undo_as_one_step(qapp, tmp_path):
    win, _primary, _chorus = _role_reference_window(
        _FontMigrationSettingsProvider, tmp_path, "角色方案A"
    )
    panel = win._property_panel
    win._undo_stack = []

    changes = panel._role_controller.rename_changes(
        panel._style, "角色方案A", "角色方案A 1", panel._current_scheme_snapshot()
    )
    panel.roleReferencesRemapped.emit("角色方案A", "角色方案A 1")
    panel._update_style(**changes)

    assert len(win._undo_stack) == 1
    assert win._undo_stack[-1][0] == "style_tracks"

    win._undo_edit()
    assert win._timing_track.role_options == ["角色方案A"]
    assert "角色方案A" in win._style.custom_style_schemes

    win._redo_edit()
    assert win._timing_track.role_options == ["角色方案A 1"]
    assert "角色方案A 1" in win._style.custom_style_schemes


def test_deleting_a_role_can_migrate_its_references_to_another_role(qapp, tmp_path):
    """删除弹窗选「迁移到 B」：歌词 / 副轨 / 导唱符 / 标题引用全部改指 B，一步撤销。"""

    from krok_helper.subtitle_render.domain.timing import (
        GuideSymbol,
        guide_symbol_role_labels,
    )

    win, primary, chorus = _role_reference_window(
        _FontMigrationSettingsProvider, tmp_path, "角色方案A"
    )
    panel = win._property_panel
    panel._add_custom_scheme("角色方案B")
    primary.lines[0].guide_symbol = GuideSymbol(count=1, role_labels=("角色方案A",))
    win._style = replace(
        win._style,
        title_overlays=[
            TitleOverlay(
                text_template="AB",
                char_role_labels=[["角色方案A", None]],
                guide_symbols={0: GuideSymbol(count=1, role_labels=("角色方案A",))},
            )
        ],
    )
    panel.set_style(win._style)
    win._undo_stack = []
    panel._confirm_role_deletion = lambda name: "角色方案B"
    panel._singer_combo.setCurrentIndex(
        panel._singer_combo.findData("custom:角色方案A")
    )

    panel._delete_current_role()

    assert primary.lines[0].chars[0].role_label == "角色方案B"
    assert chorus.lines[0].chars[0].role_label == "角色方案B"
    assert guide_symbol_role_labels(primary.lines[0].guide_symbol) == ("角色方案B",)
    title = win._style.title_overlays[0]
    assert title.char_role_labels == [["角色方案B", None]]
    assert guide_symbol_role_labels(title.guide_symbols[0]) == ("角色方案B",)
    assert "角色方案A" not in win._style.custom_style_schemes
    assert "角色方案B" in win._style.custom_style_schemes
    assert panel.role_names == ["角色方案B"]
    assert win._merged_role_options() == ["角色方案B"]
    # 删除后停在迁移目标上，方便接着编辑它。
    assert panel.current_scheme_key() == "custom:角色方案B"
    # 样式 + 轨道合成一步撤销（撤销会用快照替换轨道对象，按窗口当前轨道断言）。
    assert win._undo_stack[-1][0] == "style_tracks"
    win._undo_edit()
    assert win._timing_track.lines[0].chars[0].role_label == "角色方案A"
    assert win._extra_sources[0].track.lines[0].chars[0].role_label == "角色方案A"
    assert "角色方案A" in win._style.custom_style_schemes
    assert "角色方案A" in panel.role_names


def test_role_registry_mirrors_the_scheme_table(qapp):
    """方案表是角色全集的唯一事实源：外部写入的方案键登记进下拉，方案没了的名字不再显示。"""

    panel = PropertyPanel()
    panel.set_roles(["角色A"])
    # 外部（物化 / 预设导入）直接往方案表写入一个新键，没有经过注册表。
    panel.set_style(
        replace(
            panel.subtitle_style,
            custom_style_schemes={
                **panel.subtitle_style.custom_style_schemes,
                "角色B": SubtitleStyleScheme(),
            },
        )
    )
    assert "角色B" not in panel.role_names

    panel.merge_roles([])

    assert panel.role_names == ["角色A", "角色B"]
    assert panel._singer_combo.findData("custom:角色B") >= 0
    assert TITLE_SCHEME_NAME not in panel.role_names

    # 方案表里删掉「角色A」后，再同步一次注册表就不该再显示它，也不能被
    # _ensure_role_schemes 复活成一个空壳方案。
    schemes = dict(panel.subtitle_style.custom_style_schemes)
    schemes.pop("角色A")
    panel.set_style(replace(panel.subtitle_style, custom_style_schemes=schemes))
    panel.merge_roles([])

    assert panel.role_names == ["角色B"]
    assert "角色A" not in panel.subtitle_style.custom_style_schemes
    assert panel._singer_combo.findData("custom:角色A") == -1


def test_materializing_a_role_registers_it_even_without_a_lyrics_track(qapp):
    """纯标题工程（没有字幕源）里逐字符分配的角色也要进方案表与下拉。"""

    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert win._active_track() is None

    win._materialize_role_schemes({"标题角色"})

    assert "标题角色" in win._style.custom_style_schemes
    assert "标题角色" in win._property_panel.role_names


def test_materializing_a_role_whose_scheme_already_exists_registers_it(qapp):
    """方案在、注册表不在（孤儿方案）：名字再出现时必须重新登记进下拉。"""

    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    panel = win._property_panel
    win._style = replace(
        win._style,
        custom_style_schemes={
            **win._style.custom_style_schemes,
            "孤儿": SubtitleStyleScheme(fill_color="#123456"),
        },
    )
    panel.set_style(win._style)
    panel._role_controller.replace([])
    assert "孤儿" not in panel.role_names

    win._materialize_role_schemes({"孤儿"})

    assert panel.role_names == ["孤儿"]
    # 既有方案原样保留，不被自动建的空壳覆盖。
    assert win._style.custom_style_schemes["孤儿"].fill_color == "#123456"


def test_content_role_options_include_title_guide_symbol_roles(qapp):
    """只挂在标题行前 / 行内导唱符上的角色也算「出现过」。"""

    from krok_helper.subtitle_render.domain.timing import GuideSymbol

    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._style = replace(
        win._style,
        title_overlays=[
            TitleOverlay(
                text_template="AB",
                guide_symbols={0: GuideSymbol(count=1, role_labels=("行前",))},
                inline_guide_symbols={
                    (0, 1): GuideSymbol(count=1, role_labels=("行内",))
                },
            )
        ],
    )

    assert win._content_role_options() == ["行前", "行内"]


def test_undoing_a_role_assignment_registers_the_restored_role(qapp, tmp_path):
    """撤销恢复出的角色名要重新物化进方案表并进下拉，且撤销期间不污染撤销栈。"""

    win, primary, chorus = _role_reference_window(
        _FontMigrationSettingsProvider, tmp_path, "角色方案A"
    )
    panel = win._property_panel
    # 当前内容里已经没有任何地方引用「角色方案A」，只剩一条可撤销的分配记录。
    primary.lines[0].chars[0].role_label = None
    chorus.lines[0].chars[0].role_label = None
    win._undo_stack = [("char_roles", 0, 0, ("角色方案A",), (None,))]
    win._redo_stack = []
    # 模拟方案表 / 注册表都已失去「角色方案A」（外部清理）。
    schemes = dict(win._style.custom_style_schemes)
    schemes.pop("角色方案A", None)
    win._style = replace(win._style, custom_style_schemes=schemes)
    panel.set_style(win._style)
    panel._role_controller.replace([])
    assert "角色方案A" not in panel.role_names

    win._undo_edit()

    assert primary.lines[0].chars[0].role_label == "角色方案A"
    assert "角色方案A" in win._style.custom_style_schemes
    assert "角色方案A" in panel.role_names
    # 补建方案是修复性副作用：不新增撤销条目，被撤销的命令留在 redo 栈。
    assert win._undo_stack == []
    assert [entry[0] for entry in win._redo_stack] == ["char_roles"]

    # 重做走同一批恢复处理器：栈保持干净，方案（已物化）与登记仍在。
    win._redo_edit()

    assert primary.lines[0].chars[0].role_label is None
    assert [entry[0] for entry in win._undo_stack] == ["char_roles"]
    assert win._redo_stack == []
    assert "角色方案A" in win._style.custom_style_schemes
    assert "角色方案A" in panel.role_names


def test_role_delete_dialog_offers_other_roles_and_maps_the_choice(qapp, monkeypatch):
    """迁移下拉 = 「回归全局默认」+ 其余角色（过滤掉被删角色），选中项映射到返回值。

    正文沿用原确认框的两行文案：默认项与原文案一字不差，选了目标则第二行
    改成「迁移到」；弹窗按最长文案预先撑开，切到长目标名时正文不被裁。
    """

    from krok_helper.subtitle_render.frontend.dialogs import fluent_dialogs as fd

    long_name = "一个名字特别长的和声角色方案名称"
    seen: dict[str, object] = {}

    def fake_exec(self):
        combo = self.findChild(ComboBox)
        seen["items"] = [combo.itemText(i) for i in range(combo.count())]
        seen["default_text"] = self.contentLabel.text()
        combo.setCurrentIndex(3)
        label = self.contentLabel
        seen["long_text"] = label.text()
        seen["long_fits"] = label.width() >= max(
            label.fontMetrics().horizontalAdvance(line)
            for line in label.text().split("\n")
        )
        self.findChild(CheckBox).setChecked(True)
        return 1

    monkeypatch.setattr(fd.FluentMessageDialog, "exec", fake_exec)

    confirmed, target, dont_ask = fd.fluent_role_delete_dialog(
        None, "角色A", ["角色A", "角色B", " 角色C ", "角色B", "", long_name]
    )

    assert seen["items"] == ["回归全局默认", "角色B", "角色C", long_name]
    assert seen["default_text"] == (
        "确定删除角色「角色A」吗？\n引用该角色的歌词、标题与导唱符会回到默认样式。"
    )
    assert seen["long_text"] == (
        f"确定删除角色「角色A」吗？\n引用该角色的歌词、标题与导唱符会迁移到「{long_name}」。"
    )
    assert seen["long_fits"] is True
    assert (confirmed, target, dont_ask) == (True, long_name, True)

    # 首项（回归全局默认）映射为 None；取消时 confirmed 为 False。
    def fake_exec_cancel(self):
        self.findChild(ComboBox).setCurrentIndex(0)
        return 0

    monkeypatch.setattr(fd.FluentMessageDialog, "exec", fake_exec_cancel)
    confirmed, target, dont_ask = fd.fluent_role_delete_dialog(None, "角色A", ["角色B"])
    assert (confirmed, target, dont_ask) == (False, None, False)


def test_layout_deletion_repairs_all_tracks_in_combined_style_undo(qapp, tmp_path):
    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    old_style = replace(
        win._style,
        layouts=[LyricsLayout(name="删除"), LyricsLayout(name="保留")],
    )
    new_style = replace(old_style, layouts=[old_style.layouts[1]])
    primary = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("主", 0)], layout_index=1)]
    )
    chorus = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("和", 0)], layout_index=2)]
    )
    win._timing_track = primary
    win._extra_sources = [
        ExtraSubtitleSource("和声", tmp_path / "chorus.lrc", chorus)
    ]
    win._style = new_style
    win._undo_stack = [
        (
            "style",
            style_to_dict(old_style),
            style_to_dict(new_style),
            frozenset({"layouts"}),
            0.0,
        )
    ]

    win._on_layout_deleted(1)

    assert win._undo_stack[-1][0] == "style_tracks"
    assert win._timing_track.lines[0].layout_index == 0
    assert win._extra_sources[0].track.lines[0].layout_index == 1

    win._undo_edit()
    assert [layout.name for layout in win._style.layouts[:2]] == ["删除", "保留"]
    assert win._timing_track.lines[0].layout_index == 1
    assert win._extra_sources[0].track.lines[0].layout_index == 2

    win._redo_edit()
    assert win._style.layouts[0].name == "保留"
    assert "删除" not in {layout.name for layout in win._style.layouts}
    assert win._timing_track.lines[0].layout_index == 0
    assert win._extra_sources[0].track.lines[0].layout_index == 1


def _font_migration_catalog() -> N3FontCatalog:
    return N3FontCatalog(
        families=("游明朝", "标准名称"),
        aliases={"游明朝": "游明朝", "old alias": "标准名称", "标准名称": "标准名称"},
        authoritative=True,
    )


def test_startup_rewrites_persisted_font_alias(monkeypatch, qapp):
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(Style(font_family="Old Alias"))}
    )
    monkeypatch.setattr(
        mw, "get_n3_font_catalog", _font_migration_catalog, raising=False
    )

    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert win._style.font_family == "标准名称"
    assert provider.data["style"]["font_family"] == "标准名称"


def test_startup_normalizes_saved_style_presets(monkeypatch, qapp):
    provider = _FontMigrationSettingsProvider(
        {
            "style": style_to_dict(Style(font_family="游明朝")),
            "style_presets": {
                "旧预设": {
                    "group": "",
                    "scheme": {"font_family": "Old Alias"},
                    "source_type": "",
                    "source_data": {},
                }
            },
        }
    )
    monkeypatch.setattr(
        mw, "get_n3_font_catalog", _font_migration_catalog, raising=False
    )

    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert win._style_presets["旧预设"].scheme.font_family == "标准名称"
    assert provider.data["style_presets"][0]["name"] == "旧预设"
    assert provider.data["style_presets"][0]["scheme"]["font_family"] == "标准名称"


def test_project_load_normalizes_font_alias_in_memory(monkeypatch, qapp):
    provider = _FontMigrationSettingsProvider(
        {"style": style_to_dict(Style(font_family="游明朝"))}
    )
    monkeypatch.setattr(
        mw, "get_n3_font_catalog", _font_migration_catalog, raising=False
    )
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    win._apply_project_data(
        {"style": style_to_dict(Style(font_family="Old Alias"))}
    )

    assert win._style.font_family == "标准名称"


def test_delete_layout_uses_two_step_fluent_confirmation(qapp, monkeypatch):
    panel = PropertyPanel()
    panel.set_style(Style(layouts=[LyricsLayout(name="副歌布局")]))
    panel._layout_combo.setCurrentIndex(panel._layout_combo.findData(1))
    captured: list[tuple] = []

    def reject(*args, **kwargs):
        captured.append(args)
        return False

    monkeypatch.setattr(pp, "fluent_question", reject)
    before = [layout.name for layout in panel.subtitle_style.layouts]
    panel._on_delete_layout()

    assert [layout.name for layout in panel.subtitle_style.layouts] == before
    assert captured[-1][1] == "删除布局（1/2）"

    # 第一步同意、第二步取消：仍不删除。
    monkeypatch.setattr(pp, "fluent_question", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        pp, "fluent_confirm_dont_ask", lambda *args, **kwargs: False
    )
    panel._on_delete_layout()
    assert [layout.name for layout in panel.subtitle_style.layouts] == before

    # 两步都同意：删除生效。
    monkeypatch.setattr(
        pp, "fluent_confirm_dont_ask", lambda *args, **kwargs: True
    )
    panel._on_delete_layout()
    names = [layout.name for layout in panel.subtitle_style.layouts]
    assert "副歌布局" not in names


def test_property_panel_set_style_populates_controls(qapp):
    panel = PropertyPanel()
    style = Style(
        font_family="Microsoft YaHei UI",
        font_family_latin="Arial",
        font_size_px=72,
        latin_font_size_px=64,
        latin_font_weight=600,
        letter_spacing_px=6,
        space_width_percent=35,
        allow_biting=True,
        font_weight=900,
        italic=True,
        affects_ruby_anchor=False,
        base_color="#102030",
        fill_color="#405060",
        fill_gradient_enabled=True,
        fill_gradient_start_color="#111111",
        fill_gradient_end_color="#EEEEEE",
        fill_gradient_angle_deg=45,
        stroke_color="#708090",
        stroke_width_px=8,
        shadow_color="#A0B0C0",
        shadow_offset_x=3,
        shadow_offset_y=4,
        viewport_align="bottom_right",
        viewport_offset_x=-120,
        viewport_offset_y=60,
        viewport_scale_pct=150,
        viewport_rotation_deg=-30,
        line_y_position="top",
        line_y_margin_px=120,
        dual_line_layout=False,
        right_to_left=True,
        vertical=True,
        line_horizontal_layout="per_row",
        line_gap_px=66,
        horizontal_margin_px=77,
        row1_align="center",
        row1_offset_x=11,
        row1_offset_y=-22,
        row2_align="left",
        row2_offset_x=33,
        row2_offset_y=44,
        line_lead_in_ms=900,
        line_tail_ms=1100,
        timing_offset_ms=-120,
        ruby_main_progress_mode="reading_units",
        section_gap_ms=5000,
        sync_entry=True,
        sync_ending=True,
        section_ending_mode="clear",
        line_lane_gap_ms=250,
        entry_anim="utopia",
        entry_lead_ms=450,
        exit_anim="char_fade",
        exit_fade_ms=650,
        karaoke_anim="utopia",
        lit_enabled=True,
        lit_appearance_mode="custom",
        lit_style="rounded",
        lit_number=2,
        lit_size=36,
        lit_offset_x=90,
        lit_offset_y=70,
        lit_tracking=14,
        lit_fill_color="#333333",
        lit_stroke_color="#AABBCC",
        lit_stroke_width=5,
        lit_stroke_soften=3,
        lit_opacity_pct=80,
        lit_edge_brightness_pct=45,
        lit_shadow=True,
        lit_time_offset_ms=-300,
        lit_waiting_time_ms=200,
        lit_transition_mode="slide",
        lit_transition_ratio_pct=30,
        lit_transition_angle_deg=45,
        lit_transition_distance=24,
        signals_duration_ms=1800,
        volume_size=64,
        volume_offset_x=12,
        volume_offset_y=-8,
        volume_column_width=10,
        volume_column_count=5,
        volume_column_spacing=3,
        volume_align=2,
        volume_ratio=4.0,
        volume_fill_color="#010203",
        volume_stroke_color="#040506",
        volume_overlay_fill_color="#070809",
        volume_overlay_stroke_color="#0A0B0C",
        volume_flash_times=6,
        volume_flash_duration_ratio=0.75,
        volume_transition_ratio_pct=55,
        ruby_font_size_px=30,
        ruby_color="#223344",
        ruby_gap_px=9,
    )

    panel.set_style(style)

    assert panel.subtitle_style == style
    assert panel._font_size_spin.value() == 72
    assert panel._font_latin_combo.currentFont().family() == "Arial"
    assert panel._font_latin_size_spin.value() == 64
    assert panel._font_latin_weight_combo.currentData() == 600
    assert panel._letter_spacing_spin.value() == 6
    assert panel._space_width_spin.value() == 35
    assert panel._font_weight_combo.currentData() == 900
    assert panel._italic_check.isChecked()
    assert not panel._ruby_anchor_check.isChecked()
    assert panel._allow_biting_check.isChecked()
    assert panel._color_state_combo.currentData() == "after"
    assert panel._color_layer_combo.currentData() == "text"
    assert panel._fill_mode_combo.currentData() == "gradient_horizontal"
    assert panel._paint_gradient_start_btn.color == "#111111"
    assert panel._paint_gradient_end_btn.color == "#EEEEEE"
    panel._color_state_combo.setCurrentIndex(panel._color_state_combo.findData("before"))
    assert panel._paint_solid_btn.color == "#102030"
    assert panel._stroke_width_spin.value() == 8
    assert panel._shadow_x_spin.value() == 3
    assert panel._shadow_y_spin.value() == 4
    assert panel._viewport_align_combo.currentData() == "bottom_right"
    assert panel._viewport_x_spin.value() == -120
    assert panel._viewport_y_spin.value() == 60
    assert panel._viewport_scale_spin.value() == 150
    assert panel._viewport_rotation_spin.value() == -30
    assert panel._line_position_seg.value() == "top"
    assert panel._line_margin_spin.value() == 120
    assert panel._rtl_check.isChecked()
    assert panel._vertical_check.isChecked()
    assert not panel._vertical_check.isHidden()
    assert panel._line_gap_spin.value() == 66
    assert panel._horizontal_margin_spin.value() == 77
    # 旧项目的「单行 + 逐行独立」投影为右侧唯一的行布局列表。
    assert panel._current_layout_alignments() == ["center"]
    assert not hasattr(panel, "_dual_line_check")
    assert not hasattr(panel, "_horizontal_layout_combo")
    assert panel._line_lead_spin.value() == 900
    assert panel._line_tail_spin.value() == 1100
    assert panel._line_offset_spin.value() == -120
    assert panel._ruby_main_reading_units_check.isChecked()
    assert panel._section_gap_spin.value() == 5000
    assert panel._sync_entry_check.isChecked()
    assert panel._sync_ending_check.isChecked()
    assert panel._section_ending_combo.currentData() == "clear"
    assert panel._entry_anim_combo.currentData() == "utopia"
    assert panel._entry_lead_spin.value() == 450
    assert panel._exit_anim_combo.currentData() == "char_fade"
    assert panel._exit_fade_spin.value() == 650
    assert panel._karaoke_anim_combo.currentData() == "utopia"
    assert panel._lit_enabled_switch.isChecked()
    assert panel._lit_style_combo.currentData() == "rounded"
    assert panel._lit_number_spin.value() == 2
    assert panel._lit_size_spin.value() == 36
    assert panel._lit_x_spin.value() == 90
    assert panel._lit_y_spin.value() == 70
    assert panel._lit_tracking_spin.value() == 14
    assert panel._lit_fill_btn.color == "#333333"
    assert panel._lit_stroke_btn.color == "#AABBCC"
    assert panel._lit_stroke_width_spin.value() == 5
    assert panel._lit_stroke_soften_spin.value() == 3
    assert panel._lit_opacity_spin.value() == 80
    assert panel._lit_edge_brightness_spin.value() == 45
    assert panel._lit_shadow_check.isChecked()
    assert panel._lit_waiting_time_spin.value() == 200
    assert panel._lit_transition_mode_combo.currentData() == "slide"
    assert panel._lit_transition_ratio_spin.value() == 30
    assert panel._lit_transition_angle_spin.value() == 45
    assert panel._lit_transition_distance_spin.value() == 24
    assert panel._lit_duration_spin.value() == 1800
    assert panel._volume_size_spin.value() == 64
    assert panel._volume_x_spin.value() == 12
    assert panel._volume_y_spin.value() == -8
    assert panel._volume_column_width_spin.value() == 10
    assert panel._volume_column_count_spin.value() == 5
    assert panel._volume_column_spacing_spin.value() == 3
    assert panel._volume_ratio_spin.value() == 4
    assert panel._volume_align_combo.currentData() == 2
    assert panel._volume_flash_times_spin.value() == 6
    assert panel._volume_flash_duration_spin.value() == 75
    assert panel._volume_transition_ratio_spin.value() == 55
    assert panel._volume_fill_btn.color == "#010203"
    assert panel._volume_stroke_btn.color == "#040506"
    assert panel._volume_overlay_fill_btn.color == "#070809"
    assert panel._volume_overlay_stroke_btn.color == "#0A0B0C"
    assert panel._ruby_font_size_spin.value() == 30
    assert panel._ruby_gap_spin.value() == 9


def test_effect_spatial_sliders_follow_canvas_without_clamping_input(qapp):
    panel = PropertyPanel()
    panel.set_screen_size(640, 360, 60)

    # 指示灯/音量柱偏移：滑条覆盖画布宽/高 ±20%（比通用偏移类的 ±10%
    # 更宽，随画布缩放）；输入硬范围刻意放宽（±100000，手动输入无实际
    # 上下限）。
    assert panel._lit_x_spin.slider_range() == (-128, 128)
    assert panel._lit_y_spin.slider_range() == (-72, 72)
    assert panel._volume_x_spin.slider_range() == (-128, 128)
    assert panel._volume_y_spin.slider_range() == (-72, 72)
    assert panel._lit_size_spin.slider_range() == (4, 90)
    assert panel._volume_column_width_spin.slider_range() == (1, 30)
    # 无量纲参数：滑块覆盖整个硬范围，且不随画布尺寸变化。
    assert panel._lit_number_spin.slider_range() == (1, 8)
    assert panel._volume_column_count_spin.slider_range() == (1, 16)
    assert panel._volume_ratio_spin.slider_range() == (1, 20)
    assert panel._lit_x_spin.minimumWidth() >= 190

    committed: list[int] = []
    panel._lit_x_spin.valueChanged.connect(committed.append)
    blocked = panel._lit_x_spin._slider.blockSignals(True)
    panel._lit_x_spin._slider.setValue(30)
    panel._lit_x_spin._slider.blockSignals(blocked)
    panel._lit_x_spin._on_slider_moved(30)
    assert panel._lit_x_spin.value() == 30
    assert committed == []
    panel._lit_x_spin._commit_slider_value()
    assert committed == [30]

    # 滑条范围内取值：滑块跟随到同值；size 滑块仍钳制到画布范围。
    panel._lit_x_spin.setValue(100)
    panel._lit_size_spin.setValue(150)
    assert panel._lit_x_spin.value() == 100
    assert panel._lit_x_spin._slider.value() == 100
    assert panel._lit_size_spin.value() == 150
    assert panel._lit_size_spin._slider.value() == 90

    # 超出滑条范围的值保留在输入框（不被钳制），滑块停在端点。
    panel._lit_x_spin.setValue(5_000)
    assert panel._lit_x_spin.value() == 5_000
    assert panel._lit_x_spin._slider.value() == 128

    panel.set_screen_size(1920, 1080, 60)
    assert panel._lit_x_spin.slider_range() == (-384, 384)
    assert panel._lit_y_spin.slider_range() == (-216, 216)
    assert panel._lit_x_spin.value() == 5_000
    assert panel._lit_x_spin._slider.value() == 384
    assert panel._lit_size_spin.value() == 150
    assert panel._lit_size_spin._slider.value() == 150
    assert panel._lit_number_spin.slider_range() == (1, 8)


def test_canvas_slider_handle_follows_input_and_ignores_wheel(qapp):
    from qfluentwidgets.components.widgets.slider import SliderHandle

    panel = PropertyPanel()
    panel.set_screen_size(1920, 1080, 60)
    control = panel._lit_x_spin
    slider = control._slider
    handle = slider.findChild(SliderHandle)
    assert handle is not None

    control.setValue(0)
    handle_x_before = handle.x()
    control.setValue(900)
    # 输入后滑块取值与把手位置都要跟随（把手由 _adjustHandlePos 驱动，
    # 阻塞信号更新时不会自动刷新）；超出滑块范围时钳制到端点。
    assert control.value() == 900
    assert slider.value() == 384
    assert handle.x() != handle_x_before

    control.setValue(100)
    assert slider.value() == 100

    # 滚轮/触摸板不调值：事件被忽略，值保持不变。
    wheel = QWheelEvent(
        QPointF(slider.width() / 2, slider.height() / 2),
        QPointF(0, 0),
        QPoint(0, 120),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(slider, wheel)
    QApplication.sendEvent(
        slider,
        QWheelEvent(
            QPointF(slider.width() / 2, slider.height() / 2),
            QPointF(0, 0),
            QPoint(0, -240),
            QPoint(0, -240),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        ),
    )
    assert slider.value() == 100  # 滚轮/触摸板不调值

    # 拖拽语义：按压/移动只刷新显示，松手才提交一次。
    committed: list[int] = []
    control.valueChanged.connect(committed.append)
    center = QPointF(slider.width() * 0.75, slider.height() / 2)
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress, center, QPointF(), Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(slider, press)
    move = QMouseEvent(
        QEvent.Type.MouseMove, center, QPointF(), Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(slider, move)
    assert committed == []
    assert slider.isSliderDown()
    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease, center, QPointF(), Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(slider, release)
    assert not slider.isSliderDown()
    assert len(committed) == 1


def test_volume_and_lit_sections_are_independently_switchable(qapp):
    panel = PropertyPanel()

    panel.set_style(Style(volume_enabled=True, lit_enabled=False, lit_style="square"))
    assert panel._volume_enabled_switch.isChecked()
    assert not panel._lit_enabled_switch.isChecked()
    assert panel._lit_style_combo.findData("volume") == -1

    panel._lit_enabled_switch.setChecked(True)
    assert panel._style.volume_enabled is True
    assert panel._style.lit_enabled is True


def test_volume_auto_appearance_disables_and_displays_derived_controls(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            volume_enabled=True,
            volume_appearance_mode="auto",
            font_size_px=100,
            base_color="#010203",
            fill_color="#040506",
            stroke_color="#070809",
        )
    )

    # auto：被接管的控件停用，但回显推导值（字号 100 → 50/13/6）；
    # 「相对字号」是 auto 专属可调参数，保持可用。
    assert panel._volume_appearance_mode_combo.currentData() == "auto"
    assert panel._volume_auto_size_ratio_spin.value() == 50
    assert panel._volume_auto_size_ratio_spin.isEnabled()
    assert panel._volume_auto_column_ratio_spin.value() == 25
    assert panel._volume_auto_column_ratio_spin.isEnabled()
    for control in (
        panel._volume_size_spin,
        panel._volume_column_width_spin,
        panel._volume_stroke_width_spin,
        panel._volume_fill_btn,
        panel._volume_stroke_btn,
        panel._volume_overlay_fill_btn,
        panel._volume_overlay_stroke_btn,
    ):
        assert not control.isEnabled()
    assert panel._volume_size_spin.value() == 50
    assert panel._volume_column_width_spin.value() == 13
    assert panel._volume_stroke_width_spin.value() == 6
    assert panel._volume_fill_btn.color == "#010203"
    assert panel._volume_stroke_btn.color == "#070809"
    assert panel._volume_overlay_fill_btn.color == "#040506"
    assert panel._volume_overlay_stroke_btn.color == "#070809"
    # 未被接管的参数（柱数等）保持可编辑。
    assert panel._volume_column_count_spin.isEnabled()

    # 切回自定义：控件恢复可用并回到手动值（默认 48/12/2 + 白蓝配色）；
    # 相对字号只在 auto 档有意义，切回自定义时停用。
    panel._volume_appearance_mode_combo.setCurrentIndex(
        panel._volume_appearance_mode_combo.findData("custom")
    )
    assert panel._style.volume_appearance_mode == "custom"
    assert not panel._volume_auto_size_ratio_spin.isEnabled()
    assert not panel._volume_auto_column_ratio_spin.isEnabled()
    for control in (
        panel._volume_size_spin,
        panel._volume_column_width_spin,
        panel._volume_stroke_width_spin,
        panel._volume_fill_btn,
    ):
        assert control.isEnabled()
    assert panel._volume_size_spin.value() == 48
    assert panel._volume_column_width_spin.value() == 12
    assert panel._volume_stroke_width_spin.value() == 2
    assert panel._volume_fill_btn.color == "#FFFFFF"

    # auto 模式随字号联动刷新回显（宿主回流 set_style 的全量同步路径）。
    panel.set_style(
        Style(
            volume_enabled=True,
            volume_appearance_mode="auto",
            font_size_px=40,
        )
    )
    assert panel._volume_size_spin.value() == 20
    assert panel._volume_column_width_spin.value() == 5


def test_auto_appearance_echo_follows_dominant_role_scheme(qapp):
    # 「跟随字体」auto 档回显与渲染同源：宿主推送主轨后，尺寸推导基准切到
    # 信号宿主行最高频首角色方案（单段轨首行挂「主」，字号 200 → 灯/柱
    # 100），不再是全局主样式（100 → 50）。
    panel = PropertyPanel()
    panel.set_style(
        Style(
            volume_enabled=True,
            volume_appearance_mode="auto",
            lit_enabled=True,
            lit_style="circle",
            lit_appearance_mode="auto",
            font_size_px=100,
            stroke_width_px=0,
            custom_style_schemes={
                "主": SubtitleStyleScheme(font_size_px=200),
                "副": SubtitleStyleScheme(font_size_px=40),
            },
        )
    )
    # 未推送轨道：旧口径（全局主样式 100 → 50）。
    assert panel._volume_size_spin.value() == 50
    assert panel._lit_size_spin.value() == 50

    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar(text="あ", start_ms=1000, role_label="主"),
                    TimingChar(text="い", start_ms=1100, role_label="主"),
                    TimingChar(text="う", start_ms=1200, role_label="副"),
                ],
                end_ms=2000,
            )
        ]
    )
    panel.set_auto_appearance_track(track)
    assert panel._volume_size_spin.value() == 100
    assert panel._lit_size_spin.value() == 100


def test_volume_auto_appearance_mode_roundtrips_through_payload():
    style = Style(
        volume_enabled=True,
        volume_appearance_mode="auto",
        volume_auto_size_ratio_pct=120,
        volume_auto_column_ratio_pct=40,
    )

    payload = style_to_dict(style)
    assert payload["volume_appearance_mode"] == "auto"
    assert payload["volume_auto_size_ratio_pct"] == 120
    assert payload["volume_auto_column_ratio_pct"] == 40
    restored = style_from_dict(payload)
    assert restored.volume_appearance_mode == "auto"
    assert restored.volume_auto_size_ratio_pct == 120
    assert restored.volume_auto_column_ratio_pct == 40
    assert style_from_dict({}).volume_auto_size_ratio_pct == 50
    assert style_from_dict({}).volume_auto_column_ratio_pct == 25
    # 旧工程载荷没有该字段时回退出厂 auto，未知值也按 auto 处理。
    assert style_from_dict({}).volume_appearance_mode == "auto"
    assert (
        style_from_dict({"volume_appearance_mode": "bogus"}).volume_appearance_mode
        == "auto"
    )


def test_lit_volume_role_appearance_mode_panel_flow(qapp):
    # role 档（复用配色方案）：尺寸推导与控件启停同 auto；「配色来源」
    # 下拉仅 role 档显示，切入时无引用自动补第一个角色；换来源写模型；
    # 角色注册表变化后下拉重建并保留所选；切回 auto 下拉隐藏。
    panel = PropertyPanel()
    panel.set_roles(["主唱", "和声"])
    panel.set_style(
        Style(
            volume_enabled=True,
            volume_appearance_mode="auto",
            lit_enabled=True,
            lit_style="circle",
            custom_style_schemes={
                "主唱": SubtitleStyleScheme(),
                "和声": SubtitleStyleScheme(),
            },
        )
    )
    assert panel._volume_role_combo.isHidden()
    assert panel._lit_role_combo.isHidden()

    panel._volume_appearance_mode_combo.setCurrentIndex(
        panel._volume_appearance_mode_combo.findData("role")
    )
    assert panel._style.volume_appearance_mode == "role"
    assert panel._style.volume_role_name == "主唱"
    assert not panel._volume_role_combo.isHidden()
    assert [
        panel._volume_role_combo.itemData(index)
        for index in range(panel._volume_role_combo.count())
    ] == ["__global__", "标题", "主唱", "和声"]
    # 尺寸控件启停同 auto：推导值回显、相对字号可调、手动控件停用。
    assert not panel._volume_size_spin.isEnabled()
    assert panel._volume_auto_size_ratio_spin.isEnabled()

    panel._lit_appearance_mode_combo.setCurrentIndex(
        panel._lit_appearance_mode_combo.findData("role")
    )
    assert panel._style.lit_role_name == "主唱"
    assert not panel._lit_role_combo.isHidden()
    assert not panel._lit_size_spin.isEnabled()

    # 换来源：模型跟随。
    panel._volume_role_combo.setCurrentIndex(
        panel._volume_role_combo.findData("和声")
    )
    assert panel._style.volume_role_name == "和声"
    panel._lit_role_combo.setCurrentIndex(
        panel._lit_role_combo.findData("__global__")
    )
    assert panel._style.lit_role_name == "__global__"

    # 角色注册表变化：下拉重建并保留所选。
    panel.set_roles(["主唱", "和声", "独唱"])
    assert panel._volume_role_combo.currentData() == "和声"
    assert [
        panel._volume_role_combo.itemData(index)
        for index in range(panel._volume_role_combo.count())
    ] == ["__global__", "标题", "主唱", "和声", "独唱"]

    # 引用悬空的历史样式：幽灵条目展示原名，不静默改数据。
    panel.set_style(
        Style(
            volume_enabled=True,
            volume_appearance_mode="role",
            volume_role_name="幽灵",
        )
    )
    assert panel._volume_role_combo.currentData() == "幽灵"

    # 切回 auto：下拉隐藏、尺寸推导恢复。
    panel._volume_appearance_mode_combo.setCurrentIndex(
        panel._volume_appearance_mode_combo.findData("auto")
    )
    assert panel._volume_role_combo.isHidden()

    # 没有任何角色的项目：切入 role 自动落「全局默认」。
    panel.set_roles([])
    panel.set_style(Style(volume_enabled=True, volume_appearance_mode="auto"))
    panel._volume_appearance_mode_combo.setCurrentIndex(
        panel._volume_appearance_mode_combo.findData("role")
    )
    assert panel._style.volume_role_name == "__global__"


def test_lit_volume_role_name_roundtrips_through_payload():
    style = Style(
        volume_appearance_mode="role",
        volume_role_name="青",
        lit_appearance_mode="role",
        lit_role_name="__global__",
    )

    payload = style_to_dict(style)
    assert payload["volume_role_name"] == "青"
    assert payload["lit_role_name"] == "__global__"
    restored = style_from_dict(payload)
    assert restored.volume_role_name == "青"
    assert restored.lit_role_name == "__global__"
    # 旧载荷缺字段 → None；空白串归一 None；未知模式回退出厂默认。
    assert style_from_dict({}).volume_role_name is None
    assert style_from_dict({}).lit_role_name is None
    assert style_from_dict({"volume_role_name": "  "}).volume_role_name is None
    assert style_from_dict({"lit_appearance_mode": "bogus"}).lit_appearance_mode == "auto"
    assert (
        style_from_dict({"volume_appearance_mode": "bogus"}).volume_appearance_mode
        == "auto"
    )


def test_lit_auto_appearance_disables_and_displays_derived_controls(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            lit_enabled=True,
            lit_style="circle",
            font_size_px=100,
            stroke_width_px=8,
            base_color="#010203",
            fill_color="#040506",
            stroke_color="#070809",
        )
    )

    # auto（出厂默认）：被接管的控件停用，但回显推导值（字号 100 →
    # 灯边长 50 / 描边 4）；「相对字号」是 auto 专属可调参数，保持可用。
    assert panel._lit_appearance_mode_combo.currentData() == "auto"
    assert panel._lit_auto_size_ratio_spin.value() == 50
    assert panel._lit_auto_size_ratio_spin.isEnabled()
    for control in (
        panel._lit_size_spin,
        panel._lit_fill_btn,
        panel._lit_stroke_btn,
        panel._lit_stroke_width_spin,
        panel._lit_stroke_soften_spin,
        panel._lit_shadow_check,
    ):
        assert not control.isEnabled()
    assert panel._lit_size_spin.value() == 50
    assert panel._lit_stroke_width_spin.value() == 4
    assert panel._lit_fill_btn.color == "#040506"
    assert panel._lit_stroke_btn.color == "#070809"
    # 未被接管的参数保持可编辑：高光两档共用（auto 画在装饰栈之上）。
    assert panel._lit_edge_brightness_spin.isEnabled()
    assert panel._lit_number_spin.isEnabled()
    assert panel._lit_tracking_spin.isEnabled()

    # 切回自定义：控件恢复可用并回到手动值（默认 45/2 + 蓝白配色）；
    # 相对字号只在 auto 档有意义，切回自定义时停用。
    panel._lit_appearance_mode_combo.setCurrentIndex(
        panel._lit_appearance_mode_combo.findData("custom")
    )
    assert panel._style.lit_appearance_mode == "custom"
    assert not panel._lit_auto_size_ratio_spin.isEnabled()
    for control in (
        panel._lit_size_spin,
        panel._lit_fill_btn,
        panel._lit_stroke_btn,
        panel._lit_stroke_width_spin,
        panel._lit_stroke_soften_spin,
        panel._lit_shadow_check,
    ):
        assert control.isEnabled()
    assert panel._lit_size_spin.value() == 45
    assert panel._lit_stroke_width_spin.value() == 2
    assert panel._lit_fill_btn.color == "#0000FF"

    # auto 模式随字号联动刷新回显（宿主回流 set_style 的全量同步路径）。
    panel.set_style(Style(lit_enabled=True, font_size_px=40))
    assert panel._lit_size_spin.value() == 20


def test_signal_offsets_display_in_output_scale_and_store_base(qapp):
    # 偏移存储恒为 1080 基准（同扫字线）：面板按当前输出高度显示折算值，
    # 编辑写回基准值；切换输出高度显示值重推导、存储值不动。
    panel = PropertyPanel()
    panel.set_style(Style(lit_enabled=True, lit_offset_y=-24, volume_offset_x=100))
    assert panel._lit_y_spin.value() == -24
    assert panel._volume_x_spin.value() == 100

    # 输出高度（与扫字线共用 N3 模板目标高度）切到 2160：显示值翻倍、
    # 存储基准不动。
    panel.set_n3_template_target_height(2160)
    assert panel._lit_y_spin.value() == -48
    assert panel._volume_x_spin.value() == 200
    assert panel._style.lit_offset_y == -24

    panel._lit_y_spin.setValue(-96)
    assert panel._style.lit_offset_y == -48

    panel.set_n3_template_target_height(1080)
    assert panel._lit_y_spin.value() == -48


def test_signal_offsets_legacy_payload_migrates_to_base():
    # 旧工程载荷（无 signal_offset_px_base 标记）：偏移按工程基准高度一次
    # 性折算到 1080 基准，画面不变；新载荷恒带标记不再折算。
    style = Style(lit_offset_y=-24, font_reference_height=2160)
    payload = style_to_dict(style)
    del payload["signal_offset_px_base"]
    migrated = style_from_dict(payload)
    assert migrated.lit_offset_y == -12
    fresh = style_from_dict(style_to_dict(style))
    assert fresh.lit_offset_y == -24


def test_lit_auto_appearance_mode_roundtrips_through_payload():
    style = Style(
        lit_enabled=True,
        lit_style="circle",
        lit_appearance_mode="custom",
        lit_auto_size_ratio_pct=120,
    )

    payload = style_to_dict(style)
    assert payload["lit_appearance_mode"] == "custom"
    assert payload["lit_auto_size_ratio_pct"] == 120
    restored = style_from_dict(payload)
    assert restored.lit_appearance_mode == "custom"
    assert restored.lit_auto_size_ratio_pct == 120
    # 旧工程载荷没有该字段时回退出厂 auto，未知值也按 auto 处理。
    assert style_from_dict({}).lit_appearance_mode == "auto"
    assert style_from_dict({}).lit_auto_size_ratio_pct == 50
    assert (
        style_from_dict({"lit_appearance_mode": "bogus"}).lit_appearance_mode
        == "auto"
    )


def test_property_panel_does_not_shadow_qwidget_style(qapp):
    panel = PropertyPanel()

    qt_style = panel.style()
    qt_style.unpolish(panel)
    qt_style.polish(panel)

    assert panel.subtitle_style == panel._style


def test_style_defaults_match_nicokara_layout_baseline():
    style = Style()

    assert style.font_family == "UD デジタル 教科書体 N-B"
    assert style.font_family_latin is None
    assert style.font_size_px == 100
    assert style.latin_font_size_px is None
    assert style.latin_font_weight is None
    assert style.latin_stroke_width_px is None
    assert style.latin_stroke2_enabled is None
    assert style.latin_stroke2_width_px is None
    assert style.letter_spacing_px == 0
    assert style.space_width_percent == 20
    assert style.allow_biting is False
    assert style.font_weight == 400
    assert style.fill_gradient_enabled is False
    assert style.fill_gradient_start_color == "#FF5A6F"
    assert style.fill_gradient_end_color == "#0055FF"
    assert style.fill_gradient_angle_deg == 0
    assert style.ruby_font_size_px == 45
    assert style.ruby_font_family is None
    assert style.ruby_font_weight is None
    assert style.ruby_font_family_latin is None
    assert style.ruby_latin_font_size_px is None
    assert style.ruby_latin_font_weight is None
    assert style.ruby_latin_stroke_width_px is None
    assert style.ruby_latin_stroke2_enabled is None
    assert style.ruby_latin_stroke2_width_px is None
    assert style.ruby_gap_px == 0
    assert style.ruby_stroke_width_px == 10
    assert style.ruby_stroke2_width_px == 3
    assert style.viewport_align == "center"
    assert style.viewport_offset_x == 0
    assert style.viewport_offset_y == 0
    assert style.viewport_scale_pct == 100
    assert style.viewport_rotation_deg == 0
    assert style.line_y_position == "bottom"
    # 出厂预设（74f5c7b）相对 Nicokara 基线收窄了下边距与行距。
    assert style.line_y_margin_px == 60
    assert style.dual_line_layout is True
    assert style.line_horizontal_layout == "asymmetric"
    assert style.right_to_left is False
    assert style.vertical is False
    assert style.row1_align == "left"
    assert style.row1_offset_x == 50
    assert style.row1_offset_y == 0
    assert style.row2_align == "right"
    assert style.row2_offset_x == -50
    assert style.row2_offset_y == 0
    assert style.line_gap_px == 45
    assert style.stroke_width_px == 15
    assert style.stroke2_width_px == 5
    assert style.decoration_kind == "shadow"
    assert style.glow_radius_px == 10
    # 阴影偏移 1080 下默认 5（2026-09 用户校准，与 N3 导入的 DecorSize=5 一致）。
    assert style.shadow_offset_x == 5
    assert style.shadow_offset_y == 5
    assert style.horizontal_margin_px == 50
    assert style.line_alignments == ["left", "right"]
    assert style.line_lead_in_ms == 1800
    assert style.line_tail_ms == 1000
    assert style.timing_offset_ms == 0
    assert style.section_gap_ms == 4000
    assert style.sync_entry is True
    assert style.sync_ending is False
    assert style.section_ending_mode == "hold"
    assert style.line_lane_gap_ms == 300
    assert style.entry_anim == "fade"
    assert style.entry_lead_ms == 300
    assert style.exit_anim == "fade"
    assert style.exit_fade_ms == 300
    assert style.lit_enabled is False
    assert style.volume_enabled is False
    assert style.lit_style == "circle"
    assert style.lit_number == 4
    assert style.lit_size == 45
    assert style.lit_offset_x == 0
    assert style.lit_offset_y == -24
    assert style.lit_tracking == 0
    assert style.lit_fill_color == "#0000FF"
    assert style.lit_stroke_color == "#FFFFFF"
    assert style.lit_stroke_width == 2
    assert style.lit_stroke_soften == 0
    assert style.lit_opacity_pct == 100
    assert style.lit_edge_brightness_pct == 60
    assert style.lit_shadow is True
    assert style.lit_time_offset_ms == 0
    assert style.lit_waiting_time_ms == 0
    assert style.lit_transition_mode == "fade"
    assert style.lit_transition_ratio_pct == 67
    assert style.lit_transition_angle_deg == 0
    assert style.lit_transition_distance == 0
    assert style.signals_duration_ms == 4000
    assert style.volume_appearance_mode == "auto"
    assert style.volume_auto_size_ratio_pct == 50
    assert style.volume_auto_column_ratio_pct == 25
    assert style.volume_size == 48
    assert style.volume_offset_x == 0
    assert style.volume_offset_y == 0
    assert style.volume_column_width == 12
    assert style.volume_column_count == 4
    assert style.volume_column_spacing == 0
    assert style.volume_align == 1
    assert style.volume_ratio == 3.0
    assert style.volume_fill_color == "#FFFFFF"
    assert style.volume_stroke_color == "#0000FF"
    assert style.volume_overlay_fill_color == "#0000FF"
    assert style.volume_overlay_stroke_color == "#FFFFFF"
    assert style.volume_flash_times == 3
    assert style.volume_flash_duration_ratio == 1.0
    assert style.volume_transition_ratio_pct == 67


def test_legacy_volume_indicator_migrates_to_independent_module():
    restored = style_from_dict({
        "lit_enabled": True,
        "lit_style": "volume",
        "signals_duration_ms": 2500,
        "lit_waiting_time_ms": 300,
        "lit_time_offset_ms": 40,
        "lit_stroke_width": 5,
        "lit_opacity_pct": 80,
    })

    assert restored.volume_enabled is True
    assert restored.lit_enabled is False
    assert restored.lit_style == "circle"
    assert restored.volume_duration_ms == 2500
    assert restored.volume_waiting_time_ms == 300
    assert restored.volume_time_offset_ms == 40
    assert restored.volume_stroke_width == 5
    assert restored.volume_opacity_pct == 80
    roundtrip = style_from_dict(style_to_dict(restored))
    assert roundtrip.volume_enabled is True
    assert roundtrip.lit_enabled is False
    assert roundtrip.lit_style == "circle"
    assert roundtrip.volume_duration_ms == 2500


def test_property_panel_subtitle_page_has_no_horizontal_scroll(qapp):
    panel = PropertyPanel()
    subtitle_page = panel.widget(0)
    layout_page = panel.widget(1)

    assert panel.minimumWidth() == 320
    assert subtitle_page.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert layout_page.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    panel.setCurrentIndex(1)
    panel.show()
    panel.resize(320, 800)
    qapp.processEvents()
    assert layout_page.widget().width() <= layout_page.viewport().width()
    assert panel._font_combo.minimumWidth() == 0
    # Numeric controls keep the current localized value readable; the compact
    # arrow hides before it can overlap instead of forcing a zero minimum width.
    assert panel._font_size_spin.minimumWidth() >= (
        panel._font_size_spin.lineEdit().fontMetrics().horizontalAdvance(
            panel._font_size_spin.lineEdit().text()
        )
    )
    assert panel._line_margin_spin.parentWidget() is not panel._font_size_spin.parentWidget()
    assert panel._singer_combo.parentWidget() is not panel._line_margin_spin.parentWidget()
    subtitle_layout = subtitle_page.widget().layout()
    first_section = subtitle_layout.itemAt(0).widget()
    assert first_section.objectName() == "SubtitlePropertyCard"
    assert not hasattr(first_section, "header")
    assert panel._role_section is first_section
    assert panel._font_color_section is first_section


def test_property_panel_sections_are_collapsible(qapp):
    panel = PropertyPanel()
    effects_page = panel.widget(3)
    effects_layout = effects_page.widget().layout()
    first_section = effects_layout.itemAt(0).widget()
    header = first_section.header
    content = first_section.layout().itemAt(1).widget()

    assert header.text() == "入退场/唱字动画"
    assert not content.isHidden()
    assert header.arrowType() == Qt.ArrowType.DownArrow

    header.click()
    assert content.isHidden()
    assert header.arrowType() == Qt.ArrowType.RightArrow

    header.click()
    assert not content.isHidden()
    assert header.arrowType() == Qt.ArrowType.DownArrow


def test_effects_page_uses_compact_responsive_groups(qapp):
    panel = PropertyPanel()
    panel.resize(1050, 820)
    panel.show()
    panel.setCurrentIndex(3)
    qapp.processEvents()

    assert not panel._lit_section.header.isChecked()
    assert not panel._volume_section.header.isChecked()
    assert not panel._lit_section.is_expanded()
    assert panel._lit_section.header.arrowType() == Qt.ArrowType.RightArrow

    panel._lit_section.set_expanded(True)
    panel._volume_section.set_expanded(True)
    qapp.processEvents()
    assert panel._animation_grid._columns == 2
    assert panel._entry_anim_combo.parentWidget() is panel._entry_animation_row
    assert panel._entry_lead_spin.parentWidget() is panel._entry_animation_row
    assert panel._exit_anim_combo.parentWidget() is panel._exit_animation_row
    assert panel._exit_fade_spin.parentWidget() is panel._exit_animation_row
    assert panel._lit_group_grids["布局"]._columns == 2
    assert panel._volume_group_grids["布局"]._columns == 2

    subgroup_titles = [
        label.text()
        for label in panel.widget(3).findChildren(QLabel, "SubtitlePropertySubheading")
    ]
    assert "音量柱 · 尺寸" not in subgroup_titles
    assert "音量柱 · 位置" not in subgroup_titles
    assert "形状灯 · 尺寸" not in subgroup_titles
    assert "形状灯 · 位置" not in subgroup_titles
    assert "布局" in subgroup_titles

    panel.resize(360, 820)
    qapp.processEvents()
    assert panel._animation_grid._columns == 1
    # 单列之外还不能横向溢出：粒子双色槽在窄窗转竖排，网格最小宽度
    # 必须落在视口内（此前六控件挤一行把最小宽度顶到 539px，右缘被裁）。
    assert (
        panel._animation_grid.minimumSizeHint().width()
        <= panel.widget(3).viewport().width()
    )


def test_title_page_uses_compact_responsive_appearance_and_timing(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(title_overlays=[TitleOverlay(show_mode="whole")])
    )
    panel.resize(1050, 820)
    panel.show()
    panel.setCurrentIndex(4)
    qapp.processEvents()

    card = panel._title_cards[0]
    # 开头时间行四列并排；whole 模式没有片尾行
    head_grid = card.head_row.layout().itemAt(1).widget()
    assert head_grid._columns == 4
    assert card.tail_row.isHidden()

    subgroup_titles = [
        label.text()
        for label in panel.widget(4).findChildren(QLabel, "SubtitlePropertySubheading")
    ]
    assert "时间" not in subgroup_titles

    panel.resize(360, 820)
    qapp.processEvents()
    # 单个 timecode 框在窄面板下也放不进两列（四个字段退成单列），
    # 不会把 "99:59.990" 截断。
    assert head_grid._columns == 1
    title_page = panel.widget(4)
    assert title_page.horizontalScrollBar().maximum() == 0


def test_title_head_tail_mode_has_independent_timing_rows(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            title_overlays=[TitleOverlay(
                enabled=True,
                show_mode="head_tail",
                head_offset_ms=100,
                duration_ms=2_000,
                fade_in_ms=300,
                fade_out_ms=400,
                tail_offset_ms=500,
                tail_duration_ms=3_000,
                tail_fade_in_ms=600,
                tail_fade_out_ms=700,
            )])
    )

    card = panel._title_cards[0]
    assert not card.head_row.isHidden()
    assert not card.tail_row.isHidden()
    assert card.head_row_label.text() == "开头"
    assert card.tail_edits["tail_duration_ms"].value() == 3_000
    assert card.tail_edits["tail_fade_in_ms"].value() == 600
    assert card.tail_edits["tail_fade_out_ms"].value() == 700

    card.tail_edits["tail_duration_ms"].setValue(4_000)
    card.tail_edits["tail_fade_in_ms"].setValue(800)
    card.tail_edits["tail_fade_out_ms"].setValue(900)
    title = panel._style.title_overlays[0]
    assert title.duration_ms == 2_000
    assert title.fade_in_ms == 300
    assert title.fade_out_ms == 400
    assert title.tail_duration_ms == 4_000
    assert title.tail_fade_in_ms == 800
    assert title.tail_fade_out_ms == 900


def test_title_add_keeps_collapsed_cards_collapsed(qapp):
    """「添加标题」触发卡片重建：已折叠的卡片保持折叠，只有新卡片展开。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(title_overlays=[
            TitleOverlay(name="标题 1", enabled=True),
            TitleOverlay(name="标题 2", enabled=True),
        ])
    )
    # 用户折叠第一张卡片（header 勾选态是折叠逻辑状态）
    panel._title_cards[0].section.set_expanded(False)
    assert panel._title_cards[0].section.header.isChecked() is False

    panel._on_title_add_requested()

    assert len(panel._title_cards) == 3
    assert panel._title_cards[0].section.header.isChecked() is False
    assert panel._title_cards[1].section.header.isChecked() is True
    assert panel._title_cards[2].section.header.isChecked() is True


def test_timecode_parse_and_format_round_trip():
    """宽松解析接受纯秒数 / 分:秒.毫秒 / 时:分:秒，后台换算成毫秒。"""
    assert pp.parse_timecode_ms("") == 0
    assert pp.parse_timecode_ms("  ") == 0
    assert pp.parse_timecode_ms("90") == 90_000
    assert pp.parse_timecode_ms("0.3") == 300
    assert pp.parse_timecode_ms("1:30") == 90_000
    assert pp.parse_timecode_ms("1:30.5") == 90_500
    assert pp.parse_timecode_ms("1:02:03") == 3_723_000
    assert pp.parse_timecode_ms("1,5") == 1_500
    # 半成品（空段）不算有效输入，交还给调用方恢复原值。
    assert pp.parse_timecode_ms("1:") is None
    assert pp.parse_timecode_ms(":30") is None
    assert pp.parse_timecode_ms("1::30") is None
    assert pp.parse_timecode_ms("1..2") is None
    assert pp.parse_timecode_ms("1:a") is None

    assert pp.format_timecode_ms(0) == "0:00.000"
    assert pp.format_timecode_ms(1_230) == "0:01.230"
    assert pp.format_timecode_ms(83_450) == "1:23.450"
    assert pp.format_timecode_ms(5_999_990) == "99:59.990"
    for ms in (0, 1, 999, 1_000, 83_450, 90_000, 5_999_990):
        assert pp.parse_timecode_ms(pp.format_timecode_ms(ms)) == ms


def test_title_timing_fields_use_single_timecode_edit(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            title_overlays=[TitleOverlay(
                enabled=True,
                # N3 的时间标签是 10ms 粒度，导入值本来就不是整秒。
                head_offset_ms=1_230,
                duration_ms=10_000,
                fade_in_ms=300,
            )])
    )

    # 单个输入框显示 M:SS.mmm，对外仍然是整数毫秒。
    card = panel._title_cards[0]
    assert card.head_edits["head_offset_ms"].value() == 1_230
    assert card.head_edits["head_offset_ms"].text() == "0:01.230"
    assert card.head_edits["duration_ms"].text() == "0:10.000"
    assert card.head_edits["fade_in_ms"].text() == "0:00.300"

    # 常见格式与纯秒数都能输入，写回模型的仍是整数毫秒，且回显规范化。
    assert card.head_edits["duration_ms"].submit_text("12.045")
    assert card.head_edits["head_offset_ms"].submit_text("2:03")
    assert card.head_edits["fade_in_ms"].submit_text("0,45")
    title = panel._style.title_overlays[0]
    assert title.duration_ms == 12_045
    assert title.head_offset_ms == 123_000
    assert title.fade_in_ms == 450
    assert card.head_edits["duration_ms"].text() == "0:12.045"
    assert card.head_edits["head_offset_ms"].text() == "2:03.000"


def test_title_timing_step_adjusts_by_second_and_fine_millis(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(title_overlays=[TitleOverlay(enabled=True, duration_ms=1_999)])
    )

    edit = panel._title_cards[0].head_edits["duration_ms"]
    edit.stepBy(1)  # 默认 ±1 秒
    assert edit.value() == 2_999
    assert edit.text() == "0:02.999"

    edit.stepBy(-1, fine=True)  # Ctrl ±10 毫秒
    assert edit.value() == 2_989

    title = panel._style.title_overlays[0]
    assert title.duration_ms == 2_989


def test_title_timing_input_clamps_to_field_range(qapp):
    panel = PropertyPanel()
    panel.set_style(Style(title_overlays=[TitleOverlay(enabled=True)]))

    edit = panel._title_cards[0].head_edits["fade_in_ms"]  # 上限 10 000ms
    # 越界输入在提交时钳到上限。
    assert edit.submit_text("15")
    assert edit.value() == 10_000
    assert edit.text() == "0:10.000"

    edit.setValue(99_999)
    assert edit.value() == 10_000

    # 半成品文本失焦时恢复为当前值。
    assert not edit.submit_text("1:")
    assert edit.value() == 10_000
    assert edit.text() == "0:10.000"

    # 步进不能突破下限。
    edit.setValue(0)
    edit.stepBy(-1)
    assert edit.value() == 0


def test_title_timing_timecode_typing_survives_panel_round_trip(qapp):
    """timecode 打字提交后，样式回流不能把用户正在敲的文本改写掉。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(title_overlays=[TitleOverlay(enabled=True, duration_ms=2_500)])
    )
    panel.show()
    panel.setCurrentIndex(4)
    qapp.processEvents()

    editor = panel._title_cards[0].head_edits["duration_ms"]
    editor.setFocus()
    editor.selectAll()
    QTest.keyClicks(editor, "045")
    QTest.qWait(pp.EDIT_COMMIT_DEBOUNCE_MS + 60)
    qapp.processEvents()

    # 纯数字按秒计："045" = 45 秒。
    assert editor.value() == 45_000
    title = panel._style.title_overlays[0]
    assert title.duration_ms == 45_000
    # 提交走的是防抖 → _update_title → _sync_title_controls → setValue 这条
    # 回路，途中不能把 "045" 规范化成 "0:45.000"。
    assert editor.text() == "045"

    # 失焦后才统一规范化回显。
    QTest.keyClick(editor, Qt.Key.Key_Return)
    qapp.processEvents()
    assert editor.text() == "0:45.000"
    panel.close()


def test_title_timing_timecode_edit_does_not_touch_undo_or_dirty_state(qapp, tmp_path):
    """单个 timecode 框只是显示方式：同一个毫秒值不该产生多余的样式变更。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(title_overlays=[TitleOverlay(enabled=True, duration_ms=2_500)])
    )

    emitted: list[int] = []
    panel.styleChanged.connect(lambda style: emitted.append(
        style.title_overlays[0].duration_ms if style.title_overlays else -1
    ))

    edit = panel._title_cards[0].head_edits["duration_ms"]
    edit.setValue(2_500)  # 值没变
    assert emitted == []

    edit.submit_text("3.5")
    assert emitted == [3_500]


def test_property_panel_font_and_color_sections_are_side_by_side(qapp):
    panel = PropertyPanel()
    panel.resize(900, 800)
    panel.show()
    qapp.processEvents()

    subtitle_layout = panel.widget(0).widget().layout()
    assert subtitle_layout.count() == 2  # 一张组合卡片 + 底部 stretch
    assert panel._font_color_section.isAncestorOf(panel._role_navigation)
    assert panel._scheme_section is panel._font_color_section
    assert panel._role_navigation.geometry().bottom() < panel._font_color_row.geometry().top()
    assert panel._font_section.parentWidget() is panel._font_color_row
    assert panel._color_section.parentWidget() is panel._font_color_row
    assert panel._font_section.geometry().top() == panel._color_section.geometry().top()
    # 颜色在左、字体在右（与 nicokara maker3 的编辑顺序一致）。
    assert panel._color_section.geometry().right() < panel._font_section.geometry().left()
    # 两张卡的 preferred 宽度不同（颜色 324 / 字体 253），并排时按 preferred
    # 分配而不是 1:1 等分；等分会让色卡右侧的注音 tab 与取色按钮被裁。
    assert panel._color_section.width() >= panel._color_section.sizeHint().width()
    assert panel._font_section.width() >= panel._font_section.sizeHint().width()
    # 顶部只留单行角色导航，预览嵌入色卡下方；两张卡片仍做顶部对齐。
    assert panel._color_section.isAncestorOf(panel._font_preview_widget)
    assert (
        panel._font_tab_panel.mapTo(panel._font_section, QPoint()).y()
        == panel._color_tab_panel.mapTo(panel._color_section, QPoint()).y()
    )
    font_header_top = panel._font_section.mapTo(panel._font_color_row, QPoint()).y()
    color_header_top = panel._color_section.mapTo(panel._font_color_row, QPoint()).y()
    assert font_header_top == color_header_top
    # 注音排版是排版语义，卡片挪到了「布局」页；字体列只留字体本体
    assert panel._ruby_section.header.text() == "注音"
    assert panel._pages[1].isAncestorOf(panel._ruby_section)
    assert not panel._font_section.isAncestorOf(panel._ruby_section)
    subgroup_titles = [
        label.text()
        for label in panel._font_section.findChildren(
            QLabel, "SubtitlePropertySubheading"
        )
    ]
    assert subgroup_titles == ["字体"]


def test_property_panel_font_and_color_sections_stack_in_narrow_viewport(qapp):
    panel = PropertyPanel()
    panel.resize(520, 800)
    panel.show()
    qapp.processEvents()

    row = panel._font_color_row
    assert row.is_stacked()
    assert panel._color_section.geometry().bottom() < panel._font_section.geometry().top()
    assert panel._color_section.geometry().right() <= row.rect().right()
    assert panel._font_section.geometry().right() <= row.rect().right()

    subtitle_page = panel.widget(0)
    assert subtitle_page.widget().width() <= subtitle_page.viewport().width()


def test_role_navigation_keeps_all_fixed_controls_at_minimum_panel_width(qapp):
    panel = PropertyPanel()
    panel.resize(320, 800)
    panel.show()
    qapp.processEvents()

    assert panel.currentIndex() == 0
    assert panel._singer_combo.width() == 120
    for button in (
        panel._add_scheme_button,
        panel._rename_role_button,
        panel._delete_role_button,
        panel._manage_presets_button,
        panel._save_scheme_button,
    ):
        assert button.isVisible()
        assert button.size() == QSize(30, 30)
    assert panel._font_preview_button.isVisible()
    assert panel._font_preview_button.size() == QSize(
        panel._font_preview_button.sizeHint().width(), 30
    )


def test_subtitle_preview_frame_keeps_child_at_16_9(qapp):
    child = QWidget()
    frame = mw._AspectRatioBox(child)

    frame.show()
    frame.resize(1000, 700)
    qapp.processEvents()

    geometry = child.geometry()
    assert geometry.width() == 1000
    assert geometry.height() == pytest.approx(562, abs=1)
    assert geometry.width() / geometry.height() == pytest.approx(16 / 9, rel=0.003)


def test_layout_schematic_tracks_output_resolution_and_aspect_ratio(qapp):
    schematic = _LayoutSchematic()

    assert (schematic._virtual_width, schematic._virtual_height) == (1920, 1080)

    # Same aspect ratio changes pixel mapping even though the widget shape is stable.
    schematic.set_output_size(3840, 2160)
    assert (schematic._virtual_width, schematic._virtual_height) == (3840, 2160)
    assert schematic.width() / schematic.height() == pytest.approx(16 / 9, rel=0.01)

    # A non-16:9 output also changes the visible curtain shape.
    schematic.set_output_size(1024, 768)
    assert (schematic._virtual_width, schematic._virtual_height) == (1024, 768)
    assert schematic.width() / schematic.height() == pytest.approx(4 / 3, rel=0.01)


def test_property_panel_forwards_output_size_to_layout_schematic(qapp):
    panel = PropertyPanel()

    panel.set_output_size(3840, 2160)

    assert panel._n3_template_target_height == 2160
    assert panel._layout_schematic._virtual_width == 3840
    assert panel._layout_schematic._virtual_height == 2160


def test_schematic_board_places_margin_controls_beside_and_below_screen(qapp):
    left = QWidget()
    top_left = QWidget()
    top_center = QWidget()
    bottom_left = QWidget()
    bottom_right = QWidget()
    center = QWidget()
    bottom = QWidget()
    right = QWidget()
    left.setFixedSize(100, 60)
    top_left.setFixedSize(100, 40)
    top_center.setFixedSize(120, 40)
    bottom_left.setFixedSize(120, 40)
    bottom_right.setFixedSize(120, 24)
    center.setFixedSize(320, 180)
    bottom.setFixedSize(180, 32)
    right.setFixedSize(100, 60)
    board = _SchematicBoard(
        left,
        center,
        bottom,
        right,
        top_left=top_left,
        top_center=top_center,
        bottom_left=bottom_left,
        bottom_right=bottom_right,
    )

    board.resize(700, 240)
    board.show()
    qapp.processEvents()

    assert left.geometry().right() < center.geometry().left()
    assert center.geometry().left() - left.geometry().right() <= 13
    assert top_left.geometry().right() < center.geometry().left()
    assert top_left.geometry().top() == center.geometry().top()
    assert top_center.geometry().bottom() < center.geometry().top()
    assert top_center.geometry().center().x() == pytest.approx(
        center.geometry().center().x(), abs=1
    )
    assert bottom_left.geometry().bottom() == bottom.geometry().bottom()
    assert bottom_right.geometry().center().y() == bottom.geometry().center().y()
    assert bottom_right.geometry().right() == board.contentsRect().right()
    assert bottom_left.geometry().right() < center.geometry().left()
    assert left.geometry().center().y() == pytest.approx(
        center.geometry().center().y(), abs=1
    )
    assert bottom.geometry().top() > center.geometry().bottom()
    assert bottom.geometry().center().x() == pytest.approx(
        center.geometry().center().x(), abs=1
    )


def test_layout_schematic_preserves_columns_until_controls_would_collide(qapp):
    panel = PropertyPanel()
    panel.setCurrentIndex(1)
    # 「强制顶底(N3)」+「启用文字咬合」并排加宽右下角，三列断点随之抬高。
    panel.resize(780, 800)
    panel.show()
    qapp.processEvents()

    assert panel._schematic_board._wide is True
    assert panel._schematic_board.height() < 300
    assert panel._layout_navigation.geometry().top() == (
        panel._layout_assignment_actions.geometry().top()
    )
    assert panel._smart_horizontal_field.mapTo(
        panel._schematic_board, QPoint()
    ).x() < panel._layout_schematic.geometry().left()
    assert panel._layout_schematic.geometry().right() < (
        panel._line_alignments_box.geometry().left()
    )


def test_layout_schematic_reflows_into_semantic_groups(qapp):
    panel = PropertyPanel()
    panel.setCurrentIndex(1)
    panel.resize(700, 1000)
    panel.show()
    qapp.processEvents()

    board = panel._schematic_board
    assert board.width() < board._wide_width_hint()
    assert board._wide is False
    # 旧的单列堆叠把卡片撑到约 720px；分组压缩后应显著更低。
    assert board.height() < 600

    schematic = panel._layout_schematic.mapTo(board, QPoint())
    line_position = panel._line_position_field.mapTo(board, QPoint())
    vertical_margin = panel._vertical_margin_field.mapTo(board, QPoint())
    left_controls = panel._left_layout_controls.mapTo(board, QPoint())
    line_alignments = panel._line_alignments_box.mapTo(board, QPoint())
    character_layout = panel._character_layout_group.mapTo(board, QPoint())
    page_anchors = panel._page_anchor_checks.mapTo(board, QPoint())

    # 余白组：示意图在左，水平余白组（智能水平 + 左右余白）居中，
    # 垂直余白组（上下配置 + 下余白）在右。同类属性不拆散。
    assert left_controls.x() >= schematic.x() + panel._layout_schematic.width()
    assert line_position.x() > left_controls.x()
    assert vertical_margin.x() == line_position.x()
    assert vertical_margin.y() > line_position.y()

    # 行组：字符排版在示意图下方，行布局在右；两组同一行。
    assert character_layout.y() >= schematic.y() + panel._layout_schematic.height()
    assert line_alignments.y() == character_layout.y()
    assert line_alignments.x() > character_layout.x()

    # 页锚点单独铺底。
    assert page_anchors.y() > character_layout.y()

    for widget in (
        panel._layout_navigation,
        panel._layout_assignment_actions,
        panel._line_position_field,
        panel._layout_schematic,
        panel._vertical_margin_field,
        panel._left_layout_controls,
        panel._character_layout_group,
        panel._line_alignments_box,
        panel._page_anchor_checks,
    ):
        top_left = widget.mapTo(board, QPoint())
        assert top_left.x() >= 0
        assert top_left.x() + widget.width() <= board.width()


def test_layout_schematic_stacks_semantic_groups_at_minimum_width(qapp):
    panel = PropertyPanel()
    panel.setCurrentIndex(1)
    panel.resize(480, 1000)
    panel.show()
    qapp.processEvents()

    board = panel._schematic_board
    assert board._wide is False
    assert board.height() < 700

    schematic = panel._layout_schematic.mapTo(board, QPoint())
    horizontal = panel._left_layout_controls.mapTo(board, QPoint())
    line_position = panel._line_position_field.mapTo(board, QPoint())
    vertical_margin = panel._vertical_margin_field.mapTo(board, QPoint())
    character = panel._character_layout_group.mapTo(board, QPoint())
    line = panel._line_alignments_box.mapTo(board, QPoint())
    anchors = panel._page_anchor_checks.mapTo(board, QPoint())

    # 示意图独占一行；余白组在下一行并排：水平余白在左、垂直余白在右。
    assert horizontal.y() > schematic.y() + panel._layout_schematic.height()
    assert line_position.y() == horizontal.y()
    assert vertical_margin.x() == line_position.x()
    assert vertical_margin.y() > line_position.y()
    # 行组窄到放不下时上下排列：字符排版在上，行布局在下；锚点铺底。
    assert character.y() > horizontal.y()
    assert line.y() > character.y()
    assert anchors.y() > line.y()

    for widget in (
        panel._layout_navigation,
        panel._layout_assignment_actions,
        panel._line_position_field,
        panel._layout_schematic,
        panel._vertical_margin_field,
        panel._left_layout_controls,
        panel._character_layout_group,
        panel._line_alignments_box,
        panel._page_anchor_checks,
    ):
        top_left = widget.mapTo(board, QPoint())
        assert top_left.x() >= 0
        assert top_left.x() + widget.width() <= board.width()


def test_property_cards_keep_full_width_at_workspace_minimum_and_side_by_side(qapp):
    panel = PropertyPanel()
    panel.show()
    panel.resize(480, 900)
    panel.setCurrentIndex(0)
    qapp.processEvents()

    role_page = panel.widget(0)
    assert role_page.widget().width() <= role_page.viewport().width()
    assert (
        panel._role_navigation.geometry().right()
        <= panel._scheme_section.contentsRect().right()
    )
    assert panel._color_section.width() >= panel._color_section.minimumSizeHint().width()

    pair = panel._font_color_row
    panel.resize(pair.horizontal_width_hint() + 80, 900)
    qapp.processEvents()
    assert not pair.is_stacked()
    assert pair._first.width() >= pair._first.sizeHint().width()
    assert pair._second.width() >= pair._second.sizeHint().width()


def test_vertical_margin_label_follows_line_anchor(qapp):
    panel = PropertyPanel()

    assert panel._line_position_seg.value() == "bottom"
    assert panel._vertical_margin_label.text() == "下余白"
    assert not panel._vertical_margin_field.isHidden()

    panel._line_position_seg.setValue("top")
    assert panel._vertical_margin_label.text() == "上余白"
    assert not panel._vertical_margin_field.isHidden()

    panel._line_position_seg.setValue("center")
    assert panel._vertical_margin_field.isHidden()


def test_property_panel_basic_page_has_no_screen_section(qapp):
    panel = PropertyPanel()
    basic_layout = panel.widget(1).widget().layout()
    assert basic_layout.itemAt(0).widget() is panel._layout_section
    assert panel._layout_section.objectName() == "SubtitlePropertyCard"
    pair = basic_layout.itemAt(1).widget()
    assert [
        pair.layout().itemAt(index).widget().header.text()
        for index in range(pair.layout().count())
    ] == ["注音", "垂直与方向"]
    assert not hasattr(panel, "_screen_preset_combo")
    # 视图是低频的整体变换，默认折叠
    viewport_section = basic_layout.itemAt(basic_layout.count() - 2).widget()
    assert viewport_section.header.text() == "视图"
    assert viewport_section.is_expanded() is False

    timing_layout = panel.widget(2).widget().layout()
    timing_titles = [
        timing_layout.itemAt(index).widget().header.text()
        for index in range(timing_layout.count() - 1)
    ]
    # 「重叠设置」随字幕轴编辑迁入时间卡片（布局页不再持有）。
    assert timing_titles == ["时间", "重叠设置"]


def test_layout_navigation_is_merged_above_row_structure(qapp):
    panel = PropertyPanel()
    panel.setCurrentIndex(1)
    panel.resize(1000, 800)
    panel.show()
    qapp.processEvents()

    basic_layout = panel.widget(1).widget().layout()
    assert basic_layout.itemAt(0).widget() is panel._layout_section
    assert panel._layout_section.height() < 360
    assert panel._layout_section.isAncestorOf(panel._layout_navigation)
    assert panel._layout_navigation.geometry().right() < (
        panel._layout_assignment_actions.geometry().left()
    )
    assert panel._layout_navigation.geometry().top() == (
        panel._layout_assignment_actions.geometry().top()
    )
    assert panel._layout_navigation.geometry().right() < (
        panel._line_position_field.geometry().left()
    )
    assert panel._line_position_field.geometry().right() < (
        panel._layout_assignment_actions.geometry().left()
    )
    assert panel._layout_navigation.width() < panel._layout_section.width()
    assert not panel._layout_navigation.isAncestorOf(panel._smart_horizontal_field)
    smart_top_left = panel._smart_horizontal_field.mapTo(
        panel._schematic_board, QPoint()
    )
    assert smart_top_left.x() + panel._smart_horizontal_field.width() < (
        panel._layout_schematic.geometry().left()
    )
    assert smart_top_left.y() == panel._layout_schematic.geometry().top()
    horizontal_margin_top_left = panel._horizontal_margin_field.mapTo(
        panel._schematic_board, QPoint()
    )
    assert horizontal_margin_top_left.y() > (
        smart_top_left.y() + panel._smart_horizontal_field.height()
    )
    assert panel._line_position_field.geometry().bottom() < (
        panel._layout_schematic.geometry().top()
    )
    assert panel._line_position_field.geometry().center().x() == pytest.approx(
        panel._layout_schematic.geometry().center().x(), abs=1
    )
    character_top_left = panel._character_layout_group.mapTo(
        panel._schematic_board, QPoint()
    )
    assert character_top_left.y() > (
        horizontal_margin_top_left.y() + panel._horizontal_margin_field.height()
    )
    assert character_top_left.x() + panel._character_layout_group.width() < (
        panel._layout_schematic.geometry().left()
    )
    assert 105 <= panel._letter_spacing_spin.width() <= 120
    assert 105 <= panel._space_width_spin.width() <= 120
    horizontal_gap = panel._layout_schematic.geometry().left() - (
        horizontal_margin_top_left.x() + panel._horizontal_margin_field.width()
    )
    line_margin_top_left = panel._line_margin_spin.mapTo(
        panel._schematic_board, QPoint()
    )
    vertical_gap = line_margin_top_left.y() - (
        panel._layout_schematic.geometry().top()
        + panel._layout_schematic.height()
    )
    assert horizontal_gap == pytest.approx(vertical_gap, abs=1)
    assert panel._letter_spacing_spin.height() == panel._line_margin_spin.height()
    assert panel._space_width_spin.height() == panel._line_margin_spin.height()
    letter_top_left = panel._letter_spacing_spin.mapTo(
        panel._schematic_board, QPoint()
    )
    space_top_left = panel._space_width_spin.mapTo(
        panel._schematic_board, QPoint()
    )
    line_margin_bottom = line_margin_top_left.y() + panel._line_margin_spin.height()
    assert letter_top_left.y() + panel._letter_spacing_spin.height() == (
        line_margin_bottom
    )
    assert space_top_left.y() + panel._space_width_spin.height() == (
        line_margin_bottom
    )
    biting_top_left = panel._allow_biting_check.mapTo(
        panel._schematic_board, QPoint()
    )
    assert biting_top_left.y() + panel._allow_biting_check.height() / 2 == pytest.approx(
        line_margin_top_left.y() + panel._line_margin_spin.height() / 2,
        abs=1,
    )
    assert biting_top_left.x() + panel._allow_biting_check.width() - 1 == (
        panel._schematic_board.contentsRect().right()
    )


def test_property_panel_uses_scrollable_icon_tabs_in_expected_order(qapp):
    panel = PropertyPanel()
    panel.resize(480, 700)
    panel.show()
    qapp.processEvents()

    assert isinstance(panel._navigation, SegmentedWidget)
    assert panel.count() == 7
    assert [spec[1] for spec in panel._PAGE_SPECS] == [
        "角色", "布局", "时间", "特效", "标题", "背景/音频", "前黑/后黑",
    ]
    for route_key, label in panel._PAGE_SPECS:
        item = panel._navigation.widget(route_key)
        assert item.text() == label
        assert item.accessibleName() == label
        assert not item.icon().isNull()
        assert item.height() == 32

    assert panel._navigation_scroll.horizontalScrollBar().maximum() > 0
    assert panel._navigation_next.isVisible()

    panel.setCurrentIndex(3)
    assert panel.currentIndex() == 3
    assert panel._navigation.currentRouteKey() == "effects"

    for expected_index, (route_key, _label) in enumerate(panel._PAGE_SPECS):
        item = panel._navigation.widget(route_key)
        # Real mouse input must cover the same full target as the hover state;
        # .click() bypasses QPushButton.hitButton and misses dead edge strips.
        for point in (
            QPoint(item.width() // 2, 1),
            QPoint(item.width() // 2, item.height() - 2),
            QPoint(1, item.height() // 2),
            QPoint(item.width() - 2, item.height() // 2),
            QPoint(4, item.height() - 3),
        ):
            panel.setCurrentIndex((expected_index + 1) % panel.count())
            panel._navigation_scroll.ensureWidgetVisible(item, 8, 0)
            qapp.processEvents()
            QTest.mouseClick(item, Qt.MouseButton.LeftButton, pos=point)
            qapp.processEvents()
            assert panel.currentIndex() == expected_index, (route_key, point)
            assert panel._navigation.currentRouteKey() == route_key
        viewport = panel._navigation_scroll.viewport()
        assert viewport.rect().contains(QRect(item.mapTo(viewport, QPoint()), item.size()))


def test_property_panel_reports_role_page_and_font_script_changes(qapp):
    panel = PropertyPanel()
    pages: list[int] = []
    panel.pageChanged.connect(pages.append)

    panel.setCurrentIndex(1)
    panel.setCurrentIndex(0)
    panel._font_tab_panel._buttons[("left", "latin")].click()

    assert pages == [1, 0]
    assert panel.current_font_script() == "latin"
    assert panel._font_preview_widget._script == "latin"


def test_font_preview_uses_role_japanese_ruby_and_latin_samples(qapp):
    owner = QWidget()
    preview = pp._FontPreviewWidget(owner)

    preview.set_preview_state(Style(), "custom:主唱", "japanese")
    assert preview._sample_text == "人"
    assert preview._ruby_text == "ひと"

    preview.set_preview_state(Style(), "custom:主唱", "latin")
    assert preview._sample_text == "LinK"
    assert preview._ruby_text == "リンク"


def test_font_preview_resolves_localized_families_before_worker(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.controls import (
        font_preview,
    )

    aliases = {
        "UD Digi Kyokasho N-B": "UD デジタル 教科書体 N-B",
        "Latin Display Name": "Latin Runtime Family",
        "Ruby Display Name": "Ruby Runtime Family",
        "Ruby Latin Display Name": "Ruby Latin Runtime Family",
    }
    calls: list[str] = []

    def resolve(name: str) -> str:
        calls.append(name)
        return aliases.get(name, name)

    monkeypatch.setattr(font_preview, "resolve_qt_font_family", resolve)
    owner = QWidget()
    preview = pp._FontPreviewWidget(owner)
    preview.set_preview_state(
        Style(
            font_family="UD Digi Kyokasho N-B",
            font_family_latin="Latin Display Name",
            ruby_font_family="Ruby Display Name",
            ruby_font_family_latin="Ruby Latin Display Name",
        ),
        "global",
        "japanese",
    )

    assert preview.canvas._pending_render is not None
    resolved = preview.canvas._pending_render[1]
    assert resolved.font_family == "UD デジタル 教科書体 N-B"
    assert resolved.font_family_latin == "Latin Runtime Family"
    assert resolved.ruby_font_family == "Ruby Runtime Family"
    assert resolved.ruby_font_family_latin == "Ruby Latin Runtime Family"
    assert "UD Digi Kyokasho N-B" in calls


def _wait_for_font_preview(preview, qapp, timeout_ms: int = 5_000) -> None:
    elapsed = 0
    while preview.canvas._rendering and elapsed < timeout_ms:
        QTest.qWait(20)
        qapp.processEvents()
        elapsed += 20
    assert not preview.canvas._rendering, "font preview render timed out"


def test_font_preview_neutralizes_project_overlays_and_layout(qapp):
    owner = QWidget()
    preview = pp._FontPreviewWidget(owner)
    preview.set_preview_state(
        Style(
            title_overlays=[TitleOverlay(enabled=True, text_template="不应显示的标题")],
            lit_enabled=True,
            viewport_offset_x=600,
            viewport_offset_y=-300,
            viewport_scale_pct=175,
            viewport_rotation_deg=30,
            line_y_position="bottom",
            entry_anim="slide",
            exit_anim="fade",
        ),
        "global",
        "japanese",
    )

    assert preview._style.title_overlays == []
    assert preview._style.lit_enabled is False
    assert preview._style.viewport_offset_x == 0
    assert preview._style.viewport_scale_pct == 100
    assert preview._style.line_y_position == "center"
    assert preview._style.entry_anim == "none"
    _wait_for_font_preview(preview, qapp)
    assert not preview.canvas._sample.isNull()


def test_font_preview_uses_supersampling_and_full_gradient_states(qapp):
    owner = QWidget()
    preview = pp._FontPreviewWidget(owner)
    before = KaraokeColorState(
        text=PaintFill(
            mode="gradient_vertical",
            start_color="#112233",
            end_color="#445566",
            gradient_stops=[(0, "#112233"), (100, "#445566")],
        ),
        stroke=PaintFill(mode="solid", color="#778899"),
        stroke2=PaintFill(mode="solid", color="#AABBCC"),
        shadow=PaintFill(mode="solid", color="#010203"),
    )
    after = replace(
        before,
        text=PaintFill(
            mode="gradient_horizontal",
            start_color="#FF0000",
            end_color="#FFFF00",
            gradient_stops=[(0, "#FF0000"), (100, "#FFFF00")],
        ),
    )
    preview.set_preview_state(
        Style(
            stroke_width_px=12,
            stroke2_enabled=True,
            stroke2_width_px=12,
            karaoke_colors=KaraokeColors(before=before, after=after),
        ),
        "global",
        "latin",
    )

    _wait_for_font_preview(preview, qapp)
    assert preview.canvas._sample.devicePixelRatioF() == pytest.approx(3.0)
    assert preview._style.stroke_width_px == 12
    assert preview._style.karaoke_colors.before.text.mode == "gradient_vertical"
    assert preview._style.karaoke_colors.after.text.mode == "gradient_horizontal"
    assert pp._FontSampleCanvas._brush(
        before.text, QRectF(0, 0, 80, 60)
    ).gradient() is not None

    preview.show()
    qapp.processEvents()
    rendered = preview.grab().toImage().convertToFormat(
        QImage.Format.Format_ARGB32
    )
    background = rendered.pixelColor(rendered.width() - 4, rendered.height() - 4)
    assert any(
        rendered.pixelColor(x, y) != background
        for y in range(8, max(rendered.height() - 8, 8))
        for x in range(8, max(rendered.width() - 8, 8))
    ), "DPR sample must remain visible inside the logical widget bounds"


def test_font_preview_renders_glow_decoration_for_main_and_ruby(qapp):
    owner = QWidget()
    preview = pp._FontPreviewWidget(owner)
    preview.set_preview_state(
        Style(
            decoration_kind="glow",
            glow_before_radius_px=8,
            glow_after_radius_px=14,
            glow_concentration_level=2,
            ruby_decoration_kind="glow",
            ruby_glow_before_radius_px=5,
            ruby_glow_after_radius_px=9,
            ruby_glow_concentration_level=1,
        ),
        "global",
        "japanese",
    )

    _wait_for_font_preview(preview, qapp)
    assert not preview.canvas._sample.isNull()
    assert preview._style.decoration_kind == "glow"
    assert preview._style.ruby_decoration_kind == "glow"


def test_font_preview_renders_full_shadow_silhouette(qapp):
    state = KaraokeColorState(
        text=PaintFill(mode="solid", color="#FFFFFF"),
        stroke=PaintFill(mode="solid", color="#000000"),
        stroke2=PaintFill(mode="solid", color="#FFFFFF"),
        shadow=PaintFill(mode="solid", color="#FF0000"),
    )
    image = pp._FontSampleCanvas._render_sample(
        Style(
            decoration_kind="shadow",
            shadow_offset_x=8,
            shadow_offset_y=8,
            stroke_width_px=12,
            stroke2_enabled=True,
            stroke2_width_px=12,
            karaoke_colors=KaraokeColors(before=state, after=state),
        ),
        "japanese",
    ).toImage().convertToFormat(QImage.Format.Format_ARGB32)

    assert any(
        (color := image.pixelColor(x, y)).alpha() > 0
        and color.red() > 180
        and color.red() > color.green() * 2
        and color.red() > color.blue() * 2
        for y in range(image.height())
        for x in range(image.width())
    ), "the decoration fill must be visible as a complete offset silhouette"


def test_font_preview_keeps_ruby_and_main_outline_ink_separate(qapp):
    def solid(color: str) -> PaintFill:
        return PaintFill(mode="solid", color=color)

    def one_color_state(color: str) -> KaraokeColorState:
        fill = solid(color)
        return KaraokeColorState(
            text=fill,
            stroke=fill,
            stroke2=fill,
            shadow=fill,
        )

    main_state = one_color_state("#0000FF")
    ruby_state = one_color_state("#FF0000")
    image = pp._FontSampleCanvas._render_sample_image(
        Style(
            decoration_kind="none",
            stroke_width_px=15,
            stroke2_enabled=True,
            stroke2_width_px=5,
            karaoke_colors=KaraokeColors(
                before=main_state,
                after=main_state,
            ),
            ruby_colors_follow_main=False,
            ruby_karaoke_colors=KaraokeColors(
                before=ruby_state,
                after=ruby_state,
            ),
            ruby_stroke_width_px=10,
            ruby_stroke2_enabled=True,
            ruby_stroke2_width_px=3,
            ruby_gap_px=0,
        ),
        "japanese",
    ).convertToFormat(QImage.Format.Format_ARGB32)

    ruby_rows: list[int] = []
    main_rows: list[int] = []
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.red() > 180 and color.blue() < 80:
                ruby_rows.append(y)
            elif color.blue() > 180 and color.red() < 80:
                main_rows.append(y)

    assert ruby_rows and main_rows
    assert max(ruby_rows) < min(main_rows)


def test_font_preview_uses_isolated_production_glyph_stacks(qapp, monkeypatch):
    from krok_helper.subtitle_render.engine import painter as engine_painter
    from krok_helper.subtitle_render.frontend.properties.controls import (
        font_preview,
    )

    calls: list[tuple[str, float]] = []
    original_main = font_preview._paint_char_karaoke_stack
    original_ruby = font_preview._paint_ruby_karaoke_fragment

    def main_stack(*args, **kwargs):
        calls.append(("main", kwargs["ratio"]))
        return original_main(*args, **kwargs)

    def ruby_stack(*args, **kwargs):
        calls.append(("ruby", args[3]))
        return original_ruby(*args, **kwargs)

    def reject_full_frame(*args, **kwargs):
        raise AssertionError("compact font preview must not render project/title layers")

    monkeypatch.setattr(font_preview, "_paint_char_karaoke_stack", main_stack)
    monkeypatch.setattr(font_preview, "_paint_ruby_karaoke_fragment", ruby_stack)
    monkeypatch.setattr(engine_painter, "paint_frame", reject_full_frame)

    image = pp._FontSampleCanvas._render_sample_image(
        Style(title_overlays=[TitleOverlay(enabled=True, text_template="标题")]),
        "latin",
    )

    assert not image.isNull()
    assert calls == [("main", 0.5), ("ruby", 0.5)]


def test_font_preview_render_is_async_and_reports_busy(qapp, monkeypatch):
    owner = QWidget()
    preview = pp._FontPreviewWidget(owner)
    original = pp._FontSampleCanvas._render_sample_image.__func__

    def slow_render(cls, style, script):
        time.sleep(0.15)
        return original(cls, style, script)

    monkeypatch.setattr(
        pp._FontSampleCanvas,
        "_render_sample_image",
        classmethod(slow_render),
    )
    started = time.perf_counter()
    preview.set_preview_state(Style(font_size_px=96), "global", "japanese")
    elapsed = time.perf_counter() - started

    assert elapsed < 0.08
    assert preview.canvas._rendering
    assert preview.canvas.accessibleName() == "字体预览（正在渲染）"
    _wait_for_font_preview(preview, qapp)
    assert preview.canvas.accessibleName() == "字体预览"


def test_font_preview_button_lives_in_role_navigation(qapp):
    panel = PropertyPanel()
    button = panel._font_preview_button

    assert panel._role_navigation.isAncestorOf(button)
    assert not panel._navigation_row.isAncestorOf(button)
    assert button.text() == "显示/隐藏预览"


def test_font_preview_widget_embeds_below_color_panel(qapp):
    panel = PropertyPanel()
    preview = panel._font_preview_widget
    panel.resize(1200, 700)
    panel.show()
    qapp.processEvents()

    assert panel._color_section.isAncestorOf(preview)
    assert preview.geometry().top() > panel._color_tab_panel.geometry().bottom()
    assert panel._font_color_row.geometry().top() < 80
    assert preview.canvas.size() == QSize(168, 76)
    assert preview.target_caption.text() == "编辑对象：全局默认"

    height_with_preview = panel._color_section.sizeHint().height()
    panel._font_preview_button.click()
    qapp.processEvents()
    assert not preview.isVisible()
    assert panel._color_section.sizeHint().height() < height_with_preview


def test_font_preview_canvas_geometry_is_stable_across_scripts(qapp):
    panel = PropertyPanel()
    panel.resize(1200, 700)
    panel.show()
    qapp.processEvents()
    preview = panel._font_preview_widget
    japanese_geometry = preview.geometry()
    japanese_canvas_size = preview.canvas.size()

    panel._font_tab_panel._buttons[("left", "latin")].click()
    qapp.processEvents()

    assert preview.geometry() == japanese_geometry
    assert preview.canvas.size() == japanese_canvas_size == QSize(168, 76)
    assert preview._sample_text == "LinK"


def test_font_preview_caption_tracks_scheme_selection(qapp):
    panel = PropertyPanel()
    preview = panel._font_preview_widget
    assert preview.target_caption.text() == "编辑对象：全局默认"

    panel.set_current_scheme_key("custom:标题")
    assert preview.target_caption.text() == "编辑对象：标题"

    panel._add_custom_scheme("角色A")
    assert preview.target_caption.text() == "编辑对象：角色A"


def test_role_font_preview_window_opens_once_and_scales_visible_glyphs(qapp):
    """从角色页样字打开独立窗口，拉伸时实际可见的笔画也要变大。"""
    panel = PropertyPanel()
    panel.show()
    qapp.processEvents()
    preview = panel._font_preview_widget
    assert preview._sample_window is None

    QTest.mouseClick(preview.canvas, Qt.MouseButton.LeftButton)
    window = preview._sample_window
    assert window is not None and window.isWindow() and window.isVisible()
    assert window.windowModality() == Qt.WindowModality.NonModal
    assert isinstance(window.titleBar, FluentTitleBar)
    assert window.titleBar.isVisible() and window.titleBar.closeBtn.isVisible()
    QTest.mouseClick(preview.canvas, Qt.MouseButton.LeftButton)
    assert preview._sample_window is window

    def ink_height():
        # 只量透明背景上的墨迹，避免把“画布变大，字保持原尺寸”误判为通过。
        qapp.processEvents()
        _wait_for_font_preview(window, qapp)
        sample = window.canvas._sample
        assert not sample.isNull()
        return QRegion(sample.mask()).boundingRect().height() / sample.devicePixelRatio()

    window.resize(320, 220)
    small = ink_height()
    window.resize(640, 440)
    assert small > 0 and ink_height() > small * 1.5
    assert window.titleBar.width() == window.width()
    assert window.titleBar.closeBtn.geometry().right() == window.titleBar.rect().right()
    assert preview.canvas.size() == QSize(168, 76)
    # 把浮窗停在自己选的位置后，移动和拉伸主窗均应保留浮窗的位置和大小。
    window.move(panel.pos() + QPoint(60, 40))
    qapp.processEvents()
    floating_geometry = window.frameGeometry()
    panel.move(panel.pos() + QPoint(24, 32))
    qapp.processEvents()
    assert window.frameGeometry() == floating_geometry
    panel.resize(panel.size() + QSize(60, 48))
    qapp.processEvents()
    assert window.frameGeometry() == floating_geometry
    # 即使先收起内嵌小样，关闭宿主时也不能留下一个独立浮窗。
    panel._font_preview_button.click()
    assert window.isVisible()
    panel.close()
    qapp.processEvents()
    assert not window.isVisible()


def test_role_font_preview_window_tracks_style_and_role_after_reopen(qapp):
    """在角色页修改字体与配色、切换角色、关闭再打开，逐次核对浮窗画面。"""
    panel = PropertyPanel()
    panel.set_roles(["主唱", "合唱"])
    panel.show()
    qapp.processEvents()
    panel.set_current_scheme_key("custom:主唱")
    preview = panel._font_preview_widget
    QTest.keyClick(preview.canvas, Qt.Key.Key_Return)
    window = preview._sample_window
    assert window is not None and "主唱" in window.windowTitle()
    assert window.titleBar.titleLabel.text() == window.windowTitle()

    def current_image():
        qapp.processEvents()
        _wait_for_font_preview(window, qapp)
        image = window.canvas._sample.toImage()
        assert not image.isNull()
        return image

    initial = current_image()
    panel._font_size_spin.setValue(28)
    font_changed = current_image()
    assert font_changed != initial
    panel._set_color("fill_color", "#00AAEE")
    color_changed = current_image()
    assert color_changed != font_changed

    panel.set_current_scheme_key("custom:合唱")
    assert "合唱" in window.windowTitle()
    assert window.titleBar.titleLabel.text() == window.windowTitle()
    assert current_image() != color_changed
    # 窗口关闭期间切回主唱，再次打开应读取当前角色的最新样式。
    QTest.mouseClick(window.titleBar.closeBtn, Qt.MouseButton.LeftButton)
    assert not window.isVisible()
    panel.set_current_scheme_key("custom:主唱")
    QTest.mouseClick(preview.canvas, Qt.MouseButton.LeftButton)
    assert preview._sample_window is window
    assert window.isVisible() and "主唱" in window.windowTitle()
    assert current_image() == color_changed
    window.close()
    panel.close()


def test_role_font_preview_window_follows_workspace_navigation(qapp):
    """浮窗随工作区暂时隐藏，编辑页内部换属性和手动关闭则各自独立。"""
    host = QStackedWidget()
    workspace = mw.SubtitleRenderWindow(
        embedded=True, settings_provider=_FontMigrationSettingsProvider({})
    )
    other_module = QWidget()
    host.addWidget(workspace)
    host.addWidget(other_module)
    host.resize(1100, 760)
    host.show()
    try:
        qapp.processEvents()
        panel = workspace._property_panel
        preview = panel._font_preview_widget
        QTest.mouseClick(preview.canvas, Qt.MouseButton.LeftButton)
        window = preview._sample_window
        assert window is not None and window.isVisible()
        window.move(host.pos() + QPoint(80, 64))
        window.resize(390, 280)
        qapp.processEvents()
        geometry = window.frameGeometry()

        # 切属性页仍属于编辑工作区，样字应继续显示；切导出页才临时收起。
        panel.setCurrentIndex(1)
        qapp.processEvents()
        assert window.isVisible()
        workspace._nav_btns["export"].click()
        qapp.processEvents()
        assert not window.isVisible()
        workspace._nav_btns["preview"].click()
        qapp.processEvents()
        assert window.isVisible() and window.frameGeometry() == geometry

        # 模拟外层工作流切走并返回，验证宿主的 hide/show 生命周期。
        host.setCurrentWidget(other_module)
        qapp.processEvents()
        assert not window.isVisible()
        host.setCurrentWidget(workspace)
        qapp.processEvents()
        assert window.isVisible() and window.frameGeometry() == geometry

        # 复用视频预览的后台导出状态，无需实际启动编码器。
        workspace._render_thread = object()
        workspace._sync_preview_window_visibility()
        qapp.processEvents()
        assert not window.isVisible()
        workspace._render_thread = None
        workspace._sync_preview_window_visibility()
        qapp.processEvents()
        assert window.isVisible() and window.frameGeometry() == geometry

        QTest.mouseClick(window.titleBar.closeBtn, Qt.MouseButton.LeftButton)
        workspace._nav_btns["export"].click()
        workspace._nav_btns["preview"].click()
        qapp.processEvents()
        assert not window.isVisible()
    finally:
        workspace._render_thread = None
        workspace.close()
        host.close()


def test_font_preview_restores_open_state_after_page_round_trip(qapp):
    panel = PropertyPanel()
    panel.show()
    qapp.processEvents()
    assert panel._font_preview_widget.isVisible()

    panel.setCurrentIndex(1)
    assert not panel._font_preview_widget.isVisible()
    panel.setCurrentIndex(0)
    assert panel._font_preview_widget.isVisible()

    panel._font_preview_button.click()
    assert not panel._font_preview_widget.isVisible()
    panel.setCurrentIndex(1)
    panel.setCurrentIndex(0)
    assert not panel._font_preview_widget.isVisible()

    panel._font_preview_button.click()
    assert panel._font_preview_widget.isVisible()


def test_font_preview_survives_repeated_panel_teardown(qapp):
    for _index in range(20):
        panel = PropertyPanel()
        panel.show()
        panel.setCurrentIndex(1)
        panel.setCurrentIndex(0)
        panel._font_preview_button.click()
        panel.close()
        panel.deleteLater()
        qapp.processEvents()


def test_property_panel_font_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._font_size_spin.setValue(88)
    panel._font_latin_size_spin.setValue(76)
    panel._font_latin_weight_combo.setCurrentIndex(
        panel._font_latin_weight_combo.findData(600)
    )
    panel._letter_spacing_spin.setValue(7)
    panel._space_width_spin.setValue(30)
    panel._font_weight_combo.setCurrentIndex(panel._font_weight_combo.findData(500))
    panel._italic_check.setChecked(True)
    panel._ruby_anchor_check.setChecked(False)
    panel._allow_biting_check.setChecked(True)

    assert emitted[-1].font_size_px == 88
    assert emitted[-1].latin_font_size_px == 76
    assert emitted[-1].latin_font_weight == 600
    assert emitted[-1].letter_spacing_px == 7
    assert emitted[-1].space_width_percent == 30
    assert emitted[-1].font_weight == 500
    assert emitted[-1].italic is True
    assert emitted[-1].affects_ruby_anchor is False
    assert emitted[-1].allow_biting is True


def test_space_width_spin_writes_layout_scope_even_with_scheme_selected(qapp):
    """回归：空格宽度归属布局页，字体页停在自定义方案时也必须写全局。

    旧实现走 ``_update_style``（跟随方案选择器），「标题」方案选中时改动被
    静默吞进方案槽位，正文渲染毫无变化。
    """
    panel = PropertyPanel()
    style = Style(
        custom_style_schemes={"标题": SubtitleStyleScheme(font_size_px=40)},
    )
    panel.set_style(style)
    panel.set_current_scheme_key("custom:标题")
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._space_width_spin.setValue(60)

    assert emitted[-1].space_width_percent == 60
    assert emitted[-1].custom_style_schemes["标题"].space_width_percent is None
    panel.deleteLater()
    qapp.processEvents()


def test_space_width_spin_writes_named_layout_slot(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            layouts=[
                LyricsLayout(name="测试布局", layout_id="test-1", line_alignments=["left"])
            ]
        )
    )
    panel._layout_combo.setCurrentIndex(
        max(0, panel._layout_combo.findData(1))
    )
    qapp.processEvents()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._space_width_spin.setValue(45)

    assert emitted[-1].layouts[0].space_width_percent == 45
    assert emitted[-1].space_width_percent == 20
    panel.deleteLater()
    qapp.processEvents()


def test_space_width_spin_readback_follows_selected_layout(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            space_width_percent=25,
            layouts=[
                LyricsLayout(
                    name="宽空格",
                    layout_id="wide",
                    line_alignments=["left"],
                    space_width_percent=70,
                )
            ],
        )
    )

    assert panel._space_width_spin.value() == 25

    panel._layout_combo.setCurrentIndex(
        max(0, panel._layout_combo.findData(1))
    )
    qapp.processEvents()

    assert panel._space_width_spin.value() == 70
    panel.deleteLater()
    qapp.processEvents()


def test_font_tabs_own_four_independent_stroke_groups(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            stroke_width_px=12,
            stroke2_enabled=True,
            stroke2_width_px=5,
            latin_stroke_width_px=9,
            latin_stroke2_enabled=False,
            latin_stroke2_width_px=4,
            ruby_stroke_width_px=6,
            ruby_stroke2_enabled=True,
            ruby_stroke2_width_px=3,
            ruby_latin_stroke_width_px=2,
            ruby_latin_stroke2_enabled=True,
            ruby_latin_stroke2_width_px=1,
        )
    )

    assert panel._stroke_width_spin.value() == 12
    assert panel._latin_stroke_width_spin.value() == 9
    assert panel._ruby_stroke_width_spin.value() == 6
    assert panel._ruby_latin_stroke_width_spin.value() == 2
    assert panel._latin_stroke2_enabled_check.isChecked() is False
    assert panel._latin_stroke2_width_spin.value() == 4
    assert panel._latin_stroke2_width_spin.isEnabled() is False
    for prefix in ("", "latin_", "ruby_", "ruby_latin_"):
        enabled_check = getattr(panel, f"_{prefix}stroke2_enabled_check")
        enabled_field = getattr(panel, f"_{prefix}stroke2_enabled_field")
        width_field = getattr(panel, f"_{prefix}stroke2_width_field")
        assert enabled_check.text() == ""
        assert enabled_field is width_field
    for field in (
        panel._stroke_width_field,
        panel._latin_stroke_width_field,
        panel._ruby_stroke_width_field,
        panel._ruby_latin_stroke_width_field,
    ):
        assert panel._font_section.isAncestorOf(field)
        assert not panel._color_section.isAncestorOf(field)

    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._latin_stroke2_enabled_check.setChecked(True)
    panel._ruby_latin_stroke_width_spin.setValue(7)

    assert emitted[-1].latin_stroke2_enabled is True
    assert emitted[-1].latin_stroke2_width_px == 4
    assert emitted[-1].ruby_latin_stroke_width_px == 7


def test_role_latin_glyph_width_edits_and_round_trips(qapp):
    panel = PropertyPanel()
    initial = Style(
        latin_font_stretch_pct=90,
        ruby_latin_font_stretch_pct=110,
        custom_style_schemes={
            "A": SubtitleStyleScheme(
                latin_font_stretch_pct=125,
                ruby_latin_font_stretch_pct=80,
            )
        },
    )
    panel.set_style(initial)
    panel.set_roles(["A"])
    assert panel._latin_font_stretch_spin.value() == 90
    assert panel._ruby_latin_font_stretch_spin.value() == 110

    panel._latin_font_stretch_spin.setValue(75)
    assert panel.subtitle_style.latin_font_stretch_pct == 75
    panel._ruby_latin_font_stretch_spin.setValue(135)
    assert panel.subtitle_style.ruby_latin_font_stretch_pct == 135
    assert panel.subtitle_style.ruby_font_follow_main is True
    panel.set_current_scheme_key("custom:A")
    assert panel._latin_font_stretch_spin.value() == 125
    assert panel._ruby_latin_font_stretch_spin.value() == 80
    panel._latin_font_stretch_spin.setValue(150)
    assert panel.subtitle_style.custom_style_schemes["A"].latin_font_stretch_pct == 150
    panel.set_current_scheme_key("global")
    assert panel._latin_font_stretch_spin.value() == 75
    restored = style_from_dict(style_to_dict(panel.subtitle_style))
    assert restored.latin_font_stretch_pct == 75
    assert restored.ruby_latin_font_stretch_pct == 135
    assert restored.custom_style_schemes["A"].latin_font_stretch_pct == 150
    assert restored.custom_style_schemes["A"].ruby_latin_font_stretch_pct == 80
    assert style_for_role(restored, "A").latin_font_stretch_pct == 150
    assert style_for_role(restored, "A").ruby_latin_font_stretch_pct == 80
    assert style_from_dict({}).latin_font_stretch_pct == 100
    panel.deleteLater()
    qapp.processEvents()


def test_title_role_latin_width_reaches_title_font(qapp):
    from krok_helper.subtitle_render.engine.render.elements.title import (
        build_title_font, build_title_latin_font, make_title_font_for,
    )
    from krok_helper.subtitle_render.engine.style.title_semantics import (
        resolve_title_overlay,
    )

    panel = PropertyPanel()
    panel.set_style(Style())
    panel.set_current_scheme_key(f"custom:{TITLE_SCHEME_NAME}")
    panel._latin_font_stretch_spin.setValue(135)
    title = resolve_title_overlay(panel.subtitle_style)
    assert title is not None
    assert title.latin_font_stretch_pct == 135
    assert build_title_latin_font(title).stretch() == 135
    same_family = replace(title, font_family="Arial", font_family_latin=None)
    font_for = make_title_font_for(
        same_family, build_title_font(same_family), build_title_latin_font(same_family)
    )
    assert font_for is not None
    assert font_for("A").stretch() == 135
    assert font_for("あ").stretch() != 135
    assert style_from_dict(style_to_dict(panel.subtitle_style)).custom_style_schemes[
        TITLE_SCHEME_NAME
    ].latin_font_stretch_pct == 135
    panel.deleteLater()
    qapp.processEvents()


@pytest.mark.skipif(os.name != "nt", reason="Uses the installed Windows Arial font")
def test_latin_stretch_changes_real_glyph_and_layout_width(qapp, request):
    from krok_helper.subtitle_render.engine.ruby.layout import ruby_unit_layouts
    from krok_helper.subtitle_render.engine.ruby.style import build_ruby_font_for_text
    from krok_helper.subtitle_render.engine.text.metrics import (
        build_font, build_latin_font, char_ink_width, char_layout_width, make_font_for,
    )

    handle = QFontDatabase.addApplicationFont(r"C:\Windows\Fonts\arial.ttf")
    assert handle >= 0
    # 应用字体是进程级污染：offscreen 下注册 arial.ttf 后 QFontDatabase 对
    # "Arial" 的样式枚举从空（字重下拉走兜底全集）变成仅 400，后继测试的
    # findData(600) 等会落空。结束后注销，恢复进程字体环境。
    request.addfinalizer(lambda: QFontDatabase.removeApplicationFont(handle))

    def measured(style, text):
        japanese = build_font(style)
        latin = build_latin_font(style)
        font_for = make_font_for(style, japanese, latin)
        font = font_for(text)
        path = QPainterPath()
        path.addText(0, 0, font, text)
        return (
            path.boundingRect().width(),
            char_layout_width(
                text, japanese, QFontMetrics(japanese),
                QFontMetrics(latin), font_for, style,
            ),
            char_ink_width(
                text, japanese, QFontMetrics(japanese),
                QFontMetrics(latin), font_for,
            ),
        )

    base = Style(font_family="Arial", font_family_latin="Arial",
                 font_size_px=80, stroke_width_px=0)
    narrow = replace(base, latin_font_stretch_pct=70)
    wide = replace(base, latin_font_stretch_pct=140)
    narrow_ink, narrow_layout, narrow_timing_ink = measured(narrow, "W")
    wide_ink, wide_layout, wide_timing_ink = measured(wide, "W")
    assert narrow_ink < wide_ink
    assert narrow_layout < wide_layout
    assert narrow_timing_ink < wide_timing_ink
    assert measured(narrow, "あ") == measured(wide, "あ")
    assert build_ruby_font_for_text(narrow, "W").stretch() == 70
    assert build_ruby_font_for_text(
        replace(narrow, ruby_latin_font_stretch_pct=125), "W"
    ).stretch() == 125
    narrow_ruby = build_ruby_font_for_text(narrow, "W")
    wide_ruby_style = replace(narrow, ruby_latin_font_stretch_pct=140)
    wide_ruby = build_ruby_font_for_text(wide_ruby_style, "W")
    assert ruby_unit_layouts(
        ["W"], QFontMetrics(narrow_ruby), narrow
    )[0][1] < ruby_unit_layouts(
        ["W"], QFontMetrics(wide_ruby), wide_ruby_style
    )[0][1]


def test_role_japanese_font_size_controls_korean_and_chinese(qapp):
    from krok_helper.subtitle_render.engine.text.layout import build_text_layout

    panel = PropertyPanel()
    panel.set_roles(["A"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:A"))
    panel._font_size_spin.setValue(92)
    panel._font_latin_size_spin.setValue(38)
    track_line = TimingLine(
        chars=[
            TimingChar("한", 0, role_label="A"),
            TimingChar("中", 1, role_label="A"),
            TimingChar("A", 2, role_label="A"),
        ],
        end_ms=1_000,
    )
    layout = build_text_layout(
        track_line, panel.subtitle_style, x0=0, baseline_y=100,
        inline_styles=True,
    )
    assert [glyph.font.pixelSize() for glyph in layout.glyphs] == [92, 92, 38]
    panel._font_latin_size_spin.setValue(72)
    layout = build_text_layout(
        track_line, panel.subtitle_style, x0=0, baseline_y=100,
        inline_styles=True,
    )
    assert [glyph.font.pixelSize() for glyph in layout.glyphs] == [92, 92, 72]
    track_line.chars.insert(2, TimingChar("。", 2, role_label="A"))
    track_line.chars.insert(3, TimingChar("!", 2, role_label="A"))
    layout = build_text_layout(
        track_line, panel.subtitle_style, x0=0, baseline_y=100,
        inline_styles=True,
    )
    assert [glyph.font.pixelSize() for glyph in layout.glyphs] == [
        92, 92, 92, 92, 72,
    ]
    panel.deleteLater()
    qapp.processEvents()


def test_default_style_stroke2_sub_slots_show_inherited_state(qapp):
    panel = PropertyPanel()
    panel.set_style(Style())

    # 日文-主文字是唯一非三态槽，默认仍是显式勾选。
    assert panel._stroke2_enabled_check.isChecked() is True
    # 出厂预设（74f5c7b）显式开启注音描边 2；英数与注音英数保持半选继承。
    assert panel._ruby_stroke2_enabled_check.checkState() is Qt.CheckState.Checked
    for prefix in ("latin_", "ruby_latin_"):
        check = getattr(panel, f"_{prefix}stroke2_enabled_check")
        assert check.checkState() == Qt.CheckState.PartiallyChecked


def test_stroke2_checkbox_sits_tightly_beside_width_input(qapp):
    panel = PropertyPanel()
    panel.resize(900, 800)
    panel.show()
    qapp.processEvents()

    checkbox = panel._stroke2_enabled_check
    width_spin = panel._stroke2_width_spin
    assert checkbox.width() <= 30
    assert checkbox.parentWidget() is width_spin.parentWidget()
    gap = width_spin.geometry().left() - checkbox.geometry().right() - 1
    assert 0 <= gap <= 2


def test_font_japanese_tab_stays_compact_and_aligned_with_color_panel(qapp):
    """日文页只有 3 行，不能被英数页（6 行）撑高，同排标签高度须对齐。"""
    panel = PropertyPanel()
    panel.resize(900, 800)
    panel.show()
    qapp.processEvents()

    jp_page = panel._font_tab_stack.widget(0)
    latin_page = panel._font_tab_stack.widget(1)
    assert jp_page.sizeHint().height() < latin_page.sizeHint().height()
    assert panel._font_tab_stack.height() == jp_page.sizeHint().height()

    size_field = panel._font_size_spin.parentWidget()
    weight_field = panel._font_weight_combo.parentWidget()
    italic_field = panel._italic_check.parentWidget().parentWidget()
    assert size_field.height() == weight_field.height() == italic_field.height()
    assert size_field.geometry().top() == weight_field.geometry().top() == italic_field.geometry().top()

    stroke_field = panel._stroke_width_spin.parentWidget()
    stroke2_field = panel._stroke2_width_spin.parentWidget().parentWidget()
    assert stroke_field.height() == stroke2_field.height()
    assert stroke_field.geometry().top() == stroke2_field.geometry().top()

    color_width_jp = panel._color_section.width()
    font_width_jp = panel._font_section.width()
    jp_stack_height = panel._font_tab_stack.height()

    panel._font_tab_panel._buttons[("left", "latin")].click()
    qapp.processEvents()
    assert panel._font_tab_stack.height() == latin_page.sizeHint().height()
    assert panel._font_tab_stack.height() > jp_stack_height
    assert panel._color_section.width() == color_width_jp
    assert panel._font_section.width() == font_width_jp

    panel._font_tab_panel._buttons[("left", "japanese")].click()
    qapp.processEvents()
    assert panel._font_tab_stack.height() == jp_stack_height


def test_font_scripts_are_tabs_and_spacing_lives_on_layout_page(qapp):
    panel = PropertyPanel()

    assert not hasattr(panel, "_font_latin_check")
    assert panel._font_tab_stack.count() == 4
    assert panel._font_tab_panel._buttons[("left", "japanese")].text() == "日文"
    assert panel._font_tab_panel._buttons[("left", "latin")].text() == "英数"
    assert panel._font_tab_panel._buttons[("right", "main")].text() == "主文字"
    assert panel._font_tab_panel._buttons[("right", "ruby")].text() == "注音"
    assert panel._font_tab_stack.currentIndex() == 0

    panel._font_tab_panel._buttons[("left", "latin")].click()
    qapp.processEvents()
    assert panel._font_tab_stack.currentIndex() == 1
    assert panel._font_latin_combo.isEnabled()

    panel._font_tab_panel._buttons[("right", "ruby")].click()
    qapp.processEvents()
    assert panel._font_tab_stack.currentIndex() == 3
    assert panel._ruby_font_latin_combo.isEnabled()

    subgroup_titles = [
        label.text()
        for label in panel._character_layout_section.findChildren(
            QLabel, "SubtitlePropertySubheading"
        )
    ]
    assert subgroup_titles == ["字符排版"]
    assert panel._layout_section.isAncestorOf(panel._character_layout_section)
    assert not panel._layout_section.isAncestorOf(panel._ruby_font_size_spin)
    assert not panel._font_tab_panel.isAncestorOf(panel._letter_spacing_spin)
    assert not panel._font_tab_panel.isAncestorOf(panel._space_width_spin)
    assert not panel._character_layout_section.isAncestorOf(panel._allow_biting_check)
    assert panel._schematic_board.isAncestorOf(panel._allow_biting_check)

    panel.set_style(
        Style(font_family="Yu Gothic UI", font_size_px=70, font_weight=800)
    )
    assert panel._font_latin_combo.is_inherited()
    assert panel._font_latin_size_spin.value() == 0
    assert panel._font_latin_weight_combo.currentData() == 0


def test_latin_font_overrides_round_trip_and_legacy_values_inherit():
    style = Style(
        font_family="Yu Gothic UI",
        font_family_latin="Arial",
        font_size_px=72,
        font_weight=700,
        latin_font_size_px=60,
        latin_font_weight=500,
        latin_stroke_width_px=8,
        latin_stroke2_enabled=False,
        latin_stroke2_width_px=3,
        ruby_latin_stroke_width_px=4,
        ruby_latin_stroke2_enabled=True,
        ruby_latin_stroke2_width_px=2,
    )

    restored = style_from_dict(style_to_dict(style))
    assert restored.font_family_latin == "Arial"
    assert restored.latin_font_size_px == 60
    assert restored.latin_font_weight == 500
    assert restored.latin_stroke_width_px == 8
    assert restored.latin_stroke2_enabled is False
    assert restored.latin_stroke2_width_px == 3
    assert restored.ruby_latin_stroke_width_px == 4
    assert restored.ruby_latin_stroke2_enabled is True
    assert restored.ruby_latin_stroke2_width_px == 2

    legacy = style_from_dict(
        {"font_family": "Yu Gothic UI", "font_size_px": 72, "font_weight": 700}
    )
    assert legacy.font_family_latin is None
    assert legacy.latin_font_size_px is None
    assert legacy.latin_font_weight is None
    assert legacy.latin_stroke_width_px is None
    assert legacy.latin_stroke2_enabled is None
    assert legacy.latin_stroke2_width_px is None

    zero_slots = style_from_dict(
        {
            "font_family_latin": 0,
            "latin_font_size_px": 0,
            "latin_font_weight": 0,
            "latin_stroke_width_px": 0,
            "latin_stroke2_width_px": 0,
            "ruby_font_family": 0,
            "ruby_font_weight": 0,
            "ruby_font_family_latin": 0,
            "ruby_latin_font_size_px": 0,
            "ruby_latin_font_weight": 0,
            "ruby_latin_stroke_width_px": 0,
            "ruby_latin_stroke2_width_px": 0,
        }
    )
    assert zero_slots.font_family_latin is None
    assert zero_slots.latin_font_size_px is None
    assert zero_slots.latin_font_weight is None
    assert zero_slots.latin_stroke_width_px is None
    assert zero_slots.latin_stroke2_width_px is None
    assert zero_slots.ruby_font_family is None
    assert zero_slots.ruby_font_weight is None
    assert zero_slots.ruby_font_family_latin is None
    assert zero_slots.ruby_latin_font_size_px is None
    assert zero_slots.ruby_latin_font_weight is None
    assert zero_slots.ruby_latin_stroke_width_px is None
    assert zero_slots.ruby_latin_stroke2_width_px is None


@pytest.mark.parametrize("legacy_single_title", [False, True])
def test_project_without_latin_stretch_fields_keeps_natural_width(
    legacy_single_title, qapp,
):
    from krok_helper.subtitle_render.engine.ruby.style import build_ruby_font_for_text
    from krok_helper.subtitle_render.engine.style.title_semantics import resolve_title_overlay
    from krok_helper.subtitle_render.engine.text.metrics import build_latin_font
    from krok_helper.subtitle_render.native.protocol import gpu_unsupported_features

    base = Style()
    payload = style_to_dict(replace(
        base,
        custom_style_schemes={
            **base.custom_style_schemes,
            "A": SubtitleStyleScheme(font_family_latin="Arial",
                                     n3_font_inheritance=True),
        },
        singer_style_overrides={1: SubtitleStyleScheme(font_family_latin="Arial")},
    ))
    payload.pop("latin_font_stretch_pct")
    payload.pop("ruby_latin_font_stretch_pct")
    for scheme in (
        *payload["custom_style_schemes"].values(),
        *payload["singer_style_overrides"].values(),
    ):
        scheme.pop("latin_font_stretch_pct", None)
        scheme.pop("ruby_latin_font_stretch_pct", None)
    for title in payload["title_overlays"]:
        title.pop("latin_font_stretch_pct")
    payload["title_overlay"].pop("latin_font_stretch_pct", None)
    if legacy_single_title:
        payload.pop("title_overlays")
        payload["custom_style_schemes"].pop(TITLE_SCHEME_NAME)

    restored = style_from_dict(payload)
    assert restored.latin_font_stretch_pct == 100
    assert restored.ruby_latin_font_stretch_pct is None
    assert build_latin_font(restored).stretch() == 0  # Qt natural width
    assert build_ruby_font_for_text(restored, "A").stretch() == 0
    for scheme in (
        restored.custom_style_schemes["A"],
        restored.singer_style_overrides[1],
    ):
        assert scheme.latin_font_stretch_pct is None
        assert scheme.ruby_latin_font_stretch_pct is None
    assert style_for_role(restored, "A").latin_font_stretch_pct == 100
    title = resolve_title_overlay(restored)
    assert title is not None
    assert title.latin_font_stretch_pct == 100
    assert restored.custom_style_schemes[TITLE_SCHEME_NAME].latin_font_stretch_pct == 100
    assert "latin_font_stretch" not in gpu_unsupported_features(
        TimingTrack(lines=[]), restored
    )
    saved = style_to_dict(restored)
    assert saved["latin_font_stretch_pct"] == 100
    assert saved["title_overlays"][0]["latin_font_stretch_pct"] == 100
    panel = PropertyPanel()
    panel.set_style(restored)
    panel.set_roles(["A"])
    assert panel._latin_font_stretch_spin.value() == 100
    assert panel._ruby_latin_font_stretch_spin.value() == 100
    panel.set_current_scheme_key("custom:A")
    assert panel._latin_font_stretch_spin.value() == 100
    panel.set_current_scheme_key(f"custom:{TITLE_SCHEME_NAME}")
    assert panel._latin_font_stretch_spin.value() == 100
    panel.deleteLater()
    qapp.processEvents()


def test_ruby_font_defaults_show_zero_inheritance_but_keep_own_size(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_family="Arial",
            font_family_latin="Courier New",
            font_size_px=72,
            latin_font_size_px=64,
            font_weight=700,
            latin_font_weight=600,
        )
    )

    assert panel._ruby_font_combo.is_inherited()
    assert panel._ruby_font_size_spin.value() == 45
    assert panel._ruby_font_weight_combo.currentData() == 0
    assert panel._ruby_font_latin_combo.is_inherited()
    assert panel._ruby_font_latin_size_spin.value() == 0
    assert panel._ruby_font_latin_weight_combo.currentData() == 0

    panel._font_size_spin.setValue(80)
    assert panel.subtitle_style.ruby_font_follow_main is True
    assert panel._ruby_font_size_spin.value() == 45

    panel._ruby_font_size_spin.setValue(34)
    assert panel.subtitle_style.ruby_font_follow_main is False
    panel._font_size_spin.setValue(90)
    assert panel._ruby_font_size_spin.value() == 34


def test_default_latin_controls_keep_zero_until_user_adds_override(qapp):
    panel = PropertyPanel()
    panel.set_style(Style(font_family="Arial", font_weight=700, stroke_width_px=12))

    assert panel._font_latin_combo.is_inherited()
    assert panel._font_latin_size_spin.value() == 0
    assert panel._font_latin_weight_combo.currentData() == 0
    assert panel._latin_stroke_width_spin.value() == 0
    assert (
        panel._latin_stroke2_enabled_check.checkState()
        == Qt.CheckState.PartiallyChecked
    )
    assert panel._latin_stroke2_width_spin.value() == 0
    assert panel._ruby_font_combo.is_inherited()
    assert panel._ruby_font_weight_combo.currentData() == 0
    assert panel._ruby_font_latin_combo.is_inherited()
    assert panel._ruby_font_latin_size_spin.value() == 0
    assert panel._ruby_font_latin_weight_combo.currentData() == 0
    assert panel._ruby_latin_stroke_width_spin.value() == 0
    assert (
        panel._ruby_latin_stroke2_enabled_check.checkState()
        == Qt.CheckState.PartiallyChecked
    )
    assert panel._ruby_latin_stroke2_width_spin.value() == 0

    panel._font_latin_size_spin.setValue(64)
    panel._font_latin_weight_combo.setCurrentIndex(
        panel._font_latin_weight_combo.findData(600)
    )
    panel._latin_stroke_width_spin.setValue(8)
    assert panel.subtitle_style.latin_font_size_px == 64
    assert panel.subtitle_style.latin_font_weight == 600
    assert panel.subtitle_style.latin_stroke_width_px == 8

    panel._font_latin_size_spin.setValue(0)
    panel._font_latin_weight_combo.setCurrentIndex(
        panel._font_latin_weight_combo.findData(0)
    )
    panel._latin_stroke_width_spin.setValue(0)
    assert panel.subtitle_style.latin_font_size_px is None
    assert panel.subtitle_style.latin_font_weight is None
    assert panel.subtitle_style.latin_stroke_width_px is None

    panel._latin_stroke2_enabled_check.setCheckState(Qt.CheckState.Checked)
    assert panel.subtitle_style.latin_stroke2_enabled is True
    panel._latin_stroke2_enabled_check.setCheckState(Qt.CheckState.PartiallyChecked)
    assert panel.subtitle_style.latin_stroke2_enabled is None


def test_new_project_global_font_sizes_are_main_100_and_ruby_45(qapp):
    panel = PropertyPanel()

    panel.set_style(Style())

    assert panel.subtitle_style.font_size_px == 100
    assert panel.subtitle_style.ruby_font_size_px == 45
    assert panel._font_size_spin.value() == 100
    assert panel._ruby_font_size_spin.value() == 45


def test_layout_ruby_and_direction_controls_are_single_row(qapp):
    panel = PropertyPanel()
    panel.setCurrentIndex(1)
    panel.resize(1000, 800)
    panel.show()
    qapp.processEvents()

    assert not panel._ruby_section.isAncestorOf(panel._ruby_font_size_spin)
    ruby_controls = [
        panel._ruby_gap_spin,
        panel._ruby_interval_spin,
        panel._ruby_alignment_combo,
    ]
    assert len({control.geometry().top() for control in ruby_controls}) == 1
    # The vertical box stays hidden unless the project already uses vertical layout.
    assert panel._vertical_check.isHidden()
    direction_controls = [
        panel._line_gap_spin,
        panel._rtl_check,
    ]
    assert len({control.geometry().bottom() for control in direction_controls}) == 1
    assert not any(
        label.text() == "书写方向"
        for label in panel._layout_section.parentWidget().findChildren(QLabel)
    )


def test_property_panel_color_controls_emit_normalized_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._set_color("fill_color", "#123abc")
    panel._set_color("stroke_color", "not-a-color")

    assert emitted[-1].fill_color == "#123ABC"
    assert emitted[-1].stroke_color == "#222222"
    assert emitted[-1].karaoke_colors.after.text.color == "#123ABC"
    assert emitted[-1].karaoke_colors.after.stroke.color == "#222222"
    assert panel._paint_solid_btn.color == "#123ABC"


def test_property_panel_color_controls_preserve_alpha(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._set_color("fill_color", "#80123abc")

    assert emitted[-1].fill_color == "#80123ABC"
    assert emitted[-1].karaoke_colors.after.text.color == "#80123ABC"
    assert panel._paint_solid_btn.color == "#80123ABC"


def test_property_panel_swaps_complete_before_after_color_states(qapp):
    main_colors = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#112233")),
        after=KaraokeColorState(text=PaintFill(color="#AABBCC")),
    )
    ruby_colors = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#334455")),
        after=KaraokeColorState(text=PaintFill(color="#DDEEFF")),
    )
    panel = PropertyPanel()
    panel.set_style(
        Style(
            karaoke_colors=main_colors,
            ruby_colors_follow_main=False,
            ruby_karaoke_colors=ruby_colors,
        )
    )
    panel.resize(520, 900)
    panel.show()
    qapp.processEvents()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    tabs = panel._color_tab_panel
    button = panel._color_state_swap_button
    assert not button.icon().isNull()
    assert button.toolTip() == "交换走字前后配色"
    after_tab = tabs._buttons[("left", "after")]
    before_tab = tabs._buttons[("left", "before")]
    after_origin = after_tab.mapTo(panel._color_section, QPoint(0, 0))
    before_origin = before_tab.mapTo(panel._color_section, QPoint(0, 0))
    assert button.geometry().bottom() < after_origin.y()
    seam_x = (after_origin.x() + after_tab.width() - 1 + before_origin.x()) / 2
    assert button.geometry().center().x() == pytest.approx(seam_x, abs=1)

    panel.resize(900, 900)
    qapp.processEvents()
    after_origin = after_tab.mapTo(panel._color_section, QPoint(0, 0))
    before_origin = before_tab.mapTo(panel._color_section, QPoint(0, 0))
    seam_x = (after_origin.x() + after_tab.width() - 1 + before_origin.x()) / 2
    assert button.geometry().bottom() < after_origin.y()
    assert button.geometry().center().x() == pytest.approx(seam_x, abs=1)

    button.click()

    assert emitted[-1].karaoke_colors == KaraokeColors(
        before=main_colors.after,
        after=main_colors.before,
    )
    assert emitted[-1].ruby_karaoke_colors == ruby_colors
    assert panel._color_state_combo.currentData() == "after"
    assert panel._paint_solid_btn.color == "#112233"

    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    button.click()

    assert emitted[-1].ruby_karaoke_colors == KaraokeColors(
        before=ruby_colors.after,
        after=ruby_colors.before,
    )
    assert emitted[-1].karaoke_colors == KaraokeColors(
        before=main_colors.after,
        after=main_colors.before,
    )
    panel.close()


def test_color_tabs_put_karaoke_state_left_and_subject_right(qapp):
    panel = PropertyPanel()
    panel.resize(520, 900)
    panel.show()
    qapp.processEvents()

    tabs = panel._color_tab_panel
    assert tabs._buttons[("left", "after")].text() == "走字后"
    assert tabs._buttons[("left", "before")].text() == "走字前"
    assert tabs._buttons[("right", "main")].text() == "主文字"
    assert tabs._buttons[("right", "ruby")].text() == "注音"
    assert tabs.current_left() == "after"
    assert tabs.current_right() == "main"

    tabs._buttons[("left", "before")].click()
    tabs._buttons[("right", "ruby")].click()
    qapp.processEvents()

    assert panel._color_state_combo.currentData() == "before"
    assert panel._color_subject_combo.currentData() == "ruby"
    panel.close()


def test_hex_entry_and_screen_pick_record_recent_colors(qapp):
    """手动输入色号（含粘贴）和屏幕取色也按同一规则进入最近颜色。"""
    hex_argb = QColor.NameFormat.HexArgb
    color_controls_module.clear_recent_colors()
    button = ColorButton("#000000")
    picker = ScreenColorPicker()
    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(QColor("#776655"))
    picker._screens = [(QRect(0, 0, 10, 10), image)]
    picked: list[QColor] = []
    picker.colorPicked.connect(picked.append)
    try:
        # 输入过程只预览不记账，焦点离开（输入完成）才记。
        button._begin_color_entry()
        button._color_edit.setText("#80ABCDEF")
        button._apply_live_color_entry()
        assert color_controls_module.recent_colors() == []
        button._finish_color_entry()
        recent = [
            c.name(hex_argb).upper() for c in color_controls_module.recent_colors()
        ]
        assert recent == ["#80ABCDEF"]

        # 回车提交同样记账。
        button._begin_color_entry()
        button._color_edit.setText("#123456")
        button._commit_color_entry()
        recent = [
            c.name(hex_argb).upper() for c in color_controls_module.recent_colors()
        ]
        assert recent == ["#FF123456", "#80ABCDEF"]

        # 取消（Esc）不记账。
        button._begin_color_entry()
        button._color_edit.setText("#654321")
        button._cancel_color_entry()
        recent = [
            c.name(hex_argb).upper() for c in color_controls_module.recent_colors()
        ]
        assert recent == ["#FF123456", "#80ABCDEF"]

        # 粘贴色号记账。
        QApplication.clipboard().setText("#0A0B0C")
        assert button._paste_color_from_clipboard()
        recent = [
            c.name(hex_argb).upper() for c in color_controls_module.recent_colors()
        ]
        assert recent == ["#FF0A0B0C", "#FF123456", "#80ABCDEF"]

        # 屏幕取色（左键确认）记账，右键/取消路径不经过这里。
        event = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(2, 2),
            QPointF(2, 2),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        picker.mousePressEvent(event)
        assert picked == []
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(2, 2),
            QPointF(2, 2),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        picker.mouseReleaseEvent(release)
        assert [c.name(hex_argb).upper() for c in picked] == ["#FF776655"]
        recent = [
            c.name(hex_argb).upper() for c in color_controls_module.recent_colors()
        ]
        assert recent == ["#FF776655", "#FF0A0B0C", "#FF123456", "#80ABCDEF"]
    finally:
        color_controls_module.clear_recent_colors()
        button.deleteLater()


def test_color_dialog_brings_itself_to_front_each_time_it_is_shown(qapp):
    dialog = _ColorDialog(QColor("#4093E9"))
    calls: list[str] = []
    dialog.raise_ = lambda: calls.append("raise")
    dialog.activateWindow = lambda: calls.append("activate")

    dialog.show()
    QTest.qWait(10)

    # 显示时立即抬一次，事件循环起来后再抬一次，避免主窗口随后把桌面
    # 焦点抢回去、调色板留在主窗口后面。
    assert calls.count("raise") >= 2
    assert calls.count("activate") >= 2
    dialog.close()


def test_property_panel_fill_modes_use_compact_svg_icon_buttons(qapp):
    panel = PropertyPanel()
    expected_labels = {
        "solid": "全色",
        "gradient_linear": "渐变",
        "gradient_radial": "径向",
        "split_vertical": "拼色",
        "image": "图像",
        "material": "材质",
    }

    for key, label in expected_labels.items():
        button = panel._fill_mode_pill._buttons[key]
        assert button.text() == ""
        assert not button.icon().isNull()
        assert not button.icon().pixmap(button.iconSize()).isNull()
        assert button.toolTip() == label
        assert button.accessibleName() == label
        assert button.width() == button.height()
        assert button.iconSize().width() < button.width()

    panel._fill_mode_pill._buttons["gradient_linear"].click()
    assert panel._fill_mode_combo.currentData() == "gradient_vertical"
    assert panel._fill_mode_pill.current() == "gradient_linear"
    panel._fill_mode_pill._buttons["gradient_radial"].click()
    assert panel._fill_mode_combo.currentData() == "gradient_radial"
    assert panel._fill_mode_pill.current() == "gradient_radial"


def test_color_fill_modes_keep_a_stable_preferred_width(qapp):
    panel = PropertyPanel()
    panel.show()
    panel.resize(700, 1000)
    panel.setCurrentIndex(0)
    qapp.processEvents()

    widths: list[int] = []
    pair_hints: list[int] = []
    for mode in (
        "solid",
        "gradient_horizontal",
        "gradient_vertical",
        "split_vertical",
        "image",
    ):
        panel._fill_mode_combo.setCurrentIndex(
            panel._fill_mode_combo.findData(mode)
        )
        qapp.processEvents()
        widths.append(panel._color_section.sizeHint().width())
        pair_hints.append(panel._font_color_row.horizontal_width_hint())

    # 横渐变页不应把颜色卡的 preferred width 单独撑大；否则切模式会改变
    # 颜色/字体 pair 的断点与 stretch。
    assert len(set(widths)) == 1
    assert len(set(pair_hints)) == 1

    panel.resize(pair_hints[0] + 80, 1000)
    qapp.processEvents()
    assert panel._font_color_row.width() >= pair_hints[0]
    assert not panel._font_color_row.is_stacked()


def test_property_panel_gradient_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_vertical")
    )
    panel._update_current_fill(start_color="#00AAEE")
    panel._update_current_fill(end_color="#FFCC00")

    fill = emitted[-1].karaoke_colors.after.text
    assert fill.mode == "gradient_vertical"
    assert fill.start_color == "#00AAEE"
    assert fill.end_color == "#FFCC00"
    assert panel._paint_gradient_start_btn.color == "#00AAEE"
    assert panel._paint_gradient_end_btn.color == "#FFCC00"


def test_horizontal_gradient_shared_ruby_progress_switch_defaults_on(qapp, tmp_path):
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    assert panel._current_paint_fill().gradient_space == "glyph"
    assert panel._ruby_horizontal_gradient_with_main_check.isHidden()
    panel._gradient_space_combo.setCurrentIndex(
        panel._gradient_space_combo.findData("line")
    )
    assert not panel._ruby_horizontal_gradient_with_main_check.isHidden()
    assert panel._ruby_horizontal_gradient_with_main_check.isChecked()

    panel._ruby_horizontal_gradient_with_main_check.setChecked(False)
    assert emitted[-1].ruby_horizontal_gradient_with_main is False
    # 把面板手选的整行落盘，再从实际工程文件恢复。
    path = tmp_path / "渐变范围.yurika"
    save_render_project(path, {"style": style_to_dict(emitted[-1])})
    saved_style = load_render_project(path)["style"]
    assert saved_style["karaoke_colors"]["after"]["text"]["gradient_space"] == "line"
    restored = style_from_dict(saved_style, legacy_project=True)
    assert restored.ruby_horizontal_gradient_with_main is False
    assert restored.karaoke_colors.after.text.gradient_space == "line"

    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_vertical")
    )
    assert panel._ruby_horizontal_gradient_with_main_check.isHidden()


def test_property_panel_gradient_stop_editor_emits_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    panel._gradient_editor.add_stop(50, "#808080")
    panel._gradient_stop_position_spin.setValue(60.125)
    panel._gradient_editor.set_selected_color("#336699")

    fill = emitted[-1].karaoke_colors.after.text
    assert fill.mode == "gradient_horizontal"
    assert (60.125, "#336699") in fill.gradient_stops
    # 纯色切入渐变按 legacy 预置起稿（出厂 #FF5A6F → #0055FF）。
    assert fill.start_color == "#FF5A6F"
    assert fill.end_color == "#0055FF"


def test_gradient_stop_json_round_trip_preserves_positions_and_colors():
    stops = [
        (0, "#112233"),
        (40.125, "#804093E9"),
        (40.125, "#AABBCC"),
        (100, "#DDEEFF"),
    ]

    text = pp._gradient_stops_to_json(stops)
    payload = json.loads(text)

    assert payload["format"] == "karaoke-studio/gradient-stops"
    assert payload["version"] == 1
    assert "mode" not in payload
    assert pp._gradient_stops_from_json(text) == stops


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"format": "other", "version": 1, "stops": []}, "无法识别"),
        (
            {
                "format": "karaoke-studio/gradient-stops",
                "version": 2,
                "stops": [],
            },
            "不支持",
        ),
        (
            {
                "format": "karaoke-studio/gradient-stops",
                "version": 1,
                "stops": [
                    {"position": 0, "color": "#FFFFFF"},
                    {"position": 101, "color": "#000000"},
                ],
            },
            "0 到 100",
        ),
        (
            {
                "format": "karaoke-studio/gradient-stops",
                "version": 1,
                "stops": [
                    {"position": 0, "color": "#FFFFFF"},
                    {"position": 100, "color": "not-a-color"},
                ],
            },
            "色号无效",
        ),
    ],
)
def test_gradient_stop_json_rejects_invalid_payload(payload, message):
    with pytest.raises(ValueError, match=message):
        pp._gradient_stops_from_json(json.dumps(payload))


def test_gradient_stop_copy_and_paste_applies_to_current_layer(
    qapp, monkeypatch
):
    panel = PropertyPanel()
    notices = []
    monkeypatch.setattr(pp.InfoBar, "success", lambda **kwargs: notices.append(kwargs))
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    source_stops = [
        (0, "#112233"),
        (37.5, "#804093E9"),
        (100, "#DDEEFF"),
    ]
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_vertical")
    )
    panel._gradient_editor.set_stops(source_stops)
    panel._gradient_copy_btn.click()
    copied = pp._gradient_stops_to_json(source_stops)

    assert QApplication.clipboard().text() == copied
    assert len(notices) == 1
    assert notices[0]["title"] == "复制成功"
    assert notices[0]["content"] == "渐变信息已复制到剪贴板。"
    assert notices[0]["parent"] is panel

    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("stroke2")
    )
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    monkeypatch.setattr(
        pp._GradientStopsPasteDialog,
        "exec",
        lambda _self: pytest.fail("有效渐变信息不应弹窗"),
    )

    panel._gradient_paste_btn.click()

    fill = emitted[-1].karaoke_colors.after.stroke2
    assert notices[-1]["title"] == "粘贴成功"
    assert notices[-1]["content"] == "渐变信息已应用到当前图层。"
    assert fill.mode == "gradient_horizontal"
    assert fill.gradient_stops == source_stops
    assert fill.start_color == "#112233"
    assert fill.end_color == "#DDEEFF"

    assert panel._gradient_copy_btn.accessibleName() == "复制渐变信息"
    assert panel._gradient_paste_btn.accessibleName() == "粘贴渐变信息"


def test_gradient_bar_context_menu_exposes_copy_and_paste(qapp, monkeypatch):
    editor = pp.GradientStopsEditor()
    action_texts: list[str] = []

    def fake_exec(menu, _pos):
        action_texts.extend(action.text() for action in menu.actions())

    monkeypatch.setattr(role_fills_module.RoundMenu, "exec", fake_exec)

    class FakeContextMenuEvent:
        accepted = False

        @staticmethod
        def globalPos():  # noqa: N802 - Qt API shape
            return QPoint(10, 10)

        def accept(self):
            self.accepted = True

    event = FakeContextMenuEvent()
    editor.contextMenuEvent(event)

    assert action_texts == ["复制渐变信息", "粘贴渐变信息…"]
    assert event.accepted


def test_split_bar_copy_and_paste_preserves_hard_color_bands(qapp, monkeypatch):
    panel = PropertyPanel()
    notices = []
    monkeypatch.setattr(pp.InfoBar, "success", lambda **kwargs: notices.append(kwargs))
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    source_stops = [
        (0, "#112233"), (37.5, "#112233"),
        (37.5, "#804093E9"), (100, "#804093E9"),
    ]
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("split_vertical")
    )
    panel._split_editor.set_stops(source_stops)
    panel._split_copy_btn.click()

    assert QApplication.clipboard().text() == pp._gradient_stops_to_json(source_stops)
    assert notices[0]["content"] == "拼色信息已复制到剪贴板。"
    assert panel._split_copy_btn.accessibleName() == "复制拼色信息"
    assert panel._split_paste_btn.accessibleName() == "粘贴拼色信息"
    assert panel._split_editor_layout.getItemPosition(
        panel._split_editor_layout.indexOf(panel._split_actions_row)
    ) == (2, 0, 1, 1)

    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("stroke2")
    )
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("split_vertical")
    )
    monkeypatch.setattr(
        pp._GradientStopsPasteDialog,
        "exec",
        lambda _self: pytest.fail("有效拼色信息不应弹窗"),
    )
    panel._split_paste_btn.click()

    fill = emitted[-1].karaoke_colors.after.stroke2
    assert fill.mode == "split_vertical"
    assert fill.split_stops == source_stops
    assert panel._split_editor._hard_edges is True
    assert notices[-1]["title"] == "粘贴成功"
    assert notices[-1]["content"] == "拼色信息已应用到当前图层。"


@pytest.mark.parametrize(
    ("mode", "button_name", "label"),
    [
        ("gradient_horizontal", "_gradient_paste_btn", "渐变"),
        ("split_vertical", "_split_paste_btn", "拼色"),
    ],
)
def test_color_bar_button_invalid_clipboard_opens_validation_dialog(
    qapp, monkeypatch, mode, button_name, label
):
    panel = PropertyPanel()
    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData(mode))
    warnings = []
    successes = []
    dialogs = []
    monkeypatch.setattr(pp.InfoBar, "warning", lambda **kwargs: warnings.append(kwargs))
    monkeypatch.setattr(pp.InfoBar, "success", lambda **kwargs: successes.append(kwargs))
    monkeypatch.setattr(
        pp._GradientStopsPasteDialog,
        "exec",
        lambda dialog: dialogs.append((dialog.windowTitle(), dialog.apply_button.isEnabled()))
        or QDialog.DialogCode.Rejected,
    )
    QApplication.clipboard().setText("不是 JSON")

    getattr(panel, button_name).click()

    assert dialogs == [(f"粘贴{label}信息", False)]
    assert warnings[0]["title"] == f"无法直接粘贴{label}信息"
    assert "JSON 格式错误" in warnings[0]["content"]
    assert warnings[0]["parent"] is panel
    assert successes == []


def test_split_bar_context_menu_exposes_copy_and_paste(qapp, monkeypatch):
    editor = pp.GradientStopsEditor()
    editor.set_orientation("split_vertical")
    action_texts = []
    monkeypatch.setattr(
        role_fills_module.RoundMenu, "exec",
        lambda menu, _pos: action_texts.extend(action.text() for action in menu.actions()),
    )

    class FakeContextMenuEvent:
        @staticmethod
        def globalPos():  # noqa: N802 - Qt API shape
            return QPoint(10, 10)

        def accept(self):
            pass

    editor.contextMenuEvent(FakeContextMenuEvent())
    assert action_texts == ["复制拼色信息", "粘贴拼色信息…"]


def test_property_panel_gradient_bar_click_adds_stop(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )

    editor = panel._gradient_editor
    editor.resize(240, editor.sizeHint().height())
    point = editor._bar_rect().center()  # noqa: SLF001
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        point,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )

    editor.mousePressEvent(event)

    fill = emitted[-1].karaoke_colors.after.text
    assert any(position == 50 for position, _color in fill.gradient_stops)


def test_property_panel_gradient_endpoint_stops_cannot_be_deleted(qapp):
    panel = PropertyPanel()
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    editor = panel._gradient_editor

    editor._selected = 0  # noqa: SLF001
    editor.delete_selected_stop()
    editor._selected = len(editor._stops) - 1  # noqa: SLF001
    editor.delete_selected_stop()

    assert editor._stops[0][0] == 0  # noqa: SLF001
    assert editor._stops[-1][0] == 100  # noqa: SLF001


def _render_vertical_gradient_stop_editor(qapp):
    editor = pp.GradientStopsEditor()
    editor.set_orientation("gradient_vertical")
    editor.resize(editor.sizeHint())
    editor.set_stops(
        [
            (0, "#F8E599"),
            (25, "#F8E599"),
            (50, "#F8E599"),
            (100, "#EDBD46"),
        ]
    )
    editor._selected = 2  # noqa: SLF001
    editor.show()
    editor.update()
    qapp.processEvents()
    return editor, editor.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)


def test_gradient_stop_markers_are_external_pointers(qapp):
    editor, image = _render_vertical_gradient_stop_editor(qapp)
    del image
    bar = editor._bar_rect()  # noqa: SLF001
    tip = editor._marker_tip(25)  # noqa: SLF001
    marker = editor._marker_polygon(25, selected=False)  # noqa: SLF001

    assert tip.x() > bar.right()
    assert tip.y() == pytest.approx(bar.top() + bar.height() * 0.25)
    assert all(point.x() > bar.right() for point in marker)


def test_selected_gradient_stop_pointer_keeps_size_and_uses_blue_fill(qapp):
    editor, image = _render_vertical_gradient_stop_editor(qapp)
    regular = editor._marker_polygon(50, selected=False)  # noqa: SLF001
    selected = editor._marker_polygon(50, selected=True)  # noqa: SLF001
    center = editor._marker_center(50)  # noqa: SLF001

    fill = image.pixelColor(round(center.x()), round(center.y()))

    assert selected.boundingRect() == regular.boundingRect()
    assert fill == QColor(editor._POINTER_BLUE)  # noqa: SLF001


def test_gradient_stop_pointer_uses_compact_geometry(qapp):
    editor, image = _render_vertical_gradient_stop_editor(qapp)
    del image
    marker = editor._marker_polygon(25, selected=False)  # noqa: SLF001

    assert marker.boundingRect().width() == pytest.approx(24)
    assert marker.boundingRect().height() == pytest.approx(10)


def test_unselected_gradient_stop_pointer_uses_neutral_fill(qapp):
    editor, image = _render_vertical_gradient_stop_editor(qapp)
    center = editor._marker_center(25)  # noqa: SLF001
    fill = image.pixelColor(round(center.x()), round(center.y()))

    assert fill == QColor(pp.palette().input_bg)


def test_gradient_editor_does_not_draw_a_secondary_rail(qapp):
    editor, image = _render_vertical_gradient_stop_editor(qapp)
    old_rail_point = QPoint(round(editor._bar_rect().right() + 19), 95)  # noqa: SLF001
    background_point = QPoint(editor.width() - 2, 95)

    assert image.pixelColor(old_rail_point) == image.pixelColor(background_point)


def test_gradient_and_split_bars_share_pointer_geometry(qapp):
    editor = pp.GradientStopsEditor()
    editor.resize(editor.sizeHint())
    editor.set_orientation("gradient_vertical")
    gradient_pointer = list(editor._marker_polygon(50, selected=True))  # noqa: SLF001
    editor.set_orientation("split_vertical")
    split_pointer = list(editor._marker_polygon(50, selected=True))  # noqa: SLF001

    assert split_pointer == gradient_pointer


def test_horizontal_gradient_pointer_sits_below_bar_and_points_up(qapp):
    editor = pp.GradientStopsEditor()
    editor.resize(editor.sizeHint())
    bar = editor._bar_rect()  # noqa: SLF001
    tip = editor._marker_tip(50)  # noqa: SLF001
    marker = editor._marker_polygon(50, selected=False)  # noqa: SLF001

    assert tip.y() > bar.bottom()
    assert tip.x() == pytest.approx(bar.center().x())
    assert all(point.y() > bar.bottom() for point in marker)


def test_gradient_pointer_tip_selects_existing_stop(qapp):
    editor = pp.GradientStopsEditor()
    editor.resize(editor.sizeHint())
    editor.set_stops([(0, "#FFFFFF"), (50, "#808080"), (100, "#000000")])
    editor._selected = 0  # noqa: SLF001

    editor.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            editor._marker_tip(50),  # noqa: SLF001
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )

    assert editor.selected_stop[0] == 50
    assert len(editor._stops) == 3  # noqa: SLF001


def test_selected_gradient_endpoint_outline_is_not_clipped(qapp):
    editor = pp.GradientStopsEditor()
    editor.set_orientation("gradient_vertical")
    editor.resize(editor.sizeHint())
    editor.show()
    editor.update()
    qapp.processEvents()
    image = editor.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)

    blue_rows = [
        y
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y) == QColor(editor._POINTER_BLUE)  # noqa: SLF001
    ]

    assert blue_rows
    assert min(blue_rows) > 0


def test_property_panel_dragging_endpoint_creates_mergeable_stop(qapp):
    panel = PropertyPanel()
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    editor = panel._gradient_editor
    editor.resize(240, editor.sizeHint().height())

    start = editor._marker_center(0)  # noqa: SLF001
    middle = editor._bar_rect().center()  # noqa: SLF001
    editor.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            start,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    editor.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove,
            middle,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )

    assert [position for position, _color in editor._stops] == [0, 50, 100]  # noqa: SLF001

    editor.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove,
            start,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    editor.mouseReleaseEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            start,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )

    assert [position for position, _color in editor._stops] == [0, 100]  # noqa: SLF001


def test_property_panel_fill_editor_height_follows_current_page(qapp):
    panel = PropertyPanel()

    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_vertical")
    )
    gradient_height = panel._fill_editor_stack.sizeHint().height()
    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData("solid"))
    solid_height = panel._fill_editor_stack.sizeHint().height()

    assert solid_height < gradient_height


def test_vertical_gradient_and_split_use_compact_matching_bar_layout(qapp):
    panel = PropertyPanel()
    panel.resize(900, 800)
    panel.show()
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_vertical")
    )
    qapp.processEvents()
    layout = panel._gradient_editor_layout

    bar_position = layout.getItemPosition(layout.indexOf(panel._gradient_bar_field))
    color_position = layout.getItemPosition(layout.indexOf(panel._gradient_color_field))
    stop_position = layout.getItemPosition(layout.indexOf(panel._gradient_position_field))
    actions_position = layout.getItemPosition(layout.indexOf(panel._gradient_actions_row))
    assert bar_position == (0, 0, 2, 1)
    assert color_position == (0, 1, 1, 1)
    assert stop_position == (1, 1, 1, 1)
    assert actions_position == (2, 0, 1, 1)
    assert panel._gradient_editor.sizeHint().width() == panel._split_editor.sizeHint().width()
    assert panel._gradient_editor._bar_rect().width() == panel._split_editor._bar_rect().width()

    def label_control_gap(field):
        field_layout = field.layout()
        label = field_layout.itemAt(0).widget()
        control = field_layout.itemAt(1).widget()
        return control.geometry().top() - label.geometry().bottom() - 1

    assert label_control_gap(panel._gradient_color_field) == label_control_gap(
        panel._stroke_width_field
    )

    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    bar_position = layout.getItemPosition(layout.indexOf(panel._gradient_bar_field))
    assert bar_position == (0, 0, 1, 2)
    assert layout.getItemPosition(layout.indexOf(panel._gradient_actions_row)) == (1, 0, 1, 2)
    assert layout.getItemPosition(layout.indexOf(panel._gradient_color_field)) == (2, 0, 1, 1)


def test_gradient_and_split_editors_do_not_show_redundant_titles(qapp):
    panel = PropertyPanel()

    assert panel._gradient_bar_field is panel._gradient_editor
    assert panel._split_bar_field is panel._split_editor


def test_solid_fill_editor_does_not_show_color_title(qapp):
    panel = PropertyPanel()

    assert panel._paint_solid_btn.parent().objectName() != "SubtitlePropertyField"


def test_property_panel_split_and_image_fill_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    assert panel._paint_image_scale_spin.minimum() == 1
    assert panel._paint_image_scale_spin.maximum() == 1000

    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData("split_vertical"))
    panel._update_split_stops(
        [(0, "#FFFFFF"), (30, "#FF0000"), (65, "#888888"), (100, "#888888")]
    )

    split = emitted[-1].karaoke_colors.after.text
    assert split.mode == "split_vertical"
    assert split.split_stops == [
        (0, "#FFFFFF"),
        (30, "#FF0000"),
        (65, "#888888"),
        (100, "#888888"),
    ]
    assert split.split_top_color == "#FFFFFF"
    assert split.split_bottom_color == "#888888"
    assert split.split_position_pct == 30

    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData("image"))
    panel._paint_image_path_edit.setText(r"D:\cover.png")
    panel._paint_image_path_edit.editingFinished.emit()
    panel._paint_image_scale_spin.setValue(150)

    image = emitted[-1].karaoke_colors.after.text
    assert image.mode == "image"
    assert image.image_path == r"D:\cover.png"
    assert image.image_scale_pct == 150


def test_split_fill_editor_supports_multiple_hard_color_bands(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("split_vertical")
    )

    editor = panel._split_editor
    assert editor._orientation == "vertical"
    assert editor._hard_edges is True

    panel._update_split_stops(
        [(0, "#FFFFFF"), (30, "#FF0000"), (65, "#888888"), (100, "#888888")]
    )
    editor.add_stop(80, "#123456")

    assert emitted[-1].karaoke_colors.after.text.split_stops == [
        (0, "#FFFFFF"),
        (30, "#FF0000"),
        (65, "#888888"),
        (80, "#123456"),
        (100, "#888888"),
    ]


def test_spin_box_uses_direct_input_without_step_button_overlay(qapp):
    panel = PropertyPanel()
    spin = panel._font_size_spin
    spin.setParent(None)
    spin.setValue(spin.maximum())
    spin.resize(1, spin.height())
    spin.show()
    qapp.processEvents()

    text_width = spin.lineEdit().fontMetrics().horizontalAdvance(
        spin.lineEdit().text()
    )
    assert spin.lineEdit().width() >= text_width
    assert spin.upButton.isHidden()
    assert spin.downButton.isHidden()
    assert not hasattr(spin, "spinFlyout")
    spin.close()
    spin.deleteLater()


def test_style_serialization_preserves_complex_fills_and_schemes(tmp_path):
    image_path = str(tmp_path / "texture.png")
    fill = PaintFill(
        mode="image",
        color="#112233",
        start_color="#112233",
        end_color="#445566",
        gradient_stops=[(0, "#112233"), (40, "#778899"), (100, "#445566")],
        split_top_color="#112233",
        split_bottom_color="#445566",
        split_position_pct=35,
        split_stops=[
            (0, "#112233"),
            (35, "#778899"),
            (70, "#445566"),
            (100, "#445566"),
        ],
        image_path=image_path,
        image_scale_pct=175,
    )
    scheme = SubtitleStyleScheme(
        font_size_px=88,
        letter_spacing_px=5,
        space_width_percent=40,
        allow_biting=True,
        fill_color="#112233",
        karaoke_colors=KaraokeColors(after=KaraokeColorState(text=fill)),
    )
    style = Style(
        letter_spacing_px=3,
        space_width_percent=25,
        allow_biting=True,
        entry_anim="utopia",
        entry_lead_ms=500,
        exit_anim="char_fade",
        exit_fade_ms=700,
        line_protect_ms=450,
        entry_anim_protect_ms=600,
        exit_anim_protect_ms=140,
        lit_enabled=True,
        lit_style="square",
        lit_number=2,
        lit_size=40,
        lit_offset_x=80,
        lit_offset_y=70,
        lit_tracking=12,
        lit_fill_color="#222222",
        lit_stroke_color="#FFFFFF",
        lit_stroke_width=4,
        lit_stroke_soften=2,
        lit_opacity_pct=75,
        lit_edge_brightness_pct=60,
        lit_shadow=True,
        lit_time_offset_ms=-250,
        lit_waiting_time_ms=100,
        lit_transition_mode="fade",
        lit_transition_ratio_pct=25,
        lit_transition_angle_deg=-30,
        lit_transition_distance=16,
        signals_duration_ms=1500,
        volume_size=54,
        volume_offset_x=8,
        volume_offset_y=-6,
        volume_column_width=9,
        volume_column_count=6,
        volume_column_spacing=2,
        volume_align=2,
        volume_ratio=5.0,
        volume_fill_color="#101112",
        volume_stroke_color="#131415",
        volume_overlay_fill_color="#161718",
        volume_overlay_stroke_color="#191A1B",
        volume_flash_times=4,
        volume_flash_duration_ratio=0.5,
        volume_transition_ratio_pct=44,
        singer_style_overrides={2: scheme},
        custom_style_schemes={"图像方案": scheme},
    )

    restored = style_from_dict(style_to_dict(style))

    assert restored.letter_spacing_px == 3
    assert restored.space_width_percent == 25
    assert restored.allow_biting is True
    assert restored.singer_style_overrides[2].letter_spacing_px == 5
    assert restored.singer_style_overrides[2].space_width_percent == 40
    assert restored.singer_style_overrides[2].allow_biting is True
    assert restored.entry_anim == "utopia"
    assert restored.exit_anim == "char_fade"
    assert restored.line_protect_ms == 450
    assert restored.entry_anim_protect_ms == 600
    assert restored.exit_anim_protect_ms == 140
    assert restored.lit_enabled is True
    assert restored.lit_style == "square"
    assert restored.lit_number == 2
    assert restored.lit_size == 40
    assert restored.lit_offset_x == 80
    assert restored.lit_offset_y == 70
    assert restored.lit_tracking == 12
    assert restored.lit_fill_color == "#222222"
    assert restored.lit_stroke_color == "#FFFFFF"
    assert restored.lit_stroke_width == 4
    assert restored.lit_stroke_soften == 2
    assert restored.lit_opacity_pct == 75
    assert restored.lit_edge_brightness_pct == 60
    assert restored.lit_shadow is True
    assert restored.lit_time_offset_ms == -250
    assert restored.lit_waiting_time_ms == 100
    assert restored.lit_transition_mode == "fade"
    assert restored.lit_transition_ratio_pct == 25
    assert restored.lit_transition_angle_deg == -30
    assert restored.lit_transition_distance == 16
    assert restored.signals_duration_ms == 1500
    assert restored.volume_size == 54
    assert restored.volume_offset_x == 8
    assert restored.volume_offset_y == -6
    assert restored.volume_column_width == 9
    assert restored.volume_column_count == 6
    assert restored.volume_column_spacing == 2
    assert restored.volume_align == 2
    assert restored.volume_ratio == 5.0
    assert restored.volume_fill_color == "#101112"
    assert restored.volume_stroke_color == "#131415"
    assert restored.volume_overlay_fill_color == "#161718"
    assert restored.volume_overlay_stroke_color == "#191A1B"
    assert restored.volume_flash_times == 4
    assert restored.volume_flash_duration_ratio == 0.5
    assert restored.volume_transition_ratio_pct == 44
    assert restored.singer_style_overrides[2].karaoke_colors.after.text.image_path == image_path
    assert restored.singer_style_overrides[2].karaoke_colors.after.text.image_scale_pct == 175
    assert restored.singer_style_overrides[2].karaoke_colors.after.text.split_stops == [
        (0, "#112233"),
        (35, "#778899"),
        (70, "#445566"),
        (100, "#445566"),
    ]
    assert restored.custom_style_schemes["图像方案"].karaoke_colors.after.text.mode == "image"


def test_legacy_two_color_split_fill_is_upgraded_to_hard_stops():
    fill = paint_fill_from_dict(
        {
            "mode": "split_vertical",
            "split_top_color": "#FFFFFF",
            "split_bottom_color": "#777777",
            "split_position_pct": 35,
        }
    )

    assert fill.split_stops == [
        (0, "#FFFFFF"),
        (35, "#777777"),
        (100, "#777777"),
    ]


def test_paint_fill_preserves_fractional_and_duplicate_gradient_stops():
    fill = paint_fill_from_dict(
        {
            "mode": "gradient_vertical",
            "gradient_stops": [
                (0, "#FFFFFF"),
                (33.3333, "#FF0000"),
                (33.3333, "#0000FF"),
                (100, "#000000"),
            ],
        }
    )

    assert fill.gradient_stops == [
        (0, "#FFFFFF"),
        (33.3333, "#FF0000"),
        (33.3333, "#0000FF"),
        (100, "#000000"),
    ]


def test_property_panel_decoration_controls_visibility_and_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    assert panel._decoration_type_field.isHidden()
    assert not panel._stroke_width_field.isHidden()
    assert not panel._stroke2_width_field.isHidden()
    assert panel._font_section.isAncestorOf(panel._stroke_width_field)
    assert panel._font_section.isAncestorOf(panel._stroke2_width_field)

    panel._color_layer_combo.setCurrentIndex(panel._color_layer_combo.findData("shadow"))
    assert not panel._decoration_type_field.isHidden()
    assert not panel._stroke_width_field.isHidden()
    assert not panel._stroke2_width_field.isHidden()
    assert not panel._shadow_x_field.isHidden()
    assert not panel._shadow_y_field.isHidden()

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("glow")
    )
    panel._color_layer_combo.setCurrentIndex(panel._color_layer_combo.findData("glow"))
    assert emitted[-1].decoration_kind == "glow"
    assert panel._shadow_x_field.isHidden()
    assert panel._shadow_y_field.isHidden()
    # 两张走字卡片都同时保留“走字前发光/走字后发光”两个控件。
    assert not panel._glow_radius_field.isHidden()
    assert not panel._glow_after_radius_field.isHidden()
    assert not panel._glow_controls_row.isHidden()
    glow_layout = panel._glow_controls_row.layout()
    assert [glow_layout.itemAt(index).widget() for index in range(3)] == [
        panel._glow_radius_field,
        panel._glow_after_radius_field,
        panel._glow_concentration_field,
    ]

    panel._glow_radius_spin.setValue(28)
    assert emitted[-1].glow_radius_px == 10
    assert emitted[-1].glow_before_radius_px == 28
    assert emitted[-1].glow_after_radius_px == 10

    panel._glow_after_radius_spin.setValue(16)
    assert emitted[-1].glow_before_radius_px == 28
    assert emitted[-1].glow_after_radius_px == 16

    panel._glow_radius_spin.setValue(0)
    assert emitted[-1].glow_before_radius_px == 0
    assert emitted[-1].glow_after_radius_px == 16

    panel._glow_after_radius_spin.setValue(0)
    assert emitted[-1].glow_before_radius_px == 0
    assert emitted[-1].glow_after_radius_px == 0

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("none")
    )
    assert emitted[-1].decoration_kind == "none"
    assert panel._shadow_x_field.isHidden()
    assert panel._shadow_y_field.isHidden()
    assert panel._glow_radius_field.isHidden()
    assert panel._glow_after_radius_field.isHidden()
    assert panel._glow_controls_row.isHidden()

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("shadow")
    )
    panel._color_layer_combo.setCurrentIndex(panel._color_layer_combo.findData("shadow"))
    assert emitted[-1].decoration_kind == "shadow"
    assert not panel._shadow_x_field.isHidden()
    assert not panel._shadow_y_field.isHidden()
    assert panel._glow_radius_field.isHidden()
    assert panel._glow_after_radius_field.isHidden()
    assert panel._glow_controls_row.isHidden()


def test_title_scheme_opens_on_before_color_state(qapp):
    """标题渲染固定取走字前快照，打开标题方案时颜色页也应停在走字前。"""
    panel = PropertyPanel()
    panel.set_style(Style())
    panel.set_current_scheme_key("custom:标题")
    assert panel._color_state_combo.currentData() == "before"


def test_decoration_sync_defaults_on_and_routes_before_edits_to_after(qapp):
    """新工程默认同步：任一侧编辑装饰类型/浓度/阴影都写前后两侧。"""
    panel = PropertyPanel()
    panel.set_style(Style(decoration_kind="glow"))
    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("shadow")
    )
    panel._color_state_combo.setCurrentIndex(
        panel._color_state_combo.findData("before")
    )
    assert panel._decoration_sync_check.isChecked()

    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("shadow")
    )
    assert emitted[-1].decoration_kind == "shadow"
    assert emitted[-1].decoration_kind_before == "shadow"

    panel._shadow_x_spin.setValue(11)
    assert emitted[-1].shadow_offset_x == 11
    assert emitted[-1].shadow_before_offset_x == 11

    panel._glow_concentration_combo.setCurrentIndex(
        panel._glow_concentration_combo.findData(2)
    )
    assert emitted[-1].glow_concentration_level == 2
    assert emitted[-1].glow_before_concentration_level == 2

    # 同步不绑定发光宽度：两个宽度控件始终各改各的。
    panel._glow_after_radius_spin.setValue(21)
    assert emitted[-1].glow_after_radius_px == 21
    assert emitted[-1].glow_before_radius_px == 10
    panel._glow_radius_spin.setValue(6)
    assert emitted[-1].glow_before_radius_px == 6
    assert emitted[-1].glow_after_radius_px == 21


def test_enabling_decoration_sync_copies_before_values_to_after(qapp):
    """打开同步时以走字前为源：类型/浓度/阴影全部复制到走字后。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            decoration_before_sync=False,
            decoration_kind="glow",
            decoration_kind_before="shadow",
            glow_concentration_level=2,
            glow_before_concentration_level=-1,
            shadow_offset_x=7,
            shadow_offset_y=8,
            shadow_before_offset_x=-3,
            shadow_before_offset_y=4,
            glow_before_radius_px=9,
            glow_after_radius_px=13,
        )
    )
    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("shadow")
    )
    panel._color_state_combo.setCurrentIndex(
        panel._color_state_combo.findData("before")
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._decoration_sync_check.setChecked(True)
    style = emitted[-1]
    assert style.decoration_before_sync is True
    assert style.decoration_kind == "shadow"
    assert style.decoration_kind_before == "shadow"
    assert style.glow_concentration_level == -1
    assert style.glow_before_concentration_level == -1
    assert style.shadow_offset_x == -3
    assert style.shadow_before_offset_x == -3
    assert style.shadow_offset_y == 4
    assert style.shadow_before_offset_y == 4
    # 发光宽度不参与同步。
    assert style.glow_before_radius_px == 9
    assert style.glow_after_radius_px == 13


def test_decoration_sync_off_keeps_before_slots_independent(qapp):
    """关闭同步后，四张卡各自写入走字前/后槽，互不覆盖。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            decoration_kind="glow",
            decoration_before_sync=True,
            glow_before_radius_px=8,
            glow_after_radius_px=12,
        )
    )
    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("shadow")
    )
    panel._color_state_combo.setCurrentIndex(
        panel._color_state_combo.findData("before")
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._decoration_sync_check.setChecked(False)
    assert emitted[-1].decoration_before_sync is False
    # 物化当前生效值，外观不跳变。
    assert emitted[-1].decoration_kind_before == "glow"
    assert emitted[-1].glow_before_concentration_level == 0
    assert emitted[-1].shadow_before_offset_x == 5
    assert emitted[-1].shadow_before_offset_y == 5

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("shadow")
    )
    assert emitted[-1].decoration_kind_before == "shadow"
    assert emitted[-1].decoration_kind == "glow"

    panel._shadow_x_spin.setValue(-7)
    assert emitted[-1].shadow_before_offset_x == -7
    assert emitted[-1].shadow_offset_x == 5

    panel._glow_concentration_combo.setCurrentIndex(
        panel._glow_concentration_combo.findData(-1)
    )
    assert emitted[-1].glow_before_concentration_level == -1
    assert emitted[-1].glow_concentration_level == 0


def test_legacy_project_loads_with_decoration_sync_off():
    """旧工程没有同步开关：默认不同步，但走字前槽位仍跟随走字后。"""
    payload = style_to_dict(Style())
    payload.pop("decoration_before_sync", None)
    payload.pop("decoration_kind_before", None)
    payload.pop("glow_before_concentration_level", None)
    payload.pop("shadow_before_offset_x", None)
    payload.pop("shadow_before_offset_y", None)

    legacy = style_from_dict(payload, legacy_project=True)
    assert legacy.decoration_before_sync is False
    assert legacy.decoration_kind_before is None

    fresh = style_from_dict(payload)
    assert fresh.decoration_before_sync is True


def test_zero_glow_width_resolves_to_no_decoration():
    style = Style(
        decoration_kind="glow",
        glow_before_radius_px=0,
        glow_after_radius_px=0,
        decoration_before_sync=False,
    )
    assert decoration_kind_for_state(style, after=False) == "none"
    assert decoration_kind_for_state(style, after=True) == "none"
    assert decoration_kind_for_state(
        replace(style, glow_after_radius_px=9), after=True
    ) == "glow"


def test_before_and_after_decoration_resolve_independently():
    style = Style(
        decoration_kind="glow",
        decoration_kind_before="shadow",
        decoration_before_sync=False,
        shadow_offset_x=7,
        shadow_before_offset_x=-3,
        shadow_before_offset_y=9,
        glow_before_concentration_level=-1,
        glow_concentration_level=2,
    )
    assert decoration_kind_for_state(style, after=False) == "shadow"
    assert decoration_kind_for_state(style, after=True) == "glow"
    assert shadow_offset_x(style, after=False) == -3
    assert shadow_offset_y(style, after=False) == 9
    assert shadow_offset_x(style, after=True) == 7
    assert glow_concentration_level(style, after=False) == -1
    assert glow_concentration_level(style, after=True) == 2


def test_ruby_before_decoration_is_independent_when_sync_off(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            decoration_before_sync=False,
            decoration_kind="shadow",
            ruby_colors_follow_main=False,
            ruby_decoration_kind="glow",
            ruby_glow_before_radius_px=4,
            ruby_glow_after_radius_px=9,
            ruby_glow_concentration_level=1,
            ruby_glow_before_concentration_level=2,
        )
    )
    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("shadow")
    )
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    panel._color_state_combo.setCurrentIndex(
        panel._color_state_combo.findData("before")
    )
    assert panel._decoration_type_combo.currentData() == "glow"
    assert panel._glow_radius_spin.value() == 4
    assert panel._glow_after_radius_spin.value() == 9
    assert panel._glow_concentration_combo.currentData() == 2

    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("none")
    )
    assert emitted[-1].ruby_decoration_kind_before == "none"
    assert emitted[-1].ruby_decoration_kind == "glow"
    assert emitted[-1].ruby_colors_follow_main is False


def test_property_panel_glow_concentration_routes_by_color_subject(qapp):
    """主文字主体编辑浓度：跟随中注音同步清槽；注音主体编辑：独立写槽。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            ruby_decoration_kind="shadow",
            ruby_glow_concentration_level=2,
        )
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("shadow")
    )
    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("glow")
    )
    assert emitted[-1].ruby_decoration_kind is None

    assert not panel._glow_concentration_field.isHidden()
    assert panel._glow_concentration_combo.currentData() == 0

    panel._glow_concentration_combo.setCurrentIndex(
        panel._glow_concentration_combo.findData(-1)
    )
    assert emitted[-1].glow_concentration_level == -1
    assert emitted[-1].glow_before_radius_px == 10
    assert emitted[-1].glow_after_radius_px == 10
    assert emitted[-1].ruby_glow_concentration_level is None

    panel._glow_concentration_combo.setCurrentIndex(
        panel._glow_concentration_combo.findData(2)
    )
    assert emitted[-1].glow_concentration_level == 2
    assert emitted[-1].ruby_glow_concentration_level is None

    # 切到注音主体：跟随中显示主文字的生效浓度。
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    assert panel._glow_concentration_combo.currentData() == 2

    # 注音主体下编辑 = 退出跟随 + 写注音自己的槽位；主文字不再被改写。
    panel._glow_concentration_combo.setCurrentIndex(
        panel._glow_concentration_combo.findData(1)
    )
    assert emitted[-1].ruby_colors_follow_main is False
    assert emitted[-1].ruby_glow_concentration_level == 1
    assert emitted[-1].glow_concentration_level == 2

    # 应用主文字配色只动颜色矩阵，装饰槽保持独立值。
    panel._apply_main_colors_to_ruby()
    assert emitted[-1].ruby_glow_concentration_level == 1

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("shadow")
    )
    assert emitted[-1].ruby_decoration_kind == "shadow"
    assert panel._glow_concentration_field.isHidden()


@pytest.mark.parametrize("skia", [False, True])
def test_property_panel_glow_strength_is_skia_only(qapp, monkeypatch, skia):
    """发光强度只在 Skia 后端显示；编辑写主文字槽位，注音主体下也不分流。"""
    monkeypatch.setattr(pp, "skia_requested", lambda: skia)
    panel = PropertyPanel()
    panel.set_style(Style(decoration_kind="glow", decoration_kind_before="glow"))
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._color_layer_combo.setCurrentIndex(
        panel._color_layer_combo.findData("glow")
    )
    assert not panel._glow_concentration_field.isHidden()
    assert panel._glow_strength_field.isHidden() is (not skia)
    assert panel._glow_strength_spin.value() == 1.0
    assert panel._glow_strength_spin.text().startswith("×")
    assert panel._glow_strength_spin.maximum() == 10.0
    assert panel._glow_strength_spin.minimum() == 0.0
    # 导出页「使用 Skia 后端」开关在运行中切换，面板跟随显示/隐藏。
    panel.set_skia_backend_enabled(not skia)
    assert panel._glow_strength_field.isHidden() is skia
    panel.set_skia_backend_enabled(skia)
    assert panel._glow_strength_field.isHidden() is (not skia)

    panel._glow_strength_spin.setValue(2.5)
    assert emitted[-1].glow_strength == 2.5

    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    assert panel._glow_strength_spin.value() == 2.5
    panel._glow_strength_spin.setValue(0.3)
    assert emitted[-1].glow_strength == 0.3
    assert emitted[-1].ruby_colors_follow_main is not False

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("shadow")
    )
    assert panel._glow_strength_field.isHidden()


def test_glow_strength_round_trips_and_clamps():
    from krok_helper.subtitle_render.domain.models import (
        normalize_glow_strength,
        style_from_dict,
        style_to_dict,
        subtitle_style_scheme_from_dict,
    )

    assert Style().glow_strength == 1.0
    assert normalize_glow_strength(-1) == 0.0
    assert normalize_glow_strength(25) == 10.0
    assert normalize_glow_strength("bad") == 1.0
    assert normalize_glow_strength(float("nan")) == 1.0
    assert normalize_glow_strength(2.3456) == 2.35
    payload = style_to_dict(Style(glow_strength=3.5))
    assert style_from_dict(payload).glow_strength == 3.5
    # 旧工程没有这个键：回落默认 ×1.0，与 D2D/旧画面一致。
    payload.pop("glow_strength")
    assert style_from_dict(payload).glow_strength == 1.0
    assert subtitle_style_scheme_from_dict({}).glow_strength is None
    assert subtitle_style_scheme_from_dict({"glow_strength": 40}).glow_strength == 10.0


def test_property_panel_ruby_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._ruby_font_size_spin.setValue(34)
    panel._ruby_gap_spin.setValue(11)

    assert emitted[-1].ruby_font_size_px == 34
    assert emitted[-1].ruby_font_follow_main is False
    assert emitted[-1].ruby_gap_px == 11


def test_property_panel_ruby_section_has_no_color_controls(qapp):
    panel = PropertyPanel()

    assert not hasattr(panel, "_ruby_color_btn")
    assert not hasattr(panel, "_ruby_color_hint")


def test_property_panel_layout_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._line_margin_spin.setValue(123)
    panel._line_gap_spin.setValue(70)
    panel._horizontal_margin_spin.setValue(31)

    panel._rtl_check.setChecked(True)
    panel._vertical_check.setChecked(True)

    assert emitted[-1].dual_line_layout is True
    assert emitted[-1].right_to_left is True
    assert emitted[-1].vertical is True
    assert emitted[-1].line_horizontal_layout == "asymmetric"
    assert emitted[-1].line_y_margin_px == 123
    assert emitted[-1].line_gap_px == 70
    assert emitted[-1].horizontal_margin_px == 31
    # 旧字段镜像跟随（native 后端序列化兼容）
    assert emitted[-1].upper_line_left_margin_px == 31
    assert emitted[-1].lower_line_right_margin_px == 31


def test_property_panel_preserves_high_resolution_n3_layout_values(qapp):
    panel = PropertyPanel()
    style = Style(
        line_y_margin_px=1_010,
        line_gap_px=-620,
        horizontal_margin_px=1_234,
        letter_spacing_px=-240,
        ruby_interval_px=300,
        ruby_gap_px=-180,
    )

    panel.set_style(style)

    assert panel._line_margin_spin.value() == 1_010
    assert panel._line_gap_spin.value() == -620
    assert panel._horizontal_margin_spin.value() == 1_234
    assert panel._letter_spacing_spin.value() == -240
    assert panel._ruby_interval_spin.value() == 300
    assert panel._ruby_gap_spin.value() == -180


def test_property_panel_accepts_negative_layout_margins(qapp):
    panel = PropertyPanel()

    panel._line_margin_spin.setValue(-123)
    panel._horizontal_margin_spin.setValue(-234)

    assert panel._line_margin_spin.value() == -123
    assert panel._horizontal_margin_spin.value() == -234
    assert panel._style.line_y_margin_px == -123
    assert panel._style.horizontal_margin_px == -234


def test_property_panel_line_layout_directly_controls_rows(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    assert panel._current_layout_alignments() == ["left", "right"]
    panel._on_line_alignment_changed(0, "center")

    assert emitted[-1].line_alignments == ["center", "right"]
    assert emitted[-1].dual_line_layout is True
    assert emitted[-1].line_horizontal_layout == "asymmetric"

    panel._on_add_line_alignment()
    assert len(emitted[-1].line_alignments) == 3
    panel._on_remove_line_alignment(0)
    assert len(emitted[-1].line_alignments) == 2


def test_property_panel_legacy_layout_modes_project_into_line_list(qapp):
    """旧模式只用于导入投影；用户一旦编辑行列表就归一化为新逻辑。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            dual_line_layout=False,
            line_horizontal_layout="per_row",
            row1_align="center",
        )
    )
    assert panel._current_layout_alignments() == ["center"]
    assert not panel._line_alignments_box.isHidden()

    panel._on_line_alignment_changed(0, "right")
    assert panel.subtitle_style.line_alignments == ["right"]
    assert panel.subtitle_style.dual_line_layout is True
    assert panel.subtitle_style.line_horizontal_layout == "asymmetric"


def test_property_panel_viewport_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._viewport_align_combo.setCurrentIndex(
        panel._viewport_align_combo.findData("top_left")
    )
    panel._viewport_x_spin.setValue(-80)
    panel._viewport_y_spin.setValue(45)
    panel._viewport_scale_spin.setValue(120)
    panel._viewport_rotation_spin.setValue(15)

    assert emitted[-1].viewport_align == "top_left"
    assert emitted[-1].viewport_offset_x == -80
    assert emitted[-1].viewport_offset_y == 45
    assert emitted[-1].viewport_scale_pct == 120
    assert emitted[-1].viewport_rotation_deg == 15


def test_property_panel_timing_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._line_lead_spin.setValue(1500)
    panel._line_tail_spin.setValue(1200)
    panel._line_offset_spin.setValue(-250)
    panel._section_gap_spin.setValue(6000)
    panel._section_ending_combo.setCurrentIndex(
        panel._section_ending_combo.findData("clear")
    )
    panel._sync_entry_check.setChecked(True)
    panel._sync_ending_check.setChecked(True)
    panel._allow_animation_overlap_check.setChecked(True)
    panel._auto_fill_section_time_check.setChecked(False)
    panel._sync_each_page_check.setChecked(True)
    panel._ruby_main_reading_units_check.setChecked(True)

    assert emitted[-1].line_lead_in_ms == 1500
    assert emitted[-1].line_tail_ms == 1200
    assert emitted[-1].timing_offset_ms == -250
    assert emitted[-1].section_gap_ms == 6000
    assert emitted[-1].section_ending_mode == "clear"
    assert emitted[-1].sync_entry is True
    assert emitted[-1].sync_ending is True
    assert emitted[-1].allow_entry_exit_animation_overlap is True
    assert emitted[-1].auto_fill_section_time is False
    assert emitted[-1].sync_each_page is True
    assert emitted[-1].ruby_main_progress_mode == "reading_units"


def test_ruby_main_progress_mode_round_trips_and_rejects_unknown_values():
    restored = style_from_dict(
        style_to_dict(Style(ruby_main_progress_mode="reading_units"))
    )

    assert restored.ruby_main_progress_mode == "reading_units"
    assert (
        style_from_dict({"ruby_main_progress_mode": "unknown"}).ruby_main_progress_mode
        == "checkpoint_segments"
    )
    assert (
        style_from_dict({"ruby_main_progress_mode": []}).ruby_main_progress_mode
        == "checkpoint_segments"
    )


def test_karaoke_animation_round_trips_and_rejects_unknown_values():
    assert (
        style_from_dict(style_to_dict(Style(karaoke_anim="utopia"))).karaoke_anim
        == "utopia"
    )
    # 出厂预设（74f5c7b）默认走字动画为 utopia；缺省与非法值都落回默认。
    assert style_from_dict({}).karaoke_anim == "utopia"
    assert style_from_dict({"karaoke_anim": "unknown"}).karaoke_anim == "utopia"
    restored = style_from_dict(
        style_to_dict(
            Style(karaoke_anim="no_wipe", reverse_karaoke_anim="no_wipe")
        )
    )
    assert restored.karaoke_anim == "no_wipe"
    assert restored.reverse_karaoke_anim == "no_wipe"


def test_property_panel_animation_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    assert [
        panel._karaoke_anim_combo.itemText(index)
        for index in range(panel._karaoke_anim_combo.count())
    ] == ["无", "无 Wipe", "utopia", "整字放大"]
    assert [
        panel._reverse_karaoke_anim_combo.itemText(index)
        for index in range(panel._reverse_karaoke_anim_combo.count())
    ] == [
        "跟随唱字特效", "Wipe", "无 Wipe", "Utopia", "整字放大"
    ]
    # 扫字线是独立总开关：关闭时参数灰显。
    assert not panel._scanline_mode_combo.isEnabled()
    assert not panel._scanline_width_spin.isEnabled()
    panel._scanline_enabled_switch.setChecked(True)
    assert emitted[-1].scanline_enabled is True
    assert panel._scanline_mode_combo.isEnabled()
    assert panel._scanline_width_spin.isEnabled()
    assert panel._scanline_mode_combo.currentData() == "color"
    assert not panel._scanline_color_btn.isHidden()
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("default")
    )
    assert emitted[-1].scanline_mode == "default"
    assert panel._scanline_color_btn.isHidden()
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("color")
    )
    assert emitted[-1].scanline_mode == "color"
    assert panel._scanline_color_btn.isEnabled()
    assert not panel._scanline_color_btn.isHidden()
    assert panel._scanline_brightness_spin.isHidden()
    assert panel._scanline_glow_spin.isEnabled()
    panel._scanline_width_spin.setValue(42)
    assert emitted[-1].scanline_width_px == 42
    panel._scanline_glow_spin.setValue(11)
    assert emitted[-1].scanline_glow_px == 11
    # 底色发光模式：隐藏颜色、显示亮度提升。
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("brighten")
    )
    assert emitted[-1].scanline_mode == "brighten"
    assert panel._scanline_color_btn.isHidden()
    assert not panel._scanline_brightness_spin.isHidden()
    assert panel._scanline_brightness_spin.isEnabled()
    panel._scanline_brightness_spin.setValue(80)
    assert emitted[-1].scanline_brightness_pct == 80
    # 选色：调色板确认后模型与按钮同步更新（不在方案/指示灯再同步集合，
    # 需要显式回显，否则宿主回流 set_style 走等值快路径按钮一直是旧色）。
    panel._set_color("scanline_color", "#123456")
    assert emitted[-1].scanline_color == "#123456"
    assert panel._scanline_color_btn.color == "#123456"
    # 切回单独颜色：颜色回来、亮度隐藏。
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("color")
    )
    assert not panel._scanline_color_btn.isHidden()
    assert panel._scanline_brightness_spin.isHidden()
    # 三态应用范围：仅正向 / 仅反向 / 全部。
    scope_item = panel._scanline_scope_pill.widget("reverse")
    QTest.mouseClick(scope_item, Qt.MouseButton.LeftButton, pos=QPoint(scope_item.width() // 2, 1))
    assert emitted[-1].scanline_forward_enabled is False
    assert emitted[-1].scanline_reverse_enabled is True
    scope_item = panel._scanline_scope_pill.widget("both")
    QTest.mouseClick(scope_item, Qt.MouseButton.LeftButton,
                     pos=QPoint(scope_item.width() // 2, scope_item.height() - 2))
    assert emitted[-1].scanline_forward_enabled is True
    assert emitted[-1].scanline_reverse_enabled is True
    panel._reverse_karaoke_anim_combo.setCurrentIndex(
        panel._reverse_karaoke_anim_combo.findData("utopia")
    )
    assert emitted[-1].reverse_karaoke_anim == "utopia"
    assert panel._scanline_width_spin.isEnabled()
    # 粒子设置对象药丸：切到扫字线后颜色/尺寸/数量编辑扫字线独立字段。
    assert panel._fx_target_pill.currentRouteKey() == "sing"
    target_item = panel._fx_target_pill.widget("scanline")
    QTest.mouseClick(target_item, Qt.MouseButton.LeftButton,
                     pos=QPoint(target_item.width() // 2, target_item.height() - 2))
    assert panel._fx_particle_mode_combo.currentData() == "theme"
    assert panel._fx_count_spin.isEnabled()
    assert panel._scanline_effect_combo.currentData() == "none"
    assert panel._scanline_shape_combo.currentData() == "band"
    panel._scanline_effect_combo.setCurrentIndex(
        panel._scanline_effect_combo.findData("snow")
    )
    assert emitted[-1].scanline_effect == "snow"
    panel._fx_size_spin.setValue(55)
    assert emitted[-1].scanline_effect_size_pct == 55
    panel._fx_count_spin.setValue(16)
    assert emitted[-1].scanline_effect_count == 16
    # 扫字线形态：普通高亮 → 烈焰棒/水泡；形态与扫字线粒子特效互不干扰。
    panel._scanline_shape_combo.setCurrentIndex(
        panel._scanline_shape_combo.findData("flame")
    )
    assert emitted[-1].scanline_shape == "flame"
    assert panel._scanline_effect_combo.isEnabled()
    # 外部灌入样式：档位/数值/形态回显。
    panel.set_style(
        Style(
            karaoke_anim="scanline",
            scanline_effect="snow",
            scanline_effect_size_pct=40,
            scanline_effect_count=6,
            scanline_shape="bubble",
            scanline_effect_color_mode="color",
            scanline_effect_color="#123456",
        )
    )
    assert panel._scanline_effect_combo.currentData() == "snow"
    assert panel._scanline_shape_combo.currentData() == "bubble"
    assert panel._scanline_effect_combo.isEnabled()
    assert panel._fx_size_spin.value() == 40
    assert panel._fx_count_spin.value() == 6
    assert panel._fx_particle_mode_combo.currentData() == "color"
    assert panel._fx_color_btn.color == "#123456"
    panel.set_style(Style(karaoke_anim="scanline", scanline_effect="none"))
    assert panel._scanline_effect_combo.currentData() == "none"
    assert panel._scanline_effect_combo.isEnabled()
    # 回显：外部灌入样式后参数仍激活、值跟随、可见性按模式同步。
    panel.set_style(
        Style(
            karaoke_anim="utopia",
            scanline_enabled=True,
            scanline_width_px=30,
        )
    )
    assert panel._karaoke_anim_combo.currentData() == "utopia"
    assert panel._scanline_width_spin.isEnabled()
    assert panel._scanline_width_spin.value() == 30
    assert not panel._scanline_color_btn.isHidden()
    assert panel._scanline_brightness_spin.isHidden()
    panel.set_style(Style(karaoke_anim="scanline", scanline_mode="brighten"))
    assert panel._scanline_color_btn.isHidden()
    assert not panel._scanline_brightness_spin.isHidden()
    # 复用配色方案：第三列换成来源下拉；无引用时切入自动补第一个
    # 角色。「全局默认」（保留键）与「标题」方案恒在前列。
    panel.set_roles(["主唱", "和声"])
    panel.set_style(
        Style(
            karaoke_anim="scanline",
            scanline_mode="color",
            custom_style_schemes={
                "主唱": SubtitleStyleScheme(),
                "和声": SubtitleStyleScheme(),
            },
        )
    )
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("role")
    )
    assert emitted[-1].scanline_mode == "role"
    assert emitted[-1].scanline_role_name == "主唱"
    assert panel._scanline_color_btn.isHidden()
    assert panel._scanline_brightness_spin.isHidden()
    assert not panel._scanline_role_combo.isHidden()
    assert panel._scanline_role_combo.isEnabled()
    assert [
        panel._scanline_role_combo.itemData(index)
        for index in range(panel._scanline_role_combo.count())
    ] == ["__global__", "标题", "主唱", "和声"]
    assert panel._scanline_role_combo.itemText(0) == "全局默认"
    # 换来源：模型跟随；角色注册表变化后下拉重建并保留所选。
    panel._scanline_role_combo.setCurrentIndex(
        panel._scanline_role_combo.findData("和声")
    )
    assert emitted[-1].scanline_role_name == "和声"
    panel.set_roles(["主唱", "和声", "独唱"])
    assert [
        panel._scanline_role_combo.itemData(index)
        for index in range(panel._scanline_role_combo.count())
    ] == ["__global__", "标题", "主唱", "和声", "独唱"]
    assert panel._scanline_role_combo.currentData() == "和声"
    # 引用悬空的历史样式：保留幽灵条目展示原名，不静默改数据。
    panel.set_style(
        Style(
            karaoke_anim="scanline",
            scanline_mode="role",
            scanline_role_name="幽灵",
        )
    )
    assert panel._scanline_role_combo.currentData() == "幽灵"
    assert panel._scanline_role_combo.count() == 6
    # 没有任何角色的项目：下拉仍有「全局默认」和「标题」，切入模式自动
    # 落全局默认。
    panel.set_roles([])
    panel.set_style(Style(karaoke_anim="scanline", scanline_mode="color"))
    assert panel._scanline_role_combo.count() == 2
    assert panel._scanline_role_combo.itemData(0) == "__global__"
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("role")
    )
    assert emitted[-1].scanline_mode == "role"
    assert emitted[-1].scanline_role_name == "__global__"
    assert panel._scanline_role_combo.isEnabled()
    # 跟随字体两档：第三列复用亮度提升（与底色发光同参数），来源/颜色隐藏。
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("follow_after")
    )
    assert emitted[-1].scanline_mode == "follow_after"
    assert panel._scanline_color_btn.isHidden()
    assert not panel._scanline_brightness_spin.isHidden()
    assert panel._scanline_role_combo.isHidden()
    panel._scanline_brightness_spin.setValue(25)
    assert emitted[-1].scanline_brightness_pct == 25
    panel._scanline_mode_combo.setCurrentIndex(
        panel._scanline_mode_combo.findData("follow_before")
    )
    assert emitted[-1].scanline_mode == "follow_before"
    assert not panel._scanline_brightness_spin.isHidden()

    panel._entry_anim_combo.setCurrentIndex(
        panel._entry_anim_combo.findData("char_fade")
    )
    panel._entry_lead_spin.setValue(700)
    panel._exit_anim_combo.setCurrentIndex(panel._exit_anim_combo.findData("utopia"))
    panel._exit_fade_spin.setValue(900)
    panel._karaoke_anim_combo.setCurrentIndex(
        panel._karaoke_anim_combo.findData("utopia")
    )

    assert emitted[-1].entry_anim == "char_fade"
    assert emitted[-1].entry_lead_ms == 700
    assert emitted[-1].exit_anim == "utopia"
    assert emitted[-1].exit_fade_ms == 900
    assert effective_karaoke_animation(emitted[-1]) == "utopia"


def test_property_panel_particle_color_mode_controls(qapp):
    """粒子颜色模式（仿扫字线）+「入退场同用」开关的联动与回显。"""
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    assert [
        panel._fx_particle_mode_combo.itemText(index)
        for index in range(panel._fx_particle_mode_combo.count())
    ] == [
        "默认颜色", "单独颜色", "跟随字体·前后各一",
        "跟随字体·走字前", "跟随字体·走字后", "复用配色方案",
    ]
    assert [
        panel._fx_particle_layers_combo.itemText(index)
        for index in range(panel._fx_particle_layers_combo.count())
    ] == ["仅实色", "+描边", "+装饰", "全有"]
    # 取色层级仅对来源配色四档启用：默认单独颜色灰显。
    assert not panel._fx_particle_layers_combo.isEnabled()
    # 默认单独颜色：显示双色槽（两颗颜色按钮）、隐藏来源下拉。
    assert not panel._fx_color_slot.isHidden()
    assert not panel._fx_color_btn2.isHidden()
    assert panel._fx_particle_role_combo.isHidden()
    # 药丸默认编辑唱字装饰粒子；扫字线目标额外有「特效主题色」档。
    assert panel._fx_target_pill.currentRouteKey() == "sing"
    assert "theme" not in [
        panel._fx_particle_mode_combo.itemData(index)
        for index in range(panel._fx_particle_mode_combo.count())
    ]
    panel._fx_target_pill.setCurrentItem("scanline")
    assert panel._fx_particle_mode_combo.currentData() == "theme"
    assert panel._fx_particle_mode_combo.itemData(0) == "theme"
    panel._fx_target_pill.setCurrentItem("sing")
    # 跟随字体档：双色槽与来源都隐藏（粒子无亮度参数）；取色层级启用。
    panel._fx_particle_mode_combo.setCurrentIndex(
        panel._fx_particle_mode_combo.findData("follow_before")
    )
    assert emitted[-1].fx_particle_color_mode == "follow_before"
    assert panel._fx_color_slot.isHidden()
    assert panel._fx_particle_role_combo.isHidden()
    assert panel._fx_particle_layers_combo.isEnabled()
    # 入退场/扫字线首次切到复用配色同样补默认来源，不能留 None。
    panel._fx_target_pill.setCurrentItem("anim")
    panel._fx_particle_mode_combo.setCurrentIndex(
        panel._fx_particle_mode_combo.findData("role")
    )
    assert emitted[-1].anim_fx_color_mode == "role"
    assert emitted[-1].anim_fx_role_name == "__global__"
    panel._fx_target_pill.setCurrentItem("scanline")
    panel._fx_particle_mode_combo.setCurrentIndex(
        panel._fx_particle_mode_combo.findData("role")
    )
    assert emitted[-1].scanline_effect_role_name == "__global__"
    # 取色层级回显到当前目标，切目标后也显示该目标自己的值。
    panel.set_style(
        Style(
            anim_fx_color_layers="all",
            fx_particle_color_layers="stroke",
            scanline_effect_color_layers="decor",
        )
    )
    panel._fx_target_pill.setCurrentItem("anim")
    assert panel._fx_particle_layers_combo.currentData() == "all"
    panel._fx_target_pill.setCurrentItem("sing")
    assert panel._fx_particle_layers_combo.currentData() == "stroke"
    panel._fx_target_pill.setCurrentItem("scanline")
    assert panel._fx_particle_layers_combo.currentData() == "decor"
    # 切页/画布刷新颜色条时必须按当前目标取色，不能回落到唱字粒子。
    panel.set_style(
        Style(
            fx_particle_color="#111111",
            anim_fx_color="#222222",
            scanline_effect_color="#333333",
        )
    )
    panel._fx_target_pill.setCurrentItem("scanline")
    panel._refresh_effects_page_color_buttons()
    assert panel._fx_color_btn.color == "#333333"
    panel._fx_target_pill.setCurrentItem("anim")
    panel._refresh_effects_page_color_buttons()
    assert panel._fx_color_btn.color == "#222222"
    panel._fx_target_pill.setCurrentItem("sing")
    # 复用配色方案：第三列换来源下拉；无引用时切入自动补第一个角色。
    panel.set_roles(["主唱", "和声"])
    panel._fx_particle_mode_combo.setCurrentIndex(
        panel._fx_particle_mode_combo.findData("role")
    )
    assert emitted[-1].fx_particle_color_mode == "role"
    assert emitted[-1].fx_particle_role_name == "主唱"
    assert panel._fx_color_slot.isHidden()
    assert not panel._fx_particle_role_combo.isHidden()
    assert [
        panel._fx_particle_role_combo.itemData(index)
        for index in range(panel._fx_particle_role_combo.count())
    ] == ["__global__", "标题", "主唱", "和声"]
    # 换来源：模型跟随；角色注册表变化后下拉重建并保留所选。
    panel._fx_particle_role_combo.setCurrentIndex(
        panel._fx_particle_role_combo.findData("和声")
    )
    assert emitted[-1].fx_particle_role_name == "和声"
    panel.set_roles(["主唱", "和声", "独唱"])
    assert panel._fx_particle_role_combo.currentData() == "和声"
    # 引用悬空的历史样式：保留幽灵条目展示原名，不静默改数据。
    panel.set_style(
        Style(
            fx_particle_color_mode="role",
            fx_particle_role_name="幽灵",
        )
    )
    assert panel._fx_particle_role_combo.currentData() == "幽灵"
    # 回显：外部灌入样式后模式下拉跟随、可见性按模式同步。
    panel.set_style(
        Style(fx_particle_color_mode="follow_after")
    )
    assert panel._fx_particle_mode_combo.currentData() == "follow_after"
    assert panel._fx_color_slot.isHidden()
    assert panel._fx_particle_role_combo.isHidden()
    # 未知模式回落单独颜色。
    panel.set_style(Style(fx_particle_color_mode="bogus"))
    assert panel._fx_particle_mode_combo.currentData() == "color"
    assert not panel._fx_color_slot.isHidden()


def test_property_panel_effects_page_switch_refreshes_color_buttons(qapp):
    """切到特效页时从当前样式重灌三颗颜色条，漏显路径兜底。

    任何只刷新子集的样式更新路径漏掉特效页颜色条时，用户首次切到
    特效页会看到默认白色，需要点一下才显示项目已设置的颜色。
    """
    panel = PropertyPanel()
    style = Style(
        scanline_color="#12AB34",
        fx_particle_color="#FF0000",
        fx_particle_color2="#00FF00",
        lit_fill_color="#1234FF",
        volume_fill_color="#FEDCBA",
    )
    panel.set_style(style)
    effects_index = pp.property_page_index("effects")
    assert effects_index is not None

    # 人为把按钮置为过期值（模拟子集刷新路径漏掉它们）。
    panel._scanline_color_btn.set_color("#FFFFFF")
    panel._fx_color_btn.set_color("#FFFFFF")
    panel._fx_color_btn2.set_color("#FFFFFF")
    panel._lit_fill_btn.set_color("#FFFFFF")
    panel._lit_stroke_btn.set_color("#FFFFFF")
    panel._volume_fill_btn.set_color("#FFFFFF")
    panel._volume_stroke_btn.set_color("#FFFFFF")
    panel._volume_overlay_fill_btn.set_color("#FFFFFF")
    panel._volume_overlay_stroke_btn.set_color("#FFFFFF")
    panel.setCurrentIndex(effects_index)
    assert panel._scanline_color_btn.color == "#12AB34"
    assert panel._fx_color_btn.color == "#FF0000"
    assert panel._fx_color_btn2.color == "#00FF00"
    # 指示灯/音量柱颜色条同源重灌（custom 档 = 样式自带色）。
    assert panel._lit_fill_btn.color == "#1234FF"
    assert panel._volume_fill_btn.color == "#FEDCBA"


def test_property_panel_rescaled_style_refreshes_effects_color_buttons(qapp):
    """高度重算路径只刷新子集，特效页颜色条必须与 set_style 保持 parity。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            scanline_color="#12AB34",
            fx_particle_color="#FF0000",
            fx_particle_color2="#00FF00",
            font_size_px=64,
        )
    )
    rescaled = replace(
        panel.subtitle_style, font_size_px=96, scanline_color="#333333"
    )
    panel.set_rescaled_style(rescaled)
    assert panel._scanline_color_btn.color == "#333333"
    assert panel._fx_color_btn.color == "#FF0000"
    assert panel._fx_color_btn2.color == "#00FF00"


def test_property_panel_scanline_spins_show_canvas_values_over_fixed_base(qapp):
    """扫字线像素 spin 显示当前画布换算值,存储恒为 1080 基准。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(karaoke_anim="scanline", scanline_width_px=16, scanline_glow_px=8)
    )
    assert panel._scanline_width_spin.value() == 16
    assert panel._scanline_glow_spin.value() == 8

    # 画布切到 2K(1440):显示值按新高度重映射,存储基准不变。
    panel.set_output_size(2560, 1440)
    assert panel._scanline_width_spin.value() == 21
    assert panel._scanline_glow_spin.value() == 11
    assert panel.subtitle_style.scanline_width_px == 16
    assert panel.subtitle_style.scanline_glow_px == 8

    # 画布切到 4K(2160) 再编辑粗细 100:写回 1080 基准 50,上限随画布放大。
    panel.set_output_size(3840, 2160)
    assert panel._scanline_width_spin.value() == 32
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._scanline_width_spin.setValue(100)
    assert emitted[-1].scanline_width_px == 50
    assert panel._scanline_width_spin.maximum() >= 100

    # 高度重算的定向同步(字号 rescale 路径)同样按当前画布映射显示。
    panel.set_output_size(1920, 1080)
    panel.set_rescaled_style(rescale_font_sizes(panel.subtitle_style, 1080))
    assert panel._scanline_width_spin.value() == 50
    assert panel.subtitle_style.scanline_width_px == 50


def test_property_panel_shows_legacy_utopia_as_utopia_karaoke_effect(qapp):
    panel = PropertyPanel()
    # 出厂预设默认走字动画已是 utopia；本测试验证 legacy 映射不动显式 inherit，
    # 先显式回到 inherit 基线。
    panel.set_style(Style(karaoke_anim="inherit"))

    panel._entry_anim_combo.setCurrentIndex(
        panel._entry_anim_combo.findData("utopia")
    )
    assert panel.subtitle_style.karaoke_anim == "inherit"
    assert panel._karaoke_anim_combo.currentData() == "utopia"

    panel.set_style(Style(entry_anim="utopia", karaoke_anim="inherit"), emit=False)
    assert panel.subtitle_style.karaoke_anim == "inherit"
    assert panel._karaoke_anim_combo.currentData() == "utopia"

    panel._karaoke_anim_combo.setCurrentIndex(
        panel._karaoke_anim_combo.findData("none")
    )
    assert panel.subtitle_style.karaoke_anim == "none"


def test_property_panel_exposes_n3_char_drip_animation(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._entry_anim_combo.setCurrentIndex(
        panel._entry_anim_combo.findData("char_drip")
    )
    panel._exit_anim_combo.setCurrentIndex(
        panel._exit_anim_combo.findData("char_drip")
    )

    assert emitted[-1].entry_anim == "char_drip"
    assert emitted[-1].exit_anim == "char_drip"


def test_section_edge_animation_style_round_trips():
    style = Style(
        section_edge_anim_enabled=True,
        section_edge_both_animations=True,
        section_head_anim="utopia",
        section_tail_anim="slide_out",
    )
    restored = style_from_dict(style_to_dict(style))
    assert restored.section_edge_anim_enabled is True
    assert restored.section_edge_both_animations is True
    assert restored.section_head_anim == "utopia"
    assert restored.section_tail_anim == "slide_out"
    # 旧工程没有这些键：关闭、默认动画。
    fresh = style_from_dict({})
    assert fresh.section_edge_anim_enabled is False
    assert fresh.section_edge_both_animations is False
    assert fresh.section_head_anim == "fade"
    assert fresh.section_tail_anim == "fade"
    assert style_from_dict({"section_head_anim": "unknown"}).section_head_anim == "fade"
    assert style_from_dict({"section_tail_anim": "utopia"}).section_tail_anim == "utopia"


def test_property_panel_section_edge_controls_emit_and_echo_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    assert not panel._section_edge_check.isChecked()
    assert not panel._section_edge_both_check.isChecked()
    assert not panel._section_head_anim_combo.isEnabled()
    assert not panel._section_tail_anim_combo.isEnabled()
    assert not panel._section_edge_both_check.isEnabled()

    panel._section_edge_check.setChecked(True)
    assert emitted[-1].section_edge_anim_enabled is True
    assert panel._section_head_anim_combo.isEnabled()
    assert panel._section_tail_anim_combo.isEnabled()
    assert panel._section_edge_both_check.isEnabled()

    panel._section_edge_both_check.setChecked(True)
    assert emitted[-1].section_edge_both_animations is True

    panel._section_head_anim_combo.setCurrentIndex(
        panel._section_head_anim_combo.findData("utopia")
    )
    panel._section_tail_anim_combo.setCurrentIndex(
        panel._section_tail_anim_combo.findData("slide_out")
    )
    assert emitted[-1].section_head_anim == "utopia"
    assert emitted[-1].section_tail_anim == "slide_out"

    panel.set_style(
        Style(
            section_edge_anim_enabled=True,
            section_edge_both_animations=True,
            section_head_anim="rise",
            section_tail_anim="utopia",
        ),
        emit=False,
    )
    assert panel._section_edge_check.isChecked()
    assert panel._section_edge_both_check.isChecked()
    assert panel._section_head_anim_combo.currentData() == "rise"
    assert panel._section_tail_anim_combo.currentData() == "utopia"
    assert panel._section_head_anim_combo.isEnabled()
    assert panel._section_edge_both_check.isEnabled()

    # 关闭期间下拉与子开关置灰，但仍显示（并保留）所选动画值。
    panel.set_style(
        Style(section_edge_anim_enabled=False, section_head_anim="rise"),
        emit=False,
    )
    assert not panel._section_edge_check.isChecked()
    assert not panel._section_head_anim_combo.isEnabled()
    assert not panel._section_tail_anim_combo.isEnabled()
    assert not panel._section_edge_both_check.isEnabled()
    assert panel._section_head_anim_combo.currentData() == "rise"


def test_property_panel_lit_controls_emit_style(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._lit_enabled_switch.setChecked(True)
    panel._lit_style_combo.setCurrentIndex(panel._lit_style_combo.findData("square"))
    panel._lit_number_spin.setValue(2)
    panel._lit_size_spin.setValue(44)
    panel._lit_x_spin.setValue(120)
    panel._lit_y_spin.setValue(64)
    panel._lit_tracking_spin.setValue(18)
    panel._lit_duration_spin.setValue(1700)
    panel._lit_stroke_width_spin.setValue(6)
    panel._lit_stroke_soften_spin.setValue(4)
    panel._lit_opacity_spin.setValue(70)
    panel._lit_edge_brightness_spin.setValue(50)
    panel._lit_shadow_check.setChecked(True)
    panel._lit_waiting_time_spin.setValue(250)
    panel._lit_transition_mode_combo.setCurrentIndex(
        panel._lit_transition_mode_combo.findData("fade")
    )
    panel._lit_transition_ratio_spin.setValue(20)
    panel._lit_transition_angle_spin.setValue(90)
    panel._lit_transition_distance_spin.setValue(30)
    panel._volume_size_spin.setValue(72)
    panel._volume_x_spin.setValue(24)
    panel._volume_y_spin.setValue(-12)
    panel._volume_column_width_spin.setValue(11)
    panel._volume_column_count_spin.setValue(5)
    panel._volume_column_spacing_spin.setValue(4)
    panel._volume_ratio_spin.setValue(6)
    panel._volume_align_combo.setCurrentIndex(panel._volume_align_combo.findData(2))
    panel._volume_flash_times_spin.setValue(5)
    panel._volume_flash_duration_spin.setValue(40)
    panel._volume_transition_ratio_spin.setValue(58)
    panel._set_color("lit_fill_color", "#111111")
    panel._set_color("lit_stroke_color", "#eeeeee")
    panel._set_color("volume_fill_color", "#112244")
    panel._set_color("volume_stroke_color", "#223355")
    panel._set_color("volume_overlay_fill_color", "#334466")
    panel._set_color("volume_overlay_stroke_color", "#445577")

    assert emitted[-1].lit_enabled is True
    assert emitted[-1].lit_style == "square"
    assert emitted[-1].lit_number == 2
    assert emitted[-1].lit_size == 44
    assert emitted[-1].lit_offset_x == 120
    assert emitted[-1].lit_offset_y == 64
    assert emitted[-1].lit_tracking == 18
    assert emitted[-1].signals_duration_ms == 1700
    assert emitted[-1].lit_stroke_width == 6
    assert emitted[-1].lit_stroke_soften == 4
    assert emitted[-1].lit_opacity_pct == 70
    assert emitted[-1].lit_edge_brightness_pct == 50
    assert emitted[-1].lit_shadow is True
    assert emitted[-1].lit_waiting_time_ms == 250
    assert emitted[-1].lit_transition_mode == "fade"
    assert emitted[-1].lit_transition_ratio_pct == 20
    assert emitted[-1].lit_transition_angle_deg == 90
    assert emitted[-1].lit_transition_distance == 30
    assert emitted[-1].lit_fill_color == "#111111"
    assert emitted[-1].lit_stroke_color == "#EEEEEE"
    assert emitted[-1].volume_size == 72
    assert emitted[-1].volume_offset_x == 24
    assert emitted[-1].volume_offset_y == -12
    assert emitted[-1].volume_column_width == 11
    assert emitted[-1].volume_column_count == 5
    assert emitted[-1].volume_column_spacing == 4
    assert emitted[-1].volume_align == 2
    assert emitted[-1].volume_ratio == 6.0
    assert emitted[-1].volume_flash_times == 5
    assert emitted[-1].volume_flash_duration_ratio == 0.4
    assert emitted[-1].volume_transition_ratio_pct == 58
    assert emitted[-1].volume_fill_color == "#112244"
    assert emitted[-1].volume_stroke_color == "#223355"
    assert emitted[-1].volume_overlay_fill_color == "#334466"
    assert emitted[-1].volume_overlay_stroke_color == "#445577"


def test_property_panel_role_scheme_controls_emit_style(qapp):
    panel = PropertyPanel()
    panel.set_roles(["A", "B"])  # 角色名来自字幕标签
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:B"))
    panel._font_size_spin.setValue(88)
    panel._font_latin_size_spin.setValue(74)
    panel._letter_spacing_spin.setValue(9)
    panel._set_color("fill_color", "#00aaee")
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    panel._update_current_fill(start_color="#00AAEE")
    panel._update_current_fill(end_color="#FFCC00")
    panel._set_color("base_color", "#112233")
    panel._ruby_gap_spin.setValue(8)

    # 编辑进角色 B（按名字存进 custom_style_schemes）
    scheme = emitted[-1].custom_style_schemes["B"]
    assert scheme.font_size_px == 88
    assert scheme.latin_font_size_px == 74
    assert emitted[-1].letter_spacing_px == 9
    assert scheme.letter_spacing_px != 9
    assert scheme.fill_color == "#00AAEE"
    assert scheme.karaoke_colors.after.text.mode == "gradient_horizontal"
    assert scheme.karaoke_colors.after.text.start_color == "#00AAEE"
    assert scheme.karaoke_colors.after.text.end_color == "#FFCC00"
    assert scheme.base_color == "#112233"
    assert scheme.karaoke_colors.before.text.color == "#112233"
    assert emitted[-1].ruby_gap_px == 8
    assert scheme.ruby_gap_px != 8
    assert panel._paint_gradient_start_btn.color == "#00AAEE"


def test_property_panel_role_ruby_color_matrix_edits_go_into_custom_scheme(qapp):
    panel = PropertyPanel()
    panel.set_roles(["B"])
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:B"))
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    panel._color_state_combo.setCurrentIndex(panel._color_state_combo.findData("after"))
    panel._color_layer_combo.setCurrentIndex(panel._color_layer_combo.findData("text"))
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )
    panel._update_current_fill(start_color="#11AAFF")
    panel._update_current_fill(end_color="#FFAA11")

    scheme = emitted[-1].custom_style_schemes["B"]
    assert scheme.ruby_karaoke_colors is not None
    fill = scheme.ruby_karaoke_colors.after.text
    assert fill.mode == "gradient_horizontal"
    assert fill.start_color == "#11AAFF"
    assert fill.end_color == "#FFAA11"
    assert (
        scheme.karaoke_colors is None
        or scheme.karaoke_colors.after.text.start_color != "#11AAFF"
    )


def test_property_panel_apply_main_colors_button_only_shows_for_ruby_colors(qapp):
    panel = PropertyPanel()

    assert panel._color_subject_combo.currentData() == "main"
    assert panel._ruby_apply_main_btn.isHidden()
    assert panel._ruby_colors_follow_main_check.isHidden()

    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )

    assert not panel._ruby_apply_main_btn.isHidden()
    assert not panel._ruby_colors_follow_main_check.isHidden()
    assert panel._ruby_colors_follow_main_check.isChecked()
    assert not panel._ruby_apply_main_btn.isEnabled()


def test_ruby_colors_follow_every_main_color_layer_and_fill_setting(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    for index, layer in enumerate(("text", "stroke", "stroke2", "shadow")):
        panel._color_layer_combo.setCurrentIndex(
            panel._color_layer_combo.findData(layer)
        )
        panel._update_current_fill(
            mode="gradient_horizontal",
            color=f"#FF{index + 1:02X}2233",
            start_color=f"#FF{index + 1:02X}4455",
            end_color=f"#FF{index + 1:02X}6677",
            gradient_stops=[
                (0, f"#FF{index + 1:02X}4455"),
                (100, f"#FF{index + 1:02X}6677"),
            ],
        )

        assert emitted[-1].ruby_karaoke_colors is None
        assert emitted[-1].ruby_colors_follow_main is True
        assert panel._current_ruby_karaoke_colors() == emitted[-1].karaoke_colors


def test_ruby_color_follow_toggle_detaches_and_restores_live_inheritance(qapp):
    panel = PropertyPanel()
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._ruby_colors_follow_main_check.setChecked(False)
    detached = emitted[-1].ruby_karaoke_colors
    assert detached is not None
    assert emitted[-1].ruby_colors_follow_main is False
    assert detached == panel._current_karaoke_colors()
    assert panel._ruby_apply_main_btn.isEnabled()

    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("main")
    )
    panel._update_current_fill(color="#FF123456")
    assert emitted[-1].ruby_karaoke_colors == detached
    assert emitted[-1].ruby_karaoke_colors != emitted[-1].karaoke_colors

    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    panel._ruby_colors_follow_main_check.setChecked(True)
    assert emitted[-1].ruby_karaoke_colors is None
    assert emitted[-1].ruby_colors_follow_main is True
    assert panel._current_ruby_karaoke_colors() == emitted[-1].karaoke_colors
    assert not panel._ruby_apply_main_btn.isEnabled()


def test_ruby_follow_off_snapshots_decoration_and_main_edits_stop_leaking(qapp):
    """关闭跟随后装饰参数整卡独立：主文字改阴影 X 不再牵动注音（旧 BUG）。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_size_px=100,
            ruby_font_size_px=50,
            decoration_kind="shadow",
            shadow_offset_x=10,
            shadow_offset_y=10,
        )
    )
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    # 跟随中注音主体显示缩放后的生效值（10 × 50/100 = 5）。
    assert panel._shadow_x_spin.value() == 5

    panel._ruby_colors_follow_main_check.setChecked(False)
    detached = emitted[-1]
    assert detached.ruby_colors_follow_main is False
    assert detached.ruby_karaoke_colors is not None
    assert detached.ruby_decoration_kind == "shadow"
    assert detached.ruby_shadow_offset_x == 5
    assert detached.ruby_shadow_offset_y == 5

    # 回主文字主体改阴影 X：注音独立值保持 5 不动。
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("main")
    )
    panel._shadow_x_spin.setValue(30)
    assert emitted[-1].shadow_offset_x == 30
    assert emitted[-1].ruby_shadow_offset_x == 5

    # 重新打开跟随：装饰槽全部清空，渲染回退主文字（30 → 15）。
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    panel._ruby_colors_follow_main_check.setChecked(True)
    restored = emitted[-1]
    assert restored.ruby_colors_follow_main is True
    assert restored.ruby_shadow_offset_x is None
    assert restored.ruby_decoration_kind is None
    assert restored.ruby_karaoke_colors is None
    panel._sync_color_subject_style_controls()
    assert panel._shadow_x_spin.value() == 15


def test_skia_shadow_glow_switches_and_ruby_snapshot_keep_independent_paints(qapp):
    panel = PropertyPanel()
    panel.set_style(Style(font_size_px=100, ruby_font_size_px=50,
                          decoration_kind="shadow", shadow_offset_x=0, shadow_offset_y=0,
                          shadow_blur_px=12, shadow_spread_px=4))
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._color_layer_combo.setCurrentIndex(panel._color_layer_combo.findData("shadow"))
    panel._glow_enabled_check.setChecked(True)
    assert emitted[-1].decoration_kind == "both"
    assert emitted[-1].decoration_kind_before == "both"
    assert (emitted[-1].shadow_offset_x, emitted[-1].shadow_offset_y) == (0, 0)

    panel._color_layer_combo.setCurrentIndex(panel._color_layer_combo.findData("glow"))
    panel._update_current_fill(color="#FF3366AA")
    main_glow = panel._current_karaoke_colors().after.glow
    assert main_glow is not None and main_glow.color == "#FF3366AA"
    assert panel._current_karaoke_colors().after.shadow.color != main_glow.color

    panel._color_subject_combo.setCurrentIndex(panel._color_subject_combo.findData("ruby"))
    assert panel._glow_enabled_check.isChecked() and panel._shadow_enabled_check.isChecked()
    panel._ruby_colors_follow_main_check.setChecked(False)
    detached = emitted[-1]
    assert detached.ruby_decoration_kind == "both"
    assert detached.ruby_shadow_blur_px == 6
    assert detached.ruby_shadow_spread_px == 2
    assert detached.ruby_karaoke_colors.after.glow == main_glow

    panel._color_subject_combo.setCurrentIndex(panel._color_subject_combo.findData("main"))
    panel._update_current_fill(color="#FFBB3300")
    assert emitted[-1].ruby_karaoke_colors.after.glow == main_glow


def test_skia_dual_decoration_survives_project_roundtrip_and_resolution_scale():
    from krok_helper.subtitle_render.domain.models import (
        SubtitleStyleScheme, rescale_font_sizes, style_from_dict, style_to_dict,
    )
    from krok_helper.subtitle_render.domain.paint import PaintFill

    base = Style(font_reference_height=1080, decoration_kind="both",
                 decoration_kind_before="both", ruby_decoration_kind="both",
                 shadow_blur_px=12, shadow_spread_px=4,
                 ruby_shadow_blur_px=6, ruby_shadow_spread_px=2)
    colors = base.karaoke_colors or KaraokeColors()
    colors = replace(colors, after=replace(colors.after, glow=PaintFill(color="#FF3366AA")))
    scheme = SubtitleStyleScheme(decoration_kind="both", decoration_kind_before="both",
                                 ruby_decoration_kind_before="both", shadow_blur_px=12,
                                 shadow_spread_px=4, ruby_shadow_blur_px=6,
                                 ruby_shadow_spread_px=2, karaoke_colors=colors)
    style = replace(base, karaoke_colors=colors, custom_style_schemes={"测试": scheme})
    restored = style_from_dict(style_to_dict(style))
    assert restored.decoration_kind == restored.decoration_kind_before == "both"
    assert restored.karaoke_colors.after.glow.color == "#FF3366AA"
    assert restored.custom_style_schemes["测试"].decoration_kind_before == "both"
    assert restored.custom_style_schemes["测试"].ruby_shadow_spread_px == 2
    scaled = rescale_font_sizes(restored, 540)
    assert (scaled.shadow_blur_px, scaled.shadow_spread_px) == (6, 2)
    assert (scaled.ruby_shadow_blur_px, scaled.ruby_shadow_spread_px) == (3, 1)
    assert (scaled.custom_style_schemes["测试"].shadow_blur_px,
            scaled.custom_style_schemes["测试"].ruby_shadow_spread_px) == (6, 1)


def test_font_preview_renders_both_soft_shadow_and_independent_glow(qapp):
    import numpy as np
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from krok_helper.subtitle_render.frontend.properties.controls.font_preview import (
        _FontSampleCanvas,
    )

    def to_rgba(img):
        img = img.convertToFormat(img.Format.Format_RGBA8888)
        ptr = img.constBits()
        ptr.setsize(img.sizeInBytes())
        raw = np.frombuffer(ptr, dtype=np.uint8).reshape((img.height(), img.bytesPerLine()))
        return raw[:, : img.width() * 4].reshape((img.height(), img.width(), 4)).copy()

    colors = KaraokeColors()
    colors = replace(
        colors,
        before=replace(
            colors.before,
            shadow=PaintFill(color="#FFE02020"),
            glow=PaintFill(color="#FF20E040"),
        ),
        after=replace(
            colors.after,
            shadow=PaintFill(color="#FFE02020"),
            glow=PaintFill(color="#FF20E040"),
        ),
    )
    both_style = Style(
        font_size_px=64,
        ruby_font_size_px=28,
        karaoke_colors=colors,
        decoration_kind="both",
        decoration_kind_before="both",
        shadow_offset_x=0,
        shadow_offset_y=0,
        shadow_blur_px=12,
        shadow_spread_px=4,
        glow_before_radius_px=8,
        glow_after_radius_px=8,
    )
    shadow_only = replace(both_style, decoration_kind="shadow", decoration_kind_before="shadow")
    glow_only = replace(both_style, decoration_kind="glow", decoration_kind_before="glow")
    hard_zero = replace(shadow_only, shadow_blur_px=0, shadow_spread_px=0)

    both_arr = to_rgba(_FontSampleCanvas._render_sample_image(both_style, "jp"))
    shadow_arr = to_rgba(_FontSampleCanvas._render_sample_image(shadow_only, "jp"))
    glow_arr = to_rgba(_FontSampleCanvas._render_sample_image(glow_only, "jp"))
    hard_arr = to_rgba(_FontSampleCanvas._render_sample_image(hard_zero, "jp"))

    assert not np.array_equal(both_arr, shadow_arr)
    assert not np.array_equal(both_arr, glow_arr)
    assert not np.array_equal(shadow_arr, hard_arr)
    # Green channel from independent glow fill must be present in both/glow samples.
    assert int(((glow_arr[..., 3] > 20) & (glow_arr[..., 1].astype(int) > glow_arr[..., 0].astype(int) + 40)).sum()) > 10


def test_animation_preview_glyph_supports_both_and_independent_glow(qapp):
    import numpy as np
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QFont, QImage, QPainter, QPainterPath
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import (
        _resolve_preview_text_appearance,
        paint_styled_karaoke_glyph,
    )

    colors = KaraokeColors()
    colors = replace(
        colors,
        after=replace(
            colors.after,
            text=PaintFill(color="#00000000"),
            stroke=PaintFill(color="#00000000"),
            stroke2=PaintFill(color="#00000000"),
            shadow=PaintFill(color="#FFFF0000"),
            glow=PaintFill(color="#FF00FF00"),
        ),
    )
    style = Style(
        font_size_px=64,
        stroke_width_px=0,
        stroke2_enabled=False,
        karaoke_colors=colors,
        decoration_kind="both",
        decoration_kind_before="both",
        shadow_offset_x=10,
        shadow_offset_y=10,
        glow_before_radius_px=10,
        glow_after_radius_px=10,
    )
    appearance = _resolve_preview_text_appearance(style, preview_font_px=24.0)
    path = QPainterPath()
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(24)
    path.addText(20.0, 42.0, font, "歌")
    img = QImage(80, 64, QImage.Format.Format_RGBA8888)
    img.fill(0)
    painter = QPainter(img)
    try:
        paint_styled_karaoke_glyph(
            painter, path, QRectF(0, 0, 80, 64), QRectF(0, 0, 80, 64),
            appearance.colors.after, appearance, after=True,
        )
    finally:
        painter.end()
    ptr = img.constBits()
    ptr.setsize(img.sizeInBytes())
    arr = np.frombuffer(ptr, dtype=np.uint8).reshape((64, 80, 4))
    has_red_shadow = (arr[..., 3] > 20) & (arr[..., 0] > 150) & (arr[..., 1] < 80)
    has_green_glow = (arr[..., 3] > 20) & (arr[..., 1] > 150) & (arr[..., 0] < 80)
    assert int(has_red_shadow.sum()) > 10
    assert int(has_green_glow.sum()) > 10


def test_title_padding_and_effect_decor_follow_both_and_glow_paint():
    from krok_helper.subtitle_render.domain.models import TitleOverlay
    from krok_helper.subtitle_render.domain.paint import PaintFill
    from krok_helper.subtitle_render.engine.render.effects.metrics import title_visual_padding
    from krok_helper.subtitle_render.engine.fx.particles import _state_paint_spec
    from krok_helper.subtitle_render.engine.render.elements.scanline_image import (
        ScanlineImagePaintSource,
        _decor_plan,
    )

    base_title = TitleOverlay(
        stroke_width_px=4, stroke2_width_px=0, decoration_kind="shadow",
        shadow_offset_y=5, shadow_blur_px=0, shadow_spread_px=0, glow_radius_px=8,
    )
    both_soft = replace(base_title, decoration_kind="both", shadow_blur_px=12, shadow_spread_px=4)
    assert title_visual_padding(both_soft) >= title_visual_padding(base_title) + 16

    colors = KaraokeColors()
    colors = replace(
        colors,
        after=replace(
            colors.after,
            shadow=PaintFill(color="#FFFF0000"),
            glow=PaintFill(color="#FF00FF00"),
        ),
    )
    style = Style(
        font_size_px=100,
        karaoke_colors=colors,
        decoration_kind="both",
        decoration_kind_before="both",
        glow_after_radius_px=8,
        scanline_image_color_layers="decor",
    )
    particle_spec = _state_paint_spec(
        style, colors.after, 40.0,
        layers="decor", after=True, include_strokes=True, fallback="#FFFFFF",
    )
    assert particle_spec is not None
    assert particle_spec["decor"]["kind"] == "glow"
    assert particle_spec["decor"]["fill"]["color"] == "#FF00FF00"

    plan = _decor_plan(
        ("decor",),
        ScanlineImagePaintSource(state=colors.after, geometry_style=style),
        tint_strength=50,
        effect_ratio=0.25,
        raster_h=100.0,
        gradient_line=None,
        anchor_x=0.0,
        anchor_y=0.0,
        fallback_color="#FFFFFF",
    )
    assert plan is not None
    assert plan.decor_kind == "glow"
    assert plan.decor_color == "#FF00FF00"


def test_ruby_decoration_edit_exits_follow_with_full_snapshot(qapp):
    """跟随中在注音主体下编辑装饰 = 先整卡快照退出跟随，再落独立值。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_size_px=100,
            ruby_font_size_px=50,
            decoration_kind="shadow",
            shadow_offset_x=10,
        )
    )
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._shadow_x_spin.setValue(7)

    style = emitted[-1]
    assert style.ruby_colors_follow_main is False
    assert style.ruby_shadow_offset_x == 7
    assert style.shadow_offset_x == 10  # 主文字槽不动
    assert style.ruby_karaoke_colors is not None  # 矩阵同步快照
    assert style.ruby_decoration_kind == "shadow"
    # 勾选框立即退出勾选（宿主回流 set_style 有等值快路径，不会补同步）。
    assert not panel._ruby_colors_follow_main_check.isChecked()


def test_ruby_subject_displays_scaled_effective_glow_values(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_size_px=100,
            ruby_font_size_px=50,
            decoration_kind="glow",
            glow_before_radius_px=20,
            glow_after_radius_px=24,
            glow_concentration_level=2,
        )
    )
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    panel._sync_color_subject_style_controls()

    assert panel._decoration_type_combo.currentData() == "glow"
    assert panel._glow_radius_spin.value() == 10
    assert panel._glow_after_radius_spin.value() == 12
    assert panel._glow_concentration_combo.currentData() == 2


def test_role_ruby_follow_on_clears_inherited_independent_overrides(qapp):
    """角色开跟随时，从全局继承来的注音独立值不得顶掉跟随语义。"""
    style = Style(
        ruby_colors_follow_main=False,
        ruby_shadow_offset_x=9,
        custom_style_schemes={"A": SubtitleStyleScheme(ruby_colors_follow_main=True)},
    )
    merged = style_for_role(style, "A")
    assert merged.ruby_colors_follow_main is True
    assert merged.ruby_shadow_offset_x is None
    assert merged.ruby_karaoke_colors is None


def test_role_ruby_follow_off_keeps_own_overrides(qapp):
    style = Style(
        ruby_colors_follow_main=False,
        ruby_shadow_offset_x=9,
        custom_style_schemes={"A": SubtitleStyleScheme(ruby_shadow_offset_x=4)},
    )
    merged = style_for_role(style, "A")
    assert merged.ruby_shadow_offset_x == 4


def test_role_card_ruby_follow_toggle_materializes_scheme_slots(qapp):
    """角色卡片关跟随：装饰按角色自己的主文字物化进方案槽。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_size_px=100,
            ruby_font_size_px=50,
            decoration_kind="shadow",
            shadow_offset_x=10,
            custom_style_schemes={"A": SubtitleStyleScheme(shadow_offset_x=20)},
        )
    )
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._ruby_colors_follow_main_check.setChecked(False)

    scheme = emitted[-1].custom_style_schemes["A"]
    assert scheme.ruby_colors_follow_main is False
    # 物化基于角色自己的主文字阴影 X（20 × 50/100 = 10），不是全局的 10。
    assert scheme.ruby_shadow_offset_x == 10
    assert scheme.ruby_decoration_kind == "shadow"
    assert scheme.ruby_karaoke_colors is not None


def _latin_follow_check(panel):
    return panel._font_size_follow_checks[("main", "latin")]


def _role_panel(*, global_latin, scheme=None):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_size_px=100,
            latin_font_size_px=global_latin,
            custom_style_schemes={"A": scheme or SubtitleStyleScheme(font_size_px=120)},
        )
    )
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    return panel


def test_latin_follow_stays_checked_when_the_global_pins_a_latin_size(qapp):
    """全局写死英数字号时，角色勾「跟随」也得勾得上 —— 以前点了当场弹回来。"""
    panel = _role_panel(global_latin=72)
    check = _latin_follow_check(panel)
    assert not check.isChecked()  # 空槽此时继承的是全局那个数，并没有跟随

    check.setChecked(True)
    panel._sync_subtitle_scheme_controls()

    assert check.isChecked()
    assert not panel._font_latin_size_spin.isEnabled()
    scheme = panel.subtitle_style.custom_style_schemes["A"]
    assert scheme.latin_font_size_px is None


def test_latin_follow_actually_follows_the_role_at_render_time(qapp):
    """勾上以后渲染要真的跟着本角色的日文字号，而不是全局那个数。"""
    panel = _role_panel(global_latin=72)
    _latin_follow_check(panel).setChecked(True)

    merged = style_for_role(panel.subtitle_style, "A")

    assert merged.font_size_px == 120
    assert merged.latin_font_size_px is None  # None → 画的时候落回本方案日文字号


def test_turning_on_latin_follow_keeps_the_other_empty_slots_looking_the_same(qapp):
    """方案内解析是整套子槽共用的开关，别让它顺手改了别的槽的外观。"""
    panel = _role_panel(global_latin=72)
    style = replace(
        panel.subtitle_style,
        font_family_latin="Comic Sans MS",
        latin_font_weight=800,
    )
    panel.set_style(style)
    panel.set_current_scheme_key("custom:A")
    before = style_for_role(panel.subtitle_style, "A")

    _latin_follow_check(panel).setChecked(True)
    after = style_for_role(panel.subtitle_style, "A")

    assert after.font_family_latin == before.font_family_latin == "Comic Sans MS"
    assert after.latin_font_weight == before.latin_font_weight == 800


def test_a_new_role_copied_from_a_following_role_keeps_following(qapp):
    """新建角色是复制当前角色 —— 跟随不能在复制时被固化成一个死数字。"""
    panel = _role_panel(global_latin=72)
    _latin_follow_check(panel).setChecked(True)

    panel._add_custom_scheme("B")

    assert panel._current_custom_scheme_name() == "B"
    assert _latin_follow_check(panel).isChecked()
    assert panel.subtitle_style.custom_style_schemes["B"].latin_font_size_px is None
    assert style_for_role(panel.subtitle_style, "B").latin_font_size_px is None


def test_a_new_role_copied_from_a_pinned_role_keeps_the_pinned_size(qapp):
    panel = _role_panel(global_latin=None)
    check = _latin_follow_check(panel)
    assert check.isChecked()
    check.setChecked(False)  # 取消跟随 → 写死当前生效字号

    panel._add_custom_scheme("B")

    scheme = panel.subtitle_style.custom_style_schemes["B"]
    assert scheme.latin_font_size_px == 120
    assert not _latin_follow_check(panel).isChecked()


def test_ruby_color_follow_state_is_saved_per_role_scheme(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            custom_style_schemes={
                "主唱": SubtitleStyleScheme(
                    ruby_colors_follow_main=False,
                    ruby_karaoke_colors=KaraokeColors(),
                )
            }
        )
    )
    panel.set_roles(["主唱"])
    panel.set_current_scheme_key("custom:主唱")
    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("ruby")
    )
    assert not panel._ruby_colors_follow_main_check.isChecked()

    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._ruby_colors_follow_main_check.setChecked(True)

    scheme = emitted[-1].custom_style_schemes["主唱"]
    assert scheme.ruby_colors_follow_main is True
    assert scheme.ruby_karaoke_colors is None
    restored = style_from_dict(style_to_dict(emitted[-1]))
    assert restored.custom_style_schemes["主唱"].ruby_colors_follow_main is True


def test_new_role_from_n3_global_does_not_leak_global_ruby_colors(qapp):
    """从带有 ruby_colors_follow_main=True + ruby_karaoke_colors 的全局创建角色时，
    新角色的注音不得残留全局默认的主文字颜色。"""
    global_colors = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#112233")),
        after=KaraokeColorState(text=PaintFill(color="#445566")),
    )
    panel = PropertyPanel()
    panel.set_style(
        Style(
            karaoke_colors=global_colors,
            ruby_colors_follow_main=True,
            ruby_karaoke_colors=deepcopy(global_colors),
        )
    )
    panel.set_roles(["角色A"])
    scheme = panel.subtitle_style.custom_style_schemes["角色A"]
    assert scheme.ruby_colors_follow_main is True
    assert scheme.ruby_karaoke_colors is None
    assert scheme.karaoke_colors is not None
    assert scheme.karaoke_colors.after.text.color != "#445566"


def test_role_follow_main_controller_hides_global_ruby_decoration_and_stale_matrix(qapp):
    """角色开启 ruby_colors_follow_main=True 时，controller.value 与 snapshot 不得泄漏全局注音装饰，
    changes_from_scheme 应用到全局时同步清空旧注音覆盖。"""
    controller = PropertyStyleController()
    global_colors = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#111111")),
        after=KaraokeColorState(text=PaintFill(color="#222222")),
    )
    role_colors = KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color="#AA0000")),
        after=KaraokeColorState(text=PaintFill(color="#00AA00")),
    )
    style = Style(
        karaoke_colors=global_colors,
        ruby_colors_follow_main=False,
        ruby_karaoke_colors=global_colors,
        ruby_decoration_kind="shadow",
        ruby_shadow_offset_x=9,
        custom_style_schemes={
            "A": SubtitleStyleScheme(
                karaoke_colors=role_colors,
                ruby_colors_follow_main=True,
                ruby_karaoke_colors=global_colors,
            )
        },
    )
    assert controller.value(style, "A", "ruby_karaoke_colors") is None
    assert controller.value(style, "A", "ruby_decoration_kind") is None
    assert controller.value(style, "A", "ruby_shadow_offset_x") is None
    snap = controller.snapshot(style, "A")
    assert snap.ruby_colors_follow_main is True
    assert snap.ruby_karaoke_colors is None
    assert snap.ruby_decoration_kind is None
    assert snap.ruby_shadow_offset_x is None

    changes = controller.changes_from_scheme(snap)
    assert changes["ruby_colors_follow_main"] is True
    assert changes["ruby_karaoke_colors"] is None
    assert changes["ruby_decoration_kind"] is None
    assert changes["ruby_shadow_offset_x"] is None

    panel = PropertyPanel()
    panel.set_style(style)
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")
    assert panel._effective_ruby_matrix().after.text.color == "#00AA00"


def test_role_ruby_font_controls_inherit_role_main_not_global(qapp):
    """角色在字体页把注音斜体、描边2、字体或字重切回「跟随主文字」时，
    自动启用方案内继承，不会被全局的独立注音设置覆盖。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            font_family="Arial",
            font_weight=400,
            italic=False,
            stroke2_enabled=True,
            ruby_font_family="Times New Roman",
            ruby_font_weight=700,
            ruby_italic=True,
            ruby_stroke2_enabled=True,
            custom_style_schemes={
                "A": SubtitleStyleScheme(
                    font_family="Microsoft YaHei",
                    font_weight=600,
                    italic=False,
                    stroke2_enabled=False,
                    ruby_font_family="Times New Roman",
                    ruby_font_weight=700,
                    ruby_italic=True,
                    ruby_stroke2_enabled=True,
                )
            },
        )
    )
    panel.set_roles(["A"])
    panel.set_current_scheme_key("custom:A")

    # 注音描边 2 点成半选（跟随本角色主文字 stroke2_enabled=False）
    panel._ruby_stroke2_enabled_check.setCheckState(Qt.CheckState.PartiallyChecked)
    scheme = panel.subtitle_style.custom_style_schemes["A"]
    assert scheme.n3_font_inheritance is True
    assert scheme.ruby_stroke2_enabled is None
    merged = style_for_role(panel.subtitle_style, "A")
    assert merged.ruby_stroke2_enabled is None
    assert merged.stroke2_enabled is False

    # 注音斜体点成半选（跟随本角色主文字 italic=False）
    panel._font_italic_checks[("ruby", "japanese")].setCheckState(
        Qt.CheckState.PartiallyChecked
    )
    scheme = panel.subtitle_style.custom_style_schemes["A"]
    assert scheme.ruby_italic is None
    assert style_for_role(panel.subtitle_style, "A").ruby_italic is None

    # 注音字重切到 0（跟随本角色主文字 font_weight=600）
    zero_idx = panel._ruby_font_weight_combo.findData(0)
    assert zero_idx >= 0
    panel._ruby_font_weight_combo.setCurrentIndex(zero_idx)
    scheme = panel.subtitle_style.custom_style_schemes["A"]
    assert scheme.ruby_font_weight is None
    assert style_for_role(panel.subtitle_style, "A").ruby_font_weight is None

    # 注音字体切到「跟随主文字（0）」
    panel._ruby_font_combo.setCurrentIndex(0)
    scheme = panel.subtitle_style.custom_style_schemes["A"]
    assert scheme.ruby_font_family is None
    assert style_for_role(panel.subtitle_style, "A").ruby_font_family is None


def test_property_panel_ruby_font_tab_controls_emit_ruby_strokes(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            stroke_width_px=10,
            stroke2_width_px=4,
            decoration_kind="shadow",
            shadow_offset_y=3,
            ruby_stroke_width_px=None,
            ruby_stroke2_width_px=None,
        )
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    assert panel._ruby_stroke_width_spin.value() == 4
    assert panel._ruby_stroke2_width_spin.value() == 2

    panel._ruby_stroke_width_spin.setValue(6)
    assert emitted[-1].ruby_stroke_width_px == 6
    assert emitted[-1].stroke_width_px == 10

    panel._ruby_stroke2_width_spin.setValue(3)
    assert emitted[-1].ruby_stroke2_width_px == 3
    assert emitted[-1].stroke2_width_px == 4

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("glow")
    )
    assert emitted[-1].ruby_decoration_kind is None
    assert emitted[-1].decoration_kind == "glow"

    panel._glow_radius_spin.setValue(9)
    assert emitted[-1].ruby_glow_radius_px is None
    assert emitted[-1].ruby_glow_before_radius_px is None
    assert emitted[-1].glow_before_radius_px == 9

    panel._color_subject_combo.setCurrentIndex(
        panel._color_subject_combo.findData("main")
    )
    assert panel._stroke_width_spin.value() == 10
    assert panel._decoration_type_combo.currentData() == "glow"


def test_property_panel_role_ruby_subject_controls_go_into_custom_scheme(qapp):
    panel = PropertyPanel()
    panel.set_roles(["B"])
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:B"))
    panel._ruby_stroke_width_spin.setValue(7)
    panel._shadow_y_spin.setValue(5)

    scheme = emitted[-1].custom_style_schemes["B"]
    assert scheme.ruby_stroke_width_px == 7
    assert scheme.shadow_offset_y == 5
    assert scheme.ruby_shadow_offset_y is None
    assert scheme.stroke_width_px != 7
    assert emitted[-1].ruby_stroke_width_px == 10


def test_property_panel_role_scheme_switches_subtitle_controls(qapp):
    panel = PropertyPanel()
    panel.set_roles(["A"])
    style = Style(
        custom_style_schemes={
            "A": SubtitleStyleScheme(
                font_size_px=72,
                letter_spacing_px=11,
                font_weight=700,
                fill_color="#0088ff",
                fill_gradient_enabled=True,
                fill_gradient_start_color="#0088ff",
                fill_gradient_end_color="#ffcc00",
                fill_gradient_angle_deg=270,
                ruby_gap_px=12,
            )
        }
    )

    panel.set_style(style)
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:A"))

    assert panel._font_size_spin.value() == 72
    assert panel._letter_spacing_spin.value() == style.letter_spacing_px
    assert panel._font_weight_combo.currentData() == 700
    assert panel._fill_mode_combo.currentData() == "gradient_vertical"
    assert panel._paint_gradient_start_btn.color == "#0088FF"
    assert panel._paint_gradient_end_btn.color == "#FFCC00"
    assert panel._ruby_gap_spin.value() == style.ruby_gap_px

    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("global"))
    assert panel._font_size_spin.value() == style.font_size_px
    assert panel._letter_spacing_spin.value() == style.letter_spacing_px
    assert panel._paint_solid_btn.color == style.fill_color


def test_property_panel_hides_presets_when_subtitle_has_no_roles(qapp):
    panel = PropertyPanel()
    panel.set_preset_schemes(
        {
            "蓝色方案": StylePreset(
                name="蓝色方案",
                group="常用",
                scheme=SubtitleStyleScheme(fill_color="#123456"),
            )
        }
    )

    panel.set_roles([])

    # 全局默认 + 内置「标题」方案（恒在），预设不自动进入角色下拉
    assert panel._singer_combo.count() == 2
    assert panel._singer_combo.currentData() == "global"
    assert panel._singer_combo.findData("custom:标题") >= 0
    assert panel._singer_combo.findData("custom:蓝色方案") == -1
    assert panel.preset_schemes["蓝色方案"].scheme.fill_color == "#123456"


def test_property_panel_does_not_guess_between_cross_group_same_name_presets(qapp):
    panel = PropertyPanel()
    panel.set_preset_schemes(
        {
            "preset-a": StylePreset(
                name="A",
                group="作品一",
                scheme=SubtitleStyleScheme(fill_color="#111111"),
            ),
            "preset-b": StylePreset(
                name="A",
                group="作品二",
                scheme=SubtitleStyleScheme(fill_color="#222222"),
            ),
        }
    )

    panel.set_roles(["A"])

    assert panel.subtitle_style.custom_style_schemes["A"].fill_color == "#FF5A6F"


def test_auto_role_scheme_derives_from_title_selection_falls_back_to_global(qapp):
    """选中「标题」页时新发现的角色不能继承标题样式（标题外观不是歌词角色外观）。

    第 4→5 步交接在恢复选中页签之前就会 merge_roles，此时常停在标题页；
    「未知」角色曾因此整份套上标题的字体与字号。
    """
    panel = PropertyPanel()
    style = replace(
        Style(),
        font_size_px=50,
        font_family="GlobalFont",
        custom_style_schemes={
            TITLE_SCHEME_NAME: SubtitleStyleScheme(
                font_size_px=40, font_family="TitleFont"
            ),
            "角色A": SubtitleStyleScheme(
                font_size_px=66, font_family="RoleAFont"
            ),
        },
    )
    panel.set_style(style)
    panel._singer_combo.setCurrentIndex(
        panel._singer_combo.findData(f"custom:{TITLE_SCHEME_NAME}")
    )

    panel.merge_roles(["未知"])

    scheme = panel.subtitle_style.custom_style_schemes["未知"]
    assert scheme.font_size_px == 50
    assert scheme.font_family == "GlobalFont"


def test_auto_role_scheme_derives_from_selected_role_when_not_title(qapp):
    """选中普通角色方案时，新角色照常继承当前正在编辑的样式。"""
    panel = PropertyPanel()
    style = replace(
        Style(),
        font_size_px=50,
        font_family="GlobalFont",
        custom_style_schemes={
            TITLE_SCHEME_NAME: SubtitleStyleScheme(
                font_size_px=40, font_family="TitleFont"
            ),
            "角色A": SubtitleStyleScheme(
                font_size_px=66, font_family="RoleAFont"
            ),
        },
    )
    panel.set_style(style)
    panel.set_roles(["角色A"])
    panel._singer_combo.setCurrentIndex(
        panel._singer_combo.findData("custom:角色A")
    )

    panel.merge_roles(["新角色"])

    scheme = panel.subtitle_style.custom_style_schemes["新角色"]
    assert scheme.font_size_px == 66
    assert scheme.font_family == "RoleAFont"


def test_property_panel_prompts_each_ambiguous_imported_role_for_group(
    qapp, monkeypatch
):
    panel = PropertyPanel()
    panel.set_preset_schemes(
        {
            "miku-common": StylePreset(
                name="初音", group="常用", scheme=SubtitleStyleScheme(fill_color="#111111")
            ),
            "miku-sekai": StylePreset(
                name="初音",
                group="Project SEKAI",
                scheme=SubtitleStyleScheme(fill_color="#222222"),
            ),
            "rin-common": StylePreset(
                name="镜音", group="常用", scheme=SubtitleStyleScheme(fill_color="#333333")
            ),
            "rin-sekai": StylePreset(
                name="镜音",
                group="Project SEKAI",
                scheme=SubtitleStyleScheme(fill_color="#444444"),
            ),
            "luka-only": StylePreset(
                name="巡音", group="常用", scheme=SubtitleStyleScheme(fill_color="#555555")
            ),
        }
    )
    captured: dict[str, list[tuple[str, str]]] = {}

    class FakeDialog:
        def __init__(self, candidates, parent=None):
            captured.update(
                {
                    role: [(preset.preset_id, preset.group) for preset in presets]
                    for role, presets in candidates.items()
                }
            )

        def exec(self):
            return pp.QDialog.DialogCode.Accepted

        def selected_preset_ids(self):
            return {"初音": "miku-sekai", "镜音": "rin-common"}

    monkeypatch.setattr(pp, "_RolePresetGroupDialog", FakeDialog)

    selected = panel.choose_role_presets_for_import(["初音", "镜音", "巡音"])

    assert captured == {
        "初音": [("miku-common", "常用"), ("miku-sekai", "Project SEKAI")],
        "镜音": [("rin-common", "常用"), ("rin-sekai", "Project SEKAI")],
    }
    assert selected["初音"].fill_color == "#222222"
    assert selected["镜音"].fill_color == "#333333"
    assert "巡音" not in selected


def test_role_preset_group_dialog_requires_each_role_dropdown_selection(qapp):
    dialog = pp._RolePresetGroupDialog(
        {
            "初音": [
                StylePreset(name="初音", group="常用", preset_id="miku-common"),
                StylePreset(name="初音", group="Project SEKAI", preset_id="miku-sekai"),
            ],
            "镜音": [
                StylePreset(name="镜音", group="常用", preset_id="rin-common"),
                StylePreset(name="镜音", group="Project SEKAI", preset_id="rin-sekai"),
            ],
        }
    )

    assert list(dialog._combos) == ["初音", "镜音"]
    assert [dialog._combos["初音"].itemText(index) for index in range(3)] == [
        "请选择分组",
        "常用",
        "Project SEKAI",
    ]
    assert not dialog.apply_button.isEnabled()

    dialog._combos["初音"].setCurrentIndex(2)
    assert not dialog.apply_button.isEnabled()
    dialog._combos["镜音"].setCurrentIndex(1)

    assert dialog.apply_button.isEnabled()
    assert dialog.selected_preset_ids() == {
        "初音": "miku-sekai",
        "镜音": "rin-common",
    }
    dialog.close()
    dialog.deleteLater()
    qapp.processEvents()


def test_property_panel_delete_role_keeps_same_named_preset(qapp):
    panel = PropertyPanel()
    panel.set_preset_schemes(
        {
            "fhana": StylePreset(
                name="fhana", scheme=SubtitleStyleScheme(fill_color="#123456")
            )
        }
    )
    panel.set_roles(["fhana"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:fhana"))

    assert panel.subtitle_style.custom_style_schemes["fhana"].fill_color == "#123456"

    panel._confirm_role_deletion = lambda name: ""
    panel._delete_current_role()

    assert panel._singer_combo.findData("custom:fhana") == -1
    assert "fhana" not in panel.subtitle_style.custom_style_schemes
    assert panel.preset_schemes["fhana"].scheme.fill_color == "#123456"


def test_property_panel_role_delete_confirmation_and_session_suppression(
    qapp, monkeypatch
):
    """删除角色必须二次确认；「本次运行内不再提醒」只在确认成功后生效。"""

    monkeypatch.setattr(pp, "_ROLE_DELETE_CONFIRM_SUPPRESSED", False)
    panel = PropertyPanel()
    panel.set_roles(["角色A", "角色B"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色A"))
    calls: list[tuple[tuple, dict]] = []

    def cancel_with_dont_ask(*args, **kwargs):
        calls.append((args, kwargs))
        return False, None, True

    monkeypatch.setattr(pp, "fluent_role_delete_dialog", cancel_with_dont_ask)
    panel._delete_current_role()

    assert len(calls) == 1
    # 弹窗收到的候选迁移目标不含被删角色自己。
    assert calls[0][0][1] == "角色A"
    assert list(calls[0][0][2]) == ["角色B"]
    assert "角色A" in panel.role_names
    assert pp._ROLE_DELETE_CONFIRM_SUPPRESSED is False

    monkeypatch.setattr(
        pp, "fluent_role_delete_dialog", lambda *a, **k: (True, None, True)
    )
    panel._delete_current_role()

    assert panel.role_names == ["角色B"]
    assert pp._ROLE_DELETE_CONFIRM_SUPPRESSED is True

    # 进程内后续删除不再弹窗。
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色B"))
    monkeypatch.setattr(
        pp,
        "fluent_role_delete_dialog",
        lambda *a, **k: pytest.fail("suppressed deletion must not ask again"),
    )
    panel._delete_current_role()

    assert panel.role_names == []


def test_property_panel_delete_role_aborts_when_project_changed_during_prompt(
    qapp, monkeypatch
):
    """非模态确认框打开期间切工程，确认后不能误删新工程里的同名角色。"""

    monkeypatch.setattr(pp, "_ROLE_DELETE_CONFIRM_SUPPRESSED", False)
    warnings: list[str] = []
    monkeypatch.setattr(
        pp.InfoBar,
        "warning",
        lambda **kwargs: warnings.append(str(kwargs.get("content") or "")),
    )
    panel = PropertyPanel()
    panel.set_roles(["角色A"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色A"))
    panel.set_project_generation(7)

    def switch_project_then_confirm(*_args, **_kwargs):
        # 对话框打开期间宿主切到另一个工程（代号推进）。
        panel.set_project_generation(8)
        return True, None, True

    monkeypatch.setattr(pp, "fluent_role_delete_dialog", switch_project_then_confirm)
    panel._delete_current_role()

    assert panel.role_names == ["角色A"]
    assert "角色A" in panel.subtitle_style.custom_style_schemes
    assert any("切换了工程" in text for text in warnings)
    # 过期的确认不能顺带打开「不再提醒」。
    assert pp._ROLE_DELETE_CONFIRM_SUPPRESSED is False


def test_property_panel_delete_role_aborts_when_target_changed_during_prompt(
    qapp, monkeypatch
):
    """确认期间把编辑目标切到别的角色，也不能按旧名字继续删除。"""

    monkeypatch.setattr(pp, "_ROLE_DELETE_CONFIRM_SUPPRESSED", False)
    monkeypatch.setattr(pp.InfoBar, "warning", lambda **_kwargs: None)
    panel = PropertyPanel()
    panel.set_roles(["角色A", "角色B"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色A"))

    def switch_target_then_confirm(*_args, **_kwargs):
        panel._singer_combo.setCurrentIndex(
            panel._singer_combo.findData("custom:角色B")
        )
        return True, None, True

    monkeypatch.setattr(pp, "fluent_role_delete_dialog", switch_target_then_confirm)
    panel._delete_current_role()

    assert panel.role_names == ["角色A", "角色B"]


def test_property_panel_delete_role_aborts_when_migration_target_vanished(
    qapp, monkeypatch
):
    """确认期间迁移目标角色被删掉 / 改名，不能把引用改写成悬空名。"""

    monkeypatch.setattr(pp, "_ROLE_DELETE_CONFIRM_SUPPRESSED", False)
    warnings: list[str] = []
    monkeypatch.setattr(
        pp.InfoBar,
        "warning",
        lambda **kwargs: warnings.append(str(kwargs.get("content") or "")),
    )
    panel = PropertyPanel()
    panel.set_roles(["角色A", "角色B"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色A"))

    def pick_vanished_target(*_args, **_kwargs):
        # 对话框打开期间「角色B」被另一条路径删掉了。
        panel._role_controller.remove("角色B")
        return True, "角色B", True

    monkeypatch.setattr(pp, "fluent_role_delete_dialog", pick_vanished_target)
    panel._delete_current_role()

    assert "角色A" in panel.role_names
    assert "角色A" in panel.subtitle_style.custom_style_schemes
    assert any("迁移目标" in text for text in warnings)
    assert pp._ROLE_DELETE_CONFIRM_SUPPRESSED is False


def test_property_panel_delete_role_recovers_when_style_update_is_gated(qapp):
    """_update_style 被 _syncing 挡掉时也要把方案表里的旧名清掉。

    否则同名角色只能建成「角色A 2」，内容引用也永远得不到清理。
    """

    panel = PropertyPanel()
    panel.set_roles(["角色A"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色A"))
    panel._confirm_role_deletion = lambda name: ""
    panel._syncing = True

    panel._delete_current_role()

    assert panel.role_names == []
    assert "角色A" not in panel.subtitle_style.custom_style_schemes
    panel._add_custom_scheme("角色A")
    assert panel.role_names == ["角色A"]
    assert "角色A 2" not in panel.subtitle_style.custom_style_schemes


def test_creating_or_renaming_a_role_updates_the_host_selected_scheme(
    qapp, monkeypatch
):
    """新建 / 改名后宿主记住的选中方案必须跟着面板走（写进工程）。"""

    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    provider = _FontMigrationSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    panel = win._property_panel
    assert win._selected_scheme_key == "global"

    panel._add_custom_scheme("角色A")
    assert win._selected_scheme_key == "custom:角色A"
    # 应用级偏好只记 global / 标题（角色属于工程），工程快照才记角色目标。
    assert win._current_project_data()["selected_scheme_key"] == "custom:角色A"

    monkeypatch.setattr(
        pp, "fluent_get_text", lambda *a, **k: ("角色B", True)
    )
    panel._rename_current_role()
    assert win._selected_scheme_key == "custom:角色B"
    assert win._current_project_data()["selected_scheme_key"] == "custom:角色B"


def test_merge_roles_refreshes_title_card_scheme_combo(qapp):
    """自动物化的角色也要出现在标题卡片的「基础配色方案」下拉里。"""

    panel = PropertyPanel()
    panel.set_style(
        Style(
            title_overlays=[
                TitleOverlay(enabled=True, name="标题", text_template="AB")
            ]
        )
    )
    combo = panel._title_cards[0].scheme_combo
    assert combo.findData("自动角色") < 0

    panel.merge_roles(["自动角色"])

    assert combo.findData("自动角色") >= 0


def test_undoing_role_creation_and_deletion_reconciles_the_role_registry(
    qapp, monkeypatch
):
    """撤销新建不留幽灵角色；撤销删除要把角色重新登记回导航与下拉。"""

    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    win = mw.SubtitleRenderWindow(
        embedded=True,
        settings_provider=_FontMigrationSettingsProvider(
            {"style": style_to_dict(Style())}
        ),
    )
    panel = win._property_panel
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("主", 0)], end_ms=1_000)]
    )
    win._apply_timing_track(track, None)
    win._undo_stack.clear()

    panel._add_custom_scheme("角色A")
    win._undo_edit()

    assert "角色A" not in win._style.custom_style_schemes
    assert panel.role_names == []
    assert panel._singer_combo.findData("custom:角色A") == -1
    assert win._selected_scheme_key == "global"

    # 重新建角色并分配给歌词，等过样式撤销合并窗口后再删。
    panel._add_custom_scheme("角色A")
    win._lyrics_panel.roleChangeRequested.emit([0], "角色A")
    time.sleep(1.3)
    panel._confirm_role_deletion = lambda name: ""
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色A"))
    panel._delete_current_role()
    assert panel.role_names == []
    assert "角色A" not in win._style.custom_style_schemes

    win._undo_edit()
    assert "角色A" in win._style.custom_style_schemes
    assert panel.role_names == ["角色A"]
    assert panel._singer_combo.findData("custom:角色A") >= 0
    assert "角色A" in win._merged_role_options()
    assert win._timing_track.lines[0].chars[0].role_label == "角色A"

    win._redo_edit()
    assert panel.role_names == []
    assert panel._singer_combo.findData("custom:角色A") == -1


def test_property_panel_auto_created_role_scheme_is_not_saved_as_preset(qapp):
    panel = PropertyPanel()

    panel.set_roles(["新分色"])

    assert "新分色" in panel.subtitle_style.custom_style_schemes
    assert "新分色" not in panel.preset_schemes


def test_property_panel_existing_project_role_is_not_backfilled_to_presets(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            custom_style_schemes={
                "fhana": SubtitleStyleScheme(fill_color="#123456"),
            }
        )
    )

    panel.set_roles(["fhana"])

    assert panel.subtitle_style.custom_style_schemes["fhana"].fill_color == "#123456"
    assert "fhana" not in panel.preset_schemes


def test_apply_n3_preset_to_global_keeps_ruby_stroke2_follow(qapp):
    """N3 模板应用到全局时，注音描边2 的空槽要保持“跟随主文字”。"""
    panel = PropertyPanel()
    panel._apply_preset_to_current_target(
        SubtitleStyleScheme(
            n3_font_inheritance=True,
            ruby_stroke2_enabled=None,
            ruby_latin_stroke2_enabled=None,
        )
    )

    assert panel.subtitle_style.ruby_stroke2_enabled is None
    assert panel.subtitle_style.ruby_latin_stroke2_enabled is None
    assert (
        panel._ruby_stroke2_enabled_check.checkState()
        is Qt.CheckState.PartiallyChecked
    )
    assert (
        panel._ruby_latin_stroke2_enabled_check.checkState()
        is Qt.CheckState.PartiallyChecked
    )


def test_property_panel_can_apply_preset_to_global_and_role(qapp):
    panel = PropertyPanel()
    preset = SubtitleStyleScheme(fill_color="#12ABCD", font_size_px=88)

    panel._apply_preset_to_current_target(preset)

    assert panel.subtitle_style.fill_color == "#12ABCD"
    assert panel.subtitle_style.font_size_px == 88

    panel.set_roles(["A"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:A"))
    panel._apply_preset_to_current_target(SubtitleStyleScheme(fill_color="#FFCC00"))

    assert panel.subtitle_style.custom_style_schemes["A"].fill_color == "#FFCC00"


def test_property_panel_ruby_anchor_toggle_is_saved_per_role(qapp):
    panel = PropertyPanel()
    panel.set_roles(["导唱符"])
    panel.set_current_scheme_key("custom:导唱符")

    assert panel._ruby_anchor_check.isChecked()

    panel._ruby_anchor_check.setChecked(False)

    scheme = panel.subtitle_style.custom_style_schemes["导唱符"]
    assert scheme.affects_ruby_anchor is False
    assert panel.subtitle_style.affects_ruby_anchor is True

    panel.set_current_scheme_key("global")
    assert panel._ruby_anchor_check.isChecked()


def test_apply_font_to_roles_button_applies_four_slot_cards_to_selected_roles(
    qapp, monkeypatch
):
    """「应用到其他角色」搬字体卡四个槽（含按槽斜体）；卡外的配色、注音锚点不动。"""
    panel = PropertyPanel()
    panel.set_roles(["A", "B", "C"])
    panel.set_current_scheme_key("custom:A")
    panel._update_style(
        font_size_px=88,
        latin_font_size_px=74,
        ruby_font_size_px=45,
        stroke2_enabled=True,
        stroke2_width_px=6,
        italic=True,
        latin_italic=False,
        affects_ruby_anchor=False,
    )
    panel._set_color("fill_color", "#00AAEE")
    calls: list[tuple[str, list[str]]] = []
    icon_specs: list[object] = []

    def fake_get_multiple(parent, title, label, choices, *, icons=None, **kwargs):
        calls.append((title, list(choices)))
        icon_specs.append(list(icons or []))
        return ["B", "C"], True

    monkeypatch.setattr(pp, "fluent_get_multiple", fake_get_multiple)
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._apply_font_to_roles_button.click()

    # 弹窗拿到的候选不含当前角色 A；标题与全局默认也不在角色列表里
    assert calls == [("应用到其他角色", ["B", "C"])]
    # 每个候选角色带一个「未唱/已唱」双色预览图标
    assert len(icon_specs[0]) == 2
    assert all(not icon.isNull() for icon in icon_specs[0])
    style = emitted[-1]
    for name in ("B", "C"):
        scheme = style.custom_style_schemes[name]
        assert scheme.font_size_px == 88
        assert scheme.latin_font_size_px == 74
        assert scheme.ruby_font_size_px == 45
        assert scheme.stroke2_enabled is True
        assert scheme.stroke2_width_px == 6
        # 斜体已按槽纳入字体卡：主组与英数槽独立值一起搬过去
        assert scheme.italic is True
        assert scheme.latin_italic is False
        # 卡外项保持目标角色原值（自动配色），不随源角色改写
        assert scheme.affects_ruby_anchor is not False
        assert scheme.fill_color != "#00AAEE"
    # 源角色与当前选中不变
    assert panel._current_custom_scheme_name() == "A"
    assert style.custom_style_schemes["A"].font_size_px == 88
    assert style.custom_style_schemes["A"].italic is True
    assert style.custom_style_schemes["A"].fill_color == "#00AAEE"


def test_apply_font_to_roles_carries_follow_states_not_global_values(qapp, monkeypatch):
    """源角色的「跟随」槽复制后仍是跟随，不被固化成全局/源的实际生效值。"""
    panel = _role_panel(global_latin=72)
    panel.set_roles(["A", "B"])
    panel.set_current_scheme_key("custom:A")
    _latin_follow_check(panel).setChecked(True)
    scheme_a = panel.subtitle_style.custom_style_schemes["A"]
    assert scheme_a.latin_font_size_px is None
    assert scheme_a.n3_font_inheritance is True

    panel._apply_font_card_to_roles("A", ["B"])

    scheme_b = panel.subtitle_style.custom_style_schemes["B"]
    assert scheme_b.latin_font_size_px is None
    assert scheme_b.n3_font_inheritance is True
    # 渲染口径：B 跟随 B 自己的主文字字号，而不是全局写死的 72
    merged_b = style_for_role(panel.subtitle_style, "B")
    assert merged_b.font_size_px == 120
    assert merged_b.latin_font_size_px is None


def test_apply_font_to_roles_without_other_roles_shows_warning(qapp, monkeypatch):
    panel = PropertyPanel()
    panel.set_roles(["独唱"])
    panel.set_current_scheme_key("custom:独唱")

    def fail_if_dialog_opens(*args, **kwargs):
        raise AssertionError("没有其他角色时不应弹出选择框")

    monkeypatch.setattr(pp, "fluent_get_multiple", fail_if_dialog_opens)
    warnings: list[str] = []
    monkeypatch.setattr(
        pp.InfoBar, "warning", staticmethod(lambda **kwargs: warnings.append(kwargs))
    )

    panel._on_apply_font_to_roles_requested()

    assert warnings and warnings[0]["title"] == "没有可应用的角色"


def test_apply_font_to_roles_cancel_keeps_target_schemes(qapp, monkeypatch):
    panel = PropertyPanel()
    panel.set_roles(["A", "B"])
    panel.set_current_scheme_key("custom:A")
    before = panel.subtitle_style.custom_style_schemes["B"]
    monkeypatch.setattr(
        pp, "fluent_get_multiple", lambda *args, **kwargs: ([], False)
    )

    panel._apply_font_to_roles_button.click()

    assert panel.subtitle_style.custom_style_schemes["B"] is before


def _hover_style_preset(dialog, row, monkeypatch):
    view = dialog._preset_list.viewport()
    position = dialog._preset_list.visualItemRect(dialog._preset_list.item(row)).center()
    global_position = view.mapToGlobal(position)
    monkeypatch.setattr(preset_manager_module, "QCursor", type("Cursor", (), {
        "pos": staticmethod(lambda: global_position),
    }))
    event = QMouseEvent(QEvent.Type.MouseMove, QPointF(position), QPointF(global_position),
                        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(view, event)


def test_style_preset_hover_reuses_async_role_sample_without_selecting_or_applying(qapp, monkeypatch):
    from threading import get_ident

    calls = []
    original = pp._FontSampleCanvas._render_sample_image.__func__

    def render(cls, style, script):
        calls.append((get_ident(), style, script))
        return original(cls, style, script)

    monkeypatch.setattr(pp._FontSampleCanvas, "_render_sample_image", classmethod(render))
    colors = KaraokeColors(after=KaraokeColorState(text=PaintFill(
        mode="gradient_vertical", gradient_stops=[(0, "#D28AF1"), (100, "#6D4187")],
    )))
    preset = StylePreset(name="浅紫渐变", preset_id="purple", scheme=SubtitleStyleScheme(
        karaoke_colors=colors, stroke_width_px=6, stroke2_enabled=True, stroke2_width_px=2,
        decoration_kind="shadow", shadow_offset_x=4,
    ))
    base = Style(font_family="Arial", font_size_px=100, ruby_font_size_px=40)
    dialog = StylePresetManagerDialog(
        {"first": StylePreset(name="first", preset_id="first"), "purple": preset},
        SubtitleStyleScheme(), "当前角色", target_height=720, preview_style=base,
    )
    changes = []
    dialog.presetLibraryChanged.connect(changes.append)
    dialog.show()
    qapp.processEvents()
    current = dialog._preset_list.currentItem()
    focus = QApplication.focusWidget()
    _hover_style_preset(dialog, 1, monkeypatch)
    assert dialog._hover_preview is None
    QTest.qWait(350)
    tip = dialog._hover_preview
    assert tip is not None and tip.isVisible()
    _wait_for_font_preview(tip.preview, qapp)
    assert len(calls) == 1 and calls[0][0] != get_ident()
    rendered = calls[0][1]
    assert rendered.font_family == "Arial"
    assert rendered.font_size_px == 100  # Unspecified font inherits the target's global font.
    assert rendered.stroke_width_px == 4  # Preset geometry is resolved from 1080 to 720.
    assert rendered.stroke2_enabled is True
    assert rendered.decoration_kind == "shadow"
    assert rendered.karaoke_colors == colors
    assert tip.preview.canvas._sample.toImage() == original(pp._FontSampleCanvas, rendered, "japanese")
    assert tip.preview._sample_text == "人" and tip.preview._ruby_text == "ひと"
    assert tip.preview.target_caption.text() == "浅紫渐变"
    assert dialog._preset_list.currentItem() is current
    assert QApplication.focusWidget() is focus
    assert dialog._checked_names() == [] and dialog.applied_scheme() is None
    assert changes == []
    dialog._hide_preset_preview()
    _hover_style_preset(dialog, 1, monkeypatch)
    QTest.qWait(350)
    assert dialog._hover_preview is tip and tip.isVisible()
    assert len(calls) == 1  # Returning to the last sample does not render again.
    dialog.close()
    assert not tip.isVisible()


def test_style_preset_hover_debounces_fast_moves_and_suppresses_hex_tooltip(qapp, monkeypatch):
    from PyQt6.QtGui import QHelpEvent
    from PyQt6.QtWidgets import QToolTip

    dialog = StylePresetManagerDialog({str(i): SubtitleStyleScheme() for i in range(5)}, SubtitleStyleScheme(), "目标")
    dialog.show()
    qapp.processEvents()
    for row in range(5):
        _hover_style_preset(dialog, row, monkeypatch)
        QTest.qWait(20)
        assert dialog._hover_preview is None
    view = dialog._preset_list.viewport()
    position = dialog._preset_list.visualItemRect(dialog._preset_list.item(4)).center()
    help_event = QHelpEvent(QEvent.Type.ToolTip, position, view.mapToGlobal(position))
    QApplication.sendEvent(view, help_event)
    assert help_event.isAccepted() and not QToolTip.isVisible()
    QTest.qWait(350)
    assert dialog._hover_preview.isVisible()
    assert dialog._hover_preview.preview.target_caption.text() == "4"
    _wait_for_font_preview(dialog._hover_preview.preview, qapp)
    dialog.close()


def test_style_preset_hover_switch_discards_a_slow_previous_render(qapp, monkeypatch):
    from threading import Event

    started, release = Event(), Event()
    original = pp._FontSampleCanvas._render_sample_image.__func__
    calls = []

    def slow_first_render(cls, style, script):
        calls.append(style)
        if len(calls) == 1:
            started.set()
            release.wait(3)
        return original(cls, style, script)

    monkeypatch.setattr(pp._FontSampleCanvas, "_render_sample_image", classmethod(slow_first_render))
    dialog = StylePresetManagerDialog({
        "first": SubtitleStyleScheme(fill_color="#FF0000"),
        "second": SubtitleStyleScheme(fill_color="#00FF00"),
    }, SubtitleStyleScheme(), "目标")
    dialog.show()
    qapp.processEvents()
    try:
        _hover_style_preset(dialog, 0, monkeypatch)
        for _ in range(100):
            QTest.qWait(10)
            if started.is_set():
                break
        assert started.is_set()
        tip = dialog._hover_preview
        _hover_style_preset(dialog, 1, monkeypatch)
        QTest.qWait(350)
        assert dialog._hover_preview is tip
        assert len(calls) == 1  # One worker at a time, with only the latest request pending.
        assert tip.preview.target_caption.text() == "second"
        release.set()
        _wait_for_font_preview(tip.preview, qapp)
        assert len(calls) == 2 and calls[-1].fill_color == "#00FF00"
        assert tip.preview.canvas._sample.toImage() == original(pp._FontSampleCanvas, calls[-1], "japanese")
    finally:
        release.set()
        dialog.close()


def test_style_preset_hover_long_name_stays_within_screen(qapp, monkeypatch):
    name = "渐变角色方案" * 30
    dialog = StylePresetManagerDialog({"preset": StylePreset(name=name, preset_id="preset")}, SubtitleStyleScheme(), "目标")
    available = dialog.screen().availableGeometry()
    dialog.move(available.right() - dialog.width(), available.bottom() - dialog.height())
    dialog.show()
    qapp.processEvents()
    _hover_style_preset(dialog, 0, monkeypatch)
    QTest.qWait(350)
    tip = dialog._hover_preview
    assert tip is not None and tip.isVisible()
    assert tip.width() < 200
    assert available.contains(tip.geometry())
    assert tip.preview.target_caption.accessibleName() == name
    dialog.close()


@pytest.mark.parametrize("action", ["leave", "press", "scroll", "filter", "reorder", "close"])
def test_style_preset_hover_hides_during_other_list_operations(qapp, monkeypatch, action):
    from PyQt6.QtCore import QModelIndex

    dialog = StylePresetManagerDialog({str(i): SubtitleStyleScheme() for i in range(30)}, SubtitleStyleScheme(), "目标")
    dialog.show()
    qapp.processEvents()
    _hover_style_preset(dialog, 0, monkeypatch)
    QTest.qWait(350)
    tip = dialog._hover_preview
    assert tip is not None and tip.isVisible()
    if action == "leave":
        QApplication.sendEvent(dialog._preset_list.viewport(), QEvent(QEvent.Type.Leave))
    elif action == "press":
        pos = dialog._preset_list.visualItemRect(dialog._preset_list.item(0)).center()
        QTest.mousePress(dialog._preset_list.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        QTest.mouseRelease(dialog._preset_list.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    elif action == "scroll":
        dialog._preset_list.verticalScrollBar().setValue(20)
    elif action == "filter":
        dialog._filter_edit.setText("29")
    elif action == "reorder":
        assert dialog._preset_list.model().moveRows(QModelIndex(), 0, 1, QModelIndex(), 3)
    else:
        dialog.close()
    assert not tip.isVisible()
    assert not dialog._hover_preview_timer.isActive()
    dialog.close()


def test_style_preset_manager_dialog_saves_current_scheme(qapp):
    dialog = StylePresetManagerDialog(
        presets={},
        current_scheme=SubtitleStyleScheme(fill_color="#123456", font_size_px=77),
        target_label="全局默认",
    )

    assert dialog.add_preset("蓝色方案", "常用")

    presets = dialog.preset_schemes()
    assert presets["蓝色方案"].group == "常用"
    assert presets["蓝色方案"].scheme.fill_color == "#123456"
    assert presets["蓝色方案"].scheme.font_size_px == 77
    assert dialog._preset_list.count() == 1


@pytest.mark.parametrize("mode", ["solid", "gradient_horizontal", "gradient_vertical", "split_vertical", "image"])
def test_style_preset_swatches_use_saved_matrix_and_keep_list_concise(qapp, tmp_path, mode):
    from krok_helper.subtitle_render.frontend.widgets.role_colors import (
        role_swatch_icon, role_swatch_state,
    )

    texture = QImage(8, 8, QImage.Format.Format_ARGB32)
    texture.fill(QColor("#FF0000"))
    texture_path = tmp_path / "texture.png"
    assert texture.save(str(texture_path))
    after = PaintFill(
        mode=mode, color="#FF0000" if mode == "solid" else "#FF5A6F",
        gradient_stops=[(0, "#FF0000"), (100, "#0000FF")],
        split_stops=[(0, "#FF0000"), (50, "#0000FF"), (100, "#0000FF")],
        image_path=str(texture_path),
    )
    scheme = SubtitleStyleScheme(
        fill_color="#FF5A6F", base_color="#FFFFFF", font_family="Arial",
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=PaintFill(color="#00FF00")),
            after=KaraokeColorState(text=after),
        ),
    )
    dialog = StylePresetManagerDialog({}, scheme, "测试角色", existing_role_names={"测试角色"})
    assert dialog.add_preset("测试角色")
    item = dialog._preset_list.item(0)
    assert "#" not in item.text()
    assert "同名角色" in item.text()
    assert "走字前：#00FF00" in item.toolTip()
    assert "独立保存" in item.toolTip()
    image = item.icon().pixmap(50, 22).toImage()
    assert image.pixelColor(12, 10) == QColor("#00FF00")
    if mode in {"solid", "image"}:
        assert image.pixelColor(38, 10) == QColor("#FF0000")
    elif mode == "gradient_horizontal":
        assert image.pixelColor(29, 10).red() > 200
        assert image.pixelColor(46, 10).blue() > 200
    else:
        assert image.pixelColor(38, 3).red() > 200
        assert image.pixelColor(38, 18).blue() > 200

    # 把同一组渐变/图片放在走字前，检查角色图标两层分别取对字段。
    before = KaraokeColorState(text=after, stroke=PaintFill(color="#123456"))
    role_scheme = replace(scheme, karaoke_colors=KaraokeColors(before=before))
    state = role_swatch_state(Style(custom_style_schemes={"测试角色": role_scheme}), "测试角色")
    role_image = role_swatch_icon(state).pixmap(24, 24).toImage()
    assert role_image.pixelColor(4, 12) == QColor("#123456")
    if mode in {"solid", "image"}:
        assert role_image.pixelColor(12, 12) == QColor("#FF0000")
    elif mode == "gradient_horizontal":
        assert role_image.pixelColor(7, 12).red() > role_image.pixelColor(16, 12).red()
    else:
        assert role_image.pixelColor(12, 7).red() > role_image.pixelColor(12, 16).red()


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
def test_role_swatch_uses_target_pixel_grid(qapp, scale):
    """收起态的直接绘制与菜单索取的位图都在目标设备的像素网格上画圆。"""
    from PyQt6.QtGui import QIcon, QPainter
    from krok_helper.subtitle_render.frontend.widgets.role_colors import role_swatch_icon

    state = KaraokeColorState(text=PaintFill(color="#F2E6FF"), stroke=PaintFill(color="#603882"))
    icon = role_swatch_icon(state)
    logical = QSize(24, 24)
    physical = logical * scale
    surface = QImage(physical, QImage.Format.Format_ARGB32_Premultiplied)
    surface.setDevicePixelRatio(scale)
    surface.fill(Qt.GlobalColor.transparent)
    painter = QPainter(surface)
    icon.paint(painter, QRect(QPoint(0, 0), logical))
    painter.end()

    # 菜单选中态也保留原色；高倍率时不能把原先的 24 像素放大充数。
    pixmap = icon.pixmap(logical, scale, QIcon.Mode.Selected)
    assert pixmap.size() == physical
    assert pixmap.devicePixelRatio() == pytest.approx(scale)
    menu = pixmap.toImage()
    for image in (surface, menu):
        assert image.pixelColor(round(12 * scale), round(12 * scale)) == QColor("#F2E6FF")
        assert image.pixelColor(round(4 * scale), round(12 * scale)) == QColor("#603882")
    if scale > 1:
        enlarged = icon.pixmap(logical, 1.0).toImage().scaled(
            physical, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation,
        )
        # 检查斜向边缘的抗锯齿覆盖率，排除「低清位图 + 平滑插值」。
        for image in (surface, menu):
            assert any(
                abs(image.pixelColor(x, y).alpha() - enlarged.pixelColor(x, y).alpha()) > 10
                for x in range(physical.width() // 2) for y in range(physical.height() // 2)
            )


def test_style_preset_swatches_keep_legacy_colors_and_show_transparency(qapp):
    from PyQt6.QtGui import QIcon

    legacy = preset_manager_module._scheme_icon(SubtitleStyleScheme(base_color="#123456", fill_color="#654321"))
    image = legacy.pixmap(50, 22).toImage()
    assert image.pixelColor(12, 10) == QColor("#123456")
    assert image.pixelColor(38, 10) == QColor("#654321")
    for mode in QIcon.Mode:
        for state in QIcon.State:
            assert legacy.pixmap(QSize(50, 22), mode, state).toImage() == image
    transparent = SubtitleStyleScheme(karaoke_colors=KaraokeColors(
        after=KaraokeColorState(text=PaintFill(color="#00000000")),
    ))
    image = preset_manager_module._scheme_icon(transparent).pixmap(50, 22).toImage()
    assert image.pixelColor(29, 3) != image.pixelColor(33, 3)
    assert image.pixelColor(29, 3).alpha() == 255


def test_style_preset_manager_checked_item_is_applied_after_reopening(qapp):
    presets = {
        "preset-a": StylePreset(
            name="方案 A",
            preset_id="preset-a",
            scheme=SubtitleStyleScheme(font_family="Arial", fill_color="#AA0000"),
        ),
        "preset-b": StylePreset(
            name="方案 B",
            preset_id="preset-b",
            scheme=SubtitleStyleScheme(font_family="Consolas", fill_color="#00BB00"),
        ),
    }

    first = StylePresetManagerDialog(
        presets=presets,
        current_scheme=SubtitleStyleScheme(),
        target_label="当前角色",
    )
    first._preset_list.setCurrentRow(0)
    first._on_apply()
    assert first.applied_scheme().font_family == "Arial"

    reopened = StylePresetManagerDialog(
        presets=presets,
        current_scheme=first.applied_scheme(),
        target_label="当前角色",
    )
    assert reopened._selected_name() == "preset-a"

    reopened._preset_list.item(1).setCheckState(Qt.CheckState.Checked)
    assert reopened._selected_name() == "preset-b"

    reopened._on_apply()
    applied = reopened.applied_scheme()
    assert applied.font_family == "Consolas"
    assert applied.fill_color == "#00BB00"


def test_style_preset_library_forms_use_fluent_controls(qapp):
    details = _StylePresetDetailsDialog(
        name="A", group="作品一", groups=["作品一", "作品二"]
    )
    manager = StylePresetManagerDialog(
        presets={"A": StylePreset(name="A", group="作品一")},
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )
    confirmation = FluentMessageDialog("确认", "确认内容", manager)

    assert isinstance(details.name_edit, LineEdit)
    assert isinstance(details.group_combo, EditableComboBox)
    assert isinstance(details.ok_button, PrimaryPushButton)
    assert isinstance(manager._import_n3_btn, PushButton)
    assert manager._import_n3_btn.text() == "从 N3 导入"
    assert manager.findChildren(SubtitleLabel)
    assert isinstance(confirmation, Dialog)
    assert isinstance(confirmation.yesButton, PrimaryPushButton)
    confirmation.close()
    details.close()
    manager.close()
    confirmation.deleteLater()
    details.deleteLater()
    manager.deleteLater()
    qapp.processEvents()


def test_common_input_dialogs_use_qfluentwidgets_controls(qapp):
    text_dialog = FluentTextInputDialog("新建角色", "角色名称", text="主唱")
    int_dialog = FluentIntInputDialog(
        "图片序列帧率",
        "源帧率（每秒图片数）",
        value=60,
        minimum=1,
        maximum=240,
    )

    assert isinstance(text_dialog.control, LineEdit)
    assert text_dialog.value() == "主唱"
    assert isinstance(int_dialog.control, SpinBox)
    assert int_dialog.value() == 60
    assert int_dialog.control.minimum() == 1
    assert int_dialog.control.maximum() == 240
    assert isinstance(text_dialog.ok_button, PrimaryPushButton)
    assert isinstance(int_dialog.ok_button, PrimaryPushButton)
    assert not text_dialog.findChildren(SubtitleLabel)
    assert not int_dialog.findChildren(SubtitleLabel)

    text_dialog.close()
    int_dialog.close()
    text_dialog.deleteLater()
    int_dialog.deleteLater()
    qapp.processEvents()


def test_multi_choice_dialog_reports_ticked_subset(qapp):
    dialog = FluentMultiChoiceDialog(
        "应用到其他角色",
        "选择角色：",
        ["主唱", "和声", "导唱符"],
    )

    # 默认全选，确认按钮实时显示将要应用的数量
    assert dialog.value() == ["主唱", "和声", "导唱符"]
    assert dialog.ok_button.text() == "应用（3）"
    assert dialog.ok_button.isEnabled()
    assert dialog._selection_stats.text() == "已选 3/3"

    dialog.set_checked_names(["和声"])
    assert dialog.value() == ["和声"]
    assert dialog.ok_button.text() == "应用（1）"
    assert dialog._selection_stats.text() == "已选 1/3"

    dialog._clear_button.click()
    assert dialog.value() == []
    assert dialog.ok_button.text() == "应用（0）"
    assert not dialog.ok_button.isEnabled()  # 0 个时不能误确认

    dialog._select_all_button.click()
    assert dialog.value() == ["主唱", "和声", "导唱符"]

    dialog.close()
    dialog.deleteLater()
    qapp.processEvents()


def test_multi_choice_dialog_clicking_name_toggles(qapp):
    """点行内名称部分也要能切换勾选，而不是只有小指示器可以点。"""
    dialog = FluentMultiChoiceDialog(
        "应用到其他角色",
        "选择角色：",
        ["主唱", "和声"],
    )
    dialog.show()
    qapp.processEvents()
    item_list = dialog._list
    rect = item_list.visualItemRect(item_list.item(0))

    # 默认全选；点行中部（名称区域，避开左侧指示器）→ 取消勾选
    QTest.mouseClick(
        item_list.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(rect.left() + rect.width() - 30, rect.center().y()),
    )
    assert item_list.item(0).checkState() == Qt.CheckState.Unchecked
    assert dialog.ok_button.text() == "应用（1）"

    # 点指示器本身：Qt 已切换一次，不能被二次翻转
    QTest.mouseClick(
        item_list.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(rect.left() + 10, rect.center().y()),
    )
    assert item_list.item(0).checkState() == Qt.CheckState.Checked
    assert dialog.value() == ["主唱", "和声"]

    dialog.close()
    dialog.deleteLater()
    qapp.processEvents()


def test_style_preset_manager_requires_explicit_exact_pair_overwrite(qapp):
    dialog = StylePresetManagerDialog(
        presets={
            "蓝色方案": StylePreset(
                name="蓝色方案",
                group="旧分组",
                scheme=SubtitleStyleScheme(fill_color="#111111"),
            )
        },
        current_scheme=SubtitleStyleScheme(fill_color="#222222"),
        target_label="全局默认",
    )

    assert not dialog.add_preset("蓝色方案", "旧分组")
    assert dialog.preset_schemes()["蓝色方案"].scheme.fill_color == "#111111"

    assert dialog.add_preset("蓝色方案", "旧分组", overwrite=True)
    preset = dialog.preset_schemes()["蓝色方案"]
    assert preset.group == "旧分组"
    assert preset.scheme.fill_color == "#222222"


def test_style_preset_manager_allows_same_name_in_different_groups(qapp):
    dialog = StylePresetManagerDialog(
        presets={
            "preset-a": StylePreset(
                name="蓝色方案",
                group="作品一",
                scheme=SubtitleStyleScheme(fill_color="#111111"),
            )
        },
        current_scheme=SubtitleStyleScheme(fill_color="#222222"),
        target_label="角色 A",
    )

    assert dialog.add_preset("蓝色方案", "作品二")

    matches = [
        preset
        for preset in dialog.preset_schemes().values()
        if preset.name == "蓝色方案"
    ]
    assert {(preset.group, preset.scheme.fill_color) for preset in matches} == {
        ("作品一", "#111111"),
        ("作品二", "#222222"),
    }


def test_style_preset_manager_overwrites_only_exact_name_and_group(qapp):
    dialog = StylePresetManagerDialog(
        presets={
            "preset-a": StylePreset(
                name="蓝色方案",
                group="作品一",
                scheme=SubtitleStyleScheme(fill_color="#111111"),
            ),
            "preset-b": StylePreset(
                name="蓝色方案",
                group="作品二",
                scheme=SubtitleStyleScheme(fill_color="#222222"),
            ),
        },
        current_scheme=SubtitleStyleScheme(fill_color="#333333"),
        target_label="角色 A",
    )

    assert not dialog.add_preset("蓝色方案", "作品二")
    assert dialog.add_preset("蓝色方案", "作品二", overwrite=True)

    matches = [
        preset
        for preset in dialog.preset_schemes().values()
        if preset.name == "蓝色方案"
    ]
    assert {(preset.group, preset.scheme.fill_color) for preset in matches} == {
        ("作品一", "#111111"),
        ("作品二", "#333333"),
    }


def test_style_preset_manager_same_name_save_respects_confirmation(qapp, monkeypatch):
    dialog = StylePresetManagerDialog(
        presets={
            "蓝色方案": StylePreset(
                name="蓝色方案",
                group="旧分组",
                scheme=SubtitleStyleScheme(fill_color="#111111"),
            )
        },
        current_scheme=SubtitleStyleScheme(fill_color="#222222"),
        target_label="角色 A",
    )
    monkeypatch.setattr(
        dialog, "_prompt_preset_details", lambda *_args: ("蓝色方案", "旧分组")
    )
    monkeypatch.setattr(dialog, "_confirm_overwrite", lambda _name: "cancel")

    dialog._on_save_current()
    assert dialog.preset_schemes()["蓝色方案"].scheme.fill_color == "#111111"

    monkeypatch.setattr(dialog, "_confirm_overwrite", lambda _name: "overwrite")
    dialog._on_save_current()
    preset = dialog.preset_schemes()["蓝色方案"]
    assert preset.group == "旧分组"
    assert preset.scheme.fill_color == "#222222"


def test_style_preset_settings_migrate_legacy_entries_and_roundtrip_groups():
    loaded = mw._style_presets_from_dict(
        {
            "旧预设": {"fill_color": "#123456"},
            "新预设": {
                "group": "作品一",
                "scheme": {"fill_color": "#ABCDEF", "font_size_px": 72},
                "source_type": "n3_font_template",
                "source_data": {"guid": "demo", "payload": {"SettingsName": "新预设"}},
            },
        }
    )

    assert loaded["旧预设"].group == ""
    assert loaded["旧预设"].scheme.fill_color == "#123456"
    assert loaded["新预设"].group == "作品一"
    assert loaded["新预设"].scheme.font_size_px == 72
    assert loaded["新预设"].source_type == "n3_font_template"
    assert loaded["新预设"].source_data["guid"] == "demo"

    payload = {
        item["name"]: item for item in mw._style_presets_to_dict(loaded)
    }
    assert payload["旧预设"]["group"] == ""
    assert payload["旧预设"]["scheme"]["fill_color"] == "#123456"
    assert payload["新预设"]["group"] == "作品一"
    assert payload["新预设"]["source_type"] == "n3_font_template"
    assert payload["新预设"]["source_data"]["guid"] == "demo"


def test_style_preset_settings_roundtrip_cross_group_duplicate_names():
    loaded = mw._style_presets_from_dict(
        [
            {
                "id": "preset-a",
                "name": "蓝色方案",
                "group": "作品一",
                "scheme": {"fill_color": "#111111"},
            },
            {
                "id": "preset-b",
                "name": "蓝色方案",
                "group": "作品二",
                "scheme": {"fill_color": "#222222"},
            },
        ]
    )

    assert set(loaded) == {"preset-a", "preset-b"}
    assert {preset.name for preset in loaded.values()} == {"蓝色方案"}
    assert {preset.group for preset in loaded.values()} == {"作品一", "作品二"}

    payload = mw._style_presets_to_dict(loaded)
    assert isinstance(payload, list)
    assert {(item["id"], item["name"], item["group"]) for item in payload} == {
        ("preset-a", "蓝色方案", "作品一"),
        ("preset-b", "蓝色方案", "作品二"),
    }


def test_style_preset_manager_dialog_imports_multiple_selected_schemes(qapp):
    dialog = StylePresetManagerDialog(
        presets={
            "A": StylePreset(
                name="A", group="作品一", scheme=SubtitleStyleScheme(fill_color="#111111")
            ),
            "B": StylePreset(
                name="B", group="作品二", scheme=SubtitleStyleScheme(fill_color="#222222")
            ),
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )

    dialog._preset_list.item(0).setCheckState(Qt.CheckState.Checked)
    dialog._preset_list.item(1).setCheckState(Qt.CheckState.Checked)
    dialog._on_import_selected()

    imported = dialog.imported_schemes()
    assert set(imported) == {"A", "B"}
    assert imported["A"].scheme.fill_color == "#111111"
    assert imported["B"].scheme.fill_color == "#222222"


def test_style_preset_manager_requires_one_choice_for_cross_group_same_name(
    qapp, monkeypatch
):
    dialog = StylePresetManagerDialog(
        presets={
            "preset-a": StylePreset(name="A", group="作品一"),
            "preset-b": StylePreset(name="A", group="作品二"),
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )
    for index in range(dialog._preset_list.count()):
        dialog._preset_list.item(index).setCheckState(Qt.CheckState.Checked)
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        pp.InfoBar,
        "warning",
        lambda **kwargs: warnings.append((kwargs["title"], kwargs["content"])),
    )

    dialog._on_import_selected()

    assert dialog.imported_schemes() == {}
    assert warnings == [
        ("存在同名预设", "同名预设不能同时导入为项目角色，请只选择其中一个：A")
    ]


def test_style_preset_manager_leaves_new_n3_templates_unchecked_after_import(
    qapp, monkeypatch
):
    imported_templates = tuple(
        N3TemplateLoadResult(
            path=Path(f"{name}.tpl"),
            guid=f"guid-{name}",
            name=name,
            preset=StylePreset(
                name=name,
                scheme=SubtitleStyleScheme(fill_color=color),
                source_type="n3_font_template",
            ),
        )
        for name, color in (("N3 角色 A", "#111111"), ("N3 角色 B", "#222222"))
    )
    monkeypatch.setattr(
        preset_manager_module,
        "find_n3_template_files",
        lambda: [item.path for item in imported_templates],
    )
    monkeypatch.setattr(
        preset_manager_module,
        "fluent_choice",
        lambda *_args, **_kwargs: 0,
    )
    monkeypatch.setattr(
        preset_manager_module,
        "load_n3_font_templates",
        lambda *_args, **_kwargs: N3TemplateBatchResult(
            templates=imported_templates,
            skipped=(),
            failed=(),
        ),
    )
    monkeypatch.setattr(pp.InfoBar, "success", lambda **_kwargs: None)
    dialog = StylePresetManagerDialog(
        presets={"旧预设": StylePreset(name="旧预设")},
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )

    dialog._on_import_n3()

    assert dialog._checked_names() == []
    assert not dialog._import_btn.isEnabled()
    dialog._on_import_selected()
    assert dialog.imported_schemes() == {}


def test_style_preset_manager_publishes_n3_import_before_dialog_closes(
    qapp, monkeypatch
):
    imported = N3TemplateLoadResult(
        path=Path("n3-template.tpl"),
        guid="guid-n3-template",
        name="N3 模板",
        preset=StylePreset(
            name="N3 模板",
            group="N3",
            scheme=SubtitleStyleScheme(fill_color="#123456"),
            source_type="n3_font_template",
            source_data={"payload": {"SettingsName": "N3 模板"}},
        ),
    )
    monkeypatch.setattr(
        preset_manager_module,
        "find_n3_template_files",
        lambda: [imported.path],
    )
    monkeypatch.setattr(
        preset_manager_module,
        "fluent_choice",
        lambda *_args, **_kwargs: 0,
    )
    monkeypatch.setattr(
        preset_manager_module,
        "load_n3_font_templates",
        lambda *_args, **_kwargs: N3TemplateBatchResult(
            templates=(imported,), skipped=(), failed=()
        ),
    )
    monkeypatch.setattr(pp.InfoBar, "success", lambda **_kwargs: None)
    dialog = StylePresetManagerDialog(
        presets={},
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )
    published: list[dict[str, StylePreset]] = []
    dialog.presetLibraryChanged.connect(published.append)

    dialog._on_import_n3()

    assert len(published) == 1
    saved = next(iter(published[0].values()))
    assert saved.name == "N3 模板"
    assert saved.source_type == "n3_font_template"
    assert dialog.result() == 0


def test_style_preset_save_normalizes_scheme_to_reference_height(qapp):
    """720p 工程保存的预设统一换算到基准高度 1080 入库。"""

    dialog = StylePresetManagerDialog(
        presets={},
        current_scheme=SubtitleStyleScheme(font_size_px=48, stroke_width_px=6),
        target_label="角色A",
        target_height=720,
    )

    assert dialog.add_preset("角色A") is True

    saved = dialog.preset_schemes()["角色A"]
    assert saved.reference_height == 1080
    assert saved.scheme.font_size_px == 72
    assert saved.scheme.stroke_width_px == 9


def test_style_preset_apply_rescales_to_project_output_height(qapp):
    dialog = StylePresetManagerDialog(
        presets={
            "p": StylePreset(
                name="角色A",
                scheme=SubtitleStyleScheme(font_size_px=54),
                preset_id="p",
            )
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="角色A",
        target_height=720,
    )
    dialog._preset_list.setCurrentRow(0)

    dialog._on_apply()

    applied = dialog.applied_scheme()
    assert applied is not None
    assert applied.font_size_px == 36
    # 应用只做换算，不把目标高度的值回写进库。
    assert dialog.preset_schemes()["p"].scheme.font_size_px == 54
    assert dialog.preset_schemes()["p"].reference_height == 1080


def test_style_preset_import_selected_rescales_schemes_to_project_height(qapp):
    dialog = StylePresetManagerDialog(
        presets={
            "p": StylePreset(
                name="角色A",
                scheme=SubtitleStyleScheme(font_size_px=54),
                preset_id="p",
            )
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
        target_height=720,
    )
    dialog._preset_list.item(0).setCheckState(Qt.CheckState.Checked)

    dialog._on_import_selected()

    imported = dialog.imported_schemes()
    assert imported["p"].scheme.font_size_px == 36
    assert imported["p"].reference_height == 720


def test_resolve_preset_for_target_scales_user_preset_keeps_identity():
    from krok_helper.subtitle_render.frontend.properties.preset_manager import (
        resolve_preset_for_target,
    )

    preset = StylePreset(
        name="角色A",
        group="常用",
        scheme=SubtitleStyleScheme(font_size_px=54),
        preset_id="pid",
    )

    resolved = resolve_preset_for_target(preset, target_height=720)

    assert resolved.scheme.font_size_px == 36
    assert (resolved.name, resolved.group, resolved.preset_id) == ("角色A", "常用", "pid")
    assert resolved.reference_height == 720
    # 库内原值不被就地修改。
    assert preset.scheme.font_size_px == 54
    assert preset.reference_height == 1080


def test_style_preset_manager_filters_groups_without_losing_checks(qapp):
    dialog = StylePresetManagerDialog(
        presets={
            "A": StylePreset(name="A", group="作品一"),
            "B": StylePreset(name="B", group="作品二"),
            "C": StylePreset(name="C", group=""),
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )
    item_a = next(
        dialog._preset_list.item(index)
        for index in range(dialog._preset_list.count())
        if dialog._preset_list.item(index).data(Qt.ItemDataRole.UserRole) == "A"
    )
    item_a.setCheckState(Qt.CheckState.Checked)

    dialog._group_filter.setCurrentIndex(dialog._group_filter.findData("作品二"))
    qapp.processEvents()

    assert item_a.isHidden()
    assert item_a.checkState() == Qt.CheckState.Checked
    assert dialog._checked_names() == ["A"]


def test_style_preset_manager_sets_group_for_checked_items(qapp, monkeypatch):
    dialog = StylePresetManagerDialog(
        presets={
            "A": StylePreset(name="A", group="旧分组"),
            "B": StylePreset(name="B", group=""),
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )
    for index in range(dialog._preset_list.count()):
        dialog._preset_list.item(index).setCheckState(Qt.CheckState.Checked)
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.properties.preset_manager.fluent_get_editable_choice",
        lambda *args, **kwargs: ("新分组", True),
    )

    dialog._on_set_group()

    assert {preset.group for preset in dialog.preset_schemes().values()} == {"新分组"}
    assert dialog._group_filter.findData("新分组") >= 0


def test_property_panel_imports_selected_presets_as_role_schemes(qapp):
    panel = PropertyPanel()

    panel._import_preset_schemes(
        {
            "A": StylePreset(name="A", scheme=SubtitleStyleScheme(fill_color="#111111")),
            "B": StylePreset(name="B", scheme=SubtitleStyleScheme(fill_color="#222222")),
        }
    )

    assert panel._singer_combo.findData("custom:A") >= 0
    assert panel._singer_combo.findData("custom:B") >= 0
    assert panel.subtitle_style.custom_style_schemes["A"].fill_color == "#111111"
    assert panel.subtitle_style.custom_style_schemes["B"].fill_color == "#222222"


def test_property_panel_imports_only_one_cross_group_same_name_role(qapp):
    panel = PropertyPanel()

    panel._import_preset_schemes(
        {
            "preset-a": StylePreset(
                name="A",
                group="作品一",
                scheme=SubtitleStyleScheme(fill_color="#111111"),
            ),
            "preset-b": StylePreset(
                name="A",
                group="作品二",
                scheme=SubtitleStyleScheme(fill_color="#222222"),
            ),
        }
    )

    assert panel.role_names == ["A"]
    assert set(panel.subtitle_style.custom_style_schemes) >= {"A"}
    assert "preset-a" not in panel.subtitle_style.custom_style_schemes
    assert "preset-b" not in panel.subtitle_style.custom_style_schemes


def test_property_panel_publishes_role_registry_changes_once(qapp):
    panel = PropertyPanel()
    changes: list[list[str]] = []
    panel.rolesChanged.connect(lambda names: changes.append(list(names)))

    panel.set_roles(["A"])
    panel.merge_roles(["A", "B"])
    panel.merge_roles(["B"])

    assert changes == [["A"], ["A", "B"]]


def test_property_panel_batch_import_does_not_overwrite_existing_project_role(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            custom_style_schemes={
                "A": SubtitleStyleScheme(fill_color="#AAAAAA"),
            }
        )
    )
    panel.set_roles(["A"])

    panel._import_preset_schemes(
        {
            "A": StylePreset(name="A", scheme=SubtitleStyleScheme(fill_color="#111111")),
            "B": StylePreset(name="B", scheme=SubtitleStyleScheme(fill_color="#222222")),
        }
    )

    assert panel.subtitle_style.custom_style_schemes["A"].fill_color == "#AAAAAA"
    assert panel.subtitle_style.custom_style_schemes["B"].fill_color == "#222222"


def test_property_panel_deleting_preset_keeps_same_named_project_role(qapp):
    panel = PropertyPanel()
    panel.set_preset_schemes(
        {"A": StylePreset(name="A", scheme=SubtitleStyleScheme(fill_color="#111111"))}
    )
    panel.set_roles(["A"])

    panel._set_preset_schemes_from_dialog({})

    assert "A" not in panel.preset_schemes
    assert panel.subtitle_style.custom_style_schemes["A"].fill_color == "#111111"
    assert panel._singer_combo.findData("custom:A") >= 0


def test_style_preset_manager_dialog_deletes_only_library_entry(qapp, monkeypatch):
    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.properties.preset_manager.fluent_question",
        lambda *args, **kwargs: True,
    )
    dialog = StylePresetManagerDialog(
        presets={
            "A": StylePreset(name="A", scheme=SubtitleStyleScheme(fill_color="#111111"))
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )

    dialog._preset_list.item(0).setCheckState(Qt.CheckState.Checked)
    dialog._on_delete()

    assert "A" not in dialog.preset_schemes()


def test_property_panel_dialog_library_changes_do_not_remove_project_roles(qapp, monkeypatch):
    panel = PropertyPanel()
    panel.set_preset_schemes(
        {"A": StylePreset(name="A", scheme=SubtitleStyleScheme(fill_color="#111111"))}
    )
    panel.set_roles(["A"])

    class FakeSignal:
        def connect(self, callback):
            self._callback = callback

        def emit(self, payload):
            self._callback(payload)

    class FakeDialog:
        def __init__(self, *args, **kwargs):
            self.presetLibraryChanged = FakeSignal()
            self.presetOrderChanged = FakeSignal()
            self.finished = FakeSignal()

        def exec(self):
            self.presetLibraryChanged.emit({})
            return 0

        def preset_schemes(self):
            return {}

        def imported_schemes(self):
            return {}

        def applied_scheme(self):
            return None

    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.properties.property_panel.StylePresetManagerDialog",
        FakeDialog,
    )

    panel._open_preset_manager()

    assert "A" not in panel.preset_schemes
    assert panel.subtitle_style.custom_style_schemes["A"].fill_color == "#111111"
    assert panel._singer_combo.findData("custom:A") >= 0


def test_n3_preset_import_is_persisted_before_manager_dialog_closes(qapp, monkeypatch):
    provider = _FontMigrationSettingsProvider({})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    imported = StylePreset(
        name="N3 模板",
        group="N3",
        scheme=SubtitleStyleScheme(fill_color="#123456"),
        preset_id="n3-template",
        source_type="n3_font_template",
        source_data={"payload": {"SettingsName": "N3 模板"}},
    )

    class FakeSignal:
        def connect(self, callback):
            self._callback = callback

        def emit(self, payload):
            self._callback(payload)

    class FakeDialog:
        def __init__(self, *args, **kwargs):
            self.presetLibraryChanged = FakeSignal()
            self.presetOrderChanged = FakeSignal()
            self.finished = FakeSignal()

        def exec(self):
            self.presetLibraryChanged.emit({"n3-template": imported})
            saved = provider.data["style_presets"]
            assert [(item["id"], item["source_type"]) for item in saved] == [
                ("n3-template", "n3_font_template")
            ]
            return 0

        def preset_schemes(self):
            return {"n3-template": imported}

        def imported_schemes(self):
            return {}

        def applied_scheme(self):
            return None

    monkeypatch.setattr(pp, "StylePresetManagerDialog", FakeDialog)

    win._property_panel._open_preset_manager()

    reloaded = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert reloaded._style_presets["n3-template"].name == "N3 模板"
    assert reloaded._style_presets["n3-template"].source_data == imported.source_data


def test_property_panel_can_add_custom_scheme(qapp):
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._set_color("fill_color", "#123456")
    panel._add_custom_scheme("蓝色方案")

    assert "蓝色方案" in panel.subtitle_style.custom_style_schemes
    assert emitted[-1].custom_style_schemes["蓝色方案"].fill_color == "#123456"
    assert panel._singer_combo.currentData() == "custom:蓝色方案"

    panel._font_size_spin.setValue(77)
    assert emitted[-1].custom_style_schemes["蓝色方案"].font_size_px == 77


def test_property_panel_rejects_renaming_role_to_existing_project_name(
    qapp, monkeypatch
):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            custom_style_schemes={
                "A": SubtitleStyleScheme(fill_color="#111111"),
                "B": SubtitleStyleScheme(fill_color="#222222"),
            }
        )
    )
    panel.set_roles(["A", "B"])
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:A"))
    monkeypatch.setattr(pp, "fluent_get_text", lambda *_args, **_kwargs: ("B", True))
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        pp.InfoBar,
        "warning",
        lambda **kwargs: warnings.append((kwargs["title"], kwargs["content"])),
    )

    panel._rename_current_role()

    assert panel.role_names == ["A", "B"]
    assert panel.subtitle_style.custom_style_schemes["A"].fill_color == "#111111"
    assert panel.subtitle_style.custom_style_schemes["B"].fill_color == "#222222"
    assert warnings == [("名称已存在", "项目中已经存在角色“B”。")]


def test_property_panel_scheme_selection_emits_current_key(qapp):
    panel = PropertyPanel()
    panel._add_custom_scheme("图像方案")
    emitted: list[str] = []
    panel.schemeSelectionChanged.connect(emitted.append)

    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("global"))
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:图像方案"))

    assert emitted[-1] == "custom:图像方案"


def test_property_panel_scheme_switch_announces_target_info_bar(qapp, monkeypatch):
    panel = PropertyPanel()
    panel._add_custom_scheme("角色A")
    panel._add_custom_scheme("角色B")
    notices: list[dict] = []
    monkeypatch.setattr(pp.InfoBar, "success", lambda **kwargs: notices.append(kwargs))

    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色A"))
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:角色B"))
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("custom:标题"))
    panel._singer_combo.setCurrentIndex(panel._singer_combo.findData("global"))

    assert [notice["content"] for notice in notices] == [
        "正在编辑「角色A」的样式",
        "正在编辑「角色B」的样式",
        "正在编辑「标题」的样式",
        "正在编辑「全局默认」的样式",
    ]
    assert all(notice["title"] == "编辑目标已切换" for notice in notices)


def test_property_panel_programmatic_scheme_push_does_not_announce(qapp, monkeypatch):
    panel = PropertyPanel()
    panel._add_custom_scheme("角色A")
    emitted: list[str] = []
    panel.schemeSelectionChanged.connect(emitted.append)
    notices: list[dict] = []
    monkeypatch.setattr(pp.InfoBar, "success", lambda **kwargs: notices.append(kwargs))

    panel.set_current_scheme_key("global")
    assert panel.current_scheme_key() == "global"
    assert emitted == ["global"]
    assert notices == []

    panel.set_style(
        Style(
            custom_style_schemes={
                "角色A": SubtitleStyleScheme(fill_color="#111111"),
            }
        )
    )
    panel.set_roles(["角色A", "新角色"])
    assert notices == []


def test_property_panel_title_scheme_jump_announces_target(qapp, monkeypatch):
    panel = PropertyPanel()
    notices: list[dict] = []
    monkeypatch.setattr(pp.InfoBar, "success", lambda **kwargs: notices.append(kwargs))

    panel._open_title_scheme(0)

    assert panel.current_scheme_key() == "custom:标题"
    assert [notice["content"] for notice in notices] == ["正在编辑「标题」的样式"]


def test_property_panel_add_scheme_button_ignores_clicked_checked_arg(qapp, monkeypatch):
    panel = PropertyPanel()
    monkeypatch.setattr(
        pp,
        "fluent_get_text",
        lambda *args, **kwargs: ("按钮方案", True),
    )

    panel._add_scheme_button.clicked.emit(False)

    assert "按钮方案" in panel.subtitle_style.custom_style_schemes
    assert panel._singer_combo.currentData() == "custom:按钮方案"


def test_wheel_changes_spinbox_only_when_focused(qapp):
    panel = PropertyPanel()
    panel.show()
    spin = panel._font_size_spin
    assert spin.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert spin.lineEdit().focusPolicy() == Qt.FocusPolicy.StrongFocus
    spin.setValue(100)
    panel.setFocus()
    spin.clearFocus()
    qapp.processEvents()

    unfocused_event = _wheel_event(spin)
    spin.wheelEvent(unfocused_event)
    assert spin.value() == 100
    assert not unfocused_event.isAccepted()

    spin.setFocus(Qt.FocusReason.MouseFocusReason)
    qapp.processEvents()
    focused_event = _wheel_event(spin)
    spin.wheelEvent(focused_event)
    assert spin.value() != 100


def test_unfocused_wheel_does_not_change_combo(qapp):
    panel = PropertyPanel()
    panel.show()
    combo = panel._font_weight_combo
    assert combo.focusPolicy() == Qt.FocusPolicy.StrongFocus
    combo.setCurrentIndex(combo.findData(400))
    panel.setFocus()
    combo.clearFocus()
    qapp.processEvents()

    unfocused_event = _wheel_event(combo)
    QApplication.sendEvent(combo, unfocused_event)
    assert combo.currentData() == 400
    assert not unfocused_event.isAccepted()


def test_color_button_updates_text_and_color(qapp):
    button = ColorButton("#abcdef")
    assert button.color == "#ABCDEF"
    assert button.text() == "#ABCDEF"
    button.set_color("#010203")
    assert button.color == "#010203"
    assert button.text() == "#010203"


def test_color_button_hover_keeps_neutral_border(qapp):
    button = ColorButton("#39C5BB")
    stylesheet = button._swatch.styleSheet()

    hover_rule = stylesheet.split("QPushButton:hover", 1)[1]
    assert f"border-color: {pp.palette().card_border}" in hover_rule
    assert pp.palette().accent_primary not in hover_rule


def test_color_button_click_edits_hex_without_opening_dialog(qapp):
    button = ColorButton("#4093E9")
    button.show()
    entered: list[str] = []
    dialog_requests: list[bool] = []
    button.colorEntered.connect(entered.append)
    button.clicked.connect(lambda: dialog_requests.append(True))

    button.click()
    assert button._swatch_stack.currentWidget() is button._color_edit
    button._color_edit.setText("123456")
    QTest.keyClick(button._color_edit, Qt.Key.Key_Return)
    assert button.color == "#123456"

    button.click()
    button._color_edit.setText("#ABCDEF")
    QTest.keyClick(button._color_edit, Qt.Key.Key_Return)

    assert button.color == "#ABCDEF"
    assert entered == ["#123456", "#ABCDEF"]
    assert dialog_requests == []


def _send_context_menu_event(widget: QWidget) -> None:
    pos = QPoint(5, 5)
    QApplication.sendEvent(
        widget,
        QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse,
            pos,
            widget.mapToGlobal(pos),
        ),
    )


def test_color_button_right_click_pastes_without_entering_edit_mode(
    qapp, monkeypatch
):
    button = ColorButton("#4093E9")
    button.show()
    qapp.processEvents()
    entered: list[str] = []
    menu_labels: list[str] = []
    button.colorEntered.connect(entered.append)
    QApplication.clipboard().setText("ABCDEF")

    def trigger_paste(menu, _pos):
        actions = menu.actions()
        menu_labels.extend(action.text() for action in actions)
        next(action for action in actions if action.text() == "粘贴色号").trigger()

    monkeypatch.setattr(color_controls_module.RoundMenu, "exec", trigger_paste)

    _send_context_menu_event(button._swatch)

    assert menu_labels == ["复制色号", "粘贴色号"]
    assert button.color == "#ABCDEF"
    assert entered == ["#ABCDEF"]
    assert button._swatch_stack.currentWidget() is button._swatch


def test_color_button_custom_menu_copies_color_and_has_no_edit_actions(
    qapp, monkeypatch
):
    button = ColorButton("#39C5BB")
    button.show()
    qapp.processEvents()
    QApplication.clipboard().clear()

    def trigger_copy(menu, _pos):
        actions = menu.actions()
        assert [action.text() for action in actions] == ["复制色号", "粘贴色号"]
        next(action for action in actions if action.text() == "复制色号").trigger()

    monkeypatch.setattr(color_controls_module.RoundMenu, "exec", trigger_copy)

    _send_context_menu_event(button._swatch)

    assert QApplication.clipboard().text() == "#39C5BB"


def test_color_button_right_click_paste_works_while_hex_editor_is_active(
    qapp, monkeypatch
):
    button = ColorButton("#4093E9")
    button.show()
    qapp.processEvents()
    QApplication.clipboard().setText("#123456")
    button.click()

    def trigger_paste(menu, _pos):
        assert button._color_edit._context_menu_active
        QApplication.sendEvent(
            button._color_edit,
            QFocusEvent(
                QEvent.Type.FocusOut,
                Qt.FocusReason.PopupFocusReason,
            ),
        )
        assert button._swatch_stack.currentWidget() is button._color_edit
        next(
            action for action in menu.actions() if action.text() == "粘贴色号"
        ).trigger()

    monkeypatch.setattr(color_controls_module.RoundMenu, "exec", trigger_paste)

    _send_context_menu_event(button._color_edit)

    assert button.color == "#123456"
    assert button._swatch_stack.currentWidget() is button._swatch


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("abc", "#AABBCC"),
        ("123456", "#123456"),
        ("80123456", "#80123456"),
    ],
)
def test_color_button_applies_valid_hex_without_enter(qapp, typed, expected):
    button = ColorButton("#4093E9")
    button.show()
    entered: list[str] = []
    button.colorEntered.connect(entered.append)

    button.click()
    QTest.keyClicks(button._color_edit, typed)
    QTest.qWait(button._LIVE_APPLY_DELAY_MS + 30)

    assert button.color == expected
    assert entered == [expected]
    assert button._swatch_stack.currentWidget() is button._color_edit


def test_color_button_invalid_live_text_keeps_last_valid_color(qapp):
    button = ColorButton("#4093E9")
    button.show()
    entered: list[str] = []
    button.colorEntered.connect(entered.append)

    button.click()
    QTest.keyClicks(button._color_edit, "not-a-color")
    QTest.qWait(button._LIVE_APPLY_DELAY_MS + 30)

    assert button.color == "#4093E9"
    assert entered == []
    assert button._swatch_stack.currentWidget() is button._color_edit


def test_color_button_focus_out_keeps_last_live_color(qapp):
    button = ColorButton("#4093E9")
    button.show()
    button.click()
    QTest.keyClicks(button._color_edit, "123456")
    QTest.qWait(button._LIVE_APPLY_DELAY_MS + 30)

    button._color_edit.finishRequested.emit()

    assert button.color == "#123456"
    assert button._swatch_stack.currentWidget() is button._swatch


def test_color_button_escape_reverts_entire_live_edit(qapp):
    button = ColorButton("#4093E9")
    button.show()
    entered: list[str] = []
    button.colorEntered.connect(entered.append)
    button.click()
    QTest.keyClicks(button._color_edit, "123456")
    QTest.qWait(button._LIVE_APPLY_DELAY_MS + 30)
    assert button.color == "#123456"

    QTest.keyClick(button._color_edit, Qt.Key.Key_Escape)

    assert button.color == "#4093E9"
    assert entered == ["#123456", "#4093E9"]
    assert button._swatch_stack.currentWidget() is button._swatch


def test_color_button_invalid_hex_or_escape_does_not_apply(qapp):
    button = ColorButton("#4093E9")
    button.show()
    entered: list[str] = []
    button.colorEntered.connect(entered.append)

    button.click()
    button._color_edit.setText("not-a-color")
    QTest.keyClick(button._color_edit, Qt.Key.Key_Return)
    assert button._swatch_stack.currentWidget() is button._color_edit
    assert entered == []

    QTest.keyClick(button._color_edit, Qt.Key.Key_Escape)
    assert button._swatch_stack.currentWidget() is button._swatch
    assert button.color == "#4093E9"
    assert entered == []


def test_color_button_shortens_swatch_and_exposes_two_icon_actions(qapp):
    button = ColorButton("#4093e9")
    button.resize(220, 30)
    button.show()
    qapp.processEvents()

    dialog_requests: list[bool] = []
    screen_requests: list[bool] = []
    button.clicked.connect(lambda: dialog_requests.append(True))
    button.screenPickRequested.connect(lambda: screen_requests.append(True))
    button.palette_button.click()
    button.screen_picker_button.click()

    assert button._swatch.width() < button.width() - 60
    assert button.palette_button.accessibleName() == "打开颜色选择窗口"
    assert button.screen_picker_button.accessibleName() == "从屏幕取色"
    assert dialog_requests == [True]
    assert screen_requests == [True]


def test_direct_screen_picker_maps_virtual_desktop_coordinates(qapp):
    picker = ScreenColorPicker()
    image = QImage(2, 2, QImage.Format.Format_ARGB32)
    image.fill(QColor("#123456"))
    image.setPixelColor(1, 1, QColor("#ABCDEF"))
    picker._screens = [(QRect(-10, 5, 20, 20), image)]

    assert picker.cursor().shape() == Qt.CursorShape.CrossCursor
    assert picker.color_at(QPoint(5, 20)).name().upper() == "#ABCDEF"

    picker.cancel()
    qapp.processEvents()


def test_direct_screen_picker_polls_global_cursor_without_mouse_move(
    qapp, monkeypatch
):
    picker = ScreenColorPicker()
    image = QImage(2, 2, QImage.Format.Format_ARGB32)
    image.fill(QColor("#123456"))
    image.setPixelColor(1, 1, QColor("#ABCDEF"))
    picker._screens = [(QRect(100, 200, 20, 20), image)]
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(115, 215)))
    for method_name in (
        "show",
        "raise_",
        "activateWindow",
        "setFocus",
        "grabMouse",
        "grabKeyboard",
    ):
        monkeypatch.setattr(picker, method_name, lambda *_args: None)

    hovered: list[str] = []
    picker.colorHovered.connect(lambda color: hovered.append(color.name().upper()))

    picker.start()
    assert picker._hover_timer.isActive()
    assert hovered == ["#ABCDEF"]

    picker.cancel()
    assert not picker._hover_timer.isActive()


def test_color_control_screen_action_requests_direct_screen_pick(qapp, monkeypatch):
    requests = []

    def fail_if_dialog_opens(*args, **kwargs):
        raise AssertionError("direct screen picking must not open QColorDialog")

    monkeypatch.setattr(
        "krok_helper.subtitle_render.frontend.properties.property_panel._select_color",
        fail_if_dialog_opens,
    )
    panel = PropertyPanel()
    monkeypatch.setattr(
        panel,
        "_begin_screen_color_pick",
        lambda button, callback: requests.append((button, callback)),
    )

    panel._paint_solid_btn.screen_picker_button.click()
    assert len(requests) == 1

    preview_button, callback = requests[0]
    assert preview_button is panel._paint_solid_btn
    callback(QColor("#123456"))
    assert panel._paint_solid_btn.color == "#123456"


def test_screen_picker_hover_previews_but_cancel_restores(qapp, monkeypatch):
    monkeypatch.setattr(ScreenColorPicker, "start", lambda self: None)
    panel = PropertyPanel()
    button = panel._paint_solid_btn
    original = button.color
    applied: list[str] = []

    panel._begin_screen_color_pick(
        button,
        lambda color: applied.append(color.name().upper()),
    )
    picker = panel._screen_color_picker
    assert picker is not None

    picker.colorHovered.emit(QColor("#123456"))
    assert button.color == "#123456"
    assert applied == []

    picker.cancel()
    assert button.color == original
    assert applied == []


def test_screen_picker_left_click_preview_is_applied(qapp, monkeypatch):
    monkeypatch.setattr(ScreenColorPicker, "start", lambda self: None)
    panel = PropertyPanel()
    button = panel._paint_solid_btn
    applied: list[str] = []

    panel._begin_screen_color_pick(
        button,
        lambda color: applied.append(color.name().upper()),
    )
    picker = panel._screen_color_picker
    assert picker is not None

    picker.colorHovered.emit(QColor("#123456"))
    picker.colorPicked.emit(QColor("#ABCDEF"))
    picker.cancel()

    assert button.color == "#ABCDEF"
    assert applied == ["#ABCDEF"]


def test_main_window_style_panel_updates_preview(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    monkeypatch.setattr(
        mw.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    win = mw.SubtitleRenderWindow(embedded=False)

    win._property_panel._font_size_spin.setValue(96)
    win._property_panel._set_color("fill_color", "#00aaee")
    win._property_panel._ruby_font_size_spin.setValue(28)
    win._property_panel._line_gap_spin.setValue(77)
    win._property_panel.set_roles(["A"])
    win._property_panel._singer_combo.setCurrentIndex(
        win._property_panel._singer_combo.findData("custom:A")
    )
    win._property_panel._set_color("fill_color", "#ffcc00")

    # 预览重刷有连发合并（首拍立即、停顿后补一拍）；断言前手动补齐最后一拍。
    win._apply_preview_style_now()

    assert win._style.font_size_px == 96
    assert win._style.fill_color == "#00AAEE"
    assert win._style.ruby_font_size_px == 28
    assert win._style.line_gap_px == 77
    assert win._style.custom_style_schemes["A"].fill_color == "#FFCC00"
    assert win._preview_panel.canvas._style.font_size_px == 96
    assert win._preview_panel.canvas._style.fill_color == "#00AAEE"
    assert win._preview_panel.canvas._style.ruby_font_size_px == 28
    assert win._preview_panel.canvas._style.line_gap_px == 77
    assert win._preview_panel.canvas._style.custom_style_schemes["A"].fill_color == "#FFCC00"


def test_main_window_marks_pure_color_preview_as_paint_scope(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    win = mw.SubtitleRenderWindow(embedded=False)
    seen: list[str | None] = []
    original = win._preview_panel.set_style

    def record(style, *, relayout_scope=None):
        seen.append(relayout_scope)
        return original(style, relayout_scope=relayout_scope)

    monkeypatch.setattr(win._preview_panel, "set_style", record)
    win._apply_style(replace(win._style, fill_color="#123456"))
    win._apply_preview_style_now()
    assert seen[-1] == "paint"
    assert win._preview_panel.canvas._style_relayout_scope is None

    # 宿主仍分类优化 UI 同步，但预览必须完整更新所有样式派生数据。
    win._apply_style(replace(win._style, font_size_px=win._style.font_size_px + 1))
    win._apply_preview_style_now()
    assert seen[-1] == "layout"
    assert win._preview_panel.canvas._style_relayout_scope is None
    win._apply_style(replace(win._style, font_size_px=win._style.font_size_px + 1))
    win._apply_style(replace(win._style, fill_color="#654321"))
    win._apply_preview_style_now()
    assert seen[-1] is None
    win.close()


def test_live_color_updates_merge_into_one_style_undo_step(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    win = mw.SubtitleRenderWindow(embedded=False)
    button = win._property_panel._paint_solid_btn
    original = button.color

    button.click()
    QTest.keyClicks(button._color_edit, "123456")
    QTest.qWait(button._LIVE_APPLY_DELAY_MS + 30)
    button._color_edit.selectAll()
    QTest.keyClicks(button._color_edit, "ABCDEF")
    QTest.qWait(button._LIVE_APPLY_DELAY_MS + 30)

    assert button.color == "#ABCDEF"
    assert len(win._undo_stack) == 1

    win._undo_edit()
    assert button.color == original
    win.close()


def test_escape_removes_noop_live_color_undo_step(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    win = mw.SubtitleRenderWindow(embedded=False)
    button = win._property_panel._paint_solid_btn
    original = button.color

    button.click()
    QTest.keyClicks(button._color_edit, "123456")
    QTest.qWait(button._LIVE_APPLY_DELAY_MS + 30)
    assert len(win._undo_stack) == 1

    QTest.keyClick(button._color_edit, Qt.Key.Key_Escape)

    assert button.color == original
    assert win._undo_stack == []
    win.close()


def test_main_window_preview_tab_uses_two_top_regions_and_bottom_timeline(qapp):
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    win.show()
    qapp.processEvents()

    left_width, right_width = win._preview_splitter.sizes()
    navigation_center = win._bottom_navigation.mapTo(
        win._project_bar,
        win._bottom_navigation.rect().center(),
    ).x()

    assert win.layout().count() == 2
    assert win.layout().itemAt(0).widget() is win._project_bar
    assert win.layout().itemAt(1).widget() is win._stack
    assert win._project_bar.isAncestorOf(win._bottom_navigation)
    assert abs(navigation_center - win._project_bar.rect().center().x()) <= 1
    assert win._preview_body_splitter.orientation() == Qt.Orientation.Vertical
    assert win._preview_body_splitter.widget(0) is win._preview_splitter
    assert win._preview_body_splitter.widget(1) is win._tracks_view
    assert win._preview_splitter.orientation() == Qt.Orientation.Horizontal
    assert win._preview_splitter.count() == 2
    assert win._preview_splitter.widget(0) is win._lyrics_panel
    assert win._preview_splitter.widget(1) is win._video_settings_panel
    assert win._lyrics_panel.geometry().right() < win._video_settings_panel.geometry().left()
    assert left_width >= 320
    assert right_width >= win._property_panel.minimumWidth()
    assert win._transport_bar.parentWidget() is win._preview_window


def test_preview_player_window_keeps_full_16_9_canvas_below_title_bar(qapp):
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    win.move(120, 80)
    win.show()
    qapp.processEvents()

    preview = win._preview_window
    preview.show()
    qapp.processEvents()
    geometry = preview.geometry()

    assert geometry.size() == QSize(800, 492)
    assert geometry.topLeft() == win.mapToGlobal(QPoint(0, 0))
    assert preview._top_controls.geometry() == QRect(0, 0, 800, 42)
    assert preview._preview_frame.geometry() == QRect(0, 42, 800, 450)
    assert preview.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert preview.findChild(mw.TransportBar) is win._transport_bar
    assert preview._transport_bar._preview_quality_label.parentWidget() is preview._top_controls
    assert preview._transport_bar._preview_quality_combo.parentWidget() is preview._top_controls
    assert preview._transport_bar.layout().indexOf(
        preview._transport_bar._preview_quality_combo
    ) == -1
    assert (
        preview._transport_bar._preview_quality_combo.geometry().right()
        < preview._minimize_button.geometry().left()
    )
    assert preview._transport_bar._preview_quality_combo.objectName() == (
        "PreviewQualityCombo"
    )
    combo = preview._transport_bar._preview_quality_combo
    assert combo.fontMetrics().horizontalAdvance("清晰（1/1）") + 26 <= combo.width()


def test_preview_player_keeps_geometry_when_workspace_changes(qapp):
    """缩放、移动主窗口或临时切页时，保留预览窗的位置和尺寸。"""
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    win.show()
    qapp.processEvents()
    try:
        win._show_preview_window()
        qapp.processEvents()
        preview = win._preview_window
        assert preview.isVisible()
        chosen_geometry = QRect(win.mapToGlobal(QPoint(90, 70)), QSize(624, 393))
        preview.move(chosen_geometry.topLeft())
        preview.resize(chosen_geometry.size())
        qapp.processEvents()
        assert preview.geometry() == chosen_geometry

        # 连续缩小、放大主窗口，逐次检查用户手动设置的浮窗区域。
        for size in (QSize(1280, 720), QSize(1500, 850)):
            win.resize(size)
            qapp.processEvents()
            assert preview.geometry() == chosen_geometry

        win.move(win.pos() + QPoint(30, 20))
        qapp.processEvents()
        assert preview.geometry() == chosen_geometry

        win._nav_btns["export"].click()
        qapp.processEvents()
        assert not preview.isVisible()
        win.resize(1500, 900)
        win._nav_btns["preview"].click()
        qapp.processEvents()
        assert preview.isVisible()
        assert preview.geometry() == chosen_geometry
    finally:
        win.close()


def test_preview_player_maximize_button_restores_from_fullscreen_state(qapp):
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    win.move(120, 80)
    win.show()
    qapp.processEvents()

    preview = win._preview_window
    preview.showFullScreen()
    qapp.processEvents()
    assert preview._is_expanded() is True

    preview._maximize_button.click()
    qapp.processEvents()

    assert preview._is_expanded() is False
    assert preview.geometry().size() == QSize(800, 492)
    assert preview.geometry().topLeft() == win.mapToGlobal(QPoint(0, 0))


def test_preview_player_collapses_to_labeled_bar_inside_workspace(qapp):
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    win.move(120, 80)
    win.show()
    qapp.processEvents()

    preview = win._preview_window
    preview.set_media_title(Path("demo.mp4"))
    preview.show()
    preview._minimize_button.click()
    qapp.processEvents()

    owner_top_left = win.mapToGlobal(QPoint(0, 0))
    expected_left = owner_top_left.x() + (
        win.width() - preview._COLLAPSED_SIZE.width()
    ) // 2
    expected_top = (
        owner_top_left.y()
        + round(win.height() * preview._COLLAPSED_CENTER_Y_RATIO)
        - preview._COLLAPSED_SIZE.height() // 2
    )
    assert preview.is_collapsed() is True
    assert preview.isMinimized() is False
    assert preview.geometry() == QRect(
        expected_left,
        expected_top,
        preview._COLLAPSED_SIZE.width(),
        preview._COLLAPSED_SIZE.height(),
    )
    assert preview._title_label.text() == "预览窗口"
    assert preview._top_controls.isVisible() is True
    assert preview._bottom_controls.isVisible() is False
    assert preview._transport_bar._preview_quality_label.isVisible() is False
    assert preview._transport_bar._preview_quality_combo.isVisible() is False

    preview.hide_controls(force=True)
    assert preview._title_label.text() == "预览窗口"
    assert preview._top_controls.isVisible() is True

    win._show_preview_window()
    qapp.processEvents()
    assert preview.is_collapsed() is False
    assert preview.geometry().size() == QSize(800, 492)
    assert preview._title_label.text() == "demo.mp4"
    assert preview._transport_bar._preview_quality_label.isVisible() is True
    assert preview._transport_bar._preview_quality_combo.isVisible() is True


def test_preview_player_controls_auto_hide_and_restore(qapp):
    win = mw.SubtitleRenderWindow(embedded=False)
    preview = win._preview_window
    preview.show()
    qapp.processEvents()

    preview.show_controls()
    assert preview._top_controls.isVisible() is True
    assert preview._bottom_controls.isVisible() is True

    preview.hide_controls(force=True)
    qapp.processEvents()
    assert preview._top_controls.isVisible() is True
    assert preview._bottom_controls.isVisible() is False

    preview.show_controls()
    assert preview._top_controls.isVisible() is True
    assert preview._bottom_controls.isVisible() is True


def test_preview_player_idle_timeout_hides_controls_even_with_mouse_inside(qapp, monkeypatch):
    win = mw.SubtitleRenderWindow(embedded=False)
    preview = win._preview_window
    preview.show()
    qapp.processEvents()
    preview.show_controls()
    monkeypatch.setattr(preview, "underMouse", lambda: True)
    # 光标按「停在视频区」口径模拟（不在控制栏上），否则下面的控制栏保活
    # 逻辑会续期定时器、无法验证「空闲即隐藏」本身。
    monkeypatch.setattr(preview, "_cursor_over_control_bars", lambda: False)

    preview._on_controls_idle_timeout()

    # 2026-10 起空闲即隐藏，不再因「光标停在窗口内」续期：G6 输入转发
    # 修复后光标悬停也持续有 mouse move，underMouse 恒真会让控件永不隐藏。
    # 顶栏（标题栏）保留，底栏隐藏；任何真实移动经 eventFilter 重新唤出。
    assert preview._top_controls.isVisible() is True
    assert preview._bottom_controls.isVisible() is False
    assert preview._hide_controls_timer.isActive() is False


def _preview_video_mouse_move(qapp, preview: QWidget, offset: int) -> QPoint:
    """向画布 viewport 发送一次 mouse move，返回其全局坐标。

    G5/CPU 形态下鼠标移动落在 QGraphicsView 的 viewport 上并被场景机制
    吃掉、不会冒泡到窗口层，唤出依赖 PreviewPlayerWindow 的 eventFilter。
    """
    canvas = preview.preview_panel.canvas
    viewport = canvas.viewport() if hasattr(canvas, "viewport") else canvas
    local = QPoint(viewport.width() // 2 + offset, viewport.height() // 2)
    global_pos = viewport.mapToGlobal(local)
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(local),
        QPointF(global_pos),
        QPointF(global_pos),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(viewport, event)
    qapp.processEvents()
    return global_pos


def test_preview_player_mouse_move_over_video_reshows_controls(qapp):
    # 回归（2026-10 用户实测）：空闲强制隐藏（G6 修复 e52eb49e）之后，
    # G5/CPU 形态下悬停视频区弹不出进度条——mouse move 被 viewport 吃掉、
    # 不冒泡到窗口层；必须由 eventFilter 唤出。
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    preview = win._preview_window
    preview._preview_panel.set_populated(True)
    preview.show()
    preview.apply_workspace_geometry()
    qapp.processEvents()

    preview.show_controls()
    preview.hide_controls(force=True)
    qapp.processEvents()
    assert preview._bottom_controls.isVisible() is False

    _preview_video_mouse_move(qapp, preview, 0)

    assert preview._bottom_controls.isVisible() is True
    assert preview._hide_controls_timer.isActive() is True


def test_preview_player_mouse_move_reshow_requires_position_change(qapp):
    # G6 直画时呈现中的 DComp 子窗口会让系统对停住的光标持续重发
    # mouse move（空闲超时改 force=True 的根因）——唤出去重按全局坐标：
    # 坐标不变的重复事件不唤出，真实移动才唤出，两条诉求同时成立。
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    preview = win._preview_window
    preview._preview_panel.set_populated(True)
    preview.show()
    preview.apply_workspace_geometry()
    qapp.processEvents()
    preview.show_controls()
    preview.hide_controls(force=True)

    first = _preview_video_mouse_move(qapp, preview, 0)
    assert preview._bottom_controls.isVisible() is True

    preview.hide_controls(force=True)
    # 同坐标合成重发（G6 停住光标）：不唤出
    _preview_video_mouse_move(qapp, preview, 0)
    assert preview._bottom_controls.isVisible() is False

    # 真实移动到新坐标：唤出
    second = _preview_video_mouse_move(qapp, preview, 4)
    assert second != first
    assert preview._bottom_controls.isVisible() is True


def test_preview_player_idle_timeout_keeps_controls_under_cursor_on_bars(qapp, monkeypatch):
    win = mw.SubtitleRenderWindow(embedded=False)
    win.resize(1600, 900)
    preview = win._preview_window
    preview._preview_panel.set_populated(True)
    preview.show()
    preview.apply_workspace_geometry()
    qapp.processEvents()
    preview.show_controls()

    # 光标停在底部传输条上：空闲不隐藏（用户在瞄准按钮/拖进度条）
    bar_point = preview.mapToGlobal(
        QPoint(preview.width() // 2, preview.height() - 10)
    )
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: bar_point))
    preview._on_controls_idle_timeout()
    assert preview._bottom_controls.isVisible() is True
    assert preview._hide_controls_timer.isActive() is True

    # 光标停在视频区（窗口中部）：空闲即隐藏
    video_point = preview.mapToGlobal(
        QPoint(
            preview.width() // 2,
            (preview._TITLE_BAR_HEIGHT + preview.height()) // 2,
        )
    )
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: video_point))
    preview._on_controls_idle_timeout()
    assert preview._bottom_controls.isVisible() is False


def test_preview_player_transport_bar_uses_overlay_style(qapp):
    win = mw.SubtitleRenderWindow(embedded=False)
    bar = win._transport_bar

    assert "background: transparent" in bar._play_btn.styleSheet()
    assert "border: none" in bar._play_btn.styleSheet()
    assert bar._slider.__class__.__name__ == "PlayerProgressSlider"
    assert "rgba(0, 0, 0, 0)" in bar.styleSheet()


def test_preview_player_close_pauses_and_keeps_playhead(qapp, monkeypatch):
    win = mw.SubtitleRenderWindow(embedded=False)
    preview = win._preview_window
    paused: list[bool] = []
    stopped: list[bool] = []
    monkeypatch.setattr(preview.transport_bar, "pause", lambda: paused.append(True))
    monkeypatch.setattr(preview.transport_bar, "stop", lambda: stopped.append(True))
    preview.show()
    qapp.processEvents()

    preview._close_button.click()
    qapp.processEvents()

    assert paused == [True]
    assert stopped == []
    assert preview.isVisible() is False


def test_preview_player_keyboard_shortcuts_control_transport(qapp, monkeypatch):
    win = mw.SubtitleRenderWindow(embedded=False)
    preview = win._preview_window
    toggled: list[bool] = []
    seeks: list[int] = []
    monkeypatch.setattr(
        preview.transport_bar,
        "toggle_play",
        lambda: toggled.append(True),
    )
    monkeypatch.setattr(preview.transport_bar, "seek_relative", seeks.append)

    preview.show()
    preview.activateWindow()
    preview.setFocus()
    qapp.processEvents()
    QTest.keyClick(preview, Qt.Key.Key_Space)
    QTest.keyClick(preview, Qt.Key.Key_Z)
    QTest.keyClick(preview, Qt.Key.Key_X)
    qapp.processEvents()

    assert toggled == [True]
    assert seeks == [-5_000, 5_000]
    assert preview._space_shortcut.context() == Qt.ShortcutContext.WindowShortcut


def _preview_video_click_target(preview):
    canvas = preview._preview_panel.canvas
    return getattr(canvas, "viewport", lambda: None)() or canvas


def _preview_video_mouse_event(widget, kind):
    pos = QPointF(widget.rect().center())
    return QMouseEvent(
        kind,
        pos,
        widget.mapToGlobal(widget.rect().center()).toPointF(),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def test_preview_player_video_click_toggles_playback(qapp, monkeypatch):
    monkeypatch.setenv("KROK_SUBTITLE_PREVIEW", "raster")
    owner = QWidget()
    owner.resize(1600, 900)
    preview = mw.PreviewPlayerWindow(owner)
    toggled: list[bool] = []
    monkeypatch.setattr(
        preview.transport_bar,
        "toggle_play",
        lambda: toggled.append(True),
    )
    preview._preview_panel.set_populated(True)
    preview.resize(800, 492)
    preview.show()
    qapp.processEvents()

    target = _preview_video_click_target(preview)
    event = _preview_video_mouse_event(target, QEvent.Type.MouseButtonRelease)
    assert preview.eventFilter(target, event) is True

    assert toggled == [True]
    preview.close()
    owner.close()


def test_preview_player_video_double_click_toggles_window_and_release_toggles_playback(
    qapp, monkeypatch
):
    monkeypatch.setenv("KROK_SUBTITLE_PREVIEW", "raster")
    owner = QWidget()
    owner.resize(1600, 900)
    preview = mw.PreviewPlayerWindow(owner)
    toggled: list[bool] = []
    expanded: list[bool] = []
    monkeypatch.setattr(
        preview.transport_bar,
        "toggle_play",
        lambda: toggled.append(True),
    )
    monkeypatch.setattr(preview, "_toggle_maximized", lambda: expanded.append(True))
    preview._preview_panel.set_populated(True)
    preview.resize(800, 492)
    preview.show()
    qapp.processEvents()

    target = _preview_video_click_target(preview)
    double_click = _preview_video_mouse_event(target, QEvent.Type.MouseButtonDblClick)
    assert preview.eventFilter(target, double_click) is True
    release_after_double_click = _preview_video_mouse_event(
        target, QEvent.Type.MouseButtonRelease
    )
    assert preview.eventFilter(target, release_after_double_click) is True

    assert expanded == [True]
    assert toggled == [True]
    preview.close()
    owner.close()


def test_video_drop_region_becomes_property_panel_after_video_load(qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(mw, "unified_player_enabled", lambda: False)
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    monkeypatch.setattr(
        mw.SubtitleRenderWindow,
        "_probe",
        lambda self, path, label: mw.MediaInfo(
            path=path,
            duration=10.0,
            video_streams=1,
            audio_streams=0,
            subtitle_streams=0,
            video_width=1920,
            video_height=1080,
            video_fps=60.0,
        ),
    )
    path = tmp_path / "sample.mp4"
    path.write_bytes(b"fake")
    win = mw.SubtitleRenderWindow(embedded=False)

    assert win._video_settings_panel.is_populated() is False

    info = win.load_video(path)

    assert info is not None
    assert win._video_settings_panel.is_populated() is True
    assert win._video_settings_panel._content_layout.itemAt(0).widget() is win._property_panel
    assert win._preview_panel.canvas.has_video_source is True


def test_video_import_syncs_output_size_and_rescales_style(qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(mw, "unified_player_enabled", lambda: False)
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    dimensions = {
        "4k.mp4": (3840, 2160),
        "720p.mp4": (1280, 720),
    }

    def fake_probe(self, path, label):
        width, height = dimensions[path.name]
        return mw.MediaInfo(
            path=path,
            duration=10.0,
            video_streams=1,
            audio_streams=0,
            subtitle_streams=0,
            video_width=width,
            video_height=height,
            video_fps=24.0,
        )

    monkeypatch.setattr(mw.SubtitleRenderWindow, "_probe", fake_probe)
    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._set_export_fps_value(120)

    video_4k = tmp_path / "4k.mp4"
    video_720p = tmp_path / "720p.mp4"
    video_4k.write_bytes(b"fake")
    video_720p.write_bytes(b"fake")

    win.load_video(video_4k)

    assert (win._screen_settings.width, win._screen_settings.height) == (3840, 2160)
    assert win._export_fps_value() == 120
    assert win._style.font_reference_height == 2160
    assert win._style.font_size_px == 200
    assert win._style.stroke_width_px == 30
    assert win._style.layout_reference_height == 2160
    assert win._style.line_gap_px == 90
    assert win._preview_panel.canvas._output_width == 3840
    assert win._preview_panel.canvas._output_height == 2160
    assert win._property_panel._layout_schematic._virtual_width == 3840
    assert win._property_panel._layout_schematic._virtual_height == 2160

    win.load_video(video_720p)

    assert (win._screen_settings.width, win._screen_settings.height) == (1280, 720)
    assert win._export_fps_value() == 120
    assert win._style.font_reference_height == 720
    assert win._style.font_size_px == 66
    assert win._style.stroke_width_px == 10
    assert win._style.layout_reference_height == 720
    assert win._style.line_gap_px == 30
    assert win._property_panel._layout_schematic._virtual_width == 1280
    assert win._property_panel._layout_schematic._virtual_height == 720
    win._flush_persisted_state_save()
    assert provider.data["screen"]["width"] == 1280
    assert provider.data["screen"]["height"] == 720

    # Reopening a project must keep its explicitly saved output dimensions.
    win._export_width_spin.setValue(1920)
    win._export_height_spin.setValue(1080)
    win._loading_project = True
    try:
        win.load_video(video_4k)
    finally:
        win._loading_project = False
    assert (win._screen_settings.width, win._screen_settings.height) == (1920, 1080)


def test_legacy_project_font_sizes_use_saved_screen_as_reference(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    win = mw.SubtitleRenderWindow(
        embedded=True,
        settings_provider=FakeSettingsProvider(),
    )
    win._apply_project_data(
        {
            "style": {"font_size_px": 200, "stroke_width_px": 30},
            "screen": {"width": 3840, "height": 2160, "fps": 60, "par": "1:1"},
        }
    )

    assert win._style.font_reference_height == 2160
    win._export_height_spin.setValue(1080)
    assert win._style.font_reference_height == 1080
    assert win._style.font_size_px == 100
    assert win._style.stroke_width_px == 15


def test_main_window_export_screen_controls_update_and_persist(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    win._export_width_spin.setValue(3840)
    win._export_height_spin.setValue(2160)
    win._flush_persisted_state_save()

    assert win._export_width_spin.value() == 3840
    assert win._export_height_spin.value() == 2160
    assert win._export_fps_combo.currentData() == 60
    assert win._preview_panel.canvas._output_width == 3840
    assert win._preview_panel.canvas._output_height == 2160
    assert win._property_panel._layout_schematic._virtual_width == 3840
    assert win._property_panel._layout_schematic._virtual_height == 2160
    assert provider.data["screen"] == {
        "preset_key": "uhd_4k",
        "par": "1:1",
        "width": 3840,
        "height": 2160,
        "fps": 60,
        "resolution_mode": "4k",
        "fps_mode": "source",
    }

    win._export_width_spin.setValue(4000)
    win._flush_persisted_state_save()
    assert provider.data["screen"]["preset_key"] == "custom"
    assert provider.data["screen"]["width"] == 4000

    win._export_fps_combo.setCurrentIndex(win._export_fps_combo.findData(120))
    win._flush_persisted_state_save()
    assert win._transport_bar._tick_timer.interval() == 8
    assert win._transport_bar._position_poll_timer.interval() == 8
    assert provider.data["screen"]["fps"] == 120


def _export_screen_window(monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    return mw.SubtitleRenderWindow(embedded=True, settings_provider=FakeSettingsProvider())


def test_export_height_typing_rescales_once_from_final_value(qapp, monkeypatch):
    """逐字键入高度不得让中间值链式触发字号/余白重算。

    重算按 N3 语义用 int() 截断，链式应用不等于一次应用：修复前键入
    "1440" 会先提交中间值 144，得到 font=130/margin=60，而直接一次
    1080→1440 应为 font=133/margin=66。
    """
    typed = _export_screen_window(monkeypatch)
    direct = _export_screen_window(monkeypatch)
    combo = typed._export_controls.size_preset_combo
    combo.setCurrentIndex(combo.findData("custom"))

    spin = typed._export_height_spin
    editor = spin
    editor.setSelection(0, len(editor.text()))
    QTest.keyClicks(editor, "1440")

    # 键入过程中不提交：中间值 144 不应触发任何样式重算
    assert typed._style.font_reference_height == 1080
    assert typed._style.font_size_px == direct._style.font_size_px

    spin.clearFocus()
    typed._flush_export_spin_edits()
    direct._export_height_spin.setValue(1440)

    assert spin.value() == 1440
    assert typed._style.font_reference_height == 1440
    assert typed._style.layout_reference_height == 1440
    assert typed._style.font_size_px == direct._style.font_size_px
    assert typed._style.horizontal_margin_px == direct._style.horizontal_margin_px
    assert typed._style.line_gap_px == direct._style.line_gap_px


def test_flush_export_spin_edits_skips_partial_text(qapp, monkeypatch):
    """flush 只收敛完整可解析文本；半成品留给用户继续输入或失焦处理。"""
    win = _export_screen_window(monkeypatch)
    combo = win._export_controls.size_preset_combo
    combo.setCurrentIndex(combo.findData("custom"))
    spin = win._export_height_spin
    editor = spin

    editor.setSelection(0, len(editor.text()))
    QTest.keyClicks(editor, "2160")
    assert win._style.font_reference_height == 1080

    win._flush_export_spin_edits()
    assert spin.value() == 2160
    assert win._style.font_reference_height == 2160

    editor.setSelection(0, len(editor.text()))
    QTest.keyClicks(editor, "9")
    win._flush_export_spin_edits()
    assert spin.value() == 2160
    assert win._style.font_reference_height == 2160


def test_sync_output_size_to_video_rounds_odd_source_dimensions(qapp, monkeypatch):
    """源视频奇数宽高收敛为偶数，避免导出在编码器处才失败。"""
    from pathlib import Path

    win = _export_screen_window(monkeypatch)
    info = mw.MediaInfo(
        path=Path("dummy.mp4"),
        duration=10.0,
        video_streams=1,
        audio_streams=1,
        subtitle_streams=0,
        video_width=1091,
        video_height=1081,
        video_fps=29.97,
    )

    win._sync_output_size_to_video(info)

    assert win._export_width_spin.value() == 1090
    assert win._export_height_spin.value() == 1080
    assert win._screen_settings.width == 1090
    assert win._screen_settings.height == 1080


def test_main_window_native_export_is_hard_disabled(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {"output": {"native_export_enabled": True}}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert isinstance(win._export_native_check, CheckBox)
    assert win._export_native_check.isChecked() is False
    assert win._export_native_check.isEnabled() is False
    assert win._export_native_check.isHidden() is True
    win._save_persisted_state()
    assert provider.data["output"]["native_export_enabled"] is False
    assert provider.data["output"]["gpu_preview_enabled"] is False
    assert provider.data["output"]["gpu_preview_default_version"] == mw.GPU_PREVIEW_DEFAULT_VERSION
    # Skia GPU export is the default on every platform.
    assert provider.data["output"]["gpu_export_enabled"] is True
    assert provider.data["output"]["gpu_export_default_version"] == mw.GPU_EXPORT_DEFAULT_VERSION


def test_main_window_gpu_preferences_are_local_and_persisted(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {"output": {}}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert win._gpu_preview_check.text() == "使用 GPU 渲染字幕预览"
    assert win._gpu_export_check.text() == "使用 GPU 渲染字幕导出"
    assert "AMD AMF (QVBR) 会在后台换算" in win._export_crf_spin.toolTip()
    assert "AMD AMF (CQP) 则直接作为固定量化参数直通" in win._export_crf_spin.toolTip()
    calls = []
    monkeypatch.setattr(
        win._preview_panel,
        "set_gpu_preview_enabled",
        lambda enabled: calls.append(bool(enabled)) or True,
    )

    win._gpu_preview_check.setChecked(True)
    win._gpu_export_check.setChecked(True)

    assert calls == [True]
    assert provider.data["output"]["gpu_preview_enabled"] is True
    assert provider.data["output"]["gpu_preview_default_version"] == mw.GPU_PREVIEW_DEFAULT_VERSION
    assert provider.data["output"]["gpu_export_enabled"] is True
    assert provider.data["output"]["gpu_export_default_version"] == mw.GPU_EXPORT_DEFAULT_VERSION
    assert win._project_dirty is False


def test_main_window_preview_quality_is_local_and_persisted(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {"output": {"preview_quality": "medium"}}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    calls: list[str] = []
    monkeypatch.setattr(
        win._preview_panel,
        "set_preview_quality",
        lambda quality: calls.append(str(quality)),
    )

    assert win._transport_bar._preview_quality_label.text() == "预览质量"
    assert win._transport_bar.preview_quality() == "medium"

    win._transport_bar._preview_quality_combo.setCurrentIndex(
        win._transport_bar._preview_quality_combo.findData("low")
    )

    assert calls == ["low"]
    assert provider.data["output"]["preview_quality"] == "low"
    assert win._project_dirty is False

    win._loading_project = True
    try:
        win._apply_output_settings({"preview_quality": "high"})
    finally:
        win._loading_project = False

    assert win._transport_bar.preview_quality() == "low"
    assert calls == ["low"]


def test_main_window_migrates_to_g5_default_once(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    monkeypatch.setattr(mw, "gpu_preview_enabled", lambda: True)
    monkeypatch.setattr(
        mw.PreviewPanel,
        "set_gpu_preview_enabled",
        lambda self, enabled: True,
    )

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {
                "output": {
                    "gpu_preview_enabled": False,
                    "gpu_preview_default_version": 1,
                    "gpu_export_enabled": False,
                }
            }

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert win._gpu_preview_check.isChecked() is True
    assert win._gpu_export_check.isChecked() is True
    win._save_persisted_state()
    assert provider.data["output"]["gpu_preview_default_version"] == mw.GPU_PREVIEW_DEFAULT_VERSION
    assert provider.data["output"]["gpu_export_default_version"] == mw.GPU_EXPORT_DEFAULT_VERSION

    win._gpu_preview_check.setChecked(False)
    win._gpu_export_check.setChecked(False)
    assert provider.data["output"]["gpu_preview_enabled"] is False
    assert provider.data["output"]["gpu_export_enabled"] is False
    reopened = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert reopened._gpu_preview_check.isChecked() is False
    assert reopened._gpu_export_check.isChecked() is False


def test_render_worker_choice_is_local_and_not_saved_in_project(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {"output": {"render_workers": 16}}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert [
        win._export_render_workers_combo.itemData(index)
        for index in range(win._export_render_workers_combo.count())
    ] == [0, 4, 8, 12, 16]
    assert win._export_render_workers_combo.currentData() == 16
    assert win._project_dirty is False

    win._export_render_workers_combo.setCurrentIndex(
        win._export_render_workers_combo.findData(12)
    )
    win._flush_persisted_state_save()

    assert provider.data["output"]["render_workers"] == 12
    assert win._project_dirty is False
    assert "render_workers" not in win._current_project_data()["output"]


def test_export_encoding_choices_persist_as_local_new_project_defaults(
    qapp, monkeypatch
):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {"output": {}}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._export_encoder_combo.setCurrentIndex(
        win._export_encoder_combo.findData(mw.ENCODER_NVENC)
    )
    win._export_codec_combo.setCurrentIndex(
        win._export_codec_combo.findData(mw.CODEC_HEVC)
    )
    win._export_preset_combo.setCurrentIndex(
        win._export_preset_combo.findData("slow")
    )
    win._export_crf_spin.setValue(24)
    win._export_render_workers_combo.setCurrentIndex(
        win._export_render_workers_combo.findData(12)
    )
    win._flush_persisted_state_save()

    assert provider.data["output"]["encoder_mode"] == mw.ENCODER_NVENC
    assert provider.data["output"]["codec"] == mw.CODEC_HEVC
    assert provider.data["output"]["preset"] == "slow"
    assert provider.data["output"]["crf"] == 24
    assert provider.data["output"]["render_workers"] == 12

    reopened = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert reopened._export_encoder_combo.currentData() == mw.ENCODER_NVENC
    assert reopened._export_codec_combo.currentData() == mw.CODEC_HEVC
    assert reopened._export_preset_combo.currentData() == "slow"
    assert reopened._export_crf_spin.value() == 24
    assert reopened._export_render_workers_combo.currentData() == 12

    # Existing projects retain their own encoding settings without replacing
    # the last local choices used to seed a future new project.
    win._apply_project_data(
        {
            "output": {
                "encoder_mode": mw.ENCODER_CPU,
                "codec": mw.CODEC_H264,
                "preset": "medium",
                "crf": 18,
            }
        }
    )
    assert win._export_encoder_combo.currentData() == mw.ENCODER_CPU
    assert provider.data["output"]["encoder_mode"] == mw.ENCODER_NVENC
    win._save_persisted_state()
    assert provider.data["output"]["encoder_mode"] == mw.ENCODER_NVENC

    win._set_project_dirty(False)
    win._new_project()
    assert win._export_encoder_combo.currentData() == mw.ENCODER_NVENC
    assert win._export_codec_combo.currentData() == mw.CODEC_HEVC
    assert win._export_preset_combo.currentData() == "slow"
    assert win._export_crf_spin.value() == 24
    assert win._export_render_workers_combo.currentData() == 12


def test_legacy_amf_encoder_choice_migrates_to_cqp(qapp, monkeypatch):
    """旧版保存的 "amf" 在本地偏好与工程加载时都归一到 CQP，不落回 CPU。

    QVBR 仅在用户显式选择时生效，legacy 归一与 auto 解析都不产生 QVBR。
    """
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {"output": {"encoder_mode": "amf"}}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert win._export_encoder_combo.currentData() == "amf_cqp"
    assert win._local_output_preferences["encoder_mode"] == "amf_cqp"

    # 旧工程文件里的 legacy 值同样落到 CQP 档。
    win._apply_project_data({"output": {"encoder_mode": "amf", "crf": 18}})
    assert win._export_encoder_combo.currentData() == "amf_cqp"


def test_main_window_drops_leaked_project_roles_and_falls_back_to_global_selection(
    qapp, monkeypatch
):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    initial_style = Style(
        custom_style_schemes={
            "图像方案": SubtitleStyleScheme(
                karaoke_colors=KaraokeColors(
                    after=KaraokeColorState(
                        text=PaintFill(
                            mode="image",
                            image_path=r"D:\cover.png",
                            image_scale_pct=150,
                        )
                    )
                )
            )
        }
    )

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {
                "style": style_to_dict(initial_style),
                "selected_scheme_key": "custom:图像方案",
            }

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)

    assert win._property_panel.current_scheme_key() == "global"
    assert "图像方案" not in win._style.custom_style_schemes

    win._save_persisted_state()

    saved_style = style_from_dict(provider.data["style"])
    assert "图像方案" not in saved_style.custom_style_schemes
    assert TITLE_SCHEME_NAME in saved_style.custom_style_schemes
    assert provider.data["selected_scheme_key"] == "global"


def _wheel_event(widget, delta: int = 120) -> QWheelEvent:
    center = QPointF(widget.rect().center())
    global_center = QPointF(widget.mapToGlobal(widget.rect().center()))
    return QWheelEvent(
        center,
        global_center,
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate,
        False,
    )


def test_layout_save_button_is_after_delete_and_confirms_selected_layout(
    qapp, monkeypatch
):
    panel = PropertyPanel()
    panel.set_style(Style(layouts=[LyricsLayout(name="副歌布局")]))
    panel._layout_combo.setCurrentIndex(panel._layout_combo.findData(1))
    requested: list[int] = []
    panel.defaultLayoutSaveRequested.connect(requested.append)
    captured: dict[str, object] = {}

    def confirm(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return True

    monkeypatch.setattr(pp, "fluent_question", confirm)
    panel._save_layout_btn.click()

    button_layout = panel._save_layout_btn.parentWidget().layout()
    # 与角色导航条同构：删除 → 库入口 → 保存。
    assert button_layout.indexOf(panel._save_layout_btn) == (
        button_layout.indexOf(panel._layout_library_btn) + 1
    )
    assert button_layout.indexOf(panel._layout_library_btn) == (
        button_layout.indexOf(panel._delete_layout_btn) + 1
    )
    assert requested == [1]
    assert "保存到布局库" in panel._save_layout_btn.toolTip()
    assert "不会应用到当前页面" in panel._save_layout_btn.toolTip()
    assert captured["args"][1:3] == (
        "保存到布局库",
        "是否将布局“副歌布局”保存到布局库并设为默认加载？\n"
        "以后新建的项目中，相同行数的页面将默认使用该布局；"
        "不会应用到当前页面。默认加载可随时在布局库中调整。",
    )
    assert captured["kwargs"] == {
        "yes_text": "保存",
        "no_text": "取消",
        "default_cancel": True,
    }


def test_layout_save_cancel_does_not_request_persistence(qapp, monkeypatch):
    panel = PropertyPanel()
    requested: list[int] = []
    panel.defaultLayoutSaveRequested.connect(requested.append)
    monkeypatch.setattr(pp, "fluent_question", lambda *args, **kwargs: False)

    panel._save_current_layout_default()

    assert requested == []


def test_property_panel_layout_selector_edits_selected_layout(qapp):
    panel = PropertyPanel()
    emitted = []
    panel.styleChanged.connect(emitted.append)

    base_count = len(Style().layouts)  # 内置タイトル左上
    panel._add_layout_now()
    assert len(panel.subtitle_style.layouts) == base_count + 1
    assert panel._current_layout_index() == base_count + 1

    # 编辑写入选中的布局，不动默认布局字段
    panel._line_gap_spin.setValue(33)
    panel._letter_spacing_spin.setValue(-6)
    panel._allow_biting_check.setChecked(True)
    panel._ruby_interval_spin.setValue(3)
    panel._ruby_alignment_combo.setCurrentIndex(
        panel._ruby_alignment_combo.findData("center")
    )
    panel._ruby_gap_spin.setValue(-2)
    assert emitted[-1].layouts[base_count].line_gap_px == 33
    assert emitted[-1].layouts[base_count].letter_spacing_px == -6
    assert emitted[-1].layouts[base_count].allow_biting is True
    assert emitted[-1].layouts[base_count].ruby_interval_px == 3
    assert emitted[-1].layouts[base_count].ruby_alignment == "center"
    assert emitted[-1].layouts[base_count].ruby_gap_px == -2
    assert emitted[-1].line_gap_px == Style().line_gap_px
    assert emitted[-1].letter_spacing_px == Style().letter_spacing_px

    # 切回默认布局 → 编辑写回 Style 自身
    panel._layout_combo.setCurrentIndex(0)
    panel._line_gap_spin.setValue(44)
    panel._letter_spacing_spin.setValue(8)
    assert emitted[-1].line_gap_px == 44
    assert emitted[-1].letter_spacing_px == 8
    assert emitted[-1].layouts[base_count].line_gap_px == 33
    assert emitted[-1].layouts[base_count].letter_spacing_px == -6


def test_add_layout_button_creates_directly_even_with_hidden_presets(qapp):
    """「+」直接新建（2026-10 口径）：被删出厂预设的恢复移交布局库对话框。"""
    panel = PropertyPanel()
    style = replace(
        Style(),
        layouts=[
            layout for layout in Style().layouts
            if layout.layout_id not in {"builtin-3", "title-default"}
        ],
        hidden_builtin_layout_ids=["builtin-3", "title-default"],
    )
    panel.set_style(style)
    emitted = []
    panel.styleChanged.connect(emitted.append)
    base_count = len(style.layouts)

    panel._add_layout_btn.click()

    assert len(panel.subtitle_style.layouts) == base_count + 1
    assert panel._current_layout_index() == base_count + 1
    assert panel.subtitle_style.hidden_builtin_layout_ids == [
        "builtin-3",
        "title-default",
    ]


def test_property_panel_layout_rename_uses_fluent_input(qapp, monkeypatch):
    panel = PropertyPanel()
    panel._add_layout_now()
    current = panel._current_layout_index()
    captured: dict[str, object] = {}

    def get_text(parent, title, label, *, text="", placeholder=""):
        captured.update(
            parent=parent,
            title=title,
            label=label,
            text=text,
            placeholder=placeholder,
        )
        return "主歌词布局", True

    monkeypatch.setattr(pp, "fluent_get_text", get_text)
    panel._on_rename_layout()

    assert captured == {
        "parent": panel,
        "title": "重命名布局",
        "label": "布局名称",
        "text": f"布局 {current}",
        "placeholder": "",
    }
    assert panel.subtitle_style.layouts[current - 1].name == "主歌词布局"


def test_ruby_font_tab_edits_write_ruby_fields(qapp):
    """注音字体页的描边尺寸写入注音字段（全局路径）。"""
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._ruby_stroke_width_spin.setValue(21)
    panel._ruby_stroke2_width_spin.setValue(7)

    assert emitted[-1].ruby_stroke_width_px == 21
    assert emitted[-1].ruby_stroke2_width_px == 7
    # 主文字宽度不受影响
    assert emitted[-1].stroke_width_px == Style().stroke_width_px


def test_apply_main_colors_to_ruby_preserves_font_and_decoration_parameters(qapp):
    """应用主文字配色只复制颜色矩阵；字体页描边不动，装饰参数保持当前
    生效值（跟随中调用则按注音字号比例物化冻结，外观不变）。"""
    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel.set_style(
        Style(
            stroke_width_px=20,
            stroke2_width_px=8,
            ruby_stroke_width_px=11,
            ruby_stroke2_width_px=4,
            shadow_offset_x=6,
        )
    )

    panel._apply_main_colors_to_ruby()

    style = emitted[-1]
    assert style.ruby_colors_follow_main is False
    assert style.ruby_karaoke_colors is not None
    assert style.ruby_stroke_width_px == 11
    assert style.ruby_stroke2_width_px == 4
    assert style.shadow_offset_x == 6
    # 装饰槽物化：主文字 6 × (45/100) = 3（int(round(2.7))），不再留 None
    # 让渲染期继续跟随主文字。
    assert style.ruby_shadow_offset_x == 3


def test_role_navigation_selects_target_without_card_header(qapp):
    """当前角色只由紧凑导航条显示，外层卡片没有重复标题。"""
    panel = PropertyPanel()
    panel.set_roles(["主唱"])
    for i in range(panel._singer_combo.count()):
        if "主唱" in str(panel._singer_combo.itemText(i)):
            panel._singer_combo.setCurrentIndex(i)
            break
    assert "主唱" in panel._singer_combo.currentText()
    assert not hasattr(panel, "_role_target_label")
    assert panel._singer_combo.accessibleName() == "正在编辑：主唱"
    assert "正在编辑：主唱" in panel._singer_combo.toolTip()
    assert panel._singer_combo.font().weight() >= QFont.Weight.DemiBold
    assert panel._font_color_section.objectName() == "SubtitlePropertyCard"
    assert not hasattr(panel._font_color_section, "header")

    schemes = dict(panel.subtitle_style.custom_style_schemes)
    schemes["主唱"] = replace(
        schemes["主唱"], base_color="#F0E1D2", stroke_color="#123456",
        fill_color="#39C5BB", karaoke_colors=None,
    )
    panel.set_style(replace(panel.subtitle_style, custom_style_schemes=schemes))
    assert panel._singer_combo._identity_color == QColor("#39C5BB")
    menu = panel._singer_combo._createComboMenu()
    for index in range(panel._singer_combo.count()):
        assert not panel._singer_combo.itemIcon(index).isNull()
    role_index = panel._singer_combo.findData("custom:主唱")
    # 收起和展开显示同一个双色图标；角色背景仍使用走字后的标识色。
    menu_image = panel._singer_combo.itemIcon(role_index).pixmap(24, 24).toImage()
    assert panel._singer_combo._identity_icon.pixmap(24, 24).toImage() == menu_image
    assert menu_image.pixelColor(12, 12) == QColor("#F0E1D2")
    assert menu_image.pixelColor(4, 12) == QColor("#123456")
    menu.deleteLater()

    panel._singer_combo.setCurrentIndex(0)  # 回全局默认
    assert panel._singer_combo.currentText() == "全局默认"
    assert panel._singer_combo.accessibleName() == "正在编辑：全局默认"
    assert panel._singer_combo._global_target is True
    assert panel._singer_combo._identity_color is None


def test_save_button_confirms_builtin_defaults_without_touching_preset_library(
    qapp, monkeypatch
):
    panel = PropertyPanel()
    requested: list[str] = []
    emitted_presets: list[dict] = []
    panel.defaultSchemeSaveRequested.connect(requested.append)
    panel.presetSchemesChanged.connect(emitted_presets.append)
    monkeypatch.setattr(pp, "fluent_question", lambda *args, **kwargs: True)

    panel._save_current_scheme()
    panel.set_current_scheme_key(f"custom:{TITLE_SCHEME_NAME}")
    panel._save_current_scheme()

    assert requested == ["global", f"custom:{TITLE_SCHEME_NAME}"]
    assert emitted_presets == []
    assert panel.preset_schemes == {}


def test_save_button_writes_project_role_to_software_preset_library(
    qapp, monkeypatch
):
    panel = PropertyPanel()
    panel.set_roles(["初音"])
    panel.set_current_scheme_key("custom:初音")
    panel.set_style(
        Style(
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(),
                "初音": SubtitleStyleScheme(fill_color="#39C5BB"),
            }
        )
    )
    panel.set_preset_schemes(
        {
            "existing": StylePreset(
                name="初音",
                group="VOCALOID",
                scheme=SubtitleStyleScheme(fill_color="#000000"),
                preset_id="existing",
            )
        }
    )
    emitted: list[dict] = []
    panel.presetSchemesChanged.connect(emitted.append)

    class FakeDetailsDialog:
        def __init__(self, **_kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def details(self):
            return "初音", "VOCALOID"

    monkeypatch.setattr(pp, "_StylePresetDetailsDialog", FakeDetailsDialog)
    monkeypatch.setattr(pp.InfoBar, "success", lambda *args, **kwargs: None)
    confirmations: list[tuple[str, str]] = []

    def confirm(_parent, existing, target_label):
        confirmations.append((existing.preset_id, target_label))
        return "overwrite"

    monkeypatch.setattr(pp, "_confirm_preset_overwrite", confirm)

    panel._save_current_scheme()

    assert confirmations == [("existing", "初音")]
    assert len(emitted) == 1
    assert list(panel.preset_schemes) == ["existing"]
    saved = next(iter(panel.preset_schemes.values()))
    assert saved.name == "初音"
    assert saved.group == "VOCALOID"
    assert saved.scheme.fill_color == "#39C5BB"


def _panel_with_grouped_preset_for_role():
    panel = PropertyPanel()
    panel.set_roles(["初音"])
    panel.set_current_scheme_key("custom:初音")
    panel.set_style(
        Style(
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(),
                "初音": SubtitleStyleScheme(fill_color="#39C5BB"),
            }
        )
    )
    panel.set_preset_schemes(
        {
            "existing": StylePreset(
                name="初音",
                group="VOCALOID",
                scheme=SubtitleStyleScheme(fill_color="#000000"),
                preset_id="existing",
            )
        }
    )
    return panel


def test_save_button_overwrite_prompt_cancel_and_rename(qapp, monkeypatch):
    panel = _panel_with_grouped_preset_for_role()
    answers = iter([("初音", "VOCALOID"), ("初音 2", "VOCALOID")])
    prompted: list[tuple[str, str]] = []

    class FakeDetailsDialog:
        def __init__(self, *, name, group, **_kwargs):
            prompted.append((name, group))

        def exec(self):
            return QDialog.DialogCode.Accepted

        def details(self):
            return next(answers)

    monkeypatch.setattr(pp, "_StylePresetDetailsDialog", FakeDetailsDialog)
    monkeypatch.setattr(pp.InfoBar, "success", lambda *args, **kwargs: None)
    emitted: list[dict] = []
    panel.presetSchemesChanged.connect(emitted.append)

    monkeypatch.setattr(pp, "_confirm_preset_overwrite", lambda *_args: "cancel")
    panel._save_current_scheme()
    assert emitted == []
    assert panel.preset_schemes["existing"].scheme.fill_color == "#000000"

    answers = iter([("初音", "VOCALOID"), ("初音 2", "VOCALOID")])
    prompted.clear()
    monkeypatch.setattr(pp, "_confirm_preset_overwrite", lambda *_args: "rename")
    panel._save_current_scheme()

    # 「返回修改名称」带着刚填的名称/分组重新打开表单，改名后另存为新预设。
    assert prompted == [("初音", ""), ("初音", "VOCALOID")]
    assert panel.preset_schemes["existing"].scheme.fill_color == "#000000"
    renamed = [p for p in panel.preset_schemes.values() if p.name == "初音 2"]
    assert len(renamed) == 1
    assert renamed[0].group == "VOCALOID"
    assert renamed[0].scheme.fill_color == "#39C5BB"


def test_role_combo_width_tracks_longest_option_with_cap(qapp):
    """角色下拉框跟随内容自然宽度，但超长名称不能撑满整张卡片。"""
    panel = PropertyPanel()
    panel.show()
    qapp.processEvents()

    assert panel._singer_combo.width() == 120
    panel.set_roles(["这是一个非常非常长的角色名称用于测试"])
    assert 120 < panel._singer_combo.width() <= 280
    panel.set_current_scheme_key("custom:这是一个非常非常长的角色名称用于测试")
    assert "这是一个非常非常长的角色名称用于测试" in panel._singer_combo.toolTip()
    panel.close()
    panel.deleteLater()
    qapp.processEvents()


def test_preview_splitter_defaults_to_4_6_and_remembers_dragged_ratio(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)

    class FakeSettingsProvider:
        def __init__(self):
            self.data = {}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = FakeSettingsProvider()
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win.resize(1600, 900)
    win.show()
    qapp.processEvents()

    left, right = win._preview_splitter.sizes()
    assert left / (left + right) == pytest.approx(0.4, abs=0.03)

    # 模拟拖动 splitter 到 55%，比例应被记忆并在下次构建时恢复
    total = left + right
    win._preview_splitter.setSizes([round(total * 0.55), round(total * 0.45)])
    win._on_preview_splitter_moved(0, 1)
    win._save_persisted_state()
    assert provider.data["preview_splitter_ratio"] == pytest.approx(0.55, abs=0.02)

    win2 = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win2.resize(1600, 900)
    win2.show()
    qapp.processEvents()
    left2, right2 = win2._preview_splitter.sizes()
    assert left2 / (left2 + right2) == pytest.approx(0.55, abs=0.03)
    win.close()
    win2.close()
    win.deleteLater()
    win2.deleteLater()
    qapp.processEvents()


def test_latin_font_size_follows_main_by_default(qapp):
    """英数字号默认跟随主文字日文 —— 改日文字号，英数跟着变。

    模型层一直有"``None`` = 跟随上一级"的语义，但它藏在一个 0 里；改了日文字号
    还得记得回来把英数也改一遍。这个勾选框把它摆到明面上，且默认勾着。
    """
    panel = PropertyPanel()
    panel.set_style(Style(font_size_px=40))

    check = panel._font_size_follow_checks[("main", "latin")]

    assert check.isChecked()
    assert panel.subtitle_style.latin_font_size_px is None
    # 跟随时输入框置灰、留在 0 —— 面板里 0 一律表示"跟随上一级"。
    assert not panel._font_latin_size_spin.isEnabled()
    assert panel._font_latin_size_spin.value() == 0

    panel._font_size_spin.setValue(72)

    # 仍然是"跟随"，所以渲染出来的英数字号就是 72。
    assert panel.subtitle_style.latin_font_size_px is None
    from krok_helper.subtitle_render.engine import painter as _painter

    assert _painter._latin_font_size(panel.subtitle_style) == 72


def test_unfollowing_latin_font_size_keeps_the_current_size(qapp):
    """取消跟随时把当前生效的字号写死，外观不该跳变。"""
    panel = PropertyPanel()
    panel.set_style(Style(font_size_px=56))
    check = panel._font_size_follow_checks[("main", "latin")]

    check.setChecked(False)

    assert panel.subtitle_style.latin_font_size_px == 56
    assert panel._font_latin_size_spin.isEnabled()

    panel._font_size_spin.setValue(20)

    assert panel.subtitle_style.latin_font_size_px == 56, "取消跟随后不该再跟着日文走"


def test_an_explicit_latin_font_size_shows_the_box_unchecked(qapp):
    """已经写死过英数字号的老项目，打开时勾选框应当是没勾的。"""
    panel = PropertyPanel()
    panel.set_style(Style(font_size_px=40, latin_font_size_px=64))

    check = panel._font_size_follow_checks[("main", "latin")]

    assert not check.isChecked()
    assert panel._font_latin_size_spin.isEnabled()
    assert panel._font_latin_size_spin.value() == 64


def test_ruby_latin_font_size_has_the_same_switch(qapp):
    """注音的英数页同款：跟随的是注音日文。"""
    panel = PropertyPanel()
    panel.set_style(Style(ruby_font_size_px=24))

    check = panel._font_size_follow_checks[("ruby", "latin")]

    assert check.isChecked()
    assert panel.subtitle_style.ruby_latin_font_size_px is None
    assert panel._ruby_font_latin_size_spin.value() == 0

    check.setChecked(False)

    assert panel.subtitle_style.ruby_latin_font_size_px == 24


# ------------------------------------------------------------------ background / audio page

def test_property_panel_background_page_pill_and_signals(qapp):
    panel = PropertyPanel()

    assert len(panel._pages) == 7
    # 竖排类型胶囊四状态（与颜色区图层列同一 _PillSelector 模式）
    assert set(panel._background_path_edits) == {
        "video", "image", "image_sequence",
    }
    # 独立音频行内嵌在三个非视频详情页里（每页一份，共享同一状态）
    assert len(panel._audio_path_edits) == 3

    requested = []
    panel.backgroundBrowseRequested.connect(requested.append)
    panel._on_background_kind_pill_changed("image_sequence")
    # 胶囊只切换查看，不发选择请求；选择由详情页「浏览...」按钮发出
    assert requested == []


def test_property_panel_background_state_updates_pill_and_radios(qapp):
    panel = PropertyPanel()

    panel.set_background_state(
        BackgroundSource(kind="solid", color="#20B2AA")
    )
    assert panel._background_kind_pill.current() == "solid"
    assert QColor(panel._solid_color_btn.color).name().upper() == "#20B2AA"
    assert not panel._image_fit_cover_radio.isEnabled()

    panel.set_background_state(
        BackgroundSource(
            kind="image", path=r"C:\fake dir\bg_pic.png", image_fit="contain"
        )
    )
    assert panel._background_kind_pill.current() == "image"
    assert panel._image_fit_contain_radio.isChecked()
    assert panel._image_fit_cover_radio.isEnabled()
    assert panel._background_path_edits["image"].text() == r"C:\fake dir\bg_pic.png"
    # 面板未 show 时 isVisible() 恒 False，断言显式可见性标志
    assert not panel._image_fit_group.isHidden()

    panel.set_background_state(
        BackgroundSource(kind="video", path=r"C:\fake dir\bg.mp4")
    )
    assert panel._background_kind_pill.current() == "video"
    assert panel._background_path_edits["video"].text() == r"C:\fake dir\bg.mp4"
    assert panel._image_fit_group.isHidden()


def test_property_panel_solid_color_button_emits_color(qapp):
    """纯色 ColorButton 的色值输入走 backgroundSolidColorChanged。"""
    panel = PropertyPanel()

    received = []
    panel.backgroundSolidColorChanged.connect(received.append)
    panel._apply_solid_color("#305070")
    assert received == ["#305070"]

    panel._apply_solid_color(QColor("#AA1122"))
    assert received[-1].upper() == "#AA1122"


def test_main_window_solid_color_updates_background_and_preview(qapp, monkeypatch):
    win = _export_screen_window(monkeypatch)

    win._property_panel._apply_solid_color("#305070")
    assert win._background_source.kind == "solid"
    assert win._background_source.color == "#305070"
    # 预览画布的背景底矩形即时变为纯色（承载纯色的是它，不是场景底色）
    base = win._preview_panel.canvas._main_backdrop
    assert base.brush().color().name().upper() == "#305070"
    assert base.isVisible()
    # 面板回填后 ColorButton 显示同步
    assert QColor(win._property_panel._solid_color_btn.color).name().upper() == "#305070"


def test_main_window_background_page_image_fit_updates_source(qapp, monkeypatch):
    win = _export_screen_window(monkeypatch)
    win._background_source = BackgroundSource(
        kind="image", path=r"C:\fake\bg_pic.png"
    )
    win._sync_background_panel_state()

    win._property_panel._image_fit_contain_radio.setChecked(True)
    assert win._background_source.image_fit == "contain"

    win._property_panel._image_fit_cover_radio.setChecked(True)
    assert win._background_source.image_fit == "cover"


def test_main_window_background_page_screen_size_bidirectional(qapp, monkeypatch):
    win = _export_screen_window(monkeypatch)
    panel = win._property_panel

    panel._screen_size_width_spin.setValue(2560)
    panel._screen_size_height_spin.setValue(1440)
    assert win._export_width_spin.value() == 2560
    assert win._export_height_spin.value() == 1440
    assert win._screen_settings.width == 2560

    win._export_width_spin.setValue(1280)
    win._export_height_spin.setValue(720)
    assert panel._screen_size_width_spin.value() == 1280
    assert panel._screen_size_height_spin.value() == 720


def test_main_window_screen_size_undo_restores_size_and_style(qapp, monkeypatch):
    """画面尺寸误触可 Ctrl+Z：宽高帧率与高度重算的样式一起撤回/重做。"""
    win = _export_screen_window(monkeypatch)
    old_height = win._screen_settings.height
    old_font = win._style.font_size_px

    win._export_width_spin.setValue(3840)
    win._export_height_spin.setValue(2160)
    assert win._screen_settings.width == 3840
    assert win._style.font_reference_height == 2160
    assert win._style.font_size_px != old_font
    assert win._undo_stack and win._undo_stack[-1][0] == "screen"

    win._undo_edit()

    assert win._screen_settings.width == 1920
    assert win._screen_settings.height == old_height
    assert win._export_width_spin.value() == 1920
    assert win._property_panel._screen_size_width_spin.value() == 1920
    assert win._style.font_size_px == old_font

    win._redo_edit()

    assert win._screen_settings.width == 3840
    assert win._export_height_spin.value() == 2160
    assert win._style.font_reference_height == 2160


def test_main_window_screen_size_undo_merges_rapid_edits(qapp, monkeypatch):
    """1.2s 内的连续尺寸微调合并为一条撤销记录。"""
    win = _export_screen_window(monkeypatch)

    for width in (1922, 1924, 1926):
        win._export_width_spin.setValue(width)

    screen_records = [c for c in win._undo_stack if c[0] == "screen"]
    assert len(screen_records) == 1
    # 一条 Ctrl+Z 回到第一个旧值
    win._undo_edit()
    assert win._screen_settings.width == 1920


def test_screen_height_rescale_uses_targeted_property_sync(qapp, monkeypatch):
    """输出高度变化不应调用属性面板的全量 set_style 灌控件路径。"""
    win = _export_screen_window(monkeypatch)
    targeted: list[Style] = []
    original_targeted = win._property_panel.set_rescaled_style

    def record_targeted(style):
        targeted.append(style)
        original_targeted(style)

    monkeypatch.setattr(win._property_panel, "set_rescaled_style", record_targeted)
    win._export_height_spin.setValue(720)

    assert len(targeted) == 1
    assert targeted[0].font_reference_height == 720
    assert win._property_panel.subtitle_style.font_reference_height == 720


def test_title_update_marks_partial_relayout_scope(qapp):
    """标题条目编辑标记 "titles" 局部重排；scope 只累加、take 时消费。"""
    panel = PropertyPanel()
    panel.set_style(Style())

    panel._update_title(0, fade_in_ms=700)
    assert panel.take_style_relayout_scope() == "titles"
    # 取后复位：第二次取为全量
    assert panel.take_style_relayout_scope() is None

    # 常规样式编辑不清 scope：与先前编辑的 scope 并集合并（真实链路中
    # 宿主 _apply_style 会补 "layout"/"paint" mark），多 scope 并存时
    # 取走回落全量，杜绝「字号后改色被降级成纯配色刷新」。
    panel._update_title(0, fade_in_ms=900)
    panel._update_style(stroke_width_px=max(Style.stroke_width_px + 1, 1))
    panel.mark_style_relayout_scope("layout")
    assert panel.take_style_relayout_scope() is None

    # 全量 set_style（外部灌入 / 撤销重做等）同样不清 scope——正确性由
    # 布局签名闸门把关，scope 只是性能提示。
    panel._update_title(0, fade_in_ms=800)
    panel.set_style(replace(Style(), font_size_px=Style.font_size_px + 4), emit=True)
    panel.mark_style_relayout_scope("layout")
    assert panel.take_style_relayout_scope() is None


def test_title_edit_then_host_reflow_keeps_scope_for_preview(qapp):
    """宿主把面板发出的样式原样回流（等值快路径）不得吃掉待取的 scope。"""
    panel = PropertyPanel()
    panel.set_style(Style())

    panel._update_title(0, text_template="{title}")
    emitted = panel._style
    # main_window _apply_style 的回流：等值 + emit=False → 走快路径
    panel.set_style(emitted)
    assert panel.take_style_relayout_scope() == "titles"


def test_host_can_mark_paint_relayout_scope(qapp):
    panel = PropertyPanel()
    panel.set_style(Style())

    panel.mark_style_relayout_scope("paint")
    assert panel.take_style_relayout_scope() == "paint"
    assert panel.take_style_relayout_scope() is None

    panel.mark_style_relayout_scope("unknown")
    assert panel.take_style_relayout_scope() is None


def test_title_card_layout_combo_falls_back_to_factory_title_layout(qapp):
    """悬空布局引用：下拉显示与渲染同口径回退的「タイトル左上」。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(title_overlays=[TitleOverlay(enabled=True, layout_index=99)])
    )

    card = panel._title_cards[0]
    assert card.layout_combo.currentText() == "タイトル左上"


def test_title_card_layout_materializes_code_default_into_library(qapp):
    """库里连「タイトル左上」都没有：set_style 按代码内置定义补进布局库。

    补进来的条目是真实布局（可在布局页编辑），悬空引用的下拉直接选中它。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            layouts=[LyricsLayout(name="别的布局", layout_id="other")],
            title_overlays=[TitleOverlay(enabled=True, layout_index=42)],
        )
    )

    card = panel._title_cards[0]
    assert card.layout_combo.currentText() == "タイトル左上"
    names = [layout.name for layout in panel.subtitle_style.layouts]
    assert "タイトル左上" in names


def test_switching_solid_to_gradient_seeds_legacy_preset_colors(qapp):
    """纯色切入渐变：用 legacy 渐变预置起稿，不再是两端同色的假渐变。"""
    panel = PropertyPanel()
    panel.set_style(Style())

    # 模拟在「已唱-文字」格从全色切到横向渐变（与真实 UI 同路径）。
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_horizontal")
    )

    colors = panel.subtitle_style.karaoke_colors
    fill = colors.after.text
    assert fill.mode == "gradient_horizontal"
    assert fill.start_color == "#FF5A6F"
    assert fill.end_color == "#0055FF"
    assert fill.gradient_stops == [(0, "#FF5A6F"), (100, "#0055FF")]


def test_switching_to_gradient_seeds_custom_legacy_preset(qapp):
    """用户自定的 legacy 渐变字段作为预置来源，优先于出厂值。"""
    panel = PropertyPanel()
    panel.set_style(
        Style(
            fill_gradient_start_color="#112233",
            fill_gradient_end_color="#445566",
        )
    )

    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_vertical")
    )

    fill = panel.subtitle_style.karaoke_colors.after.text
    assert fill.mode == "gradient_vertical"
    assert fill.start_color == "#112233"
    assert fill.end_color == "#445566"


@pytest.mark.parametrize("mode", ["gradient_horizontal", "gradient_vertical"])
@pytest.mark.parametrize(
    "role,subject,state,layer",
    [
        (None, "main", "after", "text"),
        (None, "ruby", "before", "stroke"),
        ("B", "main", "before", "stroke2"),
        ("B", "ruby", "after", "shadow"),
    ],
)
def test_solid_color_edit_preserves_other_fill_modes(
    qapp, monkeypatch, mode, role, subject, state, layer
):
    panel = PropertyPanel()
    if role:
        panel.set_roles([role])
        panel._singer_combo.setCurrentIndex(panel._singer_combo.findData(f"custom:{role}"))
    for combo, value in (
        (panel._color_subject_combo, subject),
        (panel._color_state_combo, state),
        (panel._color_layer_combo, layer),
    ):
        combo.setCurrentIndex(combo.findData(value))
    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData(mode))
    panel._update_gradient_stops([(0, "#123456"), (37.5, "#66CC99"), (100, "#FEDCBA")])
    panel._update_split_stops([(0, "#112233"), (60, "#445566"), (100, "#445566")])
    original = panel._current_paint_fill()
    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData("solid"))
    monkeypatch.setattr(pp, "_select_color", lambda *_args: QColor("#997755"))
    panel._paint_solid_btn.palette_button.click()
    solid = panel._current_paint_fill()
    assert solid.color == "#997755"
    assert solid.gradient_stops == original.gradient_stops
    assert solid.split_stops == original.split_stops

    # Save/reload while solid is active must retain the inactive fill settings.
    panel.set_style(style_from_dict(style_to_dict(panel.subtitle_style)))
    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData(mode))
    assert panel._current_paint_fill() == replace(original, color="#997755")
    assert panel._gradient_editor._stops == original.gradient_stops
    panel._fill_mode_combo.setCurrentIndex(panel._fill_mode_combo.findData("split_vertical"))
    assert panel._split_editor._stops == original.split_stops


def test_switching_between_gradient_modes_keeps_real_stops(qapp):
    """已有真实渐变时横向/纵向互切，色标原样保留、不被预置覆盖。"""
    panel = PropertyPanel()
    panel.set_style(Style(fill_gradient_enabled=True))
    # 当前投影已是横向渐变（真实色标）；切到纵向应只换方向、色标原样。
    panel._fill_mode_combo.setCurrentIndex(
        panel._fill_mode_combo.findData("gradient_vertical")
    )

    fill = panel.subtitle_style.karaoke_colors.after.text
    assert fill.mode == "gradient_vertical"
    assert (fill.start_color, fill.end_color) == ("#FF5A6F", "#0055FF")


def test_font_italic_tri_state_slots_follow_and_override(qapp):
    """斜体四组：日文-主文字为普通勾选框，其余三槽半选=跟随（None）。"""
    panel = PropertyPanel()
    panel.set_style(Style(italic=True))

    assert panel._italic_check.isChecked()
    for slot in (("main", "latin"), ("ruby", "japanese"), ("ruby", "latin")):
        check = panel._font_italic_checks[slot]
        assert check.checkState() == Qt.CheckState.PartiallyChecked

    # 主文字斜体翻转：跟随中的三槽显示态保持半选，存储值仍是 None。
    panel._italic_check.setChecked(False)
    assert panel.subtitle_style.italic is False
    assert panel.subtitle_style.latin_italic is None
    assert panel.subtitle_style.ruby_italic is None
    assert panel.subtitle_style.ruby_latin_italic is None

    # 显式开/关写具体布尔值，回半选写 None。
    latin_check = panel._font_italic_checks[("main", "latin")]
    latin_check.setCheckState(Qt.CheckState.Checked)
    assert panel.subtitle_style.latin_italic is True
    latin_check.setCheckState(Qt.CheckState.Unchecked)
    assert panel.subtitle_style.latin_italic is False
    latin_check.setCheckState(Qt.CheckState.PartiallyChecked)
    assert panel.subtitle_style.latin_italic is None

    # 回显：显式独立值按勾选态显示。
    panel.set_style(Style(italic=False, latin_italic=True, ruby_italic=False))
    assert panel._font_italic_checks[("main", "latin")].checkState() == (
        Qt.CheckState.Checked
    )
    assert panel._font_italic_checks[("ruby", "japanese")].checkState() == (
        Qt.CheckState.Unchecked
    )
    assert panel._font_italic_checks[("ruby", "latin")].checkState() == (
        Qt.CheckState.PartiallyChecked
    )


def test_latin_weight_follow_checkbox_materializes_on_uncheck(qapp):
    """英数字重跟随勾选框：默认跟随（None，下拉置灰停在 0 档）。"""
    panel = PropertyPanel()
    panel.set_style(Style(font_weight=700))

    check = panel._font_weight_follow_checks[("main", "latin")]
    combo = panel._font_controls[("main", "latin")][1]
    assert check.isChecked()
    assert not combo.isEnabled()
    assert combo.currentData() == 0
    assert panel.subtitle_style.latin_font_weight is None

    # 取消跟随：把当前实际生效的字重（主文字 700）写死，外观不跳变。
    check.setChecked(False)
    assert panel.subtitle_style.latin_font_weight == 700
    assert combo.isEnabled()
    assert combo.currentData() == 700

    # 重新勾选：回到 None 跟随。
    check.setChecked(True)
    assert panel.subtitle_style.latin_font_weight is None
    assert not combo.isEnabled()
    assert combo.currentData() == 0

    # 旧工程（显式英数字重）不受影响：勾选框回显未勾选。
    panel.set_style(Style(latin_font_weight=600))
    assert not panel._font_weight_follow_checks[("main", "latin")].isChecked()
    assert panel._font_controls[("main", "latin")][1].isEnabled()


def test_line_offset_edit_undo_redo_restores_model_and_control(qapp, monkeypatch):
    win = _export_screen_window(monkeypatch)
    panel = win._property_panel
    original = panel._current_layout_offsets()
    panel._on_line_offset_changed(0, -123)
    assert win._style.line_offsets_x[0] == -123
    win._undo_edit()
    assert panel._current_layout_offsets() == original
    win._redo_edit()
    assert panel._current_layout_offsets()[0] == -123
    row = panel._line_alignment_rows.itemAt(0).widget()
    spin = row.findChild(QWidget, "line_offset_x_0")
    assert spin.value() == -123


def test_delete_layout_confirm_shows_project_usage(qapp, monkeypatch):
    """回归 #13：工程内删除确认弹窗带「在用量」提示（页/行口径分开）。"""
    panel = PropertyPanel()
    panel.set_style(Style(layouts=[LyricsLayout(name="占用中")]))
    panel._layout_usage_provider = lambda: {"占用中": (2, 5)}
    panel._layout_combo.setCurrentIndex(panel._layout_combo.findData(1))
    captured: dict[str, object] = {}

    def reject(*args, **kwargs):
        captured["text"] = args[2]
        return False

    monkeypatch.setattr(pp, "fluent_question", reject)
    panel._on_delete_layout()

    assert "当前工程正在使用该布局（2 个页面、5 行歌词）。" in captured["text"]
    # 无在用时不插入该句。
    panel._layout_usage_provider = lambda: {}
    panel._on_delete_layout()
    assert "当前工程正在使用" not in captured["text"]
    panel.close()


def test_style_preset_manager_reorders_without_losing_checks_or_target(qapp):
    from PyQt6.QtCore import QModelIndex
    from PyQt6.QtWidgets import QAbstractItemView

    presets = {key: StylePreset(name=key, preset_id=key) for key in ("a", "b", "c")}
    dialog = StylePresetManagerDialog(presets, SubtitleStyleScheme(), "目标", existing_role_names={"b"})
    rows = dialog._preset_list
    assert rows.dragDropMode() == QAbstractItemView.DragDropMode.InternalMove
    rows.item(0).setCheckState(Qt.CheckState.Checked)
    selected = rows.item(0)
    published = []
    dialog.presetOrderChanged.connect(published.append)
    assert rows.model().moveRows(QModelIndex(), 0, 1, QModelIndex(), 3)
    assert list(dialog.preset_schemes()) == ["b", "c", "a"]
    assert list(published[-1]) == ["b", "c", "a"]
    assert rows.currentItem() is selected
    assert dialog._checked_names() == ["a"]
    assert not (rows.item(0).flags() & Qt.ItemFlag.ItemIsUserCheckable)
    assert rows.model().moveRows(QModelIndex(), 0, 1, QModelIndex(), 3)
    assert list(dialog.preset_schemes()) == ["c", "a", "b"]
    dialog._populate_list()
    assert dialog._checked_names() == ["a"]
    reopened = StylePresetManagerDialog(dialog.preset_schemes(), SubtitleStyleScheme(), "目标")
    assert [reopened._preset_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)] == ["c", "a", "b"]


@pytest.mark.parametrize("filter_kind", ["search", "group"])
def test_style_preset_manager_reorders_filtered_rows_without_losing_hidden_presets(qapp, filter_kind):
    from PyQt6.QtCore import QModelIndex

    presets = {key: StylePreset(name=f"匹配 {key}" if key in {"a", "c"} else key,
                               group="目标" if key in {"a", "c"} else "其他", preset_id=key)
               for key in ("a", "b", "c", "d")}
    dialog = StylePresetManagerDialog(presets, SubtitleStyleScheme(), "目标")
    if filter_kind == "search":
        dialog._filter_edit.setText("匹配")
    else:
        dialog._group_filter.setCurrentIndex(dialog._group_filter.findData("目标"))
    rows = dialog._preset_list
    rows.item(3).setCheckState(Qt.CheckState.Checked)
    assert rows.item(1).isHidden() and rows.item(3).isHidden()
    assert rows.model().moveRows(QModelIndex(), 2, 1, QModelIndex(), 0)
    assert list(dialog.preset_schemes()) == ["c", "a", "b", "d"]
    assert rows.item(2).isHidden() and rows.item(3).isHidden()
    assert dialog._checked_names() == ["d"]
    dialog._filter_edit.clear()
    dialog._group_filter.setCurrentIndex(0)
    assert all(not rows.item(i).isHidden() for i in range(4))
    assert list(dialog.preset_schemes()) == ["c", "a", "b", "d"]


def test_style_preset_drag_does_not_toggle_checkboxes(qapp, monkeypatch):
    dialog = StylePresetManagerDialog({"a": SubtitleStyleScheme()}, SubtitleStyleScheme(), "目标")
    dialog.show()
    qapp.processEvents()
    rows = dialog._preset_list
    item = rows.item(0)
    rect = rows.visualItemRect(item)
    drag_calls = []

    def fake_native_drag(self, actions):
        drag_calls.append(actions)
        self.itemClicked.emit(item)

    monkeypatch.setattr(preset_manager_module.FluentListWidget, "startDrag", fake_native_drag)
    QTest.mousePress(rows.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left() + 80, rect.center().y()))
    rows.startDrag(Qt.DropAction.MoveAction)
    QTest.mouseRelease(rows.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left() + 80, rect.center().y()))
    assert len(drag_calls) == 1
    assert item.checkState() == Qt.CheckState.Unchecked
    # A fresh press resets the drag guard; an ordinary click still checks once.
    QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left() + 80, rect.center().y()))
    assert item.checkState() == Qt.CheckState.Checked
    # Dragging from the checkbox never enters a native drag operation.
    QTest.mousePress(rows.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left() + 22, rect.center().y()))
    rows.startDrag(Qt.DropAction.MoveAction)
    QTest.mouseRelease(rows.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(rect.left() + 22, rect.center().y()))
    assert len(drag_calls) == 1
    dialog.close()


def test_style_preset_drag_order_is_saved_after_idle_and_reloaded(qapp, monkeypatch):
    from PyQt6.QtCore import QModelIndex

    presets = {key: StylePreset(name=key, preset_id=key) for key in ("a", "b", "c")}
    provider = _CountingSettingsProvider({"style_presets": mw._style_presets_to_dict(presets)})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    dialog = StylePresetManagerDialog(win._property_panel.preset_schemes, SubtitleStyleScheme(), "目标")
    dialog.presetLibraryChanged.connect(win._property_panel._set_preset_schemes_from_dialog)
    dialog.presetOrderChanged.connect(win._property_panel._set_preset_order_from_dialog)
    saves = provider.saves
    old_objects = dict(win._style_presets)

    def unexpected_full_refresh(*_args, **_kwargs):
        raise AssertionError("Sorting must not copy/serialize styles or refresh project roles")

    with monkeypatch.context() as patch:
        patch.setattr(preset_manager_module, "_normalize_style_presets", unexpected_full_refresh)
        patch.setattr(pp, "_normalize_style_presets", unexpected_full_refresh)
        patch.setattr(mw, "_style_presets_from_dict", unexpected_full_refresh)
        patch.setattr(win._lyrics_panel, "set_role_options", unexpected_full_refresh)
        for _ in range(4):
            assert dialog._preset_list.model().moveRows(QModelIndex(), 2, 1, QModelIndex(), 0)
    assert list(win._style_presets) == ["c", "a", "b"]
    assert all(win._style_presets[key] is value for key, value in old_objects.items())
    assert provider.saves == saves
    assert win._persisted_state_save_timer.isActive()
    assert [row["id"] for row in provider.data["style_presets"]] == ["a", "b", "c"]
    win._flush_persisted_state_save()
    assert provider.saves == saves + 1
    assert [row["id"] for row in provider.data["style_presets"]] == ["c", "a", "b"]
    reopened = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    assert list(reopened._property_panel.preset_schemes) == ["c", "a", "b"]
    # Saving an otherwise unchanged stale instance adopts the latest disk order.
    reopened._style_presets = presets
    reopened._style_presets_baseline = deepcopy(presets)
    reopened._property_panel.set_preset_schemes(presets)
    reopened._save_persisted_state()
    assert list(reopened._property_panel.preset_schemes) == ["c", "a", "b"]


@pytest.mark.parametrize("concurrent_add", [False, True])
def test_style_preset_pending_sort_flushes_when_manager_closes(qapp, monkeypatch, concurrent_add):
    from PyQt6.QtCore import QModelIndex, QTimer

    presets = {key: StylePreset(name=key, preset_id=key) for key in ("a", "b", "c")}
    provider = _CountingSettingsProvider({"style_presets": mw._style_presets_to_dict(presets)})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    saves = provider.saves

    def make_dialog(*args, **kwargs):
        dialog = StylePresetManagerDialog(*args, **kwargs)

        def move_and_close():
            assert dialog._preset_list.model().moveRows(QModelIndex(), 2, 1, QModelIndex(), 0)
            assert provider.saves == saves
            if concurrent_add:
                provider.data["style_presets"] = mw._style_presets_to_dict({
                    **presets, "new": StylePreset(name="new", preset_id="new"),
                })
            dialog.accept()
            assert provider.saves == saves + 1

        QTimer.singleShot(0, move_and_close)
        return dialog

    monkeypatch.setattr(pp, "StylePresetManagerDialog", make_dialog)
    win._property_panel._open_preset_manager()
    assert not win._persisted_state_save_timer.isActive()
    expected = ["c", "a", "b"] + (["new"] if concurrent_add else [])
    assert [row["id"] for row in provider.data["style_presets"]] == expected
    assert list(win._property_panel.preset_schemes) == expected
    assert provider.saves == saves + 1


def test_style_preset_reload_keeps_unsaved_sort_and_other_instances_new_rows(qapp):
    presets = {key: StylePreset(name=key, preset_id=key) for key in ("a", "b", "c")}
    provider = _FontMigrationSettingsProvider({"style_presets": mw._style_presets_to_dict(presets)})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    win._style_presets = {key: presets[key] for key in ("c", "a", "b")}
    provider.data["style_presets"] = mw._style_presets_to_dict({**presets, "d": StylePreset(name="d", preset_id="d")})
    win._reload_style_presets_from_disk()
    assert list(win._property_panel.preset_schemes) == ["c", "a", "b", "d"]
    win._save_persisted_state()
    assert [row["id"] for row in provider.data["style_presets"]] == ["c", "a", "b", "d"]


def test_style_preset_manager_click_row_blank_toggles_check(qapp, monkeypatch):
    """点行空白切换勾选（点勾选框本身的区域不重复切换）。"""

    from PyQt6.QtCore import QPoint

    from krok_helper.subtitle_render.frontend.properties import (
        preset_manager as pm,
    )

    dialog = StylePresetManagerDialog(
        presets={
            "preset-a": StylePreset(
                name="方案 A",
                preset_id="preset-a",
                scheme=SubtitleStyleScheme(fill_color="#AA0000"),
            )
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
    )
    item = dialog._preset_list.item(0)
    rect = dialog._preset_list.visualItemRect(item)
    unchecked = item.checkState() == Qt.CheckState.Unchecked

    # 行中部的空白区域：切换勾选。
    monkeypatch.setattr(
        pm,
        "QCursor",
        type(
            "Cursor",
            (),
            {"pos": staticmethod(lambda: dialog._preset_list.viewport().mapToGlobal(
                QPoint(rect.center().x() + 120, rect.center().y())
            ))},
        ),
    )
    dialog._on_preset_row_clicked(item)
    assert (
        item.checkState() == Qt.CheckState.Unchecked
    ) is not unchecked, "空白处点击应切换勾选"

    # 勾选框区域（x = rect.left()+15 起 19px）：不再二次切换。
    state = item.checkState()
    monkeypatch.setattr(
        pm,
        "QCursor",
        type(
            "Cursor",
            (),
            {"pos": staticmethod(lambda: dialog._preset_list.viewport().mapToGlobal(
                QPoint(rect.left() + 22, rect.center().y())
            ))},
        ),
    )
    dialog._on_preset_row_clicked(item)
    assert item.checkState() == state, "勾选框区域不应重复切换"
    dialog.close()


def test_style_preset_manager_row_click_respects_non_checkable_items(
    qapp, monkeypatch
):
    """回归：点「项目中已存在」的预设行不得产生清不掉的勾选。"""

    from PyQt6.QtCore import QPoint

    from krok_helper.subtitle_render.frontend.properties import (
        preset_manager as pm,
    )

    dialog = StylePresetManagerDialog(
        presets={
            "preset-a": StylePreset(
                name="方案 A",
                preset_id="preset-a",
                scheme=SubtitleStyleScheme(fill_color="#AA0000"),
            )
        },
        current_scheme=SubtitleStyleScheme(),
        target_label="全局默认",
        existing_role_names={"方案 A"},  # 与项目角色同名 → 不可勾选
    )
    item = dialog._preset_list.item(0)
    assert not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
    rect = dialog._preset_list.visualItemRect(item)
    monkeypatch.setattr(
        pm,
        "QCursor",
        type(
            "Cursor",
            (),
            {
                "pos": staticmethod(
                    lambda: dialog._preset_list.viewport().mapToGlobal(
                        QPoint(rect.center().x() + 120, rect.center().y())
                    )
                )
            },
        ),
    )

    dialog._on_preset_row_clicked(item)

    assert item.checkState() == Qt.CheckState.Unchecked
    assert dialog._checked_names() == []
    assert not dialog._import_btn.isEnabled()
    dialog.close()


def test_layout_row_click_respects_non_checkable_items(qapp):
    """布局库 delegate 同样遵守 ItemIsUserCheckable。"""

    from PyQt6.QtCore import QPointF
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QStyleOptionViewItem

    from krok_helper.subtitle_render.frontend.properties.layout_library_dialog import (
        LayoutLibraryDialog,
    )
    from krok_helper.subtitle_render.settings.layout_presets import (
        default_layout_presets,
    )

    dialog = LayoutLibraryDialog(presets=default_layout_presets())
    dialog.show()
    item = dialog._items["builtin-3"]
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
    rect = dialog._list.visualItemRect(item)
    option = QStyleOptionViewItem()
    option.rect = rect
    option.font = dialog._list.font()
    option.palette = dialog._list.palette()
    option.widget = dialog._list
    point = QPointF(rect.center().x(), rect.center().y())
    release = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        point,
        point,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )

    dialog._delegate.editorEvent(
        release,
        dialog._list.model(),
        option,
        dialog._list.indexFromItem(item),
    )

    assert item.checkState() == Qt.CheckState.Unchecked
    assert dialog._selected_ids == set()
    dialog.close()


def test_fx_particle_target_pill_keeps_settings_separate(qapp):
    """药丸切换三类粒子：颜色/尺寸/数量写各自字段，互不覆盖。"""

    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel.set_style(Style(karaoke_anim="scanline"))

    # 唱字装饰粒子。
    panel._fx_target_pill.setCurrentItem("sing")
    panel._fx_particle_mode_combo.setCurrentIndex(
        panel._fx_particle_mode_combo.findData("color")
    )
    panel._set_fx_color("color", "#111111")
    panel._set_fx_color("color2", "#222222")
    panel._fx_size_spin.setValue(60)
    panel._fx_count_spin.setValue(20)
    panel._fx_speed_control.setValue(-250)
    style = emitted[-1]
    assert style.fx_particle_color_mode == "color"
    assert style.fx_particle_color == "#111111"
    assert style.fx_particle_color2 == "#222222"
    assert style.fx_particle_size_em == pytest.approx(0.60)
    assert style.fx_particle_count == 20
    assert style.fx_particle_speed_pct == -250

    # 入退场动画：独立颜色/尺寸，数量控件保持可见但停用且不写字段。
    panel._fx_target_pill.setCurrentItem("anim")
    assert panel._fx_particle_mode_combo.currentData() == "sakura"
    assert not panel._fx_count_spin.isHidden()
    assert not panel._fx_count_spin.isEnabled()
    assert panel._fx_count_spin.value() == 14
    panel._fx_particle_mode_combo.setCurrentIndex(
        panel._fx_particle_mode_combo.findData("color")
    )
    panel._set_fx_color("color", "#333333")
    panel._set_fx_color("color2", "#444444")
    panel._fx_size_spin.setValue(70)
    panel._fx_speed_control.setValue(500)
    style = emitted[-1]
    assert style.anim_fx_color_mode == "color"
    assert style.anim_fx_color == "#333333"
    assert style.anim_fx_color2 == "#444444"
    assert style.anim_fx_size_em == pytest.approx(0.70)
    assert style.anim_fx_speed_pct == 500
    assert style.fx_particle_color == "#111111"
    assert style.fx_particle_size_em == pytest.approx(0.60)
    assert style.fx_particle_speed_pct == -250

    # 扫字线粒子：独立设置 + 主题色档。
    panel._fx_target_pill.setCurrentItem("scanline")
    assert panel._fx_particle_mode_combo.currentData() == "theme"
    assert "theme" in [
        panel._fx_particle_mode_combo.itemData(index)
        for index in range(panel._fx_particle_mode_combo.count())
    ]
    panel._fx_particle_mode_combo.setCurrentIndex(
        panel._fx_particle_mode_combo.findData("color")
    )
    panel._set_fx_color("color", "#555555")
    panel._set_fx_color("color2", "#666666")
    panel._fx_size_spin.setValue(45)
    panel._fx_count_spin.setValue(8)
    panel._fx_speed_control.setValue(1000)
    style = emitted[-1]
    assert style.scanline_effect_color_mode == "color"
    assert style.scanline_effect_color == "#555555"
    assert style.scanline_effect_color2 == "#666666"
    assert style.scanline_effect_size_pct == 45
    assert style.scanline_effect_count == 8
    assert style.scanline_effect_speed_pct == 1000
    assert style.anim_fx_speed_pct == 500
    assert style.fx_particle_speed_pct == -250
    assert style.anim_fx_color == "#333333"
    assert style.fx_particle_color == "#111111"

    # 切回唱字：控件回显原设置，不被后两类改写。
    panel._fx_target_pill.setCurrentItem("sing")
    assert panel._fx_particle_mode_combo.currentData() == "color"
    assert panel._fx_color_btn.color == "#111111"
    assert panel._fx_color_btn2.color == "#222222"
    assert panel._fx_size_spin.value() == 60
    assert panel._fx_count_spin.value() == 20
    assert panel._fx_speed_control.value() == -250

    # 再切入退场：速度回显各自的值（不串档）。
    panel._fx_target_pill.setCurrentItem("anim")
    assert panel._fx_speed_control.value() == 500
    panel._fx_target_pill.setCurrentItem("scanline")
    assert panel._fx_speed_control.value() == 1000


def test_particle_lifetime_modes_are_separate_and_hidden_for_transitions(qapp):
    panel = PropertyPanel()
    panel.set_style(Style())
    panel._fx_target_pill.setCurrentItem("sing")
    panel._fx_life_mode_combo.setCurrentIndex(panel._fx_life_mode_combo.findData("fixed"))
    panel._fx_life_min_spin.setValue(950)
    assert panel._style.fx_particle_life_mode == "fixed"
    assert panel._style.fx_particle_life_min_ms == 950
    assert panel._fx_life_max_field.isHidden()

    panel._fx_target_pill.setCurrentItem("scanline")
    assert panel._fx_life_mode_combo.currentData() == "auto"
    panel._fx_life_mode_combo.setCurrentIndex(panel._fx_life_mode_combo.findData("range"))
    panel._fx_life_min_spin.setValue(250)
    panel._fx_life_max_spin.setValue(1100)
    assert panel._style.scanline_effect_life_mode == "range"
    assert panel._style.scanline_effect_life_min_ms == 250
    assert panel._style.scanline_effect_life_max_ms == 1100
    assert not panel._fx_life_max_field.isHidden()

    panel._fx_target_pill.setCurrentItem("anim")
    assert panel._fx_life_mode_field.isHidden()
    assert panel._fx_life_min_field.isHidden()
    assert panel._fx_life_max_field.isHidden()
    panel._fx_target_pill.setCurrentItem("sing")
    assert panel._fx_life_mode_combo.currentData() == "fixed"
    assert panel._fx_life_min_spin.value() == 950

def test_zoom_pulse_peak_control_writes_and_reflects_style(qapp):
    """整字放大倍数滑条（2026-11）：写 style 字段，set_style 回显并钳制。"""

    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel.set_style(Style(karaoke_anim="zoom_pulse", zoom_pulse_peak_pct=160))

    assert panel._zoom_pulse_peak_control.value() == 160

    panel._zoom_pulse_peak_control.setValue(200)
    assert emitted[-1].zoom_pulse_peak_pct == 200
    panel._zoom_pulse_peak_control.setValue(100)
    assert emitted[-1].zoom_pulse_peak_pct == 100

    # 回显越界值钳到 [100, 200]；默认 125。
    panel.set_style(Style(karaoke_anim="zoom_pulse", zoom_pulse_peak_pct=999))
    assert panel._zoom_pulse_peak_control.value() == 200
    panel.set_style(Style(karaoke_anim="zoom_pulse", zoom_pulse_peak_pct=1))
    assert panel._zoom_pulse_peak_control.value() == 100
    panel.set_style(Style(karaoke_anim="zoom_pulse"))
    assert panel._zoom_pulse_peak_control.value() == 125


def test_line_band_color_rows_hide_instead_of_disable():
    """外观 · 颜色里不适用的控件要**整行隐藏**（用户口径 2026-10-24）。

    水泡/星火不可调色、也没有谱线/谱号层：那几行色板不该以「灰掉」的形式留着，
    否则用户会以为能点、只是没生效。可用的「不透明度」必须一直在。
    """
    from krok_helper.subtitle_render.domain.models import Style

    panel = PropertyPanel()
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:bubbles",
        line_band_fill_mode="cover",
    ))
    tint_rows = panel._line_band_color_rows["tint"]
    line_rows = panel._line_band_color_rows["line"]
    clef_rows = panel._line_band_color_rows["clef"]
    assert tint_rows and line_rows and clef_rows
    assert all(row.isHidden() for row in tint_rows)
    assert all(row.isHidden() for row in line_rows)
    assert all(row.isHidden() for row in clef_rows)
    # 不透明度与预设无关，始终显示。
    assert not panel._line_band_opacity_spin.parentWidget().isHidden()

    # 五线谱：谱线/谱号颜色出现，上色那几行仍然隐藏。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:staff_scroll",
        line_band_fill_mode="three_slice",
    ))
    assert all(not row.isHidden() for row in line_rows)
    assert all(not row.isHidden() for row in clef_rows)
    assert all(row.isHidden() for row in tint_rows)

    # 可调色预设：上色强度/上色/用预设默认色出现，谱线/谱号行隐藏。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:diagonal",
        line_band_fill_mode="cover",
    ))
    assert all(not row.isHidden() for row in tint_rows)
    assert all(row.isHidden() for row in line_rows)
    assert all(row.isHidden() for row in clef_rows)

    # 隐藏过的行再出现时，响应式网格要把它们重新排进去（不能留空位）：
    # 布局顺序里前 N 个必须正好是可见字段，隐藏的排在它们后面，一个都不能丢。
    grid = panel._line_band_color_grid
    visible_fields = [item for item in grid._items if not item.isHidden()]
    assert len(visible_fields) == 4
    order = [grid._grid.itemAt(index).widget() for index in range(grid._grid.count())]
    assert len(order) == len(grid._items)
    assert order[: len(visible_fields)] == visible_fields
    panel.deleteLater()


def test_line_band_dynamic_notes_switch_is_staff_only():
    """「中间动态音符」开关只对五线谱显示，关闭后写回样式。"""
    from krok_helper.subtitle_render.domain.models import Style

    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    check = panel._line_band_dynamic_notes_check
    row = panel._line_band_dynamic_notes_row
    assert check is not None and row is check

    # 没有静态变体的预设：整行隐藏，不留灰掉的开关。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:bubbles",
        line_band_fill_mode="cover",
    ))
    assert check.isHidden()

    # 五线谱：出现并默认勾选（保持原来的动图行为）。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:staff_scroll",
        line_band_fill_mode="three_slice",
    ))
    assert not check.isHidden()
    assert check.isChecked()

    check.setChecked(False)
    assert emitted[-1].line_band_dynamic_notes_enabled is False

    # 样式回流（工程加载/撤销）要把关闭状态回填到开关，不能弹回勾选。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:staff_scroll",
        line_band_dynamic_notes_enabled=False,
    ))
    assert not check.isChecked()

    # 切回其他预设：重新隐藏，但样式值保留给下次切回五线谱。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:stars",
        line_band_dynamic_notes_enabled=False,
    ))
    assert check.isHidden()
    assert not check.isChecked()

    # 重新选预设不重置中段动态音符开关（2026-10 用户口径）：沿用当前值。
    staff_index = panel._line_band_preset_combo.findData("preset:staff_scroll")
    panel._line_band_preset_combo.setCurrentIndex(staff_index)
    assert emitted[-1].line_band_dynamic_notes_enabled is False
    panel.deleteLater()


def test_line_band_static_notes_switch_is_staff_only():
    """「两边静态音符」开关只对五线谱显示，关闭后写回样式。"""
    from krok_helper.subtitle_render.domain.models import Style

    panel = PropertyPanel()
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    check = panel._line_band_static_notes_check
    row = panel._line_band_static_notes_row
    assert check is not None and row is check

    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:bubbles",
        line_band_fill_mode="cover",
    ))
    assert check.isHidden()

    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:staff_scroll",
        line_band_fill_mode="three_slice",
    ))
    assert not check.isHidden()
    assert check.isChecked()

    check.setChecked(False)
    assert emitted[-1].line_band_static_notes_enabled is False

    # 回填（工程加载/撤销）保持关闭状态。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:staff_scroll",
        line_band_static_notes_enabled=False,
    ))
    assert not check.isChecked()

    # 切回其他预设隐藏；样式值保留给下次切回五线谱。
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:stars",
        line_band_static_notes_enabled=False,
    ))
    assert check.isHidden()
    assert not check.isChecked()
    staff_index = panel._line_band_preset_combo.findData("preset:staff_scroll")
    panel._line_band_preset_combo.setCurrentIndex(staff_index)
    assert emitted[-1].line_band_static_notes_enabled is False
    panel.deleteLater()


def test_line_band_image_size_follows_static_variant(qapp, tmp_path, monkeypatch):
    """端点尺寸要按当前生效素材读取（关闭动态音符后是静态变体）。"""
    from krok_helper.subtitle_render.frontend.properties import (
        property_panel as panel_module,
    )

    fake_static = tmp_path / "fake_staff_static.png"
    image = QImage(320, 48, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(0, 0, 0, 0))
    assert image.save(str(fake_static))

    panel = PropertyPanel()
    panel.set_style(Style(
        line_band_enabled=True,
        line_band_image="preset:staff_scroll",
        line_band_dynamic_notes_enabled=False,
    ))

    calls: list[tuple[str, bool, bool]] = []

    def fake_resolve(
        image_spec, *, dynamic_notes_enabled=True, static_notes_enabled=True
    ):
        calls.append((
            image_spec,
            bool(dynamic_notes_enabled),
            bool(static_notes_enabled),
        ))
        return fake_static

    monkeypatch.setattr(panel_module, "resolve_band_render_image", fake_resolve)
    panel._line_band_size_cache = {}
    assert panel._line_band_image_size() == (320, 48)
    assert calls == [("preset:staff_scroll", False, True)]
    panel.deleteLater()


def test_opening_title_scheme_from_the_card_lands_on_before_state(qapp):
    """标题恒按「走字前」渲染：从标题卡片进「编辑配色」必须停在走字前。

    停在走字后页时，用户改配色/装饰都写不进标题实际读取的槽位，预览一动不动。
    角色导航下拉则是另一回事：同一个方案可能同时在给歌词上色，从下拉切过去
    不能强行改页。
    """
    panel = PropertyPanel()
    panel.set_style(
        replace(
            Style(),
            custom_style_schemes={"角色A": SubtitleStyleScheme()},
            title_overlays=[
                TitleOverlay(name="标题 1", text_template="ABC", scheme_name="角色A")
            ],
        )
    )
    panel.merge_roles(["角色A"])

    panel._open_title_scheme(0)

    assert panel.currentIndex() == 0
    assert panel._current_custom_scheme_name() == "角色A"
    assert panel._color_state_combo.currentData() == "before"

    panel._color_state_combo.setCurrentIndex(
        panel._color_state_combo.findData("after")
    )
    panel.set_current_scheme_key("custom:角色A")
    assert panel._color_state_combo.currentData() == "after"
    panel.deleteLater()
    qapp.processEvents()


def test_assigning_one_role_to_the_whole_title_syncs_the_card_scheme(qapp):
    """整条标题被同一个逐字角色覆盖后，卡片配色要指向那个角色。

    逐字角色把每个单元格都占满时，标题原来的基础配色引用对颜色已经完全
    不起作用；卡片继续显示旧引用，用户就会在那个方案上改配色/装饰却看不到
    变化（卡片状态与渲染结果脱节）。
    """
    provider = _CountingSettingsProvider({"style": style_to_dict(Style())})
    win = mw.SubtitleRenderWindow(embedded=True, settings_provider=provider)
    try:
        win._property_panel.set_style(
            replace(
                win._style,
                title_overlays=[
                    TitleOverlay(
                        name="标题 1",
                        enabled=True,
                        text_template="ABC",
                        scheme_name=TITLE_SCHEME_NAME,
                    )
                ],
            ),
            emit=True,
        )
        win._active_title_index = 0

        win._set_title_role_labels(0, ["角色A", "角色A", "角色A"])

        title = win._style.title_overlays[0]
        assert title.char_role_labels == [["角色A", "角色A", "角色A"]]
        assert title.scheme_name == "角色A"
        card = win._property_panel._title_cards[0]
        assert card.scheme_combo.currentData() == "角色A"
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_switching_decoration_type_seeds_visible_parameters(qapp):
    """装饰参数全 0 时切类型要真的能看见（N3 导入常见的「阴影 0/0」）。

    方案里装饰类型是阴影、位移却是 0/0（等于关闭）时，用户在装饰类型里
    无 → 阴影 → 发光 来回切，画面一动不动，看起来像控件坏了。只在参数全 0
    （本来就画不出任何东西）时补出厂默认值。
    """
    panel = PropertyPanel()
    panel.set_style(
        Style(
            decoration_kind="none",
            glow_radius_px=10,
            glow_before_radius_px=0,
            glow_after_radius_px=0,
            shadow_offset_x=0,
            shadow_offset_y=0,
            shadow_before_offset_x=0,
            shadow_before_offset_y=0,
        )
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("glow")
    )

    assert emitted[-1].glow_before_radius_px == 2
    assert emitted[-1].glow_after_radius_px == 2

    # 非 0 的既有值不动：用户自己调过的发光宽度必须原样保留。
    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("none")
    )
    panel._glow_radius_spin.setValue(7)
    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("glow")
    )
    assert emitted[-1].glow_before_radius_px == 7
    panel.deleteLater()
    qapp.processEvents()


def test_switching_to_shadow_with_zero_offsets_seeds_defaults(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            decoration_kind="none",
            shadow_offset_x=0,
            shadow_offset_y=0,
            shadow_before_offset_x=0,
            shadow_before_offset_y=0,
        )
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._decoration_type_combo.setCurrentIndex(
        panel._decoration_type_combo.findData("shadow")
    )

    assert emitted[-1].shadow_offset_x == 5
    assert emitted[-1].shadow_offset_y == 5
    assert emitted[-1].shadow_before_offset_x == 5
    assert emitted[-1].shadow_before_offset_y == 5
    panel.deleteLater()
    qapp.processEvents()


def test_raising_glow_width_switches_that_side_to_glow(qapp):
    """调大发光的宽度就是「我要这个装饰」：这一侧必须加上发光层。

    存量方案里「装饰类型=阴影、位移 0/0」很常见，等于没有装饰。用户把
    走字前发光从 0 调大，不加发光层的话一个像素都不会画，预览就「保持原来
    的样子」。阴影与发光可叠加（Skia），已有的阴影层保留，结果是 both。
    调回 0 是关闭，不切类型。
    """
    panel = PropertyPanel()
    panel.set_style(
        Style(
            decoration_kind="none",
            decoration_kind_before="shadow",
            glow_before_radius_px=0,
            glow_after_radius_px=0,
            shadow_offset_x=0,
            shadow_offset_y=0,
            shadow_before_offset_x=0,
            shadow_before_offset_y=0,
        )
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    panel._color_state_combo.setCurrentIndex(
        panel._color_state_combo.findData("before")
    )

    panel._glow_radius_spin.setValue(12)

    assert emitted[-1].glow_before_radius_px == 12
    assert emitted[-1].decoration_kind_before == "both"

    # 调回 0 只是关闭这一侧，不把类型改回去。
    panel._glow_radius_spin.setValue(0)
    assert emitted[-1].decoration_kind_before == "both"
    panel.deleteLater()
    qapp.processEvents()


def test_shadow_offset_edit_switches_that_side_to_shadow(qapp):
    panel = PropertyPanel()
    panel.set_style(
        Style(
            decoration_kind="glow",
            decoration_kind_before="glow",
            glow_before_radius_px=4,
            glow_after_radius_px=4,
            shadow_offset_x=0,
            shadow_offset_y=0,
            shadow_before_offset_x=0,
            shadow_before_offset_y=0,
        )
    )
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)

    panel._shadow_x_spin.setValue(5)

    assert emitted[-1].shadow_offset_x == 5
    # The glow layer stays; the shadow layer is added beside it.
    assert emitted[-1].decoration_kind == "both"
    assert emitted[-1].decoration_kind_before == "both"
    panel.deleteLater()
    qapp.processEvents()


def test_title_glow_width_edit_reaches_the_rendered_title(qapp):
    """复现「改了标题的走字前发光，预览没变化」。

    方案里装饰类型停在阴影、位移 0/0（等于关闭）时，从标题卡片进「编辑
    配色」把走字前发光调大，必须立刻变成标题真正解析到的发光装饰，否则
    预览一动不动。
    """
    from krok_helper.subtitle_render.engine.style.title_semantics import (
        resolve_title_overlay,
        resolve_title_role_overlay,
    )

    role = "小标题"
    panel = PropertyPanel()
    panel.set_style(
        Style(
            custom_style_schemes={
                TITLE_SCHEME_NAME: SubtitleStyleScheme(),
                role: SubtitleStyleScheme(
                    decoration_kind="shadow",
                    decoration_kind_before="shadow",
                    glow_before_radius_px=0,
                    glow_after_radius_px=0,
                    shadow_offset_x=0,
                    shadow_offset_y=0,
                    shadow_before_offset_x=0,
                    shadow_before_offset_y=0,
                ),
            },
            title_overlays=[
                TitleOverlay(
                    name="标题 1",
                    enabled=True,
                    text_template="KING / 秋奈",
                    scheme_name=role,
                    char_role_labels=[[role] * len("KING / 秋奈")],
                )
            ],
        )
    )
    panel.merge_roles([role])

    panel._open_title_scheme(0)
    assert panel._current_custom_scheme_name() == role
    assert panel._color_state_combo.currentData() == "before"

    panel._glow_radius_spin.setValue(12)

    style = panel.subtitle_style
    resolved = resolve_title_role_overlay(
        style, resolve_title_overlay(style), role
    )
    # The (0/0) shadow layer stays and the glow layer is added beside it.
    assert resolved.decoration_kind == "both"
    assert resolved.glow_radius_px == 12
    panel.deleteLater()
    qapp.processEvents()
