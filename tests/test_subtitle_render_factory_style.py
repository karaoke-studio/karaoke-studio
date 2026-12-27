"""出厂「全局默认」外观、缺字体替代，以及老用户的一次性迁移。"""

import json
from dataclasses import fields, replace
from types import MappingProxyType

import pytest

from krok_helper.subtitle_render.domain.gradient_path import rgba
from krok_helper.subtitle_render.domain.models import (
    STYLE_APPEARANCE_FIELDS,
    TITLE_SCHEME_NAME,
    Style,
    effective_ruby_font_size_px,
    rescale_font_sizes,
    style_from_dict,
    style_to_dict,
)
from krok_helper.subtitle_render.engine.ruby.style_semantics import (
    ruby_stroke2_width_value,
    ruby_stroke_width,
)
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role
from krok_helper.subtitle_render.n3.font_catalog import N3FontCatalog
from krok_helper.subtitle_render.settings.factory_style import (
    FACTORY_APPEARANCE_KEY,
    FACTORY_APPEARANCE_VERSION,
    factory_style,
    with_factory_appearance,
)
from krok_helper.subtitle_render.settings.layout_presets import style_for_new_project
from krok_helper.subtitle_render.settings.preferences import (
    AppPreferenceSaveInput,
    load_app_style_preferences,
    prepare_app_preferences,
)

KYOKASHO = "UD デジタル 教科書体 N-B"
FACTORY_FONT = "UD デジタル 教科書体 NK-B"


# 标题自带配色并使用发光，这几项虽然沿用全局值，但不参与绘制。
TITLE_UNUSED_FIELDS = {
    "fill_gradient_start_color", "fill_gradient_end_color", "fill_gradient_angle_deg",
    "shadow_offset_x", "shadow_offset_y", "shadow_before_offset_x", "shadow_before_offset_y",
    "shadow_blur_px",
}


def catalog(*families: str, authoritative: bool = True) -> N3FontCatalog:
    aliases = {name.casefold(): name for name in families}
    return N3FontCatalog(families, MappingProxyType(aliases), authoritative)


# 标题方案自带的字体也要在目录里，否则它会被另行替换并触发一次存盘。
WINDOWS = catalog(FACTORY_FONT, "Noto Sans JP", "Yu Gothic", KYOKASHO, "Comic Sans MS", "游明朝", "Arial")


def reread(style: Style) -> Style:
    return style_from_dict(json.loads(json.dumps(style_to_dict(style))))


def appearance(style: Style) -> dict:
    """按存盘再读回的形式比较，读取时补全的字段不算差异。"""
    style = reread(style)
    return {name: getattr(style, name) for name in STYLE_APPEARANCE_FIELDS}


def legacy_settings(**changes) -> dict:
    """旧版本存盘的设置：所有字段写全，没有出厂外观标记。"""
    payload = {"style": style_to_dict(replace(Style(), **changes)),
               "glyph_gradient_defaults_migrated": True}
    return json.loads(json.dumps(payload))


def save(existing: dict, style: Style) -> dict:
    values = AppPreferenceSaveInput(
        app_default_style=style, project_style=style, layout_assignment=None,
        subtitle_loading_defaults={}, style_presets={}, screen={},
        auto_chorus_role="", auto_chorus_begin_chars="(", auto_chorus_end_chars=")",
        auto_chorus_overwrite=False, selected_scheme_key="global",
        preview_splitter_ratio=0.4, auto_save_enabled=True,
        auto_save_interval_minutes=5, project_backup_count=5,
    )
    return json.loads(json.dumps(prepare_app_preferences(existing, values).data))


def test_fresh_install_gets_factory_appearance():
    loaded = load_app_style_preferences({}, font_catalog=WINDOWS)
    assert loaded.changed
    assert appearance(loaded.style) == appearance(factory_style(WINDOWS))
    assert loaded.style.font_family == FACTORY_FONT
    after = loaded.style.karaoke_colors.after.text
    assert (after.mode, after.start_color, after.end_color) == ("gradient_vertical", "#FF7A99", "#F02E63")
    assert after.gradient_path.anchors[1][1] == "#FF4873"  # 勾勒渐变可以接着编辑


def test_factory_ruby_scales_with_main_text():
    style = factory_style(WINDOWS)
    assert effective_ruby_font_size_px(style) == 42
    bigger = replace(style, font_size_px=200, stroke_width_px=24, stroke2_width_px=8)
    assert effective_ruby_font_size_px(bigger) == 84
    assert ruby_stroke_width(bigger) == 2 * ruby_stroke_width(style)
    assert ruby_stroke2_width_value(bigger) > ruby_stroke2_width_value(style)


def test_factory_appearance_survives_settings_round_trip():
    style = factory_style(WINDOWS)
    restored = reread(style)
    assert restored.karaoke_colors.after.text.gradient_stops == style.karaoke_colors.after.text.gradient_stops
    assert restored.karaoke_colors.after.text.gradient_path == style.karaoke_colors.after.text.gradient_path
    again = load_app_style_preferences(save({}, style), font_catalog=WINDOWS)
    assert appearance(again.style) == appearance(restored)
    assert not again.changed


@pytest.mark.parametrize("changes", [
    {},
    {"shadow_offset_x": 10, "shadow_offset_y": 10},
    {"font_family": "UD Digi Kyokasho N-B", "shadow_offset_x": 10, "shadow_offset_y": 10},
    {"ruby_stroke2_enabled": None},
    # 与外观无关的习惯不影响判断，也不能被一起重置。
    {"entry_anim": "fade", "line_lead_in_ms": 1234},
], ids=["current", "before-4.3.2", "4.0-font-name", "4.2.6.8", "other-habits"])
def test_untouched_default_migrates_to_new_appearance(changes):
    raw = legacy_settings(**changes)
    loaded = load_app_style_preferences(raw, font_catalog=WINDOWS)
    assert loaded.changed
    assert appearance(loaded.style) == appearance(factory_style(WINDOWS))
    for name in set(changes) - set(STYLE_APPEARANCE_FIELDS):
        assert getattr(loaded.style, name) == changes[name]
    # 新建工程实际拿到的也是新外观；标题方案与不迁移时相同。
    kept = load_app_style_preferences(
        {**raw, FACTORY_APPEARANCE_KEY: FACTORY_APPEARANCE_VERSION}, font_catalog=WINDOWS
    )
    project = style_for_new_project(loaded.style, [])
    assert appearance(project) == appearance(factory_style(WINDOWS))
    title, old_title = (style.custom_style_schemes[TITLE_SCHEME_NAME]
                        for style in (project, style_for_new_project(kept.style, [])))
    changed = {field.name for field in fields(title)
               if getattr(title, field.name) != getattr(old_title, field.name)}
    assert title.decoration_kind == "glow" and changed <= TITLE_UNUSED_FIELDS


@pytest.mark.parametrize("changes", [
    {"fill_color": "#00AAFF"},
    {"font_size_px": 96},
    {"font_family": "Arial"},
    {"font_family": "游明朝"},  # 装有教科书体的电脑上，这是用户自己选的
    {"stroke2_enabled": False},
    {"karaoke_colors": factory_style().karaoke_colors},
], ids=lambda changes: next(iter(changes)) + str(changes.get("font_family", "")))
def test_customized_default_is_kept(changes):
    raw = legacy_settings(**changes)
    loaded = load_app_style_preferences(raw, font_catalog=WINDOWS)
    assert appearance(loaded.style) == appearance(style_from_dict(raw["style"]))
    assert loaded.changed  # 只为写入标记


def test_default_font_replaced_by_old_fallback_still_counts_as_untouched():
    """没装教科书体的电脑，旧版会把默认字体换成明朝体存盘。"""
    machine = catalog("Yu Gothic", "游明朝", "SimSun", "Arial")
    loaded = load_app_style_preferences(legacy_settings(font_family="游明朝"), font_catalog=machine)
    assert appearance(loaded.style) == appearance(factory_style(machine))
    assert loaded.style.font_family == "Yu Gothic"


def test_fallback_font_is_a_user_choice_where_old_versions_never_replaced_fonts():
    machine = catalog("Hiragino Sans", "SimSun", authoritative=False)
    loaded = load_app_style_preferences(legacy_settings(font_family="SimSun"), font_catalog=machine)
    assert loaded.style.font_family == "SimSun"
    untouched = load_app_style_preferences(legacy_settings(), font_catalog=machine)
    assert untouched.style.font_family == "Hiragino Sans"


def test_untouched_default_saved_at_another_canvas_height():
    raw = legacy_settings()
    raw["style"] = json.loads(json.dumps(style_to_dict(rescale_font_sizes(Style(), 720))))
    style = load_app_style_preferences(raw, font_catalog=WINDOWS).style
    assert style.font_reference_height == 720
    assert (style.font_size_px, style.stroke_width_px) == (66, 8)
    assert appearance(style) == appearance(with_factory_appearance(rescale_font_sizes(Style(), 720), WINDOWS))


def test_migration_runs_once_and_respects_a_return_to_the_old_look():
    raw = legacy_settings()
    first = save(raw, load_app_style_preferences(raw, font_catalog=WINDOWS).style)
    assert first[FACTORY_APPEARANCE_KEY] == FACTORY_APPEARANCE_VERSION
    assert first["style"]["karaoke_colors"]["after"]["text"]["start_color"] == "#FF7A99"
    assert not load_app_style_preferences(first, font_catalog=WINDOWS).changed
    # 迁移后又手动存回旧外观：下次启动原样保留。
    back = save(first, Style())
    loaded = load_app_style_preferences(back, font_catalog=WINDOWS)
    assert appearance(loaded.style) == appearance(Style())
    assert not loaded.changed


def test_replacing_the_factory_gradient_drops_its_route():
    first = save({}, factory_style(WINDOWS))
    style = load_app_style_preferences(first, font_catalog=WINDOWS).style
    style.karaoke_colors.after.text = replace(
        style.karaoke_colors.after.text, gradient_stops=[(0, "#112233"), (100, "#445566")], gradient_path=None
    )
    loaded = load_app_style_preferences(save(first, style), font_catalog=WINDOWS).style.karaoke_colors
    assert loaded.after.text.gradient_path is None
    assert loaded.before.text.gradient_path is not None


@pytest.mark.parametrize("machine, expected", [
    (WINDOWS, FACTORY_FONT),
    (catalog("Yu Gothic", "Noto Sans JP", "游明朝"), "Noto Sans JP"),
    (catalog("Yu Gothic", "游明朝", "Arial"), "Yu Gothic"),
    (catalog("MS Gothic", "游明朝", "SimSun"), "MS Gothic"),
    (catalog("Hiragino Sans", "Helvetica", authoritative=False), "Hiragino Sans"),
    (catalog("DejaVu Sans", "Noto Sans CJK JP", authoritative=False), "Noto Sans CJK JP"),
    (catalog("DejaVu Sans", authoritative=False), FACTORY_FONT),
])
def test_factory_font_falls_back_to_an_installed_gothic(machine, expected):
    assert load_app_style_preferences({}, font_catalog=machine).style.font_family == expected


def test_saved_projects_and_missing_field_baseline_are_unchanged():
    """工程缺字段时仍按旧基线读取，不能因为换了出厂外观而变样。"""
    assert Style().font_family == KYOKASHO
    assert Style().karaoke_colors is None
    assert style_from_dict({"font_size_px": 80}).stroke_width_px == 15


def test_title_look_does_not_inherit_the_new_appearance():
    old, new = (style_for_role(style, TITLE_SCHEME_NAME) for style in (Style(), factory_style(WINDOWS)))
    before, after = appearance(old), appearance(new)
    assert old.decoration_kind == "glow" and old.karaoke_colors is not None
    assert {name for name in before if before[name] != after[name]} <= TITLE_UNUSED_FIELDS


def _snapshot(style: Style, role: str | None = None):
    from krok_helper.subtitle_render.settings.property_controllers import PropertyStyleController

    return PropertyStyleController().snapshot(style, role)


def _auto_role(base, index: int, **options):
    from krok_helper.subtitle_render.frontend.properties.property_panel import _auto_role_scheme

    return _auto_role_scheme(base, index, **options)


def _rendered(colors) -> list:
    return [(fill.mode, fill.color, tuple(fill.gradient_stops) if fill.mode != "solid" else ())
            for state in (colors.before, colors.after)
            for fill in (state.text, state.stroke, state.stroke2, state.shadow, state.glow)]


def test_default_keeps_blue_to_pink_contrast_with_a_single_unsung_outline():
    before, after = (getattr(factory_style(WINDOWS).karaoke_colors, side) for side in ("before", "after"))
    red, _green, blue, _alpha = rgba(before.stroke.color)
    assert blue > 2 * red  # 看得出是蓝，不是黑
    assert rgba(before.stroke2.color)[3] == 0
    assert before.text.end_color == "#A3BEFF" and after.text.start_color == "#FF7A99"


def test_auto_roles_are_distinguishable_before_and_after_singing():
    base = _snapshot(reread(factory_style(WINDOWS)))
    default = factory_style(WINDOWS).karaoke_colors
    roles = [_auto_role(base, index).karaoke_colors for index in range(8)]
    assert roles[7] == roles[0]
    for pick in (
        lambda colors: colors.before.stroke.color,
        lambda colors: colors.before.text.gradient_stops[-1][1],
        lambda colors: colors.after.text.gradient_stops[0][1],
        lambda colors: colors.after.stroke2.color,
    ):
        # 7 个角色互不相同，也不和默认样式重叠。
        assert len({pick(colors) for colors in [default, *roles[:7]]}) == 8
    for colors in roles:
        assert colors.before.text.gradient_stops[0][1] == colors.after.stroke.color == "#FFFFFF"
        assert rgba(colors.before.stroke2.color)[3] == 0
        assert colors.before.text.gradient_path is not None
        assert colors.after.text.gradient_path is not None


def test_the_only_role_of_a_song_keeps_the_default_look():
    style = reread(factory_style(WINDOWS))
    solo = _auto_role(_snapshot(style), 0, only_role=True).karaoke_colors
    assert _rendered(solo) == _rendered(style.karaoke_colors)


def test_role_created_from_another_auto_role_gets_its_own_color():
    first = _auto_role(_snapshot(factory_style(WINDOWS)), 1)
    assert _auto_role(first, 4).karaoke_colors == _auto_role(_snapshot(factory_style(WINDOWS)), 4).karaoke_colors


def test_auto_roles_keep_an_outline_the_user_changed():
    style = factory_style(WINDOWS)
    style.karaoke_colors.before.stroke = replace(style.karaoke_colors.before.stroke, color="#123456")
    colors = _auto_role(_snapshot(style), 1).karaoke_colors
    assert colors.before.stroke.color == "#123456"
    assert colors.before.text.gradient_stops != style.karaoke_colors.before.text.gradient_stops


def test_auto_roles_leave_customized_gradient_alone():
    style = factory_style(WINDOWS)
    style.karaoke_colors.after.text = replace(
        style.karaoke_colors.after.text, gradient_stops=[(0, "#112233"), (100, "#445566")], gradient_path=None
    )
    colors = _auto_role(_snapshot(style), 1).karaoke_colors
    assert colors.after.text.gradient_stops == [(0, "#112233"), (100, "#445566")]
    assert colors.before == style.karaoke_colors.before


def _track(*lines):
    from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack

    return TimingTrack(lines=[
        TimingLine(chars=[
            TimingChar(text=text, start_ms=i * 100, role_label=role)
            for i, (text, role) in enumerate(line)
        ], end_ms=len(line) * 100) for line in lines
    ])


def test_sole_role_requires_every_lyric_to_belong_to_it():
    assert _track([("歌", "A"), (" ", None)], [("声", "A")]).sole_role == "A"
    assert _track([("歌", "A")], [("声", None)]).sole_role is None
    assert _track([("歌", "A")], [("声", "B")]).sole_role is None
    assert _track([("歌", None)]).sole_role is None


def test_property_panel_colors_every_role_except_a_solo_singer(qapp):
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    style = reread(factory_style(WINDOWS))
    panels = []
    for names, sole in ((["初音ミク"], "初音ミク"), (["初音ミク"], None), (["初音ミク", "鏡音リン", "巡音ルカ"], None)):
        panel = PropertyPanel()
        panel.set_style(reread(style))
        panel.merge_roles(names, sole_role=sole)
        panels.append(panel)
    solo, added_by_hand, chorus = ([panel.subtitle_style.custom_style_schemes[name].karaoke_colors
                     for name in panel._role_controller.names] for panel in panels)
    for panel in panels:
        panel.deleteLater()
    assert {panel.subtitle_style.custom_style_schemes[name].font_family
            for panel in panels for name in panel._role_controller.names} == {FACTORY_FONT}
    assert _rendered(solo[0]) == _rendered(style.karaoke_colors)
    assert added_by_hand[0].before.stroke.color != style.karaoke_colors.before.stroke.color
    outlines = [colors.before.stroke.color for colors in chorus]
    assert len({*outlines, style.karaoke_colors.before.stroke.color}) == 4


def test_imported_song_uses_role_colors_unless_one_singer_sings_it_all(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    window = SubtitleRenderWindow()
    default = window._style.karaoke_colors
    try:
        def outline_of(name: str) -> str:
            return window._style.custom_style_schemes[name].karaoke_colors.before.stroke.color

        def load(name: str, text: str) -> None:
            path = tmp_path / name
            path.write_text(text, encoding="utf-8-sig")
            assert window.load_from_lrc(path) is not None

        load("solo.lrc", "【独唱】[00:01:00]甲[00:02:00]\n【独唱】[00:03:00]乙[00:04:00]\n")
        assert outline_of("独唱") == default.before.stroke.color
        # 之后再加人（手动新建、和声识别都走这里）要能和独唱区分开。
        window._materialize_role_schemes({"后来加的"})
        assert outline_of("后来加的") != default.before.stroke.color
        load("mixed.lrc", "[00:01:00]甲[00:02:00]\n【搭档】[00:03:00]乙[00:04:00]\n")
        assert len({outline_of("搭档"), outline_of("后来加的"), default.before.stroke.color}) == 3
    finally:
        window.close()
        window.deleteLater()
