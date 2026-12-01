"""逐行滤镜的项目往返、样式继承、缓存键与歌词重载。"""
from copy import deepcopy
from dataclasses import replace

from krok_helper.subtitle_render.domain.models import POST_FILTER_LABELS, Style
from krok_helper.subtitle_render.domain.timing import (
    LineAnimationOverride, LinePostFilterOverride, TimingChar, TimingLine, TimingTrack,
)
from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
from krok_helper.subtitle_render.engine.value_signature import track_signature_for_windows, value_signature
from krok_helper.subtitle_render.project.load import apply_track_project_data
from krok_helper.subtitle_render.project.session import ExtraSubtitleSource, SubtitleProjectDocument
from krok_helper.subtitle_render.project.store import load_render_project, save_render_project
from krok_helper.subtitle_render.serialization.timing import (
    line_post_filter_override_from_dict, line_post_filter_override_to_dict,
)
from krok_helper.subtitle_render.sources.reload import merge_reloaded_track


def lyric_track():
    """创建三行不重复的歌词，使继承、关闭和指定滤镜能在同一轨上比较。"""
    return TimingTrack(lines=[
        TimingLine(chars=[TimingChar(text, i * 1000)], end_ms=(i + 1) * 1000)
        for i, text in enumerate(("風", "海", "月"))
    ])


def test_project_roundtrip_primary_secondary_and_clear(tmp_path):
    """使用真实工程文件保存读回，同一行的动画与滤镜独立，清除后回到继承。"""
    main, extra = lyric_track(), lyric_track()
    animation = LineAnimationOverride(entry_anim="fade", exit_anim="rise")
    heat = LinePostFilterOverride("turbulence", "singing", 24, 73, "heat_haze")
    main.lines[0].animation_override = animation
    main.lines[1].post_filter_override = LinePostFilterOverride()
    main.lines[2].post_filter_override = heat
    extra.lines[0].post_filter_override = LinePostFilterOverride("directional_blur", "transition", 45, 88)
    extra.lines[1].post_filter_override = LinePostFilterOverride("starburst", starburst_mode="twinkle")
    extra.lines[0].animation_override = animation
    doc = SubtitleProjectDocument(
        timing_track=main, extra_sources=[ExtraSubtitleSource("副歌", tmp_path / "secondary.sug", extra)]
    )
    path = tmp_path / "逐行滤镜.yurika"
    options = dict(screen={}, selected_scheme_key="", output={})
    save_render_project(path, doc.to_project_data(**options))
    data = load_render_project(path)
    for before, payload in ((main, data), (extra, data["extra_subtitle_sources"][0])):
        restored = lyric_track()
        apply_track_project_data(restored, doc.style, payload)
        assert [row.post_filter_override for row in restored.lines] == [row.post_filter_override for row in before.lines]
        assert [row.animation_override for row in restored.lines] == [row.animation_override for row in before.lines]
    assert data["line_post_filter_overrides"][0] is None
    assert data["line_post_filter_overrides"][1] == {"kind": "none"}
    doc.preserved_project_data = data
    for line in main.lines + extra.lines:
        line.post_filter_override = None
    cleared = doc.to_project_data(**options)
    assert "line_post_filter_overrides" not in cleared
    assert not cleared["extra_subtitle_sources"][0].get("line_post_filter_overrides")
    restored = lyric_track()
    apply_track_project_data(restored, doc.style, cleared)
    assert restored.lines[0].animation_override == animation
    assert all(row.post_filter_override is None for row in restored.lines)


def test_separate_line_styles_and_stable_timing_cache():
    """同布局下本行可独立开启或明确关闭；触发与预设变化只影响画面。"""
    track = lyric_track()
    style = replace(Style(), post_filter_enabled=True, post_filter_kind="starburst", entry_anim="glow_in")
    timing = track_signature_for_windows(track)
    painted = value_signature(track)
    track.lines[1].post_filter_override = LinePostFilterOverride()
    track.lines[2].post_filter_override = LinePostFilterOverride("turbulence", "singing", 24, 73, "heat_haze")
    with layout_pass():
        default, off, heat = [style_for_line(style, line) for line in track.lines]
        assert default.post_filter_enabled and default.post_filter_kind == "starburst"
        assert not off.post_filter_enabled
        assert (heat.post_filter_kind, heat.post_filter_trigger, heat.post_filter_strength_pct,
                heat.post_filter_param_pct, heat.post_filter_turbulence_preset) == (
                    "turbulence", "singing", 24, 73, "heat_haze")
        assert heat.entry_anim == style.entry_anim
        assert style_for_line(replace(style, post_filter_enabled=False), track.lines[2]).post_filter_enabled
    assert track_signature_for_windows(track) == timing
    assert value_signature(track) != painted


def test_saved_ids_validate_against_catalog_and_source_reloads():
    """覆盖全部现有滤镜 ID；重载时保留已匹配行的覆盖，失去该行时报告冲突。"""
    for kind in POST_FILTER_LABELS:
        setting = LinePostFilterOverride(kind=kind, param_pct=42)
        assert line_post_filter_override_from_dict(line_post_filter_override_to_dict(setting)) == setting
    for invalid in (None, {}, {"kind": []}, {"kind": "unknown"}):
        assert line_post_filter_override_from_dict(invalid) is None
    assert line_post_filter_override_from_dict(dict(kind="glitch", strength_pct=400, param_pct=-1,
                                                    trigger=False, turbulence_preset={})) == (
        LinePostFilterOverride(kind="glitch", strength_pct=100, param_pct=0))
    previous = lyric_track()
    edited = deepcopy(previous)
    edited.lines[1].post_filter_override = LinePostFilterOverride("film_grain")
    fresh = deepcopy(previous)
    fresh.lines[1].end_ms += 10
    assert merge_reloaded_track(edited, previous, fresh).track.lines[1].post_filter_override == edited.lines[1].post_filter_override
    del fresh.lines[1]
    assert merge_reloaded_track(edited, previous, fresh).conflicts
