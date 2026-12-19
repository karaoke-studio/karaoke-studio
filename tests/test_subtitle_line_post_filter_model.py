"""逐行滤镜的项目往返、样式继承、缓存键与歌词重载。"""
from copy import deepcopy
from dataclasses import replace

from krok_helper.subtitle_render.domain.models import POST_FILTER_LABELS, Style
from krok_helper.subtitle_render.domain.timing import (
    LineAnimationOverride, LinePostFilterOverride, PostFilterEntry, TimingChar, TimingLine, TimingTrack,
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
from post_filter_fixture import first_filter, line_filter, with_post_filter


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
    heat = line_filter("turbulence", "singing", 24, 73, "heat_haze")
    main.lines[0].animation_override = animation
    main.lines[1].post_filter_override = LinePostFilterOverride()
    main.lines[2].post_filter_override = heat
    extra.lines[0].post_filter_override = line_filter("directional_blur", "transition", 45, 88)
    extra.lines[1].post_filter_override = line_filter("starburst", starburst_mode="twinkle")
    kinds = ("line_boil", "wave", "bloom", "glitch", "film_grain", "starburst")
    extra.lines[2].post_filter_override = LinePostFilterOverride(filters=(
        *(PostFilterEntry(kind, strength_pct=25 + i) for i, kind in enumerate(kinds)),
        PostFilterEntry("film_wear", sampling_mode="dynamic"),
        PostFilterEntry("gradient_map", gradient_colors=("#012345", "#AF3490", "#FFED55")),
    ))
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
    assert data["line_post_filter_overrides"][1] == {"filters": [], "kind": "none"}
    # 新格式保存整组滤镜，同时按旧格式镜像第一个，旧版本打开时至少保住它。
    assert data["line_post_filter_overrides"][2]["filters"][0]["kind"] == "turbulence"
    assert data["line_post_filter_overrides"][2]["kind"] == "turbulence"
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
    style = with_post_filter(Style(), post_filter_enabled=True, post_filter_kind="starburst", entry_anim="glow_in")
    timing = track_signature_for_windows(track)
    painted = value_signature(track)
    track.lines[1].post_filter_override = LinePostFilterOverride()
    track.lines[2].post_filter_override = line_filter("turbulence", "singing", 24, 73, "heat_haze")
    with layout_pass():
        default, off, heat = [style_for_line(style, line) for line in track.lines]
        assert default.post_filter_enabled and first_filter(default).kind == "starburst"
        assert not off.post_filter_enabled
        assert (first_filter(heat).kind, first_filter(heat).trigger, first_filter(heat).strength_pct,
                first_filter(heat).param_pct, first_filter(heat).turbulence_preset) == (
                    "turbulence", "singing", 24, 73, "heat_haze")
        assert heat.entry_anim == style.entry_anim
        assert style_for_line(replace(style, post_filter_enabled=False), track.lines[2]).post_filter_enabled
    assert track_signature_for_windows(track) == timing
    assert value_signature(track) != painted


def test_saved_ids_validate_against_catalog_and_source_reloads():
    """覆盖全部现有滤镜 ID；重载时保留已匹配行的覆盖，失去该行时报告冲突。"""
    for kind in POST_FILTER_LABELS:
        setting = line_filter(kind=kind, param_pct=42)
        assert line_post_filter_override_from_dict(line_post_filter_override_to_dict(setting)) == setting
    for invalid in (None, {}, {"kind": []}, {"kind": "unknown"}):
        assert line_post_filter_override_from_dict(invalid) is None
    assert line_post_filter_override_from_dict(dict(kind="glitch", strength_pct=400, param_pct=-1,
                                                    trigger=False, turbulence_preset={})) == (
        line_filter(kind="glitch", strength_pct=100, param_pct=0))
    previous = lyric_track()
    edited = deepcopy(previous)
    edited.lines[1].post_filter_override = line_filter("film_grain")
    fresh = deepcopy(previous)
    fresh.lines[1].end_ms += 10
    assert merge_reloaded_track(edited, previous, fresh).track.lines[1].post_filter_override == edited.lines[1].post_filter_override
    del fresh.lines[1]
    assert merge_reloaded_track(edited, previous, fresh).conflicts


def test_gradient_colors_validate_as_a_complete_rgb_triple():
    from krok_helper.subtitle_render.domain.timing import post_filter_entry_from_dict

    expected = PostFilterEntry("gradient_map")
    for colors in (None, [], ["#ABCDEF"] * 4, ["#FFFFFF", 123, "#000000"],
                   ["#123456", "#789abc", "#AABBCCDD"], ["#12ZZZZ"] * 3):
        assert post_filter_entry_from_dict({"kind": "gradient_map", "gradient_colors": colors}) == expected


def test_new_filters_take_their_recommended_place_in_the_chain():
    """滤镜按建议位置插入，手绘跳线固定最前，同类不可重复。"""
    from krok_helper.subtitle_render.domain.timing import (
        POST_FILTER_PIPELINE_ORDER, insert_post_filter, normalize_post_filters,
    )

    chain = ()
    for kind, expected in (("bloom", 0), ("glitch", 1), ("wave", 0), ("film_grain", 1)):
        chain, index = insert_post_filter(chain, PostFilterEntry(kind))
        assert index == expected
    assert [entry.kind for entry in chain] == ["wave", "film_grain", "bloom", "glitch"]
    for kind in reversed(POST_FILTER_LABELS):
        chain, _ = insert_post_filter(chain, PostFilterEntry(kind))
    assert tuple(entry.kind for entry in chain) == POST_FILTER_PIPELINE_ORDER
    assert insert_post_filter(chain, PostFilterEntry("wave")) == (chain, -1)
    assert insert_post_filter((), PostFilterEntry("unknown")) == ((), -1)
    # 用户拖动出来的顺序原样保留，重复类型去掉，手绘跳线回到最前。
    messy = [PostFilterEntry(kind) for kind in ("glitch", "wave", "line_boil", "wave", "bloom", "chromatic")]
    assert [entry.kind for entry in normalize_post_filters(messy)] == [
        "line_boil", "glitch", "wave", "bloom", "chromatic"]


def test_single_filter_projects_load_as_a_chain_and_save_a_mirror():
    """旧工程的单个滤镜读成一条链；保存时第一个启用的滤镜同时写回旧字段。"""
    from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict
    from krok_helper.subtitle_render.domain.timing import PostFilterEntry

    legacy = {"post_filter_enabled": True, "post_filter_kind": "bloom", "post_filter_trigger": "singing",
              "post_filter_strength_pct": 64, "post_filter_param_pct": 12}
    assert style_from_dict(legacy).post_filters == (PostFilterEntry("bloom", trigger="singing", strength_pct=64,
                                                                    param_pct=12),)
    chain = (PostFilterEntry("wave", enabled=False), PostFilterEntry("glitch", strength_pct=33))
    data = style_to_dict(Style(post_filter_enabled=True, post_filters=chain))
    assert [item["kind"] for item in data["post_filters"]] == ["wave", "glitch"]
    assert (data["post_filter_kind"], data["post_filter_strength_pct"]) == ("glitch", 33)
    assert style_from_dict(data).post_filters == chain
    # 叠加链存在时以它为准，旧字段只是给旧版本看的镜像。
    assert style_from_dict(dict(data, post_filter_kind="bloom")).post_filters == chain
    empty = style_to_dict(Style(post_filter_enabled=True))
    assert empty["post_filters"] == [] and empty["post_filter_enabled"] is False


def test_line_override_chain_round_trip_and_legacy_rows():
    """逐行整组滤镜可存可读；旧工程的单滤镜行读成一个滤镜，空列表表示本行关闭。"""
    from krok_helper.subtitle_render.domain.timing import PostFilterEntry

    chain = LinePostFilterOverride(filters=(PostFilterEntry("line_boil", strength_pct=40),
                                            PostFilterEntry("bloom", trigger="transition")))
    saved = line_post_filter_override_to_dict(chain)
    assert saved["kind"] == "line_boil" and len(saved["filters"]) == 2
    assert line_post_filter_override_from_dict(saved) == chain
    assert line_post_filter_override_from_dict({"kind": "wave", "strength_pct": 20}) == line_filter("wave", strength_pct=20)
    off = line_post_filter_override_from_dict({"filters": []})
    assert off == LinePostFilterOverride() and off.is_off
    style = Style(post_filter_enabled=True, post_filters=(PostFilterEntry("glitch"),))
    line = TimingLine(chars=[TimingChar("風", 0)], end_ms=1000, post_filter_override=chain)
    with layout_pass():
        look = style_for_line(style, line)
    assert look.post_filter_enabled and look.post_filters == chain.filters


def test_quick_menu_swaps_only_the_first_filter():
    """播放器快捷菜单只换第一个滤镜的类型，其余滤镜与参数保留。"""
    from krok_helper.subtitle_render.domain.timing import PostFilterEntry, active_post_filters, quick_post_filter_stack

    chain = (PostFilterEntry("wave", strength_pct=70, trigger="singing"), PostFilterEntry("bloom", enabled=False))
    assert quick_post_filter_stack(chain, "glitch") == (
        PostFilterEntry("glitch", strength_pct=70, trigger="singing"), chain[1])
    assert quick_post_filter_stack(chain, "bloom")[1].enabled
    assert quick_post_filter_stack((), "directional_blur") == (PostFilterEntry("directional_blur", trigger="transition"),)
    assert active_post_filters(True, chain + (PostFilterEntry("film_grain", strength_pct=0),)) == chain[:1]
    assert active_post_filters(False, chain) == ()
