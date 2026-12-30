"""Focused contracts for typed subtitle project load planning."""

from __future__ import annotations

from dataclasses import replace
from itertools import product
from pathlib import Path

import pytest

from krok_helper.subtitle_render.domain.models import Style, SubtitleStyleScheme
from krok_helper.subtitle_render.domain.role_effects import RoleEffects
from krok_helper.subtitle_render.domain.timing import TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.project.load import (
    ProjectLoadPlan,
    apply_track_project_data,
)


def test_project_role_effects_follow_moved_images_and_can_be_cleared(tmp_path):
    from krok_helper.subtitle_render.project.session import SubtitleProjectDocument
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project

    root = tmp_path / "原目录"
    image = Path("素材") / "装饰.png"
    (root / image).parent.mkdir(parents=True)
    (root / image).write_bytes(b"image")
    from krok_helper.subtitle_render.domain.timing import ParticleSettings
    effects = RoleEffects(
        entry="pop", exit="none", sing="bounce", entry_scope="run", particle="heart",
        particle_settings=ParticleSettings(fx_particle_color="#aB4321", fx_particle_count=8),
        entry_strength_pct=145, sing_strength_pct=60, wave_pct=35, run_accent_pct=110,
        image_path=str(root / image), image_position="above", image_motion="swing", image_size_pct=90,
    )
    role = SubtitleStyleScheme(font_size_px=80, role_effects=effects)
    style = Style(custom_style_schemes={"主唱": role, "和声": SubtitleStyleScheme()})
    save_render_project(root / "song.yurika", SubtitleProjectDocument(style=style).to_project_data(
        screen={}, selected_scheme_key="", output={},
    ))

    moved = tmp_path / "新目录"
    root.rename(moved)
    data = load_render_project(moved / "song.yurika")
    style = ProjectLoadPlan.from_data(data).style
    assert style.custom_style_schemes["主唱"].role_effects == replace(effects, image_path=str(moved / image))
    assert style.custom_style_schemes["和声"].role_effects is None

    document = SubtitleProjectDocument(style=style)
    document.remember_project_data(data)
    style.custom_style_schemes["主唱"] = replace(style.custom_style_schemes["主唱"], role_effects=None)
    saved = document.to_project_data(screen={}, selected_scheme_key="", output={})
    restored = ProjectLoadPlan.from_data(saved).style.custom_style_schemes["主唱"]
    assert restored.role_effects is None
    assert restored.font_size_px == 80


def test_legacy_scanline_migration_preserves_all_animation_combinations():
    from krok_helper.subtitle_render.domain.models import (
        effective_karaoke_scanline, style_with_line_animation,
    )
    from krok_helper.subtitle_render.project.session import SubtitleProjectDocument

    modes = (
        "inherit", "none", "no_wipe", "utopia", "scanline",
        "utopia_scanline", "zoom_pulse", "zoom_pulse_scanline",
    )
    scanline_modes = {"scanline", "utopia_scanline", "zoom_pulse_scanline"}
    for forward, reverse, local, backwards in product(
        modes, modes, (None, *modes), (False, True)
    ):
        # Old precedence: global -> explicit line -> explicit reverse animation.
        effective = local if local not in (None, "inherit") else forward
        if backwards and reverse != "inherit":
            effective = reverse
        expected = effective in scanline_modes
        payload = {
            "style": {"karaoke_anim": forward, "reverse_karaoke_anim": reverse},
            "line_animation_overrides": [None if local is None else {
                "entry_anim": "none", "exit_anim": "none", "karaoke_anim": local,
            }],
            "line_wipe_reverse_overrides": [backwards],
        }
        for generation in range(3):
            plan = ProjectLoadPlan.from_data(payload)
            track = TimingTrack(lines=[TimingLine(
                chars=[TimingChar("A", 0)], end_ms=1000,
            )])
            apply_track_project_data(track, plan.style, payload)
            line = track.lines[0]
            assert effective_karaoke_scanline(
                style_with_line_animation(plan.style, line)
            ) is expected, (forward, reverse, local, backwards, generation)
            if line.animation_override is not None:
                assert not line.animation_override.scanline_legacy
            payload = SubtitleProjectDocument(
                style=plan.style, timing_track=track,
            ).to_project_data(screen={}, selected_scheme_key="", output={})


def test_legacy_reverse_scanline_disk_roundtrip_for_main_and_extra_sources(tmp_path):
    from krok_helper.subtitle_render.domain.models import (
        effective_karaoke_scanline, style_with_line_animation,
    )
    from krok_helper.subtitle_render.project.session import (
        ExtraSubtitleSource, SubtitleProjectDocument,
    )
    from krok_helper.subtitle_render.project.store import (
        load_render_project, save_render_project,
    )

    for reverse, local, expected in (("scanline", "none", True), ("none", "scanline", False)):
        rows = {
            "line_animation_overrides": [{
                "entry_anim": "none", "exit_anim": "none", "karaoke_anim": local,
            }],
            "line_wipe_reverse_overrides": [True],
        }
        payload = {
            "style": {"karaoke_anim": "none", "reverse_karaoke_anim": reverse},
            **rows,
            "extra_subtitle_sources": [{"name": "副字幕", "path": "extra.lrc", **rows}],
        }
        path = tmp_path / f"{reverse}.yurika"
        for generation in range(3):
            save_render_project(path, payload)
            payload = load_render_project(path)
            plan = ProjectLoadPlan.from_data(payload)
            tracks = []
            for source in (payload, payload["extra_subtitle_sources"][0]):
                track = TimingTrack(lines=[TimingLine(chars=[TimingChar("A", 0)], end_ms=1000)])
                apply_track_project_data(track, plan.style, source)
                assert track.lines[0].animation_override is not None
                assert effective_karaoke_scanline(
                    style_with_line_animation(plan.style, track.lines[0])
                ) is expected, (reverse, generation, len(tracks))
                tracks.append(track)
            payload = SubtitleProjectDocument(
                style=plan.style, timing_track=tracks[0],
                extra_sources=[ExtraSubtitleSource("副字幕", Path("extra.lrc"), tracks[1])],
            ).to_project_data(screen={}, selected_scheme_key="", output={})


def test_migrated_reverse_scanline_can_be_explicitly_enabled():
    from krok_helper.subtitle_render.domain.line_effects import LineEffects
    from krok_helper.subtitle_render.domain.models import (
        effective_karaoke_scanline, style_with_line_animation,
    )

    payload = {
        "style": {"karaoke_anim": "none", "reverse_karaoke_anim": "none"},
        "line_animation_overrides": [{
            "entry_anim": "none", "exit_anim": "none", "karaoke_anim": "scanline",
        }],
        "line_wipe_reverse_overrides": [True],
    }
    plan = ProjectLoadPlan.from_data(payload)
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("A", 0)], end_ms=1000)])
    apply_track_project_data(track, plan.style, payload)
    line = track.lines[0]
    old = LineEffects.of(line)
    assert not effective_karaoke_scanline(style_with_line_animation(plan.style, line))
    requested = old.with_choices(scanline_enabled=True)
    assert requested != old
    for effects, shown in ((requested, True), (old, False), (requested, True)):
        effects.write_to(line)
        assert effective_karaoke_scanline(style_with_line_animation(plan.style, line)) is shown


def test_project_load_plan_resolves_legacy_style_reference_height() -> None:
    plan = ProjectLoadPlan.from_data(
        {
            "style": {"font_size_px": 96, "title_overlay": None},
            "screen": {"width": 3840, "height": 2160, "fps": 120},
            "selected_scheme_key": "custom:瑞",
        }
    )

    assert plan.style.font_size_px == 96
    assert plan.style.font_reference_height == 2160
    # 旧工程 ``title_overlay: null`` 现在加载为默认一条（禁用）条目
    assert plan.style.title_overlays
    assert (plan.screen.width, plan.screen.height, plan.screen.fps) == (3840, 2160, 120)
    assert plan.selected_scheme_key == "custom:瑞"


def test_project_load_plan_preserves_explicit_reference_height() -> None:
    plan = ProjectLoadPlan.from_data(
        {
            "style": {
                "font_size_px": 72,
                "font_reference_height": 1080,
            },
            "screen": {"height": 2160},
        }
    )

    assert plan.style.font_reference_height == 1080
    assert plan.selected_scheme_key is None


def test_project_load_plan_parses_paths_and_track_payloads(tmp_path: Path) -> None:
    subtitle = tmp_path / "main.sug"
    video = tmp_path / "video.mp4"
    audio = tmp_path / "audio.flac"
    background = {"kind": "image", "path": str(tmp_path / "background.png")}
    plan = ProjectLoadPlan.from_data(
        {
            "subtitle_path": str(subtitle),
            "video_path": str(video),
            "audio_path": str(audio),
            "background": background,
            "output": {"codec": "h264"},
            "line_breaks_before": ["none", "page"],
            "line_layout_indices": [0, 1],
            "char_role_labels": [["主唱"]],
            "project_role_names": ["主唱"],
        }
    )

    assert plan.subtitle_path == subtitle
    assert plan.fallback_video_path == video
    assert plan.audio_path == audio
    assert plan.background is background
    assert plan.output == {"codec": "h264"}
    assert plan.line_breaks_before == ["none", "page"]
    assert plan.line_layout_indices == [0, 1]
    assert plan.char_role_labels == [["主唱"]]
    assert plan.project_role_names == ["主唱"]


def test_project_load_plan_builds_detached_deferred_assets(tmp_path: Path) -> None:
    background = {"kind": "image", "path": str(tmp_path / "background.png")}
    extras = [{"name": "和声", "path": str(tmp_path / "chorus.lrc")}]
    audio = tmp_path / "missing-but-deferred.flac"
    plan = ProjectLoadPlan.from_data(
        {
            "background": background,
            "audio_path": str(audio),
            "extra_subtitle_sources": extras,
        }
    )

    loads = plan.deferred_assets()
    background["path"] = "changed"
    extras[0]["name"] = "changed"

    assert [load.kind for load in loads] == [
        "background",
        "audio",
        "extra_subtitle_sources",
    ]
    assert loads[0].payload["path"] != "changed"
    assert loads[2].payload[0]["name"] == "和声"


def test_project_load_plan_uses_existing_legacy_video_for_deferred_load(
    tmp_path: Path,
) -> None:
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    plan = ProjectLoadPlan.from_data({"video_path": str(video)})

    assert [(load.kind, load.payload) for load in plan.deferred_assets()] == [
        ("video", video)
    ]


def test_apply_track_project_data_restores_all_line_projections() -> None:
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)]),
            TimingLine(chars=[TimingChar("乙", 2000)]),
        ]
    )

    result = apply_track_project_data(
        track,
        Style(),
        {
            "line_breaks_before": ["page", "invalid"],
            "line_layout_indices": [1, 99],
            "char_role_labels": [["主唱"], ["和声"]],
            "line_display_overrides": [[500, None], [None, 2600]],
            "line_animation_overrides": [
                {
                    "entry_anim": "fade",
                    "entry_duration_ms": 120,
                    "exit_anim": "slide_out",
                    "exit_duration_ms": 240,
                    "karaoke_anim": "utopia",
                },
                None,
            ],
        },
    )

    assert result.char_role_labels_changed is True
    assert result.guide_symbol_mismatches == ()
    assert [line.break_before for line in track.lines] == ["none", "page"]
    assert [line.layout_index for line in track.lines] == [1, 0]
    assert [line.chars[0].role_label for line in track.lines] == ["主唱", "和声"]
    assert track.lines[0].display_start_override_ms == 500
    assert track.lines[1].display_end_override_ms == 2600
    assert track.lines[0].animation_override is not None
    assert track.lines[0].animation_override.entry_anim == "fade"
    assert track.lines[1].animation_override is None
    assert track.page_plan is not None
    assert track.loading_settings_mode == "custom"


def test_apply_track_project_data_applies_wipe_reverse_overrides() -> None:
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=2000),
            TimingLine(chars=[TimingChar("乙", 3000)], end_ms=4000),
            TimingLine(chars=[TimingChar("丙", 5000)], end_ms=6000),
        ]
    )

    apply_track_project_data(
        track,
        Style(),
        {"line_wipe_reverse_overrides": [True, False, "invalid"]},
    )

    # 手动覆盖回放时同时改写渲染消费的有效标记；非布尔项忽略
    assert track.lines[0].wipe_reverse is True
    assert track.lines[0].wipe_reverse_override is True
    assert track.lines[1].wipe_reverse is False
    assert track.lines[1].wipe_reverse_override is False
    assert track.lines[2].wipe_reverse is False
    assert track.lines[2].wipe_reverse_override is None


def test_wipe_reverse_overrides_round_trip_through_project_data() -> None:
    from krok_helper.subtitle_render.project.session import _track_project_data

    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("甲", 1000)], end_ms=2000, wipe_reverse=True
            ),
            TimingLine(
                chars=[TimingChar("乙", 3000)], end_ms=4000, wipe_reverse=False
            ),
        ]
    )
    track.lines[0].wipe_reverse_override = True
    # 源逆序自动判定为反向、用户手动取消的行也保留覆盖值
    track.lines[1].wipe_reverse_override = False

    data = _track_project_data(track)
    assert data["line_wipe_reverse_overrides"] == [True, False]

    # 全部行为自动判定时不写项目字段
    auto = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=2000, wipe_reverse=True)
        ]
    )
    assert _track_project_data(auto)["line_wipe_reverse_overrides"] is None

    # 重新解析出的顺序行回放覆盖后恢复手动反向
    restored = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("甲", 1000)], end_ms=2000)]
    )
    apply_track_project_data(restored, Style(), data)
    assert restored.lines[0].wipe_reverse is True
    assert restored.lines[0].wipe_reverse_override is True


def test_display_timing_round_trips_through_project_data() -> None:
    from krok_helper.subtitle_render.project.session import _track_project_data

    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("甲", 1000)], end_ms=2000)]
    )
    # 全默认（跟随、无覆盖）不写键——旧工程字段面保持逐字节不变。
    assert "display_timing" not in _track_project_data(track)

    track.display_timing.follow_main = False
    track.display_timing.overrides.update(
        {
            "line_lead_in_ms": 900,
            "sync_entry": False,
            "allow_inter_page_line_overlap": True,
            "overlap_fallback_mode": "displace",
        }
    )
    data = _track_project_data(track)
    assert data["display_timing"] == {
        "follow_main": False,
        "overrides": {
            "line_lead_in_ms": 900,
            "sync_entry": False,
            "allow_inter_page_line_overlap": True,
            "overlap_fallback_mode": "displace",
        },
    }

    restored = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("甲", 1000)], end_ms=2000)]
    )
    apply_track_project_data(restored, Style(), data)
    assert restored.display_timing.follow_main is False
    assert restored.display_timing.overrides == {
        "line_lead_in_ms": 900,
        "sync_entry": False,
        "allow_inter_page_line_overlap": True,
        "overlap_fallback_mode": "displace",
    }


def test_display_timing_defaults_for_missing_or_broken_payloads() -> None:
    """旧工程缺失 / 空键 / 损坏负载一律回落默认：副轴跟随主轴。"""

    def fresh() -> TimingTrack:
        track = TimingTrack(
            lines=[TimingLine(chars=[TimingChar("甲", 1000)], end_ms=2000)]
        )
        track.display_timing.follow_main = False
        track.display_timing.overrides["line_lead_in_ms"] = 900
        return track

    for payload in (
        None,  # 旧 .yurika：无 display_timing 键
        {},
        {"follow_main": None, "overrides": None},
        "garbage",
        42,
    ):
        track = fresh()
        apply_track_project_data(track, Style(), {"display_timing": payload})
        assert track.display_timing.follow_main is True
        assert track.display_timing.overrides == {}

    # 防御解析：未知字段 / 类型不合法 / 非法枚举丢弃，负数钳为 0，合法项保留。
    track = fresh()
    apply_track_project_data(
        track,
        Style(),
        {
            "display_timing": {
                "follow_main": False,
                "overrides": {
                    "line_tail_ms": 1500,
                    "bogus_field": 5,
                    "sync_entry": "yes",
                    "line_protect_ms": -3,
                    "section_ending_mode": "explode",
                    "auto_fill_section_time": False,
                    "ruby_main_progress_mode": "reading_units",
                    "allow_inter_page_line_overlap": "on",
                    "overlap_fallback_mode": "fly",
                },
            },
        },
    )
    assert track.display_timing.follow_main is False
    assert track.display_timing.overrides == {
        "line_tail_ms": 1500,
        "line_protect_ms": 0,
        "auto_fill_section_time": False,
        "ruby_main_progress_mode": "reading_units",
    }


def test_guide_symbol_table_round_trips_through_project_data() -> None:
    """同一符号应用到多行时，.yurika 只存一份轮廓 + 行数据引用 ID。"""
    from krok_helper.subtitle_render.domain.timing import GuideSymbol
    from krok_helper.subtitle_render.project.session import _track_project_data

    symbol = GuideSymbol(
        path_commands=tuple(
            ("C", float(i), 1.0, float(i) + 1.0, 2.0, float(i) + 2.0, 3.0)
            for i in range(200)
        ),
        duration_ms=400,
        count=1,
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1000)],
                guide_symbol=symbol,
            )
            for _row in range(20)
        ]
    )

    data = _track_project_data(track)
    rows = data["line_guide_symbols"]
    table = data["guide_symbol_table"]

    assert len(table) == 1
    glyph_id = next(iter(table))
    assert rows == [glyph_id] * 20
    assert len(table[glyph_id]["path_commands"]) == 200

    restored = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("歌", 1000)]) for _row in range(20)]
    )
    result = apply_track_project_data(restored, Style(), data)

    assert result.guide_symbol_mismatches == ()
    assert all(line.guide_symbol == symbol for line in restored.lines)


def test_single_use_guide_symbol_stays_inline_in_project_data() -> None:
    """只被引用一次的符号保持内嵌，兼容旧版本读取。"""
    from krok_helper.subtitle_render.domain.timing import GuideSymbol
    from krok_helper.subtitle_render.project.session import _track_project_data
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    symbol = GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 5.0, -5.0), ("Z",)),
        duration_ms=400,
    )
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("歌", 1000)], guide_symbol=symbol)])

    data = _track_project_data(track)

    assert data["line_guide_symbols"] == [guide_symbol_to_dict(symbol)]
    assert "guide_symbol_table" not in data


def test_session_to_project_data_accepts_guide_symbol_table() -> None:
    """符号表键必须能穿过 ``project_payload``（恢复自动保存的崩溃路径）。

    回归：``_track_project_data`` 产出 ``guide_symbol_table`` 后经 ``**track_data``
    展开，而 ``project_payload`` 参数表没有该键时保存链路直接 TypeError。
    """
    from krok_helper.subtitle_render.domain.timing import GuideSymbol
    from krok_helper.subtitle_render.project.session import SubtitleProjectDocument

    symbol = GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 5.0, -5.0), ("Z",)),
        duration_ms=400,
    )
    session = SubtitleProjectDocument()
    session.timing_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("歌", 1000)], guide_symbol=symbol)
            for _row in range(3)
        ]
    )

    payload = session.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60},
        selected_scheme_key="",
        output={"encoder_mode": "cpu"},
    )

    assert payload["line_guide_symbols"] == ["g0", "g0", "g0"]
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    assert payload["guide_symbol_table"]["g0"] == guide_symbol_to_dict(symbol)


def test_anchored_guide_rows_report_mismatch_after_source_rewrap() -> None:
    """保存后源被换行重排：行号错位 + 锚点对不上时报 mismatch，不静默回放。"""
    from krok_helper.subtitle_render.domain.timing import GuideSymbol
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    symbol = GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 5.0, -5.0), ("Z",)),
        replacement_prefix=("h", "h"),
        replacement_anchor=("歌", "词"),
        count=2,
    )
    # 新源的第一行行首仍是 hh，但正文换成了别句。
    restored = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("h", 0),
                    TimingChar("h", 500),
                    TimingChar("别", 1000),
                    TimingChar("句", 1500),
                ],
                end_ms=2000,
            )
        ]
    )

    result = apply_track_project_data(
        restored,
        Style(),
        {"line_guide_symbols": [guide_symbol_to_dict(symbol)]},
    )

    assert result.guide_symbol_mismatches == (0,)
    assert restored.lines[0].guide_symbol is None


def _emoji_label_avatar(name: str = "N3 Emoji 【主唱】") -> GuideSymbol:
    from krok_helper.subtitle_render.domain.timing import GuideSymbol

    return GuideSymbol(
        name=name,
        kind="bitmap",
        bitmap_before_path="avatar.png",
        bitmap_no_decor=True,
    )


@pytest.mark.parametrize("storage", ["line", "inline", "table"])
def test_project_replay_keeps_complete_source_emoji_parameters(storage, tmp_path):
    from dataclasses import replace
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    # Source loading already resolved the actual files. Even if an old image
    # still exists, the saved copy must not override source-owned resources.
    old_image = tmp_path / "old.png"
    old_image.write_bytes(b"old")
    fresh = replace(
        _emoji_label_avatar(),
        bitmap_before_path=str(tmp_path / "source" / "new.png"),
        bitmap_after_path=None,
        bitmap_zoom_percent=80,
        bitmap_margin_right_px=-999,
        bitmap_margin_bottom_px=-80,
    )
    saved = replace(
        fresh,
        bitmap_before_path=str(old_image),
        bitmap_after_path=str(tmp_path / "old_after.png"),
        bitmap_zoom_percent=75,
        bitmap_margin_right_px=0,
        bitmap_margin_bottom_px=0,
        bitmap_no_decor=False,
        duration_ms=450,
    )
    line = _line_with_synthetic_label()
    line.inline_guide_symbols[0] = fresh
    track = TimingTrack(lines=[line])
    if storage == "line":
        payload = {"line_guide_symbols": [guide_symbol_to_dict(saved)]}
    elif storage == "inline":
        payload = {"line_inline_guide_symbols": [{"0": guide_symbol_to_dict(saved)}]}
    else:
        payload = {
            "guide_symbol_table": {"g0": guide_symbol_to_dict(saved)},
            "line_inline_guide_symbols": [{"0": "g0"}],
        }

    apply_track_project_data(track, Style(), payload)

    restored = line.guide_symbol if storage == "line" else line.inline_guide_symbols[0]
    assert restored == fresh


def test_project_replay_keeps_custom_bitmap_resources(tmp_path):
    from dataclasses import replace
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    line = _line_with_synthetic_label()
    custom = replace(
        _emoji_label_avatar(), name="手动添加的图标",
        bitmap_before_path=str(tmp_path / "custom.png"),
    )

    apply_track_project_data(TimingTrack(lines=[line]), Style(), {
        "line_inline_guide_symbols": [{
            "0": guide_symbol_to_dict(line.inline_guide_symbols[0]),
            "1": guide_symbol_to_dict(custom),
        }],
    })

    assert line.inline_guide_symbols[1] == custom


def test_moved_project_loads_source_emoji_before_replaying_project_settings(tmp_path):
    from krok_helper.subtitle_render.project.store import load_render_project, save_render_project
    from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader

    original = tmp_path / "original"
    assets = original / "assets"
    assets.mkdir(parents=True)
    avatar = assets / "avatar.png"
    avatar.write_bytes(b"avatar")
    lyrics = original / "main.lrc"
    lyrics.write_text(
        "[00:01.00]【主唱】歌[00:02.00]\n"
        "@Emoji=【主唱】,assets/avatar.png,,Zoom=80%,NoDecor,"
        "MarginRight=-999,MarginBottom=-80\n",
        encoding="utf-8",
    )
    project = original / "song.yurika"
    save_render_project(project, {
        "subtitle_path": str(lyrics),
        "line_inline_guide_symbols": [{"0": {
            "name": "N3 Emoji 【主唱】", "kind": "bitmap",
            "bitmap_before_path": str(avatar),
            "bitmap_zoom_percent": 100,
            "bitmap_margin_bottom_px": 0,
        }}],
    })
    moved = tmp_path / "moved"
    original.rename(moved)
    payload = load_render_project(moved / project.name)
    track = SubtitleSourceLoader.load_file(Path(payload["subtitle_path"]))

    apply_track_project_data(track, Style(), payload)

    restored = track.lines[0].inline_guide_symbols[0]
    assert restored.bitmap_before_path == str(moved / "assets" / "avatar.png")
    assert restored.bitmap_zoom_percent == 80
    assert restored.bitmap_margin_right_px == -999
    assert restored.bitmap_margin_bottom_px == -80
    assert restored.bitmap_no_decor is True


def _user_vector_symbol() -> GuideSymbol:
    from krok_helper.subtitle_render.domain.timing import GuideSymbol

    return GuideSymbol(
        name="风车",
        path_commands=(("M", 0.0, 0.0), ("L", 5.0, -5.0), ("Z",)),
    )


def _line_with_synthetic_label() -> TimingLine:
    """模拟 dcb1cc0 起 .sug/.lrc 加载产出的行：行首合成【主唱】标签字符。"""

    return TimingLine(
        chars=[
            TimingChar("【主唱】", 1000, role_label="主唱"),
            TimingChar("甲", 1000, role_label="主唱"),
            TimingChar("乙", 1200, role_label="主唱"),
            TimingChar("丙", 1400, role_label="副唱"),
        ],
        inline_guide_symbols={0: _emoji_label_avatar()},
        end_ms=1600,
    )


def test_pre_emoji_project_replay_keeps_label_avatars_and_remaps_indices() -> None:
    """dcb1cc0 之前保存的工程：行内符号/逐字角色按「无合成标签字符」坐标回放。

    回归：整体替换行内符号会把源解析带入的透明头像抹掉，【主唱】标签字符
    随即以正文文字露出；逐字角色 zip 也会整体右移一位。
    """
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    track = TimingTrack(lines=[_line_with_synthetic_label()])

    apply_track_project_data(
        track,
        Style(),
        {
            # 保存时行内只有用户加的风车（落在真实首字「甲」上，旧坐标 0）
            "line_inline_guide_symbols": [
                {0: guide_symbol_to_dict(_user_vector_symbol())}
            ],
            # 保存时逐字角色 3 条 = 真实字符数（无合成标签字符）
            "char_role_labels": [["主唱", "主唱", "副唱"]],
        },
    )

    line = track.lines[0]
    # 标签头像保留（标签字符不会以文字露出），用户符号重映射到「甲」而非标签字符
    assert set(line.inline_guide_symbols) == {0, 1}
    assert line.inline_guide_symbols[0].name.startswith("N3 Emoji ")
    assert line.inline_guide_symbols[1].name == "风车"
    # 逐字角色按旧坐标对齐：丙拿到「副唱」，乙不再被顶位
    assert [ch.role_label for ch in line.chars] == ["主唱", "主唱", "主唱", "副唱"]


def test_pre_emoji_project_empty_symbol_rows_keep_label_avatars() -> None:
    """旧行数据为空（None/空字典）时同样不能抹掉源解析的标签头像。"""

    track = TimingTrack(
        lines=[_line_with_synthetic_label(), _line_with_synthetic_label()]
    )

    apply_track_project_data(
        track,
        Style(),
        {"line_inline_guide_symbols": [None, {}]},
    )

    for line in track.lines:
        assert set(line.inline_guide_symbols) == {0}
        assert line.inline_guide_symbols[0].name.startswith("N3 Emoji ")


def test_pre_emoji_project_replay_maps_indices_past_label_but_not_visible_avatars() -> None:
    """替换词头像挂在真实字符上不移动坐标：旧坐标只跳过标签位。

    区分两种 ``N3 Emoji`` 符号：标签位（合成【角色名】字符，插入后坐标右移）
    与替换词位（真实字符原位替换，坐标不变）。旧行数据按旧坐标回放时只有
    前者需要跳过。
    """
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    line = TimingLine(
        chars=[
            TimingChar("【主唱】", 1000, role_label="主唱"),
            TimingChar("♪", 1000, role_label="主唱"),
            TimingChar("愛", 1300, role_label="主唱"),
        ],
        inline_guide_symbols={
            0: _emoji_label_avatar(),
            1: _emoji_label_avatar("N3 Emoji ♪"),
        },
        end_ms=1600,
    )
    track = TimingTrack(lines=[line])

    # 旧坐标 0 = 真实首字 ♪（保存时没有标签字符也没有替换词头像）
    apply_track_project_data(
        track,
        Style(),
        {"line_inline_guide_symbols": [{0: guide_symbol_to_dict(_user_vector_symbol())}]},
    )

    restored = track.lines[0]
    # 标签头像保留；用户符号落在 ♪（旧坐标 0 → 新坐标 1，仅跳过标签位）
    assert set(restored.inline_guide_symbols) == {0, 1}
    assert restored.inline_guide_symbols[0].name == "N3 Emoji 【主唱】"
    assert restored.inline_guide_symbols[1].name == "风车"


def test_zip_shift_drifted_roles_self_heal_on_replay() -> None:
    """中间版本固化的「zip 漂移」角色签名命中时不回放，保留源解析角色。

    回归：dcb1cc0（标签字符插入）与旧工程对齐修复之间保存过的工程，加载时
    旧 n_real 条角色 zip 到新字符序列上产生错位并再次存盘；重开时错位被原样
    回放，sv1/sv2 交替行的演唱者肉眼可见地漂移。
    """
    track = TimingTrack(lines=[_line_with_synthetic_label()])
    # fresh 角色 [主唱, 主唱, 主唱, 副唱]，real（剔除标签位）[主唱, 主唱, 副唱]；
    # 漂移产物 = real 逐位 + fresh 尾部
    drifted = ["主唱", "主唱", "副唱", "副唱"]

    result = apply_track_project_data(
        track, Style(), {"char_role_labels": [drifted]}
    )

    # 漂移行自愈：乙不再被错标为「副唱」，保留源解析角色
    assert [ch.role_label for ch in track.lines[0].chars] == [
        "主唱",
        "主唱",
        "主唱",
        "副唱",
    ]
    assert result.char_role_labels_changed is False


def test_user_edited_roles_not_mistaken_for_zip_shift_drift() -> None:
    """与签名不符的用户编辑照常回放（只有精确命中漂移形状才自愈）。"""
    track = TimingTrack(lines=[_line_with_synthetic_label()])
    edited = ["主唱", "副唱", "主唱", "副唱"]

    apply_track_project_data(track, Style(), {"char_role_labels": [edited]})

    assert [ch.role_label for ch in track.lines[0].chars] == edited


def test_zip_shift_drift_with_overflow_tail_self_heals() -> None:
    """旧序列行尾空白被后续版本丢弃：多出的尾部条目按末位新鲜角色对齐签名。"""
    track = TimingTrack(lines=[_line_with_synthetic_label()])
    # fresh [主唱,主唱,主唱,副唱]，real [主唱,主唱,副唱]；
    # 漂移 + 一条超出当前字符数的尾巴（值同末位角色）
    drifted = ["主唱", "主唱", "副唱", "副唱", "副唱"]

    result = apply_track_project_data(
        track, Style(), {"char_role_labels": [drifted]}
    )

    assert [ch.role_label for ch in track.lines[0].chars] == [
        "主唱",
        "主唱",
        "主唱",
        "副唱",
    ]
    assert result.char_role_labels_changed is False


def test_post_emoji_project_replay_still_replaces_wholesale() -> None:
    """dcb1cc0 起保存的工程快照含 N3 Emoji 符号：整体替换语义不变（删除受尊重）。"""
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    track = TimingTrack(lines=[_line_with_synthetic_label()])

    apply_track_project_data(
        track,
        Style(),
        {
            # 新快照坐标与加载期一致：保留标签头像，抹掉过期的第 3 位符号
            "line_inline_guide_symbols": [
                {
                    0: guide_symbol_to_dict(_emoji_label_avatar()),
                    1: guide_symbol_to_dict(_user_vector_symbol()),
                }
            ],
            # 新快照逐字角色长度 = 完整字符数（含合成标签字符）
            "char_role_labels": [["主唱", "主唱", "主唱", "主唱"]],
        },
    )

    line = track.lines[0]
    assert set(line.inline_guide_symbols) == {0, 1}
    assert line.inline_guide_symbols[1].name == "风车"
    assert [ch.role_label for ch in line.chars] == ["主唱"] * 4


@pytest.mark.parametrize("copies", [1, 2, 3])
def test_sug_repeated_lyrics_only_restore_unambiguous_inline_edits(copies):
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict

    # 保存时第二句没有行首头像，重开时每句都有。增删了重复句就不能猜哪份被编辑过。
    track = TimingTrack(lines=[
        replace(_line_with_synthetic_label(), sug_line_id=("song", "main", str(i)))
        for i in range(copies)
    ])
    apply_track_project_data(track, Style(), {
        "char_role_texts": [["【主唱】", "甲", "乙", "丙"], ["甲", "乙", "丙"]],
        "char_role_labels": [["主唱", "主唱", "主唱", "副唱"], ["手动", "主唱", "副唱"]],
        "line_inline_guide_symbols": [
            {"0": guide_symbol_to_dict(_emoji_label_avatar())},
            {"1": guide_symbol_to_dict(_user_vector_symbol())},
        ],
    })

    for index, line in enumerate(track.lines):
        edited = copies == 2 and index == 1
        assert line.chars[1].role_label == ("手动" if edited else "主唱")
        expected = {0: _emoji_label_avatar()}
        if edited:
            expected[2] = _user_vector_symbol()
        assert line.inline_guide_symbols == expected


def test_stale_label_avatar_does_not_replace_lyric_or_hide_ruby() -> None:
    from krok_helper.subtitle_render.serialization.timing import guide_symbol_to_dict
    from krok_helper.subtitle_render.engine.guide import render_line_with_guide_symbols

    line = TimingLine(chars=[TimingChar("【主唱】", 0), TimingChar("世", 100),
                             TimingChar("界", 200)], end_ms=500)
    track = TimingTrack(lines=[line])
    apply_track_project_data(track, Style(), {
        "line_inline_guide_symbols": [{
            "0": guide_symbol_to_dict(_emoji_label_avatar()),
            "1": guide_symbol_to_dict(_emoji_label_avatar("N3 Emoji 【58】")),
        }],
    })
    assert set(line.inline_guide_symbols) == {0}
    rendered = render_line_with_guide_symbols(line)
    assert rendered.chars[1].text == "世"
    assert rendered.chars[1].vector_glyph is None
    assert rendered.chars[2].text == "界"


def test_apply_track_project_data_applies_head_overrides() -> None:
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=2000),
            TimingLine(chars=[TimingChar("乙", 3000)], end_ms=4000),
        ]
    )

    apply_track_project_data(
        track,
        Style(),
        {
            "line_volume_host_overrides": [True, "invalid"],
            "line_lit_host_overrides": [False, None],
        },
    )

    # 挂载行开关（音量柱/指示灯特效）回放；非布尔项按 None 处理。
    assert track.lines[0].volume_head_override is True
    assert track.lines[1].volume_head_override is None
    assert track.lines[0].lit_head_override is False
    assert track.lines[1].lit_head_override is None


def test_pre_merge_project_roles_align_via_nfd_expansion() -> None:
    """组合记号规范化之前保存的工程：SUG 源按码点存字符，テ+゙ 是两格。

    新解析把浊点并进基字后行变短；标签数恰好等于逐格 NFD 码点数之和时
    按展开量对位，角色不错位（issue #14）。
    """
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar(text="デ", start_ms=0),
                    TimingChar(text="こ", start_ms=500),
                    TimingChar(text="ろ", start_ms=900),
                ],
                end_ms=1200,
            )
        ]
    )

    apply_track_project_data(
        track,
        Style(),
        {"char_role_labels": [["主唱", "副唱", "主唱", "主唱"]]},
    )

    assert [ch.role_label for ch in track.lines[0].chars] == ["主唱", "主唱", "主唱"]


def test_role_replay_length_mismatch_without_nfd_fingerprint_keeps_zip() -> None:
    """长度不匹配但不是合并指纹时保持旧的按位 zip 行为。"""
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar(text="あ", start_ms=0),
                    TimingChar(text="い", start_ms=500),
                ],
                end_ms=900,
            )
        ]
    )

    apply_track_project_data(
        track,
        Style(),
        {"char_role_labels": [["主唱", "副唱", "主唱"]]},
    )

    # 3 条标签对 2 格：多余标签静默丢弃（历史行为）
    assert [ch.role_label for ch in track.lines[0].chars] == ["主唱", "副唱"]


def test_title_scheme_reference_is_repaired_to_the_effective_scheme() -> None:
    """标题卡片只能指向真正决定外观的那个方案。

    存量工程里常见两种「卡片撒谎」状态：引用已被删除的角色（渲染回落到
    内置「标题」，卡片却按悬空名字显示/跳转），以及整条标题被同一个逐字
    角色覆盖（基础引用对颜色完全不生效）。两种都会让用户在卡片指向的方案
    上改配色/装饰却看不到任何变化。
    """
    from krok_helper.subtitle_render.domain.models import TitleOverlay

    payload = {
        "style": {
            "custom_style_schemes": {
                "标题": {"fill_color": "#EBEBEB"},
                "小标题": {"fill_color": "#FFFFFF"},
            },
            "title_overlays": [
                {
                    "name": "悬空引用",
                    "text_template": "KING / 秋奈",
                    "scheme_name": "小标题 2",
                    "char_role_labels": [
                        ["小标题"] * len("KING / 秋奈"),
                    ],
                },
                {
                    "name": "混排保持原引用",
                    "text_template": "ABC",
                    "scheme_name": "标题",
                    "char_role_labels": [["小标题", None, "小标题"]],
                },
                {
                    "name": "悬空且无角色",
                    "text_template": "XYZ",
                    "scheme_name": "小标题 2",
                },
            ],
        }
    }

    titles = ProjectLoadPlan.from_data(payload).style.title_overlays

    # 悬空引用被逐字覆盖的角色接管：卡片、编辑跳转、渲染指向同一个方案。
    assert titles[0].scheme_name == "小标题"
    # 逐字混排时基础引用仍然决定未被覆盖的字符，不能改写。
    assert titles[1].scheme_name == "标题"
    # 纯悬空引用归零，卡片回落内置「标题」，与渲染一致。
    assert titles[2].scheme_name is None


def test_title_scheme_repair_keeps_a_valid_reference_untouched() -> None:
    payload = {
        "style": {
            "custom_style_schemes": {"标题": {}, "角色A": {}},
            "title_overlays": [
                {"text_template": "ABC", "scheme_name": "角色A"},
            ],
        }
    }

    assert ProjectLoadPlan.from_data(payload).style.title_overlays[0].scheme_name == "角色A"


def _role_line(text: str, role: str) -> TimingLine:
    return TimingLine(
        chars=[TimingChar(cell, 1000 + i, role_label=role) for i, cell in enumerate(text)]
    )


def _roles(track: TimingTrack) -> list[list]:
    return [[char.role_label for char in line.chars] for line in track.lines]


def test_saved_roles_follow_their_lyrics_after_source_lines_are_inserted() -> None:
    """回归：SUG 在工程保存后多出几行，逐字角色不能按行号滑到后面的歌词上。"""
    saved = [_role_line("あいう", "甲"), _role_line("かきく", "乙"), _role_line("さし", "丙")]
    # 工程里把第二行中间一字改成了丙（本地编辑）
    saved_rows = [["甲"] * 3, ["乙", "丙", "乙"], ["丙"] * 2]
    texts = [[char.text for char in line.chars] for line in saved]
    track = TimingTrack(
        lines=[
            _role_line("あいう", "甲"),
            _role_line("たちつ", "丁"),
            _role_line("かきく", "乙"),
            _role_line("なに", "丁"),
            _role_line("さし", "丙"),
        ]
    )

    apply_track_project_data(
        track,
        Style(),
        {"char_role_labels": saved_rows, "char_role_texts": texts},
    )

    assert _roles(track) == [
        ["甲"] * 3,
        ["丁"] * 3,
        ["乙", "丙", "乙"],
        ["丁"] * 2,
        ["丙"] * 2,
    ]


def test_saved_roles_skip_removed_lines_and_unrelated_rewrites() -> None:
    texts = [["あ", "い"], ["か", "き"], ["さ", "し", "す", "せ"]]
    saved_rows = [["甲", "甲"], ["乙", "乙"], ["丙", "丙", "丁", "丁"]]
    track = TimingTrack(
        lines=[
            _role_line("あい", "源"),
            # 第二行被换成完全不同的歌词：不能沿用旧行的角色
            _role_line("まみ", "源"),
            # 第三行只改了一个字：未变的字沿用角色，新字保留源角色
            _role_line("さしすそ", "源"),
        ]
    )

    apply_track_project_data(
        track,
        Style(),
        {"char_role_labels": saved_rows, "char_role_texts": texts},
    )

    assert _roles(track) == [
        ["甲", "甲"],
        ["源", "源"],
        ["丙", "丙", "丁", "源"],
    ]


def test_repeated_lines_with_different_roles_are_not_guessed() -> None:
    """重复歌词份数变化后无法分辨对应关系：各份角色不同时保留源角色。"""
    texts = [["は", "い"], ["は", "い"]]
    saved_rows = [["甲", "甲"], ["乙", "乙"]]
    track = TimingTrack(
        lines=[_role_line("はい", "源"), _role_line("はい", "源"), _role_line("はい", "源")]
    )

    apply_track_project_data(
        track,
        Style(),
        {"char_role_labels": saved_rows, "char_role_texts": texts},
    )

    assert _roles(track) == [["源", "源"]] * 3


def test_role_texts_that_do_not_match_label_rows_fall_back_to_index_replay() -> None:
    """旧版本改写过角色行（文本行数/字数对不上）时，退回旧的按行号回放。"""
    track = TimingTrack(lines=[_role_line("あい", "源")])

    apply_track_project_data(
        track,
        Style(),
        {"char_role_labels": [["甲", "乙"]], "char_role_texts": [["あ"]]},
    )

    assert _roles(track) == [["甲", "乙"]]


def test_project_roles_round_trip_through_saved_texts(tmp_path) -> None:
    from krok_helper.subtitle_render.project.session import SubtitleProjectDocument

    source = TimingTrack(lines=[_role_line("あい", "源"), _role_line("かき", "源")])
    edited = TimingTrack(lines=[_role_line("あい", "甲"), _role_line("かき", "源")])
    payload = SubtitleProjectDocument(timing_track=edited).to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60, "par": "1:1"},
        selected_scheme_key="global",
        output={},
    )
    # 源字幕在最前面插入了一行
    source.lines.insert(0, _role_line("さし", "源"))

    apply_track_project_data(source, Style(), payload)

    assert _roles(source) == [["源", "源"], ["甲", "甲"], ["源", "源"]]
