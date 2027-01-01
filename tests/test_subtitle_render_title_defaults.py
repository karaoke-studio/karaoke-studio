"""Regression tests for the built-in N3-aligned title scheme."""

from dataclasses import replace

from krok_helper.subtitle_render.domain.models import (
    default_title_scheme,
    migrate_legacy_app_title_default,
    style_from_dict,
)


def test_old_title_scheme_backfills_own_latin_settings():
    restored = style_from_dict(
        {
            "font_family_latin": "Comic Sans MS",
            "latin_font_size_px": 66,
            "latin_font_weight": 900,
            "latin_stroke_width_px": 1,
            "latin_stroke2_enabled": False,
            "latin_stroke2_width_px": 0,
            "custom_style_schemes": {
                "标题": {
                    "font_family": "游明朝",
                    "font_size_px": 100,
                    "font_weight": 400,
                    "stroke_width_px": 15,
                    "stroke2_enabled": True,
                    "stroke2_width_px": 5,
                }
            },
        }
    )

    title = restored.custom_style_schemes["标题"]
    assert title.font_family_latin == "游明朝"
    assert title.latin_font_size_px == 100
    assert title.latin_font_weight == 400
    assert title.latin_stroke_width_px == 15
    assert title.latin_stroke2_enabled is True
    assert title.latin_stroke2_width_px == 5


def test_title_round_trip_keeps_latin_follow_and_explicit_overrides():
    from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme, style_to_dict

    title = SubtitleStyleScheme(
        n3_font_inheritance=True,
        font_family="游明朝",
        font_size_px=20,
        font_weight=700,
        latin_font_weight=700,  # 与日文字重相同，仍是独立设置。
        stroke_width_px=3,
        stroke2_enabled=True,
        stroke2_width_px=1,
    )
    style = Style(custom_style_schemes={"标题": title}, latin_font_stretch_pct=80)
    restored = style_from_dict(style_to_dict(style)).custom_style_schemes["标题"]

    assert restored.n3_font_inheritance
    assert restored.font_family_latin is None
    assert restored.latin_font_size_px is None
    assert restored.latin_font_weight == 700
    assert restored.latin_stroke_width_px is None
    assert restored.latin_stroke2_enabled is None
    assert restored.latin_stroke2_width_px is None
    assert restored.latin_font_stretch_pct == 100

def test_application_legacy_builtin_title_migrates_to_information_small():
    legacy = style_from_dict(
        {
            "custom_style_schemes": {
                "标题": {
                    "font_family": "游明朝",
                    "font_size_px": 100,
                    "font_weight": 400,
                    "stroke_width_px": 15,
                    "stroke2_enabled": True,
                    "stroke2_width_px": 5,
                    "decoration_kind": "glow",
                    "glow_radius_px": 10,
                    "glow_before_radius_px": 10,
                    "karaoke_colors": {
                        "before": {
                            "text": {"color": "#FFEBEB"},
                            "stroke": {"color": "#000000"},
                            "stroke2": {"color": "#FFFFFF"},
                            "shadow": {"color": "#E19696"},
                        },
                        "after": {
                            "text": {"color": "#FFEBEB"},
                            "stroke": {"color": "#000000"},
                            "stroke2": {"color": "#FFFFFF"},
                            "shadow": {"color": "#E19696"},
                        },
                    },
                }
            }
        }
    )

    migrated = migrate_legacy_app_title_default(legacy)

    assert migrated.custom_style_schemes["标题"] == default_title_scheme()


def test_dangling_title_layout_falls_back_to_factory_title_layout():
    """悬空布局引用回退出厂「タイトル左上」：渲染解析与库内容一致。"""
    from krok_helper.subtitle_render.domain.models import Style, TitleOverlay
    from krok_helper.subtitle_render.engine.style.title_semantics import (
        resolve_title_overlay,
        title_layout_source,
    )

    style = Style()
    overlay = resolve_title_overlay(style, TitleOverlay(layout_index=99))
    assert overlay.anchor == "top_left"
    assert overlay.offset_x == 50
    assert overlay.offset_y == 50
    assert overlay.line_gap_px == 15
    assert overlay.align == "left"
    # 库里有同名出厂条目时，回退取的就是库里那一条。
    source = title_layout_source(style, 99)
    assert source is style.layouts[0]
    assert source.name == "タイトル左上"


def test_dangling_title_layout_uses_code_default_when_library_lacks_it():
    """布局库里连「タイトル左上」都没有时，从代码内置定义取出回退。"""
    from krok_helper.subtitle_render.domain.models import (
        Style,
        TitleOverlay,
        LyricsLayout,
        default_title_layout,
    )
    from krok_helper.subtitle_render.engine.style.title_semantics import (
        resolve_title_overlay,
        title_layout_source,
    )

    style = Style(
        layouts=[
            LyricsLayout(name="别的布局", layout_id="other"),
        ]
    )
    source = title_layout_source(style, 42)
    assert source == default_title_layout()

    style_empty = Style(layouts=[])
    overlay = resolve_title_overlay(style_empty, TitleOverlay(layout_index=7))
    assert overlay.anchor == "top_left"
    assert overlay.offset_x == 50
    assert overlay.line_gap_px == 15


def test_title_layout_none_keeps_legacy_explicit_anchor_semantics():
    """``layout_index=None`` 是旧工程显式锚点字段的合法语义，不走回退。"""
    from krok_helper.subtitle_render.domain.models import Style, TitleOverlay
    from krok_helper.subtitle_render.engine.style.title_semantics import (
        title_layout_source,
    )

    assert title_layout_source(Style(), None) is None


def test_title_follows_global_in_project_template_and_scaled_rows():
    from krok_helper.subtitle_render.domain.models import (
        TITLE_GLOBAL_SCHEME, Style, SubtitleStyleScheme, TimingTrack, TitleOverlay, style_to_dict,
    )
    from krok_helper.subtitle_render.domain.title_rows import TitleRowStyle
    from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan
    from krok_helper.subtitle_render.settings.title_templates import capture_title, apply_template

    title = TitleOverlay(
        enabled=True, text_template="A\nB", scheme_name=TITLE_GLOBAL_SCHEME, scale_pct=150,
        row_styles={0: TitleRowStyle(scale_pct=50)}, char_role_labels=[[None], ["solo"]],
    )
    original = Style(font_size_px=80, latin_font_size_px=40, title_overlays=[title])
    original.custom_style_schemes["solo"] = SubtitleStyleScheme(font_size_px=60)
    reopened = ProjectLoadPlan.from_data({"style": style_to_dict(original)}).style
    assert reopened.title_overlays[0].scheme_name == TITLE_GLOBAL_SCHEME
    assert title_to_ir(TimingTrack(), reopened)["font_size_px"] == 120
    changed = replace(reopened, font_size_px=100, latin_font_size_px=64, latin_font_weight=700,
                      font_embolden_px=2, stroke_before_width_px=6, base_color="#00AA11")
    payload = title_to_ir(TimingTrack(), changed)
    assert payload["font_size_px"] == 150
    assert payload["latin_font_size_px"] == 96
    assert payload["latin_font_weight"] == 700
    assert payload["font_embolden_px"] == 3
    assert payload["stroke_width_px"] == 9
    assert payload["fill"]["color"] == "#00AA11"
    assert payload["role_styles"]["solo"]["font_size_px"] == 90
    row = payload["role_styles"][payload["resolved_role_labels"][0][0]]
    assert row["latin_font_size_px"] == 48
    template = capture_title(original, title, "A", 0)
    target, restored = apply_template(changed, template, 0)
    assert restored.scheme_name == TITLE_GLOBAL_SCHEME
    assert title_to_ir(TimingTrack(), target, overlay=restored)["font_size_px"] == 150


def test_named_title_scheme_and_layout_stop_following_global_edits():
    from krok_helper.subtitle_render.domain.models import (
        Style, TimingTrack, TitleOverlay, style_from_dict, style_to_dict,
    )
    from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
    from krok_helper.subtitle_render.engine.style.style_semantics import (
        materialize_independent_styles,
    )

    original = Style(
        title_overlays=[TitleOverlay(enabled=True, text_template="A B")],
        decoration_kind_before="shadow",
        glow_before_concentration_level=2,
        shadow_offset_x=11,
        shadow_blur_px=4,
        letter_spacing_px=7,
        space_width_percent=80,
        allow_biting=True,
    )
    track = TimingTrack()
    before = title_to_ir(track, original)
    frozen = materialize_independent_styles(original)
    assert title_to_ir(track, frozen) == before
    assert materialize_independent_styles(frozen) == frozen
    reopened = title_to_ir(track, style_from_dict(style_to_dict(frozen)))
    assert {k: v for k, v in reopened.items() if k != "char_role_labels"} == {
        k: v for k, v in before.items() if k != "char_role_labels"
    }

    changed = replace(
        frozen,
        decoration_kind_before="none",
        glow_before_concentration_level=-1,
        shadow_offset_x=2,
        shadow_blur_px=0,
        letter_spacing_px=0,
        space_width_percent=20,
        allow_biting=False,
    )
    assert title_to_ir(track, changed) == before


def test_distinct_role_and_layout_edits_do_not_change_title_reference():
    from krok_helper.subtitle_render.domain.models import (
        LyricsLayout, Style, SubtitleStyleScheme, TimingTrack, TitleOverlay,
    )
    from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
    from krok_helper.subtitle_render.engine.style.style_semantics import (
        materialize_independent_styles,
    )
    from krok_helper.subtitle_render.settings.property_controllers import (
        LayoutCatalogController, PropertyStyleController,
    )

    style = materialize_independent_styles(Style(
        layouts=[LyricsLayout(name="A"), LyricsLayout(name="B")],
        custom_style_schemes={
            "A": SubtitleStyleScheme(font_size_px=44),
            "B": SubtitleStyleScheme(font_size_px=55),
        },
        title_overlays=[TitleOverlay(
            enabled=True, text_template="TITLE", scheme_name="B", layout_index=2,
        )],
    ))
    baseline = title_to_ir(TimingTrack(), style)
    role_edit = PropertyStyleController().update(
        style, {"decoration_kind": "shadow", "font_size_px": 88}, role_name="A",
    ).style
    assert title_to_ir(TimingTrack(), role_edit) == baseline

    layout_edit = replace(style, **LayoutCatalogController.field_changes(
        style, 1, {"line_y_margin_px": 150, "letter_spacing_px": 8},
    ))
    assert title_to_ir(TimingTrack(), layout_edit) == baseline

    shared_edit = PropertyStyleController().update(
        style, {"font_size_px": 88}, role_name="B",
    ).style
    assert title_to_ir(TimingTrack(), shared_edit)["font_size_px"] == 88


def test_legacy_color_fields_still_edit_their_own_scheme_after_freezing():
    from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme
    from krok_helper.subtitle_render.engine.style.style_semantics import (
        effective_karaoke_colors, materialize_independent_styles, style_for_role,
    )
    from krok_helper.subtitle_render.settings.property_controllers import (
        PropertyStyleController,
    )

    style = materialize_independent_styles(Style(
        custom_style_schemes={"A": SubtitleStyleScheme(fill_color="#AABBCC")},
    ))
    edited = PropertyStyleController().update(
        style, {"fill_color": "#123456"}, role_name="A",
    ).style
    assert edited.custom_style_schemes["A"].karaoke_colors is None
    assert effective_karaoke_colors(style_for_role(edited, "A")).after.text.color == "#123456"


def test_independent_role_ruby_latin_stretch_ignores_later_global_edit():
    from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme
    from krok_helper.subtitle_render.engine.style.style_semantics import (
        materialize_independent_styles, style_for_role,
    )

    style = materialize_independent_styles(Style(
        custom_style_schemes={
            "A": SubtitleStyleScheme(latin_font_stretch_pct=80),
        },
    ))
    changed = replace(style, ruby_latin_font_stretch_pct=140)
    assert style_for_role(changed, "A").ruby_latin_font_stretch_pct == 80
