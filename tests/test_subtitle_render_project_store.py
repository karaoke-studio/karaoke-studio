"""A11 项目文件（.yurika）读写与 standalone 新建/保存/打开往返。"""

from __future__ import annotations

from copy import deepcopy
import json
import os
import logging
import tempfile
from dataclasses import replace
from pathlib import Path
from fractions import Fraction
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QTimer, QUrl, Qt  # noqa: E402
from PyQt6.QtTest import QSignalSpy  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402
from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu  # noqa: E402
from qfluentwidgets.components.widgets.menu import MenuAnimationType  # noqa: E402

from krok_helper.subtitle_render.frontend import main_window as mw  # noqa: E402
from krok_helper.subtitle_render.frontend.workflow import import_controller as import_controller_module  # noqa: E402
from krok_helper.subtitle_render.frontend.editor import lyrics_list, lyrics_row_delegate  # noqa: E402
from krok_helper.subtitle_render import models as subtitle_models  # noqa: E402
from krok_helper.subtitle_render.project import controller as project_controller_module  # noqa: E402
from krok_helper.subtitle_render.project import store as project_store_module  # noqa: E402
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    BackgroundSource,
    GuideSymbol,
    LineAnimationOverride,
    Style,
    STYLE_APPEARANCE_FIELDS,
    StyleTimingConfig,
    StylePreset,
    SubtitleStyleScheme,
    TITLE_SCHEME_NAME,
    TimingChar,
    TimingLine,
    TimingTrack,
    TimingTrackMeta,
    TitleOverlay,
    style_from_dict,
    style_to_dict,
)
from krok_helper.subtitle_render.settings.preferences import (  # noqa: E402
    APP_LOCAL_ONLY_OUTPUT_FIELDS,
    AppOutputPreferenceValues,
    AppPreferenceSaveInput,
    EffectViewPreferences,
    app_default_style_to_dict,
    load_app_preferences,
    load_app_runtime_preferences,
    load_app_style_preferences,
    merge_common_style_preferences,
    prepare_app_preferences,
    style_presets_from_dict,
    style_presets_to_dict,
    update_app_output_preferences,
    update_app_runtime_preferences,
)
from krok_helper.subtitle_render.project.store import (  # noqa: E402
    PROJECT_SCHEMA_VERSION,
    backup_project_file,
    background_payload,
    inspect_project_file,
    invalidate_recovery_project,
    load_render_project,
    save_discarded_project_backup,
    save_recovery_project,
    save_render_project,
    scan_recovery_projects,
)
from krok_helper.subtitle_render.project.session import (  # noqa: E402
    ExtraSubtitleSource,
    SubtitleProjectDocument,
    SubtitleProjectSession,
)
from post_filter_fixture import first_filter  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_window(qapp, monkeypatch):
    if not os.environ.get("KARAOKE_STUDIO_SETTINGS_DIR"):
        monkeypatch.setenv(
            "KARAOKE_STUDIO_SETTINGS_DIR",
            tempfile.mkdtemp(prefix="karaoke-studio-test-settings-"),
        )
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    monkeypatch.setattr(
        mw.SubtitleRenderWindow, "_resolve_ffprobe_path", lambda self: "ffprobe"
    )
    return mw.SubtitleRenderWindow(embedded=False)


def _wait_n3_import(win, qapp, timeout_s: float = 10.0) -> None:
    """N3 导入是后台任务：泵事件直到完成回调把 worker 清空。"""
    import time as _time

    deadline = _time.monotonic() + timeout_s
    while win._n3_import_worker is not None:
        assert _time.monotonic() < deadline, "N3 后台导入超时未完成"
        qapp.processEvents()
        _time.sleep(0.01)
    # 再泵一轮，让完成回调里排队的主线程收尾信号落地
    for _ in range(5):
        qapp.processEvents()


def test_save_render_project_round_trip(tmp_path):
    path = tmp_path / "demo.yurika"
    data = {"style": {"font_size_px": 80}, "selected_scheme_key": "global"}
    save_render_project(path, data)
    assert path.is_file()
    loaded = load_render_project(path)
    assert loaded["schema_version"] == PROJECT_SCHEMA_VERSION
    assert loaded["style"]["font_size_px"] == 80


def test_post_filter_catalog_preserves_existing_project_ids(tmp_path):
    """用旧工程中的字符串 ID 逐项打开、保存、重读，分组排序不能改变滤镜或触发模式。"""
    from krok_helper.subtitle_render.domain.models import POST_FILTER_GROUPS

    expected_groups = (
        ("光学与模糊", ("chromatic", "bloom", "directional_blur", "radial_blur", "starburst",
                         "afterimage", "anamorphic_flare")),
        ("空间形变", ("wave", "turbulence", "liquid_edge", "fluted_glass")),
        ("屏幕与信号", ("glitch", "tape_distortion", "pixel_smear", "pixel_sort")),
        ("色彩与影调", ("gradient_map", "posterize")),
        ("纹理与介质", ("oil_paint", "film_grain", "sand_diffusion", "microlens", "grain_clumping",
                         "film_wear", "photocopy_loss", "line_boil", "ink_bleed")),
    )
    assert tuple((title, tuple(members)) for title, members in POST_FILTER_GROUPS) == expected_groups

    path = tmp_path / "legacy.yurika"
    for _title, kinds in expected_groups:
        for kind in kinds:
            # 直接构造历史格式，包括方向性模糊手动设为仅唱字，防止读档时套用新选项默认值。
            fields = {
                "post_filter_kind": kind, "post_filter_enabled": True,
                "post_filter_trigger": "singing", "post_filter_strength_pct": 71,
                "post_filter_param_pct": 23,
            }
            path.write_text(json.dumps({"schema_version": 2, "style": fields}), encoding="utf-8")
            restored = style_from_dict(load_render_project(path)["style"])
            save_render_project(path, {"style": style_to_dict(restored)})
            saved = load_render_project(path)["style"]
            assert {key: saved[key] for key in fields} == fields


def test_starburst_mode_survives_project_reopen(tmp_path):
    key = "post_filter_starburst_mode"
    assert first_filter(style_from_dict({"post_filter_kind": "starburst"})).starburst_mode == "static"
    assert first_filter(style_from_dict({key: {}})).starburst_mode == "static"
    path = tmp_path / "stars.yurika"
    style = style_from_dict({"post_filter_kind": "starburst", key: "twinkle"})
    save_render_project(path, {"style": style_to_dict(style)})
    assert first_filter(style_from_dict(load_render_project(path)["style"])).starburst_mode == "twinkle"


def test_turbulence_presets_survive_project_reopen(tmp_path):
    """旧工程和无效预设回到标准湍流，两种有效预设都能独立存盘。"""
    key = "post_filter_turbulence_preset"
    assert first_filter(style_from_dict({})).turbulence_preset == "standard"
    for invalid in ("unknown", {}, None):
        assert first_filter(style_from_dict({key: invalid})).turbulence_preset == "standard"
    for preset in ("standard", "heat_haze"):
        path = tmp_path / f"{preset}.yurika"
        fields = {key: preset, "post_filter_kind": "turbulence", "post_filter_enabled": True,
                  "post_filter_strength_pct": 25, "post_filter_param_pct": 50,
                  "post_filter_trigger": "singing"}
        save_render_project(path, {"style": style_to_dict(style_from_dict(fields))})
        reopened = style_to_dict(style_from_dict(load_render_project(path)["style"]))
        assert {name: reopened[name] for name in fields} == fields


def test_project_session_owns_dirty_revision_and_generation_state(tmp_path):
    session = SubtitleProjectSession(
        path=tmp_path / "demo.yurika",
        save_error="old failure",
        disk_revision=object(),
        missing_resources=(("主字幕", tmp_path / "missing.lrc"),),
        unresolved_resource_labels={"主字幕"},
        missing_resource_source_data={"subtitle_path": "missing.lrc"},
    )

    assert session.set_dirty(True) is False
    assert session.dirty is True
    assert session.revision == 1
    assert session.save_error is None

    # Reasserting dirty preserves the old window behaviour: it does not create
    # a second content revision, while an actual mutation always does.
    assert session.set_dirty(True) is True
    assert session.revision == 1
    assert session.mark_dirty() == (True, False)
    assert session.revision == 2

    session.begin_generation()
    assert session.generation == 1
    assert session.revision == 0
    assert session.saved_revision == 0
    assert session.disk_revision is None
    assert session.missing_resources == ()
    assert session.unresolved_resource_labels == set()
    assert session.missing_resource_source_data is None


def test_project_session_snapshot_preserves_host_status_text(tmp_path):
    project = tmp_path / "song.yurika"
    missing = tmp_path / "missing.lrc"
    session = SubtitleProjectSession(
        path=project,
        dirty=True,
        missing_resources=(("主字幕", missing),),
    )

    state = session.snapshot(
        has_project=True,
        exporting=True,
        recovery_path=tmp_path / "recovery.yurika",
    )

    assert state.path == project
    assert state.status_text() == "song.yurika · 未保存 · 导出中 · 素材缺失 1 项"


def test_project_document_clears_sources_without_resetting_style(tmp_path):
    style = Style(font_size_px=144)
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("歌", 1000)])])
    document = SubtitleProjectDocument(
        timing_track=track,
        extra_sources=[
            ExtraSubtitleSource(
                name="和声",
                path=tmp_path / "chorus.lrc",
                track=track,
            )
        ],
        subtitle_path=tmp_path / "main.lrc",
        video_path=tmp_path / "video.mp4",
        background_source=BackgroundSource(kind="video", path="video.mp4"),
        audio_path=tmp_path / "audio.wav",
        style=style,
        role_names=["主唱"],
    )

    document.clear_loaded_media()

    assert document.timing_track is None
    assert document.extra_sources == []
    assert document.subtitle_path is None
    assert document.video_path is None
    assert document.video_info is None
    assert document.background_source is None
    assert document.audio_path is None
    assert document.audio_info is None
    assert document.style is style
    assert document.role_names == []


def test_project_document_owns_track_lookup_and_replacement(tmp_path):
    primary = TimingTrack(lines=[TimingLine(chars=[TimingChar("主", 0)])])
    chorus = TimingTrack(lines=[TimingLine(chars=[TimingChar("和", 0)])])
    replacement = TimingTrack(lines=[TimingLine(chars=[TimingChar("新", 0)])])
    document = SubtitleProjectDocument(
        timing_track=primary,
        extra_sources=[
            ExtraSubtitleSource(
                name="和声",
                path=tmp_path / "chorus.lrc",
                track=chorus,
            )
        ],
    )

    assert document.tracks() == [primary, chorus]
    assert document.track_at(0) is primary
    assert document.track_at(1) is chorus
    assert document.track_at(2) is None
    assert document.replace_track(1, replacement) is True
    assert document.track_at(1) is replacement
    assert document.replace_track(2, primary) is False


def test_project_document_captures_track_mutation_snapshots():
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("主", 0)])])
    document = SubtitleProjectDocument(timing_track=track)

    mutation = document.mutate_track(
        0,
        lambda target: setattr(target.lines[0], "layout_index", 2) or "applied",
    )

    assert mutation is not None
    assert mutation.changed is True
    assert mutation.result == "applied"
    assert mutation.before.lines[0].layout_index == 0
    assert mutation.after.lines[0].layout_index == 2
    track.lines[0].layout_index = 3
    assert mutation.after.lines[0].layout_index == 2


def test_project_document_reports_noop_and_rejects_missing_track():
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("主", 0)])])
    document = SubtitleProjectDocument(timing_track=track)

    noop = document.mutate_track(0, lambda _target: False)

    assert noop is not None
    assert noop.changed is False
    assert noop.result is False
    assert document.mutate_track(1, lambda _target: True) is None


def test_project_document_captures_atomic_multi_track_mutation(tmp_path):
    primary = TimingTrack(lines=[TimingLine(chars=[TimingChar("主", 0)])])
    chorus = TimingTrack(lines=[TimingLine(chars=[TimingChar("和", 0)])])
    document = SubtitleProjectDocument(
        timing_track=primary,
        extra_sources=[
            ExtraSubtitleSource("和声", tmp_path / "chorus.lrc", chorus)
        ],
    )

    mutation = document.mutate_tracks(
        (0, 1),
        lambda tracks: [
            setattr(track.lines[0], "layout_index", index + 1)
            for index, track in enumerate(tracks)
        ],
    )

    assert mutation is not None
    assert mutation.changed is True
    assert mutation.track_indices == (0, 1)
    assert [track.lines[0].layout_index for track in mutation.before] == [0, 0]
    assert [track.lines[0].layout_index for track in mutation.after] == [1, 2]
    assert document.mutate_tracks((0, 2), lambda _tracks: None) is None


def test_project_document_builds_complete_ui_independent_snapshot(tmp_path):
    line = TimingLine(
        chars=[TimingChar("歌", 1000, role_label="主唱")],
        end_ms=2000,
        layout_index=2,
        break_before="page",
        display_start_override_ms=750,
        display_end_override_ms=2250,
        animation_override=LineAnimationOverride(
            entry_anim="slide_in",
            entry_duration_ms=450,
        ),
    )
    track = TimingTrack(lines=[line])
    document = SubtitleProjectDocument(
        timing_track=track,
        extra_sources=[
            ExtraSubtitleSource(
                name="和声",
                path=tmp_path / "chorus.lrc",
                track=track,
            )
        ],
        subtitle_path=tmp_path / "main.lrc",
        video_path=tmp_path / "video.mp4",
        background_source=BackgroundSource(
            kind="video",
            path=str(tmp_path / "video.mp4"),
            video_offset_ms=125,
        ),
        audio_path=tmp_path / "audio.wav",
        style=Style(font_size_px=96),
        role_names=["主唱", "和声"],
    )

    payload = document.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60, "par": "1:1"},
        selected_scheme_key="global",
        output={"encoder_mode": "cpu", "crf": 18},
    )

    assert payload["subtitle_path"] == str(tmp_path / "main.lrc")
    assert payload["video_path"] == str(tmp_path / "video.mp4")
    assert payload["audio_path"] == str(tmp_path / "audio.wav")
    assert payload["background"]["video_offset_ms"] == 125
    assert payload["style"]["font_size_px"] == 96
    assert payload["line_layout_indices"] == [2]
    assert payload["line_breaks_before"] == ["page"]
    assert payload["char_role_labels"] == [["主唱"]]
    assert payload["char_role_texts"] == [["歌"]]
    assert payload["extra_subtitle_sources"][0]["char_role_texts"] == [["歌"]]
    assert payload["line_display_overrides"] == [[750, 2250]]
    assert payload["line_animation_overrides"] == [
        {
            "entry_anim": "slide_in",
            "entry_duration_ms": 450,
            "exit_anim": "none",
            "exit_duration_ms": 300,
        }
    ]
    assert payload["project_role_names"] == ["主唱", "和声"]
    assert payload["extra_subtitle_sources"][0]["name"] == "和声"
    assert payload["extra_subtitle_sources"][0]["line_layout_indices"] == [2]
    assert payload["output"] == {"encoder_mode": "cpu", "crf": 18}


def test_project_document_preserves_future_extension_fields():
    document = SubtitleProjectDocument(style=Style(font_size_px=88))
    document.remember_project_data(
        {
            "schema_version": 99,
            "future_section": {"mode": "new"},
            "style": {"font_size_px": 12, "future_style": {"v": 1}},
            "screen": {"width": 320, "future_screen": True},
            "output": {"crf": 51, "future_output": "keep"},
            "background": {"kind": "solid", "future_background": 7},
        }
    )

    payload = document.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60, "par": "1:1"},
        selected_scheme_key="global",
        output={"crf": 18},
    )

    assert "schema_version" not in payload
    assert payload["future_section"] == {"mode": "new"}
    assert payload["style"]["font_size_px"] == 88
    assert payload["style"]["future_style"] == {"v": 1}
    assert payload["screen"]["width"] == 1920
    assert payload["screen"]["future_screen"] is True
    assert payload["output"] == {"crf": 18, "future_output": "keep"}
    assert "background" not in payload


def test_project_document_preserves_nested_future_fields_by_object_identity(tmp_path):
    style = Style(
        font_size_px=88,
        layouts=[
            subtitle_models.LyricsLayout(name="A", layout_id="layout-a"),
            subtitle_models.LyricsLayout(name="B", layout_id="layout-b"),
        ],
        custom_style_schemes={
            "主唱": SubtitleStyleScheme(fill_color="#112233")
        },
        title_overlays=[TitleOverlay(enabled=True)],
    )
    page_plan = subtitle_models.TrackPagePlan(
        [subtitle_models.TrackSection([subtitle_models.TrackPage(1, "layout-a")])]
    )
    settings = subtitle_models.SubtitleLoadingSettings(rows_per_page=3)
    primary = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("主", 0)])],
        page_plan=page_plan,
        loading_settings_mode="custom",
        loading_settings=settings,
        loading_settings_snapshot=settings,
    )
    chorus_a = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("甲", 0)])],
        page_plan=deepcopy(page_plan),
    )
    chorus_b = TimingTrack(lines=[TimingLine(chars=[TimingChar("乙", 0)])])
    document = SubtitleProjectDocument(
        timing_track=primary,
        style=style,
        extra_sources=[
            ExtraSubtitleSource("甲", tmp_path / "a.lrc", chorus_a),
            ExtraSubtitleSource("乙", tmp_path / "b.lrc", chorus_b),
        ],
    )
    source = document.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60, "par": "1:1"},
        selected_scheme_key="global",
        output={"crf": 18},
    )
    source["style"]["future_style"] = {"enabled": True}
    source["style"]["title_overlays"][0]["future_title"] = "keep"
    source["style"]["title_overlays"][0]["fill"]["future_fill"] = 7
    source["style"]["custom_style_schemes"]["主唱"]["future_scheme"] = {
        "mode": "new"
    }
    source_layouts = {
        item["layout_id"]: item for item in source["style"]["layouts"]
    }
    source_layouts["layout-a"]["future_layout"] = "A"
    source_layouts["layout-b"]["future_layout"] = "B"
    source["page_plan"]["future_plan"] = 1
    source["page_plan"]["sections"][0]["future_section"] = 2
    source["page_plan"]["sections"][0]["pages"][0]["future_page"] = 3
    source["loading_settings"]["future_loading"] = 4
    source["loading_settings_snapshot"]["future_snapshot"] = 5
    source["extra_subtitle_sources"][0]["future_source"] = "A"
    source["extra_subtitle_sources"][1]["future_source"] = "B"
    document.remember_project_data(source)

    document.style = replace(
        document.style,
        font_size_px=96,
        layouts=[document.style.layouts[1], document.style.layouts[0]],
    )
    document.extra_sources.reverse()
    payload = document.to_project_data(
        screen={"width": 1280, "height": 720, "fps": 60, "par": "1:1"},
        selected_scheme_key="global",
        output={"crf": 20},
    )

    assert payload["style"]["font_size_px"] == 96
    assert payload["style"]["future_style"] == {"enabled": True}
    assert payload["style"]["title_overlays"][0]["future_title"] == "keep"
    assert payload["style"]["title_overlays"][0]["fill"]["future_fill"] == 7
    # 双 key 序列化：旧单标题 key 是首条目的镜像（内容一致）
    assert payload["style"]["title_overlay"] == payload["style"]["title_overlays"][0]
    assert payload["style"]["title_overlay"]["future_title"] == "keep"
    assert payload["style"]["custom_style_schemes"]["主唱"]["future_scheme"] == {
        "mode": "new"
    }
    assert [item["future_layout"] for item in payload["style"]["layouts"]] == [
        "B",
        "A",
    ]
    assert payload["page_plan"]["future_plan"] == 1
    assert payload["page_plan"]["sections"][0]["future_section"] == 2
    assert payload["page_plan"]["sections"][0]["pages"][0]["future_page"] == 3
    assert payload["loading_settings"]["future_loading"] == 4
    assert payload["loading_settings_snapshot"]["future_snapshot"] == 5
    assert [
        item["future_source"] for item in payload["extra_subtitle_sources"]
    ] == ["B", "A"]

    document.style = replace(
        document.style,
        layouts=[],
        custom_style_schemes={},
    )
    document.extra_sources = []
    deleted = document.to_project_data(
        screen={}, selected_scheme_key="global", output={}
    )
    assert deleted["style"]["layouts"] == []
    assert deleted["style"]["custom_style_schemes"] == {}
    assert "extra_subtitle_sources" not in deleted


def test_app_style_preferences_do_not_leak_project_only_content():
    app_title_scheme = SubtitleStyleScheme(fill_color="#112233")
    app_title = TitleOverlay(enabled=True, text_template="应用默认标题")
    app_default = Style(
        font_size_px=80,
        line_lead_in_ms=1200,
        custom_style_schemes={TITLE_SCHEME_NAME: app_title_scheme},
        title_overlays=[app_title],
    )
    project = Style(
        font_size_px=140,
        include_ruby_in_line_width=True,
        include_band_in_line_width=True,
        line_lead_in_ms=2600,
        custom_style_schemes={
            TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#445566"),
            "主唱": SubtitleStyleScheme(fill_color="#FF0000"),
        },
        singer_style_overrides={1: SubtitleStyleScheme(fill_color="#00FF00")},
        title_overlays=[TitleOverlay(enabled=False, text_template="逐曲标题")],
    )

    merged = merge_common_style_preferences(app_default, project)

    assert merged.line_lead_in_ms == 2600
    assert merged.include_ruby_in_line_width is False
    assert merged.include_band_in_line_width is False
    assert merged.font_size_px == 80
    assert merged.custom_style_schemes == {TITLE_SCHEME_NAME: app_title_scheme}
    assert merged.singer_style_overrides == {}
    # 应用偏好只记忆一份「新标题默认值」：项目标题条目不并入应用默认
    assert merged.title_overlays == [app_title]
    assert "title_overlay" not in app_default_style_to_dict(merged)
    assert "title_overlays" not in app_default_style_to_dict(merged)


def test_app_style_preferences_keep_explicit_row_count_layout_mapping():
    """行数→布局映射是软件级选择（保存为软件默认布局写入），不被随手打开
    的工程覆盖。"""
    app_default = replace(
        Style(),
        line_alignments=["left", "center", "right"],
        default_layout_by_row_count={
            **subtitle_models.DEFAULT_LAYOUT_BY_ROW_COUNT,
            3: "default",
        },
    )
    project = Style()

    merged = merge_common_style_preferences(app_default, project)

    assert (
        merged.default_layout_by_row_count
        == app_default.default_layout_by_row_count
    )


def test_app_style_preferences_load_title_habits_without_project_content():
    persisted = Style(
        custom_style_schemes={
            TITLE_SCHEME_NAME: SubtitleStyleScheme(fill_color="#112233"),
            "逐曲角色": SubtitleStyleScheme(fill_color="#FF0000"),
        },
        singer_style_overrides={1: SubtitleStyleScheme(fill_color="#00FF00")},
        title_overlays=[TitleOverlay(enabled=False, text_template="不得继承")],
    )

    loaded = load_app_style_preferences(
        {
            "style": style_to_dict(persisted),
            "new_project_defaults": {
                "title_enabled": True,
                "title_layout_name": persisted.layouts[0].name,
                "title_fades": {
                    "fade_in_ms": -20,
                    "tail_fade_in_ms": None,
                },
                "layout_assignment": {"mode": "auto"},
            },
        }
    )

    # 应用偏好只保留单条「新标题默认值」条目
    assert len(loaded.style.title_overlays) == 1
    title = loaded.style.title_overlays[0]
    assert title.enabled is True
    assert title.layout_index == 1
    assert title.fade_in_ms == 0
    assert title.tail_fade_in_ms is None
    assert title.text_template == TitleOverlay().text_template
    assert set(loaded.style.custom_style_schemes) == {TITLE_SCHEME_NAME}
    assert loaded.style.singer_style_overrides == {}
    assert loaded.layout_assignment == {"mode": "auto"}
    assert loaded.changed is True


def test_load_app_preferences_owns_the_complete_load_projection():
    persisted_style = Style(line_lead_in_ms=2345)
    loaded = load_app_preferences(
        {
            "style": style_to_dict(persisted_style),
            "subtitle_loading_defaults": {"rows_per_page": 3},
            "style_presets": {
                "旧预设": {
                    "fill_color": "#123456",
                    "font_family": "Arial",
                }
            },
            "screen": {"width": 1280, "height": 720, "fps": 120},
            "output": {"codec": "hevc"},
            "guide_replacement": {"marker": "「", "zoom_value": 130},
            "selected_scheme_key": "custom:标题",
            "preview_splitter_ratio": 0.55,
        },
        chorus_begin_default="[{",
        chorus_end_default="]}",
    )

    assert loaded.subtitle_loading_defaults.rows_per_page == 3
    assert loaded.output == {"codec": "hevc"}
    assert loaded.guide_replacement["marker"] == "「"
    assert loaded.guide_replacement["zoom_value"] == 130
    assert loaded.app_default_style.line_lead_in_ms == 2345
    assert loaded.project_style.line_lead_in_ms == 2345
    assert [preset.name for preset in loaded.style_presets.values()] == ["旧预设"]
    assert loaded.screen.width == 1280
    assert loaded.screen.height == 720
    assert loaded.screen.fps == 120
    assert loaded.selected_scheme_key == "custom:标题"
    assert loaded.preview_splitter_ratio == 0.55
    assert mw._style_presets_from_dict is style_presets_from_dict
    assert mw._style_presets_to_dict is style_presets_to_dict


def test_app_runtime_preferences_normalize_persisted_values():
    loaded = load_app_runtime_preferences(
        {
            "output": {"codec": "hevc"},
            "auto_chorus": {
                "role": 7,
                "begin_chars": "",
                "end_chars": "]}",
                "overwrite": 1,
            },
            "guide_replacement": {
                "before_path": " D:/lead.svg ",
                "after_path": "",
                "marker": "「",
                "non_prefix": 1,
                "zoom_mode": "Fix",
                "zoom_value": "250",
                "no_decor": 1,
                "after_transparent": 1,
                "margin_left_px": "3",
                "margin_right_px": -170,
                "margin_bottom_px": None,
            },
            "selected_scheme_key": "custom:标题",
            "preview_splitter_ratio": 2.0,
            "effect_view": {"collapsed": "yes", "pinned": "false", "height": 20000},
            "auto_save": {"enabled": 0, "interval_minutes": "99"},
            "backup": {"history_count": "bad"},
        },
        chorus_begin_default="[{",
        chorus_end_default="]}",
    )

    assert loaded.output == {"codec": "hevc"}
    assert loaded.auto_chorus_role == "7"
    assert loaded.auto_chorus_begin_chars == "[{"
    assert loaded.auto_chorus_end_chars == "]}"
    assert loaded.auto_chorus_overwrite is True
    assert loaded.guide_replacement == {
        "before_path": "D:/lead.svg",
        "after_path": "",
        "marker": "「",
        "non_prefix": True,
        "no_decor": True,
        "after_transparent": True,
        "zoom_mode": "Fix",
        "zoom_value": 250,
        "margin_left_px": 3,
        "margin_right_px": -170,
        "margin_bottom_px": 0,
    }
    assert loaded.selected_scheme_key == "custom:标题"
    assert loaded.preview_splitter_ratio == 0.85
    assert loaded.effect_view == EffectViewPreferences()
    assert loaded.auto_save_enabled is False
    assert loaded.auto_save_interval_minutes == 60
    assert loaded.project_backup_count == 5


def test_app_runtime_preferences_fall_back_for_malformed_sections():
    loaded = load_app_runtime_preferences(
        {
            "output": [],
            "auto_chorus": None,
            "guide_replacement": "bad",
            "selected_scheme_key": "",
            "preview_splitter_ratio": False,
            "effect_view": [],
            "auto_save": "bad",
            "backup": 3,
        },
        chorus_begin_default="[{",
        chorus_end_default="]}",
    )

    assert loaded.output == {}
    assert loaded.auto_chorus_begin_chars == "[{"
    assert loaded.auto_chorus_end_chars == "]}"
    assert loaded.guide_replacement == {}
    assert loaded.selected_scheme_key == "global"
    assert loaded.preview_splitter_ratio == 0.15
    assert loaded.effect_view == EffectViewPreferences()
    assert loaded.auto_save_enabled is True
    assert loaded.auto_save_interval_minutes == 5
    assert loaded.project_backup_count == 5


def test_app_runtime_preferences_update_preserves_future_fields():
    existing = {
        "future_root": 1,
        "auto_chorus": {"future_chorus": 2},
        "auto_save": {"future_auto_save": 3},
        "backup": {"future_backup": 4},
        "guide_replacement": {"future_guide": 5},
    }

    updated = update_app_runtime_preferences(
        existing,
        auto_chorus_role="和声",
        auto_chorus_begin_chars="[{",
        auto_chorus_end_chars="]}",
        auto_chorus_overwrite=True,
        auto_chorus_auto_apply=True,
        selected_scheme_key="custom:不存在",
        preview_splitter_ratio=0.55555,
        auto_save_enabled=False,
        auto_save_interval_minutes=7,
        project_backup_count=9,
        guide_replacement={"marker": "「"},
    )

    assert updated["future_root"] == 1
    assert updated["auto_chorus"] == {
        "future_chorus": 2,
        "role": "和声",
        "begin_chars": "[{",
        "end_chars": "]}",
        "overwrite": True,
        "auto_apply": True,
    }
    assert updated["guide_replacement"] == {
        "future_guide": 5,
        "marker": "「",
    }
    assert updated["selected_scheme_key"] == "global"
    assert updated["preview_splitter_ratio"] == 0.5555
    assert updated["auto_save"] == {
        "future_auto_save": 3,
        "enabled": False,
        "interval_minutes": 7,
    }
    assert updated["backup"] == {
        "future_backup": 4,
        "history_count": 9,
        "discarded_retention_days": 7,
    }
    assert existing == {
        "future_root": 1,
        "auto_chorus": {"future_chorus": 2},
        "auto_save": {"future_auto_save": 3},
        "backup": {"future_backup": 4},
        "guide_replacement": {"future_guide": 5},
    }


@pytest.mark.parametrize("bitrate,expected_bitrate", [(25, 25), (None, 10), (0, 10)])
def test_app_output_preferences_are_separate_from_project_output_fields(bitrate, expected_bitrate):
    """保留有效码率；旧配置缺失值或保存了无效值时恢复默认，同时保留未知字段。"""
    output = update_app_output_preferences(
        {"future_key": "preserved"},
        gpu_preview_enabled=True,
        gpu_preview_default_version=2,
        preview_quality="balanced",
        gpu_export_enabled=False,
        gpu_export_default_version=1,
        directory_mode="custom",
        custom_directory="D:/exports",
        name_template="{source_name}",
        encoder_mode="nvenc",
        codec="hevc",
        preset="slow",
        crf=99,
        bitrate_mbps=bitrate,
        rgb_composite=True,
        low_priority_export=True,
    )

    assert output["future_key"] == "preserved"
    assert output["gpu_preview_enabled"] is True
    assert output["gpu_export_enabled"] is False
    assert output["rgb_composite"] is True
    assert output["low_priority_export"] is True
    assert output["directory_mode"] == "custom"
    assert output["crf"] == 16.5
    assert output["bitrate_mbps"] == expected_bitrate
    assert "render_workers" not in output
    project_output = {
        "encoder_mode": "nvenc",
        "codec": "hevc",
        "preset": "slow",
        "crf": 18,
        "output_path": "song.mp4",
        "native_export_enabled": False,
    }
    assert APP_LOCAL_ONLY_OUTPUT_FIELDS.isdisjoint(project_output)


@pytest.mark.parametrize("assignment", [
    {"mode": "auto"},
    {"mode": "all", "layout_name": "3 行布局"},
    None,
])
def test_prepare_app_preferences_owns_the_complete_save_projection(assignment):
    existing = {
        "future_root": {"keep": True},
        "style": {"future_style": 1},
        "new_project_defaults": {
            "future_default": 2,
            "layout_assignment": {"mode": "all", "layout_name": "3 行布局"},
        },
        "output": {"future_output": 3},
    }
    app_default = Style(
        title_overlays=[TitleOverlay(
            enabled=True,
            layout_index=1,
            fade_in_ms=123,
        )])
    project_style = replace(app_default, line_lead_in_ms=2345)
    prepared = prepare_app_preferences(
        existing,
        AppPreferenceSaveInput(
            app_default_style=app_default,
            project_style=project_style,
            layout_assignment=assignment,
            subtitle_loading_defaults={"future_loading": 4},
            style_presets={"future_preset": 5},
            screen={"width": 1920, "height": 1080, "fps": 60},
            auto_chorus_role="和声",
            auto_chorus_begin_chars="[{",
            auto_chorus_end_chars="]}",
            auto_chorus_overwrite=True,
            selected_scheme_key="global",
            preview_splitter_ratio=0.4,
            auto_save_enabled=True,
            auto_save_interval_minutes=5,
            project_backup_count=5,
            guide_replacement={"marker": "「", "future_key": 6},
            output=AppOutputPreferenceValues(
                gpu_preview_enabled=True,
                gpu_preview_default_version=2,
                preview_quality="balanced",
                gpu_export_enabled=True,
                gpu_export_default_version=1,
                directory_mode="custom",
                custom_directory="D:/exports",
                name_template="{source_name}",
                encoder_mode="nvenc",
                codec="hevc",
                preset="slow",
                crf=18,
                bitrate_mbps=35,
            ),
        ),
    )

    assert prepared.app_default_style.line_lead_in_ms == 2345
    assert prepared.data["future_root"] == {"keep": True}
    assert prepared.data["style"]["future_style"] == 1
    defaults = prepared.data["new_project_defaults"]
    assert defaults["future_default"] == 2
    assert defaults["title_enabled"] is True
    assert defaults["title_layout_name"] == app_default.layouts[0].name
    assert defaults["title_fades"]["fade_in_ms"] == 123
    if assignment == {"mode": "auto"}:
        assert defaults["layout_assignment"] == assignment
    else:
        assert "layout_assignment" not in defaults
    assert prepared.data["output"]["future_output"] == 3
    assert prepared.data["output"]["encoder_mode"] == "nvenc"
    assert "render_workers" not in prepared.data["output"]
    # 完整偏好保存结果包含输入的 35 Mbps。
    assert prepared.data["output"]["bitrate_mbps"] == 35
    assert prepared.data["guide_replacement"]["marker"] == "「"
    assert prepared.data["guide_replacement"]["future_key"] == 6
    assert existing == {
        "future_root": {"keep": True},
        "style": {"future_style": 1},
        "new_project_defaults": {
            "future_default": 2,
            "layout_assignment": {"mode": "all", "layout_name": "3 行布局"},
        },
        "output": {"future_output": 3},
    }


def test_style_timing_nested_view_preserves_flat_and_project_compatibility():
    style = Style(
        line_lead_in_ms=1800,
        section_gap_ms=4000,
        entry_anim="fade",
        exit_anim="slide_out",
    )

    timing = style.timing
    assert isinstance(timing, StyleTimingConfig)
    assert timing.line_lead_in_ms == style.line_lead_in_ms
    assert timing.entry_anim == style.entry_anim

    updated = style.with_timing(
        replace(timing, section_gap_ms=5200),
        entry_lead_ms=450,
    )
    assert updated.section_gap_ms == 5200
    assert updated.entry_lead_ms == 450
    assert updated.font_size_px == style.font_size_px

    payload = style_to_dict(updated)
    assert "timing" not in payload
    assert payload["section_gap_ms"] == 5200
    restored = style_from_dict(payload)
    assert restored.timing == updated.timing
    with pytest.raises(TypeError, match="unsupported timing field"):
        style.with_timing(font_size_px=123)


def test_lyrics_layout_space_width_percent_roundtrip_and_legacy_default():
    """布局级空格宽度序列化往返；旧工程缺键时为 None（继承全局）。"""
    layout = subtitle_models.LyricsLayout(name="布局", space_width_percent=55)

    payload = subtitle_models.lyrics_layout_to_dict(layout)
    assert payload["space_width_percent"] == 55
    restored = subtitle_models.lyrics_layout_from_dict(payload)
    assert restored.space_width_percent == 55

    legacy = {key: value for key, value in payload.items() if key != "space_width_percent"}
    legacy_layout = subtitle_models.lyrics_layout_from_dict(legacy)
    assert legacy_layout.space_width_percent is None


def test_migrate_spacing_bindings_most_used_space_width_to_used_layouts():
    """旧工程迁移：频率最高的空格宽度绑定到使用过的布局，方案槽位丢弃。"""
    style = Style(
        space_width_percent=20,
        letter_spacing_px=7,
        layouts=[
            subtitle_models.LyricsLayout(
                name="A", layout_id="a", line_alignments=["left"]
            ),
            subtitle_models.LyricsLayout(
                name="B",
                layout_id="b",
                line_alignments=["left"],
                letter_spacing_px=11,
            ),
        ],
        title_overlays=[TitleOverlay(enabled=True)],
        custom_style_schemes={"标题": SubtitleStyleScheme(space_width_percent=80)},
        singer_style_overrides={1: SubtitleStyleScheme(space_width_percent=40)},
    )
    lines = [
        TimingLine(
            chars=[TimingChar("あ", 0)], end_ms=500, singer_id=1, layout_index=2
        ),
        TimingLine(chars=[TimingChar("い", 100)], end_ms=600),
        TimingLine(chars=[TimingChar("う", 200)], end_ms=700),
    ]

    migrated = subtitle_models.migrate_spacing_bindings_to_used_layouts(style, lines)

    # 频率：全局 20 覆盖 2 行，歌手覆盖 40 覆盖 1 行 → V=20
    assert migrated.space_width_percent == 20
    # 标题默认引用布局 1（"A"），行 0 引用布局 2（"B"）→ 都算使用过
    assert migrated.layouts[0].space_width_percent == 20
    assert migrated.layouts[0].letter_spacing_px == 7  # None → 物化全局值
    assert migrated.layouts[1].space_width_percent == 20
    assert migrated.layouts[1].letter_spacing_px == 11  # 显式值保留
    # 方案与歌手覆盖的空格宽度槽位全部丢弃
    assert migrated.custom_style_schemes["标题"].space_width_percent is None
    assert migrated.singer_style_overrides[1].space_width_percent is None

    # 迁移幂等：重复执行结果不变
    again = subtitle_models.migrate_spacing_bindings_to_used_layouts(migrated, lines)
    assert again == migrated


def test_migrate_spacing_bindings_singer_majority_wins_over_global():
    """歌手覆盖值覆盖多数行时，迁移取歌手值（保持迁移前的主视觉）。"""
    style = Style(
        space_width_percent=20,
        singer_style_overrides={2: SubtitleStyleScheme(space_width_percent=60)},
    )
    lines = [
        TimingLine(chars=[TimingChar("あ", 0)], end_ms=500, singer_id=2),
        TimingLine(chars=[TimingChar("い", 100)], end_ms=600, singer_id=2),
        TimingLine(chars=[TimingChar("う", 200)], end_ms=700),
    ]

    migrated = subtitle_models.migrate_spacing_bindings_to_used_layouts(style, lines)

    assert migrated.space_width_percent == 60
    assert migrated.singer_style_overrides[2].space_width_percent is None


def test_migrate_spacing_bindings_without_lines_falls_back_to_global():
    """无轨道且无标题（缺字幕源的旧工程）时：仅默认布局绑定，不崩溃。"""
    style = Style(
        space_width_percent=30,
        letter_spacing_px=5,
        layouts=[
            subtitle_models.LyricsLayout(name="A", layout_id="a", line_alignments=["left"])
        ],
        custom_style_schemes={"标题": SubtitleStyleScheme(space_width_percent=80)},
        # 新版默认恒有一条（禁用）标题条目；显式删光才能表达「无标题」
        title_overlays=[],
    )

    migrated = subtitle_models.migrate_spacing_bindings_to_used_layouts(style, [])

    assert migrated.space_width_percent == 30
    # 没有任何行引用且无标题 → 布局保持继承（None → 全局 30）
    assert migrated.layouts[0].space_width_percent is None
    assert migrated.layouts[0].letter_spacing_px is None
    assert migrated.custom_style_schemes["标题"].space_width_percent is None


def test_style_default_layout_view_preserves_flat_project_compatibility():
    style = Style(
        line_y_position="top",
        line_y_margin_px=64,
        letter_spacing_px=7,
    )

    layout = style.default_layout
    assert isinstance(layout, subtitle_models.LyricsLayout)
    assert layout.layout_id == "default"
    assert layout.line_y_position == style.line_y_position
    assert layout.letter_spacing_px == style.letter_spacing_px

    updated = style.with_default_layout(
        replace(layout, line_y_margin_px=96, letter_spacing_px=11)
    )
    assert updated.line_y_margin_px == 96
    assert updated.letter_spacing_px == 11
    assert updated.font_size_px == style.font_size_px

    inherited = style.with_default_layout(
        subtitle_models.LyricsLayout(letter_spacing_px=None)
    )
    assert inherited.letter_spacing_px == 7
    payload = style_to_dict(updated)
    assert "default_layout" not in payload
    assert payload["line_y_margin_px"] == 96
    assert style_from_dict(payload).default_layout == updated.default_layout
    with pytest.raises(TypeError, match="unsupported layout field"):
        style.with_default_layout(font_size_px=123)


def test_style_appearance_view_uses_scheme_without_changing_project_schema():
    style = Style(
        font_family="测试字体",
        font_size_px=88,
        fill_color="#123456",
        ruby_font_size_px=40,
        font_family_latin="Latin Font",
    )

    appearance = style.appearance
    assert isinstance(appearance, SubtitleStyleScheme)
    assert appearance.font_family == style.font_family
    assert appearance.fill_color == style.fill_color
    assert "line_y_margin_px" not in STYLE_APPEARANCE_FIELDS

    updated = style.with_appearance(
        replace(
            appearance,
            font_size_px=96,
            fill_color="#654321",
            ruby_font_size_px=44,
        ),
        font_family_latin=None,
    )
    assert updated.font_size_px == 96
    assert updated.fill_color == "#654321"
    assert updated.ruby_font_size_px == 44
    assert updated.font_family_latin is None
    assert updated.line_y_margin_px == style.line_y_margin_px

    payload = style_to_dict(updated)
    assert "appearance" not in payload
    assert payload["fill_color"] == "#654321"
    restored = style_from_dict(payload)
    assert restored.font_size_px == updated.font_size_px
    assert restored.fill_color == updated.fill_color
    assert restored.ruby_font_size_px == updated.ruby_font_size_px
    with pytest.raises(TypeError, match="unsupported appearance field"):
        style.with_appearance(line_y_margin_px=123)


def test_inter_page_overlap_setting_defaults_off_and_round_trips():
    assert style_from_dict({}).allow_inter_page_line_overlap is False

    payload = style_to_dict(Style(allow_inter_page_line_overlap=True))

    assert payload["allow_inter_page_line_overlap"] is True
    assert style_from_dict(payload).allow_inter_page_line_overlap is True


@pytest.mark.parametrize("option", ["include_ruby_in_line_width", "include_band_in_line_width"])
def test_line_width_defaults_off_and_reopens_explicit_choice(tmp_path, option):
    from krok_helper.subtitle_render.project.load import ProjectLoadPlan

    path = tmp_path / "line-width.yurika"
    assert getattr(Style(), option) is False
    for source_style, expected in (({}, False), ({option: True}, True)):
        save_render_project(path, {"style": source_style})
        restored = ProjectLoadPlan.from_data(load_render_project(path)).style
        assert getattr(restored, option) is expected
        assert style_to_dict(restored)[option] is expected


def test_ruby_horizontal_gradient_alignment_setting_round_trips():
    style = Style(
        ruby_horizontal_gradient_with_main=False,
        custom_style_schemes={
            "主唱": SubtitleStyleScheme(
                ruby_horizontal_gradient_with_main=False
            )
        },
    )

    restored = style_from_dict(style_to_dict(style))

    assert restored.ruby_horizontal_gradient_with_main is False
    assert (
        restored.custom_style_schemes["主唱"].ruby_horizontal_gradient_with_main
        is False
    )
    assert style_from_dict({}).ruby_horizontal_gradient_with_main is True


def test_background_payload_round_trip(tmp_path):
    image = tmp_path / "background.png"
    payload = background_payload(
        kind="image", path=image, color="#102030", source_fps=24, video_offset_ms=125
    )
    path = tmp_path / "background.yurika"
    save_render_project(path, {"background": payload})

    assert load_render_project(path)["background"] == {
        "kind": "image",
        "path": str(image),
        "color": "#102030",
        "source_fps": 24,
        "sequence_start_number": 0,
        "video_offset_ms": 125,
        "image_fit": "cover",
    }


@pytest.mark.parametrize("source_fps", [0.5, 23.976, float(Fraction(1, 30))])
def test_background_payload_round_trip_keeps_fractional_fps(tmp_path, source_fps):
    image = tmp_path / "frames" / "frame_%04d.png"
    payload = background_payload(kind="image_sequence", path=image, source_fps=source_fps)
    path = tmp_path / "background.yurika"
    save_render_project(path, {"background": payload})

    assert load_render_project(path)["background"]["source_fps"] == source_fps


def test_background_payload_falls_back_for_invalid_fps():
    payload = background_payload(kind="image_sequence", source_fps="not-a-number")

    assert payload["source_fps"] == 60


def test_background_payload_falls_back_for_zero_fps():
    # 旧 payload 里 0 是 falsy「未设置」，保存时回退默认而不是写出 0。
    payload = background_payload(kind="image_sequence", source_fps=0)

    assert payload["source_fps"] == 60


def test_load_render_project_rejects_bad_json(tmp_path):
    path = tmp_path / "bad.yurika"
    path.write_text("not json {", encoding="utf-8")
    with pytest.raises(ValueError):
        load_render_project(path)


def test_atomic_project_save_preserves_previous_file_on_replace_failure(
    monkeypatch, tmp_path
):
    path = tmp_path / "atomic.yurika"
    save_render_project(path, {"value": "old"})
    monkeypatch.setattr(
        project_store_module.os,
        "replace",
        lambda *_args: (_ for _ in ()).throw(OSError("replace failed")),
    )

    with pytest.raises(OSError, match="replace failed"):
        save_render_project(path, {"value": "new"})

    assert load_render_project(path)["value"] == "old"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_project_file_revision_detects_content_change_with_same_mtime(tmp_path):
    path = tmp_path / "revision.yurika"
    path.write_text("AAAA", encoding="utf-8")
    original = inspect_project_file(path)

    path.write_text("BBBB", encoding="utf-8")
    os.utime(path, ns=(original.mtime_ns, original.mtime_ns))
    changed = inspect_project_file(path)

    assert changed.mtime_ns == original.mtime_ns
    assert changed.size == original.size
    assert changed.sha256 != original.sha256


def test_manual_project_backups_rotate_to_configured_count(tmp_path):
    project = tmp_path / "song.yurika"
    backup_root = tmp_path / "backups"
    for version in range(4):
        save_render_project(project, {"version": version})
        backup_project_file(project, backup_root, max_count=2)

    backups = list(backup_root.rglob("*.manual-backup.yurika"))
    assert len(backups) == 2
    assert {load_render_project(path)["version"] for path in backups} == {2, 3}


def test_backup_paths_stay_short_for_long_project_names(monkeypatch, tmp_path):
    """工程名很长时，备份目录、文件名和写入用的临时文件仍放得进 260 个字符。"""
    written: list[str] = []
    real_replace = os.replace

    def spy(source, destination):
        written.extend((str(source), str(destination)))
        real_replace(source, destination)

    project = tmp_path / f"{'长' * 80}.yurika"
    save_render_project(project, {"version": 1})
    root = tmp_path / "backups"
    monkeypatch.setattr(project_store_module.os, "replace", spy)

    manual = backup_project_file(project, root, max_count=2)
    discarded = save_discarded_project_backup(root, {}, source_project_path=project)

    assert manual.is_file() and discarded.is_file()
    assert len(written) == 4
    # %APPDATA% 下的备份根目录约 66 字符（用户名 4 字），给更长的用户名留出余量。
    assert max(len(path) - len(str(root)) for path in written) <= 150


def test_backups_under_the_full_project_name_keep_rotating(tmp_path):
    """旧版本按完整工程名建的备份目录改名沿用，旧备份继续参与轮换。"""
    project = tmp_path / f"{'长' * 40}.yurika"
    root = tmp_path / "backups"
    directory = project_store_module.project_backup_directory(root, project)
    previous = root / f"{project.stem}-{directory.name.rpartition('-')[2]}"
    previous.mkdir(parents=True)
    old = previous / f"{project.stem}.1.manual-backup.yurika"
    save_render_project(old, {"version": 0})
    os.utime(old, (1, 1))

    save_render_project(project, {"version": 1})
    backup_project_file(project, root, max_count=2)
    assert not previous.exists()
    assert {load_render_project(path)["version"] for path in directory.iterdir()} == {0, 1}

    save_render_project(project, {"version": 2})
    backup_project_file(project, root, max_count=2)
    assert {load_render_project(path)["version"] for path in directory.iterdir()} == {1, 2}


def test_discarded_backup_is_labelled_with_source_and_retention(tmp_path):
    source = tmp_path / "song.yurika"
    backup = save_discarded_project_backup(
        tmp_path / "backups",
        {"value": "unsaved"},
        source_project_path=source,
        retention_days=7,
    )

    restored = load_render_project(backup)
    assert ".discarded-backup.yurika" in backup.name
    assert restored["value"] == "unsaved"
    assert restored["backup"]["kind"] == "discarded_changes"
    assert restored["backup"]["source_project_path"] == str(source)
    assert restored["backup"]["retention_days"] == 7


def test_discard_unsaved_creates_emergency_backup_before_clearing_dirty(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "discard-me.yurika"
    win._style = Style(font_size_px=88)
    win._mark_project_dirty()

    win.discard_unsaved()

    backups = list((tmp_path / "settings" / "subtitle_render_backups").rglob(
        "*.discarded-backup.yurika"
    ))
    assert len(backups) == 1
    assert load_render_project(backups[0])["style"]["font_size_px"] == 88
    assert win.has_unsaved_changes() is False


def test_recovery_writer_rejects_an_older_snapshot(tmp_path):
    path = tmp_path / "song.yurika.recovery"
    newer = {
        "value": "newer",
        "recovery": {
            "created_at_unix": 2.0,
            "snapshot_id": 2,
            "source_project_path": None,
        },
    }
    older = {
        "value": "older",
        "recovery": {
            "created_at_unix": 1.0,
            "snapshot_id": 1,
            "source_project_path": None,
        },
    }

    assert save_recovery_project(path, newer) is True
    assert save_recovery_project(path, older) is False
    assert load_render_project(path)["value"] == "newer"


def test_recovery_invalidation_blocks_inflight_old_snapshot(tmp_path):
    path = tmp_path / "discarded.yurika.recovery"
    invalidate_recovery_project(path, snapshot_floor=10)

    written = save_recovery_project(
        path,
        {
            "recovery": {
                "created_at_unix": 1.0,
                "snapshot_id": 9,
                "source_project_path": None,
            }
        },
    )

    assert written is False
    assert not path.exists()


def test_recovery_scan_separates_valid_stale_and_invalid_files(tmp_path):
    root = tmp_path / "recovery"
    source = tmp_path / "saved.yurika"
    stale = root / "saved.yurika.stale.recovery"
    valid = root / "untitled.yurika.recovery"
    invalid = root / "broken.yurika.recovery"
    save_recovery_project(
        stale,
        {
            "recovery": {
                "created_at_unix": 1.0,
                "snapshot_id": 1,
                "source_project_path": str(source),
            }
        },
    )
    save_render_project(source, {"saved": True})
    save_recovery_project(
        valid,
        {
            "recovery": {
                "created_at_unix": 2.0,
                "snapshot_id": 2,
                "source_project_path": None,
            }
        },
    )
    invalid.write_text("broken", encoding="utf-8")

    candidates, invalid_files, stale_files = scan_recovery_projects(root)

    assert [candidate.path for candidate in candidates] == [valid]
    assert invalid_files == [invalid]
    assert stale_files == [stale]


def test_project_bar_present_in_both_modes(qapp, monkeypatch):
    # 项目命令栏与快捷键在 standalone 与嵌入模式下都提供。
    standalone = _make_window(qapp, monkeypatch)
    assert standalone._project_bar is not None
    assert hasattr(standalone, "_project_shortcuts")

    embedded = mw.SubtitleRenderWindow(embedded=True)
    assert embedded._project_bar is not None
    assert hasattr(embedded, "_project_shortcuts")


def test_recent_projects_refreshes_only_its_submenu(qapp, monkeypatch, tmp_path):
    project = tmp_path / "recent.yurika"
    save_render_project(project, {})
    win = _make_window(qapp, monkeypatch)
    file_menu = win._file_menu_btn.menu()
    recent_menu = win._recent_projects_menu
    project_bar = win._project_bar

    win._record_recent_project(project)

    assert win._file_menu_btn.menu() is file_menu
    assert win._recent_projects_menu is recent_menu
    assert win._project_bar is project_bar
    assert win._recent_project_paths == [str(project.absolute())]
    assert recent_menu.actions()[0].toolTip() == str(project.absolute())

    rebuilds = []
    monkeypatch.setattr(
        win,
        "_rebuild_recent_projects_menu",
        lambda: rebuilds.append("recent-menu"),
    )
    win._set_recent_projects(list(win._recent_project_paths))
    assert rebuilds == []
    win._set_recent_projects([])
    assert rebuilds == ["recent-menu"]


def test_recent_projects_keep_offline_entries_until_cleared(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    valid = tmp_path / "valid.yurika"
    missing = tmp_path / "missing.yurika"
    foreign = tmp_path / "import.n3proj"
    save_render_project(valid, {})
    foreign.write_text("not a native project", encoding="utf-8")

    settings = mw.load_app_settings()
    settings.subtitle_render = {
        "recent_projects": [str(missing), str(foreign), str(valid), str(valid)]
    }
    mw.save_app_settings(settings, merge_module_namespaces=False)

    probes = []
    original_stat = Path.stat

    def device_offline(path, *args, **kwargs):
        if path == missing:
            probes.append(path)
            raise OSError(0, "device unavailable", str(path), 433)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", device_offline)
    win = _make_window(qapp, monkeypatch)
    history = [str(missing), str(valid)]
    assert win._recent_project_paths == history
    assert mw.load_app_settings().subtitle_render["recent_projects"] == history
    assert probes == []

    warnings = []
    monkeypatch.setattr(mw, "fluent_warning", lambda *args: warnings.append(args))
    monkeypatch.setattr(
        win, "_confirm_discard_changes", lambda: pytest.fail("premature discard prompt")
    )
    win._open_recent_project(str(missing))
    assert probes == [missing]
    assert len(warnings) == 1
    assert str(missing) in warnings[0][2]
    assert "device unavailable" in warnings[0][2]
    assert win._recent_project_paths == history
    assert mw.load_app_settings().subtitle_render["recent_projects"] == history

    win._clear_recent_projects()
    assert win._recent_project_paths == []
    assert mw.load_app_settings().subtitle_render["recent_projects"] == []


def test_successful_open_records_recent_project(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    project = tmp_path / "opened.yurika"
    save_render_project(project, {})

    assert win._open_project_path(project, confirm_discard=False)
    assert win._recent_project_paths[0] == str(project.absolute())

    n3_project = tmp_path / "imported.n3proj"
    monkeypatch.setattr(
        win,
        "_import_n3_project_path",
        lambda path, confirm_discard=True: True,
    )
    assert win._open_project_path(n3_project, confirm_discard=False)
    assert str(n3_project.absolute()) not in win._recent_project_paths


def test_save_and_save_as_record_recent_project(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)

    # 新项目首次保存（保存/另存为共用 _write_project）即进入最近列表
    first = tmp_path / "song.yurika"
    assert win._write_project(first) is True
    assert win._recent_project_paths[0] == str(first.absolute())

    # 另存为新路径：新路径置顶，旧路径保留
    second = tmp_path / "song-renamed.yurika"
    assert win._write_project(second) is True
    assert win._recent_project_paths[0] == str(second.absolute())
    assert str(first.absolute()) in win._recent_project_paths

    # 保存失败（父路径是个文件）不得记录
    blocker = tmp_path / "blocker"
    blocker.write_text("占位", encoding="utf-8")
    broken = blocker / "broken.yurika"
    assert win._write_project(broken) is False
    assert str(broken.absolute()) not in win._recent_project_paths


def test_window_save_new_open_round_trip(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    default_font_size = win._app_default_style.font_size_px

    # 改样式 → 标脏
    win._style = Style(font_size_px=88, title_overlays=[TitleOverlay(enabled=True)])
    win._property_panel.set_style(win._style)
    win._export_crf_spin.setValue(23)
    win._mark_project_dirty()
    assert win._project_dirty is True

    # 保存
    path = tmp_path / "song.yurika"
    assert win._write_project(path) is True
    assert win._project_dirty is False
    assert win._project_path == path

    # 新建重置为默认
    win._new_project()
    assert win._style.font_size_px == default_font_size
    assert win._project_path is None
    assert win._project_dirty is False

    # 打开恢复
    data = load_render_project(path)
    win._apply_project_data(data)
    assert win._style.font_size_px == 88
    assert win._style.title_overlays and win._style.title_overlays[0].enabled
    assert win._export_crf_spin.value() == 23
    # 加载过程中不应把项目标脏
    assert win._project_dirty is False


def test_window_open_edit_save_preserves_future_project_fields(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    future_style = style_to_dict(
        Style(
            font_size_px=87,
            layouts=[subtitle_models.LyricsLayout(name="未来布局", layout_id="future")],
            custom_style_schemes={
                "主唱": SubtitleStyleScheme(fill_color="#123456")
            },
            title_overlays=[TitleOverlay(enabled=True)],
        )
    )
    future_style["future_style"] = {"version": 2}
    future_style["title_overlays"][0]["future_title"] = True
    future_style["custom_style_schemes"]["主唱"]["future_scheme"] = 7
    future_style["layouts"][0]["future_layout"] = "keep"
    win._apply_project_data(
        {
            "schema_version": 99,
            "future_section": {"mode": "new"},
            "style": future_style,
            "screen": {
                "width": 1280,
                "height": 720,
                "fps": 60,
                "par": "1:1",
                "future_screen": "keep",
            },
            "output": {"crf": 21, "future_output": [1, 2]},
            "background": {
                "kind": "solid",
                "color": "#010203",
                "future_background": True,
            },
        }
    )
    win._style = replace(win._style, font_size_px=91)

    path = tmp_path / "future.yurika"
    assert win._write_project(path) is True
    saved = load_render_project(path)

    assert saved["schema_version"] == PROJECT_SCHEMA_VERSION
    assert saved["future_section"] == {"mode": "new"}
    assert saved["style"]["font_size_px"] == 91
    assert saved["style"]["future_style"] == {"version": 2}
    assert saved["style"]["title_overlays"][0]["future_title"] is True
    assert saved["style"]["custom_style_schemes"]["主唱"]["future_scheme"] == 7
    assert saved["style"]["layouts"][0]["future_layout"] == "keep"
    assert saved["screen"]["future_screen"] == "keep"
    assert saved["output"]["future_output"] == [1, 2]
    assert saved["background"]["future_background"] is True

    win._new_project()
    assert "future_section" not in win._current_project_data()


def test_new_project_reuses_last_export_settings_and_keeps_fixed_directory(
    qapp, monkeypatch, tmp_path
):
    from krok_helper.subtitle_render.engine.export.encoder_select import (
        ENCODER_NVENC,
    )

    win = _make_window(qapp, monkeypatch)
    fixed_dir = tmp_path / "fixed-exports"
    win._set_export_directory_settings(
        mw.EXPORT_DIR_CUSTOM,
        str(fixed_dir),
        persist=False,
    )
    win._export_name_edit.setText("旧项目输出")
    win._export_encoder_combo.setCurrentIndex(
        win._export_encoder_combo.findData(ENCODER_NVENC)
    )
    win._export_codec_combo.setCurrentIndex(
        win._export_codec_combo.findData(mw.CODEC_HEVC)
    )
    win._export_preset_combo.setCurrentIndex(
        win._export_preset_combo.findData("slow")
    )
    win._export_crf_spin.setValue(27)
    win._export_parallelism_spin.setValue(8)
    win._project_dirty = False

    win._new_project()

    assert win._export_dir_mode == mw.EXPORT_DIR_CUSTOM
    assert win._export_custom_dir == str(fixed_dir)
    assert win._export_dir_edit.text() == str(fixed_dir)
    assert win._export_name_edit.text() == "subtitle_render_yurika出力"
    assert win._export_auto_name == "subtitle_render_yurika出力"
    assert win._export_encoder_combo.currentData() == ENCODER_NVENC
    assert win._export_codec_combo.currentData() == mw.CODEC_HEVC
    assert win._export_preset_combo.currentData() == "slow"
    assert win._export_crf_spin.value() == 27
    assert win._export_parallelism_spin.value() == 8
    assert (win._export_width_spin.value(), win._export_height_spin.value()) == (
        1920,
        1080,
    )
    assert win._export_fps_value() == 60
    assert win._project_dirty is False


@pytest.mark.parametrize("action", ["new", "open"])
def test_project_switch_clears_previous_export_frame_progress_and_status(
    qapp, monkeypatch, tmp_path, action
):
    from PyQt6.QtGui import QImage

    win = _make_window(qapp, monkeypatch)
    frame = QImage(32, 18, QImage.Format.Format_RGB32)
    frame.fill(0xFF336699)
    win._export_monitor_view.set_frame(frame)
    preview_dir = tmp_path / "old-export-preview"
    preview_dir.mkdir()
    win._export_preview_dir = preview_dir
    win._export_preview_file = preview_dir / "frame.png"
    win._export_progress.setRange(0, 400)
    win._export_progress.setValue(37)
    win._finish_render_cancelled("cancelled")
    assert win._export_status_label.text() == "导出已停止，未完成文件已清理。"
    assert win._export_eta_label.text() == "已停止"
    win._project_dirty = False

    if action == "new":
        assert win._new_project()
    else:
        project = tmp_path / "other.yurika"
        save_render_project(project, {})
        assert win._open_project_path(project, confirm_discard=False)

    assert win._export_monitor_view._frame is None
    assert win._export_monitor_view.text() == "准备开始导出"
    assert (win._export_progress.minimum(), win._export_progress.maximum()) == (0, 1)
    assert win._export_progress.value() == 0
    assert not win._export_progress.isPaused()
    assert not win._export_progress.isError()
    assert win._export_status_label.text() == ""
    assert win._export_eta_label.text() == ""
    assert win._export_preview_file is None
    assert not preview_dir.exists()


def test_new_project_clears_old_source_video_export_directory(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    old_video = tmp_path / "old-project" / "source.mp4"
    win._video_path = old_video
    win._set_export_directory_settings(
        mw.EXPORT_DIR_SOURCE_VIDEO,
        "",
        persist=False,
    )
    assert win._export_dir_edit.text() == str(old_video.parent)
    win._project_dirty = False

    win._new_project()

    assert win._export_dir_mode == mw.EXPORT_DIR_SOURCE_VIDEO
    assert win._export_dir_edit.text() == str(Path.cwd())
    assert win._export_name_edit.text() == "subtitle_render_yurika出力"


def test_export_location_dialog_offers_source_and_custom_modes(qapp, tmp_path):
    dialog = mw._ExportLocationDialog(
        mw.EXPORT_DIR_SOURCE_VIDEO,
        "",
        tmp_path,
    )
    assert dialog.source_radio.text() == "保存在字幕视频所在目录"
    assert dialog.custom_radio.text() == "保存在指定目录"
    assert dialog.source_radio.isChecked()
    assert not dialog.directory_edit.isEnabled()

    dialog.custom_radio.setChecked(True)
    assert dialog.directory_edit.isEnabled()
    assert not dialog.ok_button.isEnabled()
    dialog.directory_edit.setText(str(tmp_path / "exports"))
    dialog._sync_controls()
    assert dialog.ok_button.isEnabled()
    assert dialog.selection() == (mw.EXPORT_DIR_CUSTOM, str(tmp_path / "exports"))


def test_export_location_preference_persists_and_overrides_project_path(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    custom_dir = tmp_path / "exports"
    win = _make_window(qapp, monkeypatch)
    assert (
        win._export_location_settings_button.toolTip()
        == "导出视频位置与默认文件名设置"
    )

    win._set_export_directory_settings(
        mw.EXPORT_DIR_CUSTOM,
        str(custom_dir),
        persist=True,
    )
    assert win._export_dir_edit.text() == str(custom_dir)
    win._apply_output_settings(
        {"output_path": str(tmp_path / "old-project" / "旧文件名.mp4")}
    )
    assert win._export_dir_edit.text() == str(custom_dir)
    assert win._export_name_edit.text() == "旧文件名"

    win._preference_save_runtime.drain()
    restored = _make_window(qapp, monkeypatch)
    assert restored._export_dir_mode == mw.EXPORT_DIR_CUSTOM
    assert restored._export_custom_dir == str(custom_dir)
    assert restored._export_dir_edit.text() == str(custom_dir)

    source_video = tmp_path / "video" / "background.mp4"
    restored._video_path = source_video
    restored._set_export_directory_settings(
        mw.EXPORT_DIR_SOURCE_VIDEO,
        str(custom_dir),
        persist=False,
    )
    assert restored._export_dir_edit.text() == str(source_video.parent)


@pytest.fixture(params=["page", "enlarged"])
def title_text_editor(request, qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    panel = win._property_panel
    title = TitleOverlay(enabled=True, text_template="旧标题")
    win._style = replace(win._style, title_overlays=[title])
    panel.set_style(win._style)
    win._preview_panel.set_style(win._style)
    editor = panel._title_board
    if request.param == "enlarged":
        editor.enlarge.click()
        editor = panel._title_editor
    yield win, editor.content.text
    if panel._title_editor is not None:
        panel._title_editor.close()


def test_title_typing_updates_preview_and_saved_project_after_pause(title_text_editor, tmp_path, qtbot):
    win, text = title_text_editor
    edited = QSignalSpy(win._property_panel._title_board.edited)
    preview = win._preview_panel.canvas._subtitle_item
    text.setPlainText("新")
    text.setPlainText("新标题")
    assert len(edited) == 0
    # 只等预览收到新文字，不移开焦点或手动提交。
    qtbot.waitUntil(lambda: preview._style.title_overlays[0].text_template == "新标题")
    assert len(edited) == 1 and win.has_unsaved_changes()

    path = tmp_path / "title.yurika"
    assert win._write_project(path)
    assert load_render_project(path)["style"]["title_overlays"][0]["text_template"] == "新标题"
    text.editingFinished.emit()
    assert len(edited) == 1 and not win.has_unsaved_changes()
    win._undo_edit()
    assert text.toPlainText() == "旧标题"


def test_saving_before_title_typing_timeout_includes_latest_text(title_text_editor, tmp_path):
    win, text = title_text_editor
    path = tmp_path / "quick-save.yurika"
    assert win._write_project(path)
    text.setPlainText("立即保存")
    editor = win._property_panel._title_editor
    if editor is None:
        assert win.trigger_save()
    else:
        editor.projectSaveRequested.emit()
    assert load_render_project(path)["style"]["title_overlays"][0]["text_template"] == "立即保存"
    assert win._saved_revision == win._project_revision
    assert not win.has_unsaved_changes()


def test_manual_refresh_before_title_typing_timeout_uses_latest_text(title_text_editor):
    win, text = title_text_editor
    win._preview_panel.set_track(_mixed_track())
    win._preview_window.set_live_preview(False)
    text.setPlainText("手动刷新")
    editor = win._property_panel._title_editor
    if editor is None:
        win._preview_window.refresh_preview()
    else:
        editor.previewRefreshRequested.emit()
    canvas = win._preview_panel.canvas
    assert canvas._subtitle_item._style.title_overlays[0].text_template == "手动刷新"
    assert not canvas.preview_pending and not win._preview_window.live_preview()


def test_title_text_is_isolated_between_yurika_projects(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    first_path = tmp_path / "first.yurika"
    second_path = tmp_path / "second.yurika"

    first_style = replace(
        win._style,
        title_overlays=[TitleOverlay(enabled=True, text_template="第一个项目")],
    )
    win._style = first_style
    win._property_panel.set_style(first_style)
    assert win._write_project(first_path) is True

    second_style = replace(
        win._style,
        title_overlays=[TitleOverlay(enabled=True, text_template="第二个项目")],
    )
    win._style = second_style
    win._property_panel.set_style(second_style)
    assert win._write_project(second_path) is True

    win._apply_project_data(load_render_project(first_path))
    assert win._style.title_overlays
    assert win._style.title_overlays[0].text_template == "第一个项目"

    win._apply_project_data(load_render_project(second_path))
    assert win._style.title_overlays
    assert win._style.title_overlays[0].text_template == "第二个项目"


def test_open_project_clears_previous_media_before_applying_snapshot(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(lines=[TimingLine()])
    win._subtitle_path = tmp_path / "old.lrc"
    win._video_path = tmp_path / "old.mp4"
    win._audio_path = tmp_path / "old.wav"
    win._background_source = BackgroundSource(
        kind="video", path=str(tmp_path / "old.mp4")
    )
    win._extra_sources = [
        mw.ExtraSubtitleSource(
            name="旧副字幕",
            path=tmp_path / "old-extra.lrc",
            track=TimingTrack(lines=[TimingLine()]),
        )
    ]

    project_path = tmp_path / "clean.yurika"
    save_render_project(project_path, {"style": style_to_dict(Style())})
    monkeypatch.setattr(
        mw.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(project_path), ""),
    )

    win._open_project()

    assert win._timing_track is None
    assert win._subtitle_path is None
    assert win._video_path is None
    assert win._audio_path is None
    assert win._background_source is None
    assert win._extra_sources == []


@pytest.mark.parametrize(
    "panel_name",
    ["_lyrics_panel", "_preview_panel", "_video_settings_panel"],
)
def test_yurika_is_accepted_by_both_drop_regions(
    qapp, monkeypatch, tmp_path, panel_name
):
    win = _make_window(qapp, monkeypatch)
    project_path = tmp_path / "drop.yurika"
    save_render_project(project_path, {"style": style_to_dict(Style())})

    assert getattr(win, panel_name).accepts(project_path) is True


@pytest.mark.parametrize(
    "panel_name",
    ["_lyrics_panel", "_preview_panel", "_video_settings_panel"],
)
def test_n3proj_is_accepted_by_all_drop_regions(
    qapp, monkeypatch, tmp_path, panel_name
):
    win = _make_window(qapp, monkeypatch)
    project_path = tmp_path / "drop.n3proj"
    project_path.write_bytes(b"fake")

    assert getattr(win, panel_name).accepts(project_path) is True


@pytest.mark.parametrize(
    "panel_name",
    ["_lyrics_panel", "_preview_panel", "_video_settings_panel"],
)
def test_dropped_yurika_opens_complete_project_like_file_menu(
    qapp, monkeypatch, tmp_path, panel_name
):
    win = _make_window(qapp, monkeypatch)
    project_path = tmp_path / f"{panel_name}.yurika"
    save_render_project(
        project_path,
        {"style": style_to_dict(Style(font_size_px=91))},
    )

    getattr(win, panel_name).pathDropped.emit(project_path)

    assert win._project_path == project_path
    assert win._style.font_size_px == 91
    assert win._project_dirty is False


@pytest.mark.parametrize(
    "panel_name",
    ["_lyrics_panel", "_preview_panel", "_video_settings_panel"],
)
def test_dropped_n3proj_imports_complete_project_like_file_menu(
    qapp, monkeypatch, tmp_path, panel_name
):
    win = _make_window(qapp, monkeypatch)
    project_path = tmp_path / f"{panel_name}.n3proj"
    project_path.write_bytes(b"fake")

    class Result:
        project_data = {"style": style_to_dict(Style(font_size_px=91))}
        warnings = []

    loaded_paths: list[Path] = []

    def fake_load(path, progress_cb=None):
        if progress_cb is not None:
            progress_cb(50, "测试进度")
        loaded_paths.append(path)
        return Result()

    monkeypatch.setattr(import_controller_module, "load_n3proj", fake_load)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    getattr(win, panel_name).pathDropped.emit(project_path)
    _wait_n3_import(win, qapp)

    assert loaded_paths == [project_path]
    assert win._project_path is None
    assert win._style.font_size_px == 91
    assert win._project_dirty is True


def test_n3_import_with_missing_lyrics_rebuilds_sug_end_to_end(
    qapp, monkeypatch, tmp_path
):
    """字幕文件丢失时 N3 导入重建 .sug；GUI 应用后轨道与行级数据完整落地。"""
    from krok_helper.subtitle_render.n3.project_import import load_n3proj
    from test_subtitle_render_n3proj_import import (
        _project_payload,
        _write_n3proj,
    )

    win = _make_window(qapp, monkeypatch)
    payload = _project_payload(tmp_path)
    payload["SourceInfo"]["SourceKind"] = 3
    payload["SourceInfo"]["BackgroundColor"] = {"Web16": "000000"}
    (tmp_path / "demo.lrc").unlink()

    result = load_n3proj(_write_n3proj(tmp_path, payload))
    sug = tmp_path / "demo_从N3重建.sug"
    assert sug.is_file()
    assert result.project_data["subtitle_path"] == str(sug)

    win._apply_project_data(result.project_data)

    assert win._subtitle_path == sug
    track = win._timing_track
    assert track is not None
    # Kind2 不产生空行（N3 实测 LRC 0 空行），分页语义走 break payload
    assert [line.is_blank for line in track.lines] == [False, False]
    # 行级数据按 N3 记录恢复：分页 / 布局 / 逐字配色 / 逐字起点
    assert track.lines[1].break_before == "page"
    assert track.lines[0].layout_index == 1
    assert [char.role_label for char in track.lines[0].chars] == [
        "標準配色",
        "青配色",
    ]
    assert [char.start_ms for char in track.lines[0].chars] == [1000, 2000]
    assert track.lines[0].end_ms == 3000


def test_dropped_yurika_respects_unsaved_changes_confirmation(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    current_path = tmp_path / "current.yurika"
    dropped_path = tmp_path / "dropped.yurika"
    save_render_project(
        dropped_path,
        {"style": style_to_dict(Style(font_size_px=91))},
    )
    win._project_path = current_path
    win._style = Style(font_size_px=77)
    win._project_dirty = True
    monkeypatch.setattr(win, "_confirm_discard_changes", lambda: False)

    win._lyrics_panel.pathDropped.emit(dropped_path)

    assert win._project_path == current_path
    assert win._style.font_size_px == 77
    assert win._project_dirty is True


def test_dropped_n3proj_respects_unsaved_changes_confirmation(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    project_path = tmp_path / "dropped.n3proj"
    project_path.write_bytes(b"fake")
    win._style = Style(font_size_px=77)
    win._project_dirty = True
    monkeypatch.setattr(win, "_confirm_discard_changes", lambda: False)
    load_calls: list[Path] = []
    monkeypatch.setattr(
        import_controller_module,
        "load_n3proj",
        lambda path: load_calls.append(path),
    )

    win._lyrics_panel.pathDropped.emit(project_path)

    assert load_calls == []
    assert win._style.font_size_px == 77
    assert win._project_dirty is True


def test_open_project_summarizes_all_missing_resources_once(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    project_path = tmp_path / "missing-assets.yurika"
    main_subtitle = tmp_path / "missing-main.sug"
    background = tmp_path / "missing-background.mp4"
    audio = tmp_path / "missing-audio.flac"
    chorus = tmp_path / "missing-chorus.lrc"
    save_render_project(
        project_path,
        {
            "subtitle_path": str(main_subtitle),
            "audio_path": str(audio),
            "background": {
                "kind": "video",
                "path": str(background),
                "color": "#000000",
            },
            "extra_subtitle_sources": [
                {"name": "和声", "path": str(chorus)},
            ],
            "style": {},  # No explicit font dependencies in this missing-media fixture.
        },
    )
    monkeypatch.setattr(
        mw.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(project_path), ""),
    )
    warnings: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        mw,
        "fluent_warning",
        lambda *args, **kwargs: warnings.append((args, kwargs)),
    )

    win._open_project()

    assert len(warnings) == 1
    args, kwargs = warnings[0]
    assert args[1] == "项目已打开，但部分素材未找到"
    assert "主字幕" in args[2] and str(main_subtitle) in args[2]
    assert "背景视频" in args[2] and str(background) in args[2]
    assert "独立音频" in args[2] and str(audio) in args[2]
    assert "副字幕「和声」" in args[2] and str(chorus) in args[2]
    assert kwargs == {"copyable": True}


def test_open_project_lists_missing_fonts_and_keeps_their_names(
    qapp, monkeypatch, tmp_path
):
    """打开工程时遍历样式里的字体引用：缺失的保留原名，并一次列出用在哪些样式。"""
    from krok_helper.subtitle_render.domain.audio_visualizer import audio_visualizer_to_dict, new_visualizer_config

    win = _make_window(qapp, monkeypatch)
    installed = "Installed Gothic"
    catalog = type(mw.get_n3_font_catalog())(
        families=(installed,), aliases={installed.casefold(): installed}, authoritative=True,
    )
    monkeypatch.setattr(mw, "get_n3_font_catalog", lambda: catalog)
    style = replace(
        Style(),
        font_family="Missing Mincho",
        font_family_latin=installed,
        custom_style_schemes={"合唱": SubtitleStyleScheme(font_family=installed, ruby_font_family="Missing Mincho")},
        title_overlays=[TitleOverlay(name="曲名", font_family=installed, font_family_latin="Missing Latin")],
    )
    av = new_visualizer_config()
    title = replace(av.elements.title, scene_style={
        "font_family": "Missing Player", "font_family_latin": "Missing Latin", "paints": {},
    })
    av = replace(av, enabled=True, info_font="Missing Song", elements=replace(av.elements, title=title))
    project_path = tmp_path / "missing-fonts.yurika"
    save_render_project(
        project_path, {"style": style_to_dict(style), "audio_visualizer": audio_visualizer_to_dict(av)}
    )
    monkeypatch.setattr(mw.QFileDialog, "getOpenFileName", lambda *a, **k: (str(project_path), ""))
    warnings: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: warnings.append((a, k)))

    win._open_project()

    assert win._style.font_family == "Missing Mincho"
    assert win._style.title_overlays[0].font_family_latin == "Missing Latin"
    assert len(warnings) == 1
    args, kwargs = warnings[0]
    assert args[1] == "项目已打开，但部分字体未安装"
    assert "• 「Missing Mincho」" in args[2] and "• 「Missing Latin」" in args[2]
    assert "默认样式的主文字（日文）、角色「合唱」的注音（日文）" in args[2]
    assert "标题「曲名」的标题（英数）" in args[2]
    assert args[2].count("• 「Missing Latin」") == 1
    assert "播放器场景的标题（英数）" in args[2]
    assert "• 「Missing Player」" in args[2] and "播放器场景的标题（日文）" in args[2]
    assert "• 「Missing Song」" in args[2] and "音频可视化的歌曲信息" in args[2]
    assert installed not in args[2]
    assert kwargs == {"copyable": True}
    # 同一次打开只提示一次。
    win._report_missing_project_fonts()
    assert len(warnings) == 1


def test_missing_resource_scan_tolerates_invalid_image_sequence_metadata(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    pattern = tmp_path / "frame_%04d.png"

    missing = win._missing_project_resources(
        {
            "background": {
                "kind": "image_sequence",
                "path": str(pattern),
                "source_fps": "invalid",
                "sequence_start_number": "invalid",
            }
        }
    )

    assert missing == [("背景图片序列", pattern)]


@pytest.mark.parametrize(
    ("choice", "save_result", "expected", "save_calls"),
    [
        (0, True, True, 1),
        (0, False, False, 1),
        (1, True, True, 0),
        (2, True, False, 0),
        (-1, True, False, 0),
    ],
)
def test_unsaved_project_uses_fluent_save_discard_cancel_confirmation(
    qapp, monkeypatch, choice, save_result, expected, save_calls
):
    win = _make_window(qapp, monkeypatch)
    win._project_dirty = True
    captured: dict[str, object] = {}

    def fake_choice(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return choice

    calls: list[bool] = []
    monkeypatch.setattr(mw, "fluent_choice", fake_choice)
    monkeypatch.setattr(
        win, "_save_project", lambda: calls.append(True) or save_result
    )

    assert win._confirm_discard_changes() is expected
    assert len(calls) == save_calls
    assert captured["args"][3] == ["保存", "放弃", "取消"]
    assert captured["kwargs"] == {"default": 2}


def _capture_question(monkeypatch, answer: bool) -> dict:
    """把导出前的保存确认换成假的，记下文案与按钮。"""
    captured: dict = {}

    def fake_question(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return answer

    monkeypatch.setattr(mw, "fluent_question", fake_question)
    return captured


def test_export_does_not_ask_when_the_project_is_already_saved(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "demo.yurika"
    win._project_path.write_text("{}", encoding="utf-8")
    win._project_dirty = False
    captured = _capture_question(monkeypatch, False)

    assert win._confirm_project_saved_before_export() is True
    assert captured == {}


@pytest.mark.parametrize("save_result", [True, False])
def test_export_saves_a_never_saved_project_first(qapp, monkeypatch, save_result):
    """从未保存过 → 弹窗只给「保存并导出」和「取消导出」两条路。"""
    win = _make_window(qapp, monkeypatch)
    win._project_path = None
    win._project_dirty = True
    captured = _capture_question(monkeypatch, True)
    calls: list[bool] = []
    monkeypatch.setattr(win, "_save_project", lambda: calls.append(True) or save_result)

    assert win._confirm_project_saved_before_export() is save_result
    assert calls == [True]
    assert ".yurika" in captured["args"][2]
    assert captured["kwargs"] == {
        "yes_text": "保存并导出",
        "no_text": "取消导出",
        "default_cancel": True,
    }


def test_export_asks_again_when_a_saved_project_has_new_changes(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "demo.yurika"
    win._project_path.write_text("{}", encoding="utf-8")
    win._project_dirty = True
    captured = _capture_question(monkeypatch, True)
    monkeypatch.setattr(win, "_save_project", lambda: True)

    assert win._confirm_project_saved_before_export() is True
    assert "未保存的改动" in captured["args"][2]


def test_export_resaves_when_the_project_file_went_missing(qapp, monkeypatch, tmp_path):
    """保存过 ≠ 文件还在：工程文件被外部删掉后导出前要重新落盘。"""
    win = _make_window(qapp, monkeypatch)
    project = tmp_path / "deleted-by-user.yurika"
    win._project_path = project
    win._project_dirty = False
    captured = _capture_question(monkeypatch, True)

    assert win._confirm_project_saved_before_export() is True
    assert "已不在原位置" in captured["args"][2]
    assert project.is_file()


def test_cancelling_the_save_prompt_cancels_the_export(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    win._project_path = None
    win._project_dirty = True
    _capture_question(monkeypatch, False)
    calls: list[bool] = []
    monkeypatch.setattr(win, "_save_project", lambda: calls.append(True) or True)

    assert win._confirm_project_saved_before_export() is False
    assert calls == []


def _fail_saving_to(monkeypatch, unavailable: Path) -> None:
    """让真实保存对 ``unavailable`` 抛盘符/共享断开时的 WinError 3。"""
    real_save = project_controller_module.SubtitleProjectController.save

    def fake_save(path, data, *, backup_root, backup_count, on_backup_error=None):
        if Path(path) == Path(unavailable):
            raise FileNotFoundError(
                3, "系统找不到指定的路径", str(Path(unavailable).anchor)
            )
        return real_save(
            path,
            data,
            backup_root=backup_root,
            backup_count=backup_count,
            on_backup_error=on_backup_error,
        )

    monkeypatch.setattr(
        project_controller_module.SubtitleProjectController,
        "save",
        staticmethod(fake_save),
    )


def test_export_can_relocate_a_project_whose_location_is_gone(
    qapp, monkeypatch, tmp_path
):
    """工程原位置不可用（盘符拔除/共享断开）时导出前保存要能改存别处。

    直接写会抛 ``[WinError 3]``，用户点完「保存并导出」后既没有工程、导出
    也中断；这里必须弹出「另选位置保存」并真的把 .yurika 建出来。
    """
    win = _make_window(qapp, monkeypatch)
    unavailable = tmp_path / "unplugged-drive" / "song.yurika"
    win._project_path = unavailable
    win._project_dirty = True
    prompts: list[tuple] = []

    def fake_question(*args, **kwargs):
        prompts.append((args, kwargs))
        return True

    monkeypatch.setattr(mw, "fluent_question", fake_question)
    relocated = tmp_path / "relocated" / "song.yurika"
    monkeypatch.setattr(
        mw.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(relocated), ""),
    )
    _fail_saving_to(monkeypatch, unavailable)

    assert win._confirm_project_saved_before_export() is True
    assert relocated.is_file()
    assert win._project_path == relocated
    assert prompts[0][0][1] == "导出前先保存项目"
    assert prompts[-1][0][1] == "工程保存位置不可用"
    assert "系统找不到指定的路径" in prompts[-1][0][2]
    assert prompts[-1][1]["yes_text"] == "另选位置保存"


def test_failed_backup_keeps_the_save_and_only_warns(qapp, monkeypatch, tmp_path):
    """备份写不进去不能算「工程位置不可用」：工程照常存到原位置，只提示一句。"""
    win = _make_window(qapp, monkeypatch)
    project = tmp_path / "song.yurika"
    assert win._write_project(project)
    win._style = Style(font_size_px=88)
    win._mark_project_dirty()
    captured = _capture_question(monkeypatch, True)
    warnings: list[dict] = []
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: warnings.append(kwargs))
    monkeypatch.setattr(
        project_controller_module,
        "backup_project_file",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            FileNotFoundError(3, "系统找不到指定的路径")
        ),
    )

    assert win._save_project() is True
    assert load_render_project(project)["style"]["font_size_px"] == 88
    assert win.has_unsaved_changes() is False
    assert captured == {}
    assert [str(item["title"]) for item in warnings] == ["旧版本备份失败"]
    assert "系统找不到指定的路径" in str(warnings[0]["content"])


def test_disk_full_does_not_offer_relocating_the_project(qapp, monkeypatch, tmp_path):
    """磁盘满换个目录也救不了：只报错，不再弹「另选位置保存」。"""
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "song.yurika"
    win._mark_project_dirty()
    captured = _capture_question(monkeypatch, True)
    monkeypatch.setattr(
        project_controller_module.SubtitleProjectController,
        "save",
        staticmethod(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("磁盘已满"))
        ),
    )

    assert win._save_project() is False
    assert captured == {}


def test_cancelling_the_relocation_prompt_cancels_the_export(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    unavailable = tmp_path / "unplugged-drive" / "song.yurika"
    win._project_path = unavailable
    win._project_dirty = True
    dialogs: list[tuple] = []
    monkeypatch.setattr(
        mw.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (dialogs.append(args), ("", ""))[1],
    )
    _fail_saving_to(monkeypatch, unavailable)

    # 「导出前先保存」要被「工程保存位置不可用」的取消结果覆盖。
    answers = iter((True, False))
    monkeypatch.setattr(mw, "fluent_question", lambda *a, **k: next(answers))

    assert win._confirm_project_saved_before_export() is False
    assert dialogs == []
    assert win._project_path == unavailable


def test_save_as_failure_does_not_reask_to_relocate(qapp, monkeypatch, tmp_path):
    """另存为的路径是用户刚挑的：写不进去只报错，不能再弹一次另存为。"""
    win = _make_window(qapp, monkeypatch)
    win._project_path = None
    captured = _capture_question(monkeypatch, True)
    blocker = tmp_path / "blocker"
    blocker.write_text("占位", encoding="utf-8")
    monkeypatch.setattr(
        mw.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(blocker / "broken.yurika"), ""),
    )

    assert win._save_project_as() is False
    assert captured == {}


def test_export_thread_never_starts_when_the_save_prompt_is_cancelled(qapp, monkeypatch):
    """光有确认还不够 —— 取消之后导出线程一定不能起来。"""
    from types import SimpleNamespace

    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(
        win,
        "_build_render_job",
        lambda: SimpleNamespace(output_format="mp4"),
    )
    monkeypatch.setattr(win, "_confirm_project_saved_before_export", lambda: False)
    win._export_status_label.setText("空闲状态")

    win._start_render_export()

    assert win._render_thread is None
    assert win._export_start_button.isEnabled()
    # 早退不能把「正在检查导出设置…」永久留在页脚。
    assert win._export_status_label.text() == "空闲状态"


def test_start_button_is_disabled_while_the_save_prompt_is_open(qapp, monkeypatch):
    """保存确认框是非模态嵌套事件循环，期间主窗口仍可交互，按钮必须已禁用。"""
    from types import SimpleNamespace

    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(
        win,
        "_build_render_job",
        lambda: SimpleNamespace(output_format="mp4"),
    )
    states = {}

    def fake_confirm():
        states["during_prompt"] = win._export_start_button.isEnabled()
        return False

    monkeypatch.setattr(win, "_confirm_project_saved_before_export", fake_confirm)

    win._start_render_export()

    assert states["during_prompt"] is False
    # 用户取消保存后按钮必须恢复，导出页不能被锁死。
    assert win._export_start_button.isEnabled() is True


def test_start_button_recovers_when_the_job_build_fails(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)

    def build_error():
        raise mw.ProcessingError("请先加载字幕文件。")

    monkeypatch.setattr(win, "_build_render_job", build_error)
    win._export_status_label.setText("空闲状态")

    win._start_render_export()

    assert win._export_start_button.isEnabled() is True
    assert win._export_status_label.text() == "空闲状态"


def test_reentrant_start_during_the_save_prompt_is_ignored(qapp, monkeypatch):
    """确认框期间的第二次「开始导出」（重入调用）不得再走一遍启动链路。"""
    from types import SimpleNamespace

    win = _make_window(qapp, monkeypatch)

    class _RecordingController:
        def __init__(self):
            self.prepared = 0
            self.started = 0

        def is_active(self, handles):
            return False

        def prepare(self, **kwargs):
            self.prepared += 1
            return SimpleNamespace(thread=None, worker=None)

        def start(self, handles):
            self.started += 1

    controller = _RecordingController()
    monkeypatch.setattr(win, "_export_runtime_controller", controller)
    monkeypatch.setattr(
        win,
        "_build_render_job",
        lambda: SimpleNamespace(
            codec="h264", width=1920, height=1080, fps=60,
            output_path=Path("out") / "demo.mp4",
            output_format="mp4",
        ),
    )

    def fake_confirm():
        win._start_render_export()
        return True

    monkeypatch.setattr(win, "_confirm_project_saved_before_export", fake_confirm)

    win._start_render_export()
    win._cleanup_export_preview_dir()

    assert controller.prepared == 1
    assert controller.started == 1
    # 启动成功后按钮保持禁用，由 success/cancelled/failed 回调恢复。
    assert win._export_start_button.isEnabled() is False


def test_n3_import_warnings_use_copyable_fluent_dialog(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(
        mw.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: ("example.n3proj", ""),
    )

    class Result:
        project_data = {}
        warnings = ["输出格式已改为 MP4", "歌词间隔使用默认布局"]

    monkeypatch.setattr(
        import_controller_module, "load_n3proj", lambda _path, progress_cb=None: Result()
    )
    monkeypatch.setattr(win, "_clear_loaded_media", lambda: None)
    monkeypatch.setattr(win, "_apply_project_data", lambda _data, **_kwargs: None)
    monkeypatch.setattr(win, "_refresh_project_title", lambda: None)
    captured: dict[str, object] = {}

    def capture(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

    monkeypatch.setattr(mw, "fluent_info", capture)

    win._import_n3_project()
    _wait_n3_import(win, qapp)

    assert captured["args"][1] == "导入完成（部分设置需注意）"
    assert captured["args"][2] == (
        "已导入 N3 项目，以下内容请检查：\n\n"
        "• 输出格式已改为 MP4\n"
        "• 歌词间隔使用默认布局"
    )
    assert captured["kwargs"] == {"copyable": True}


def test_apply_project_data_does_not_mark_dirty(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    win._project_dirty = False
    win._apply_project_data({"style": {"font_size_px": 64}})
    assert win._project_dirty is False
    assert win._style.font_size_px == 64


def test_startup_scheme_restore_does_not_mark_project_dirty(
    qapp, monkeypatch, tmp_path
):
    """构造期按持久化偏好同步方案下拉框不得把空项目标脏。

    set_current_scheme_key 会触发 currentIndexChanged，与用户手动切换方案
    走同一条 schemeSelectionChanged 链；未受加载守卫保护时，启动 2 秒后
    自动保存就会写出 untitled 恢复快照，下次启动再弹"检测到未保存的
    项目"，形成每次启动都要放弃一次的死循环。
    """
    settings_dir = tmp_path / "settings"
    settings_dir.mkdir()
    (settings_dir / "settings.json").write_text(
        json.dumps({"subtitle_render": {"selected_scheme_key": "custom:标题"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(settings_dir))
    win = _make_window(qapp, monkeypatch)

    assert win._selected_scheme_key == "custom:标题"
    assert win.has_unsaved_changes() is False
    assert not win._auto_save_timer.isActive()

    # 用户手动切回全局方案仍应正常标脏。
    win._property_panel.set_current_scheme_key("global")
    assert win.has_unsaved_changes() is True
    win.close()


def test_public_project_state_tracks_dirty_save_and_discard(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    states = []
    win.projectStateChanged.connect(states.append)
    win._project_path = tmp_path / "song.yurika"

    win._mark_project_dirty()

    assert win.has_unsaved_changes() is True
    assert states[-1].display_name == "song.yurika"
    assert states[-1].dirty is True
    assert states[-1].status_text() == "song.yurika · 未保存"

    win.discard_unsaved()

    assert win.has_unsaved_changes() is False
    assert states[-1].dirty is False
    assert states[-1].status_text() == "song.yurika"


def test_screen_and_encoder_project_fields_mark_dirty(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)

    win._set_project_dirty(False)
    win._export_width_spin.setValue(win._export_width_spin.value() + 2)
    assert win.has_unsaved_changes() is True

    win._set_project_dirty(False)
    win._export_fps_combo.setCurrentIndex(
        (win._export_fps_combo.currentIndex() + 1) % win._export_fps_combo.count()
    )
    assert win.has_unsaved_changes() is True

    win._set_project_dirty(False)
    win._export_crf_spin.setValue(win._export_crf_spin.value() + 1)
    assert win.has_unsaved_changes() is True

    win._set_project_dirty(False)
    win._export_codec_combo.setCurrentIndex(
        (win._export_codec_combo.currentIndex() + 1) % win._export_codec_combo.count()
    )
    assert win.has_unsaved_changes() is True

    win._set_project_dirty(False)
    win._export_encoder_combo.setCurrentIndex(
        (win._export_encoder_combo.currentIndex() + 1)
        % win._export_encoder_combo.count()
    )
    assert win.has_unsaved_changes() is True

    win._set_project_dirty(False)
    win._export_preset_combo.setCurrentIndex(
        (win._export_preset_combo.currentIndex() + 1)
        % win._export_preset_combo.count()
    )
    assert win.has_unsaved_changes() is True

    win._set_project_dirty(False)
    win._export_name_edit.textEdited.emit("custom-output")
    assert win.has_unsaved_changes() is True


def test_force_exit_flush_writes_subtitle_recovery(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "song.yurika"
    win._mark_project_dirty()

    assert win.flush_unsaved() is True

    state = win.project_state()
    assert state.recovery_path is not None
    assert state.recovery_path.is_file()
    recovered = load_render_project(state.recovery_path)
    assert recovered["recovery"]["source_project_path"] == str(win._project_path)
    assert recovered["recovery"]["snapshot_id"] > 0


def test_force_exit_flush_reports_failed_write(qapp, monkeypatch, tmp_path):
    import krok_helper.subtitle_render.frontend.main_window as main_window

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._mark_project_dirty()
    monkeypatch.setattr(main_window, "save_recovery_project", lambda *_: False)
    assert win.flush_unsaved() is False
    assert win.has_unsaved_changes()


def test_background_auto_save_uses_snapshot_and_keeps_project_dirty(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "song.yurika"
    win._mark_project_dirty()
    assert win._auto_save_timer.isActive()
    win._auto_save_timer.stop()

    win._start_recovery_auto_save()
    thread = win._auto_save_thread
    assert thread is not None
    assert thread.wait(3000)
    qapp.processEvents()

    state = win.project_state()
    assert state.dirty is True
    assert state.recovery_path is not None
    recovered = load_render_project(state.recovery_path)
    assert recovered["recovery"]["project_revision"] == win._project_revision
    win.discard_unsaved()
    win.close()


def test_auto_save_configuration_persists(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)

    win._configure_auto_save(False, 7, backup_count=9, persist=True)
    win._preference_save_runtime.drain()
    restored = _make_window(qapp, monkeypatch)

    assert restored._auto_save_enabled is False
    assert restored._auto_save_interval_minutes == 7
    assert restored._project_backup_count == 9
    assert not restored._periodic_auto_save_timer.isActive()
    win.close()
    restored.close()


def test_crash_recovery_restores_dirty_project(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    recovery_root = tmp_path / "settings" / "subtitle_render_recovery"
    recovery_path = recovery_root / "untitled.yurika.recovery"
    save_recovery_project(
        recovery_path,
        {
            "style": style_to_dict(Style(font_size_px=93)),
            "recovery": {
                "created_at_unix": 2.0,
                "snapshot_id": 2,
                "source_project_path": None,
            },
        },
    )
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw, "fluent_choice", lambda *_args, **_kwargs: 0)

    assert win.has_pending_crash_recovery() is True
    assert win.check_crash_recovery(dialog_parent=win) is True
    # 装配延后到恢复对话框嵌套循环退出后的主循环执行（QTimer.singleShot(0)）。
    qapp.processEvents()

    assert win._style.font_size_px == 93
    assert win._project_path is None
    assert win.has_unsaved_changes() is True
    assert recovery_path.is_file()
    win.discard_unsaved()
    win.close()


def test_save_failure_keeps_dirty_and_reports_state(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "song.yurika"
    win._mark_project_dirty()
    monkeypatch.setattr(
        project_controller_module,
        "save_render_project",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    assert win.trigger_save() is False

    state = win.project_state()
    assert state.dirty is True
    assert state.saving is False
    assert state.save_error == "disk full"
    assert state.status_text() == "song.yurika · 保存失败"


def test_save_failure_dialog_exposes_copyable_path_and_reason(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    path = tmp_path / "copyable-error.yurika"
    win._project_path = path
    win._mark_project_dirty()
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        project_controller_module,
        "save_render_project",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )
    monkeypatch.setattr(
        mw,
        "fluent_error",
        lambda *args, **kwargs: captured.update(args=args, kwargs=kwargs),
    )

    assert win.trigger_save() is False

    assert str(path) in captured["args"][2]
    assert "disk full" in captured["args"][2]
    assert captured["kwargs"] == {"copyable": True}


def test_direct_n3_import_uses_video_resolution_and_rebases_style_without_scaling(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "4k.mp4"
    video.write_bytes(b"fake")
    monkeypatch.setattr(
        mw.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(tmp_path / "demo.n3proj"), ""),
    )
    monkeypatch.setattr(
        mw.SubtitleRenderWindow,
        "_probe",
        lambda self, path, label: mw.MediaInfo(
            path=path,
            duration=10.0,
            video_streams=1,
            audio_streams=0,
            subtitle_streams=0,
            video_width=3840,
            video_height=2160,
            video_fps=60.0,
        ),
    )

    class Result:
        project_data = {
            "style": style_to_dict(
                Style(
                    font_size_px=100,
                    stroke_width_px=10,
                    line_gap_px=90,
                    font_reference_height=1080,
                    layout_reference_height=1080,
                    custom_style_schemes={
                        "瑞": SubtitleStyleScheme(
                            font_size_px=100,
                            stroke_width_px=10,
                        )
                    },
                )
            ),
            "screen": {"width": 1920, "height": 1080, "fps": 60, "par": "1:1"},
            "selected_scheme_key": "custom:瑞",
            "project_role_names": ["瑞"],
            "video_path": str(video),
            "background": {
                "kind": "video",
                "path": str(video),
                "color": "#000000",
                "source_fps": None,
                "sequence_start_number": 0,
                "video_offset_ms": 0,
            },
        }
        warnings = []

    monkeypatch.setattr(
        import_controller_module, "load_n3proj", lambda _path, progress_cb=None: Result()
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    win._import_n3_project()
    _wait_n3_import(win, qapp)

    assert (win._screen_settings.width, win._screen_settings.height) == (3840, 2160)
    assert (win._export_width_spin.value(), win._export_height_spin.value()) == (
        3840,
        2160,
    )
    assert win._preview_panel.canvas._output_width == 3840
    assert win._preview_panel.canvas._output_height == 2160
    assert win._style.font_reference_height == 2160
    assert win._style.font_size_px == 100
    assert win._style.stroke_width_px == 10
    assert win._style.layout_reference_height == 2160
    assert win._style.line_gap_px == 90
    assert win._style.custom_style_schemes["瑞"].font_size_px == 100
    win._property_panel.set_current_scheme_key("custom:瑞")
    assert win._property_panel.current_scheme_key() == "custom:瑞"
    assert win._property_panel._font_size_spin.value() == 100


def test_external_project_change_requires_explicit_conflict_choice(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    project = tmp_path / "conflict.yurika"
    save_render_project(project, {"value": "opened", "style": style_to_dict(Style())})
    win = _make_window(qapp, monkeypatch)
    assert win._open_project_path(project)
    win._mark_project_dirty()
    save_render_project(project, {"value": "external", "style": style_to_dict(Style())})
    choices: list[tuple] = []

    def cancel_conflict(*args, **kwargs):
        choices.append((args, kwargs))
        return 2

    monkeypatch.setattr(mw, "fluent_choice", cancel_conflict)

    assert win.trigger_save() is False
    assert load_render_project(project)["value"] == "external"
    assert choices[0][0][3] == ("覆盖", "另存为", "取消")
    assert choices[0][1] == {"default": 2}
    assert win.has_unsaved_changes() is True


def test_overwriting_external_change_keeps_that_revision_as_backup(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    project = tmp_path / "overwrite.yurika"
    save_render_project(project, {"value": "opened", "style": style_to_dict(Style())})
    win = _make_window(qapp, monkeypatch)
    assert win._open_project_path(project)
    win._style = Style(font_size_px=97)
    win._property_panel.set_style(win._style)
    win._mark_project_dirty()
    save_render_project(project, {"value": "external", "style": style_to_dict(Style())})
    monkeypatch.setattr(mw, "fluent_choice", lambda *_args, **_kwargs: 0)

    assert win.trigger_save() is True

    backups = list((tmp_path / "settings" / "subtitle_render_backups").rglob(
        "*.manual-backup.yurika"
    ))
    assert len(backups) == 1
    assert load_render_project(backups[0])["value"] == "external"
    assert load_render_project(project)["style"]["font_size_px"] == 97


def test_save_action_and_missing_asset_status_share_project_state(
    qapp, monkeypatch, tmp_path
):
    project = tmp_path / "missing-state.yurika"
    subtitle = tmp_path / "later.lrc"
    save_render_project(
        project,
        {"subtitle_path": str(subtitle), "style": style_to_dict(Style())},
    )
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **_kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "info", lambda **_kwargs: None)

    assert win._open_project_path(project)
    state = win.project_state()
    assert state.dirty is False
    assert state.missing_resources == (("主字幕", subtitle),)
    assert state.status_text() == "missing-state.yurika · 素材缺失 1 项"
    assert win._save_project_action.isEnabled() is False

    subtitle.write_text("[00:00.00]test", encoding="utf-8")
    win._refresh_missing_resource_status()

    refreshed = win.project_state()
    assert refreshed.missing_resources == ()
    assert refreshed.dirty is False
    assert win._timing_track is None
    assert win._current_project_data()["subtitle_path"] == str(subtitle)

    win._mark_project_dirty()
    assert win._save_project_action.isEnabled() is True


def test_project_state_diagnostics_do_not_log_path_or_error_text(
    qapp, monkeypatch, tmp_path, caplog
):
    win = _make_window(qapp, monkeypatch)
    secret_name = "private-song-name.yurika"
    secret_error = "secret filesystem detail"
    win._project_path = tmp_path / secret_name
    win._project_dirty = True
    win._project_save_error = secret_error

    with caplog.at_level(logging.INFO, logger=mw.__name__):
        win._last_logged_project_state = None
        win._refresh_project_title()

    messages = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("字幕项目状态变化:")
    ]
    assert messages
    assert secret_name not in messages[-1]
    assert secret_error not in messages[-1]


def test_open_backup_directory_opens_shared_backup_root(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._project_path = tmp_path / "open-backups.yurika"
    opened: list[QUrl] = []
    monkeypatch.setattr(
        mw.QDesktopServices,
        "openUrl",
        lambda url: opened.append(url) or True,
    )

    win._open_project_backup_directory()

    assert len(opened) == 1
    opened_path = Path(opened[0].toLocalFile())
    assert opened_path.is_dir()
    assert opened_path.name == "subtitle_render_backups"


def test_title_char_roles_round_trip_and_follow_text_edits():
    title = TitleOverlay(
        text_template="AB\nCD",
        char_role_labels=[["red", None], ["blue", "blue"]],
        tail_duration_ms=8_000,
        tail_fade_in_ms=900,
        tail_fade_out_ms=1_100,
    )
    restored = style_from_dict(
        style_to_dict(Style(title_overlays=[title]))
    ).title_overlays[0]
    assert restored.char_role_labels == [["red", None], ["blue", "blue"]]
    assert restored.tail_duration_ms == 8_000
    assert restored.tail_fade_in_ms == 900
    assert restored.tail_fade_out_ms == 1_100

    migrated = subtitle_models.migrate_title_char_role_labels(
        "AB\nCD",
        restored.char_role_labels,
        "AXB\nD",
    )
    assert migrated == [["red", None, None], ["blue"]]


def test_title_row_role_is_independent_of_character_count():
    """整行角色与字符数无关：模板展开、改字后仍覆盖整行。"""
    template_labels = [["A"] * len("{title} / {artist}")]
    assert subtitle_models.normalize_title_char_role_labels(
        "曲名 / 歌手", template_labels
    ) == [["A"] * len("曲名 / 歌手")]

    # 逐字符混排的行仍与文字严格对位
    assert subtitle_models.normalize_title_char_role_labels(
        "甲乙丙", [["A", "B"]]
    ) == [["A", "B", None]]

    # 改标题文字时整行角色跟着整行走，新增字符不掉回标题默认
    assert subtitle_models.migrate_title_char_role_labels(
        "甲乙", [["A", "A"]], "甲乙丙"
    ) == [["A", "A", "A"]]


def test_title_role_assignment_returns_updated_immutable_value():
    title = TitleOverlay(
        text_template="甲乙\n\n丙",
        char_role_labels=[["A", None], [], [None]],
    )

    assignment = subtitle_models.assign_role_to_title_rows(
        title, [2, 1, 0, 0, 99], " B "
    )

    assert assignment is not None
    assert assignment.role_label == "B"
    assert assignment.rows == (0, 2)
    assert assignment.title.char_role_labels == [["B", "B"], [], ["B"]]
    assert title.char_role_labels == [["A", None], [], [None]]
    assert (
        subtitle_models.assign_role_to_title_rows(
            assignment.title, [0, 2], "B"
        )
        is None
    )


def test_lyrics_panel_title_mode_reuses_character_role_picker(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    title = TitleOverlay(
        enabled=True,
        text_template="标题甲\n标题乙",
        char_role_labels=[[None, None, "A"], ["B", "B", None]],
    )
    panel.set_title(title)

    assert panel.table_widget.rowCount() == 2
    assert panel.table_widget.horizontalHeaderItem(lyrics_list.COL_LANE).text() == "行"
    assert panel.table_widget.isColumnHidden(lyrics_list.COL_EFFECT)
    assert panel.table_widget.item(0, lyrics_list.COL_LANE).text() == "1"
    assert panel.table_widget.item(0, lyrics_list.COL_CONTENT).text() == "标题甲"
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        lyrics_list._StableRoundMenu,
        "exec",
        lambda menu, *_args: captured.setdefault("menu", menu),
    )
    panel._show_role_picker(0)
    assert captured["menu"].actions()[0].text() == "标题默认"

    dialog = lyrics_list._CharRoleDialog(
        0,
        ["标"],
        [None],
        ["A"],
        _role_style(),
        default_role_text="标题默认",
        default_swatch_role="标题",
    )
    assert dialog._role_buttons[0].text() == "标题默认"


@pytest.mark.parametrize("template", [
    "标题甲\n标题乙", "{title}\n{artist}", "{TITLE}\n{Vocal}",
    "なかま歌\n不知火フレアx 尾丸ポルカ xさくらみこx星街すいせい x白銀ノエル \n",
    "\n 标题甲 \n 标题乙 \n",
])
def test_title_character_roles_mouse_edit_persists(qapp, monkeypatch, tmp_path, template):
    from PyQt6.QtTest import QTest

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(
        meta=TimingTrackMeta(title="标题甲", artist="标题乙", custom=["@Vocal=标题乙"]),
        lines=_mixed_track().lines,
    )
    win._property_panel.set_style(replace(
        _role_style(),
        title_overlays=[TitleOverlay(enabled=True, text_template=template)],
    ), emit=True)
    win._refresh_source_ui()
    win._on_source_selected(1)
    win._clear_undo_history()
    expected = [
        [None] * len(line.chars) for line in win._lyrics_panel._track.lines
    ]
    expected[1][1] = "A"
    original_exec = lyrics_list._CharRoleDialog.exec
    failures = []

    def exec_and_edit(dialog):
        def edit():
            try:
                chips = dialog._chips
                QTest.mouseClick(
                    dialog.windowHandle(), Qt.MouseButton.LeftButton,
                    pos=chips.mapTo(dialog, chips._chip_rect(1).center().toPoint()),
                )
                assert chips.selected_indices() == {1}
                button = next(b for b in dialog._role_buttons if b.text() == "A")
                assert button.isEnabled()
                QTest.mouseClick(
                    dialog.windowHandle(), Qt.MouseButton.LeftButton,
                    pos=button.mapTo(dialog, button.rect().center()),
                )
                assert dialog.char_labels() == expected[1]
            except Exception as error:
                failures.append(error)
            finally:
                dialog.accept()

        QTimer.singleShot(0, edit)
        return original_exec(dialog)

    monkeypatch.setattr(lyrics_list._CharRoleDialog, "exec", exec_and_edit)
    win._lyrics_panel._edit_char_roles(1)
    assert not failures, failures
    assert win._style.title_overlays[0].char_role_labels == expected
    win._apply_preview_style_now()
    preview_title = win._preview_panel.canvas._subtitle_item._style.title_overlays[0]
    assert preview_title.char_role_labels == expected
    win._undo_edit()
    assert not any(label for row in win._style.title_overlays[0].char_role_labels
                   for label in row)
    win._redo_edit()
    assert win._style.title_overlays[0].char_role_labels == expected


def test_title_context_menu_applies_role_scheme_and_layout(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    panel.set_style(
        Style(
            layouts=[
                subtitle_models.LyricsLayout(name="标题左上"),
                subtitle_models.LyricsLayout(name="标题中央"),
            ]
        )
    )
    panel.set_role_options(["标题配色"])
    panel.set_title(
        TitleOverlay(
            enabled=True,
            text_template="标题甲\n标题乙",
            layout_index=2,
        )
    )
    for row in (0, 1):
        for column in range(panel.table_widget.columnCount()):
            panel.table_widget.item(row, column).setSelected(True)

    captured: dict[str, object] = {}
    monkeypatch.setattr(
        lyrics_list._StableRoundMenu,
        "exec",
        lambda menu, *_args: captured.setdefault("menu", menu),
    )
    role_changes: list[tuple[list[int], str]] = []
    layout_changes: list[tuple[list[int], int]] = []
    panel.roleChangeRequested.connect(
        lambda rows, name: role_changes.append((list(rows), name))
    )
    panel.layoutChangeRequested.connect(
        lambda rows, index: layout_changes.append((list(rows), index))
    )

    panel._show_context_menu(QPoint(4, 4))

    menu = captured["menu"]
    submenus = {submenu.title(): submenu for submenu in menu._subMenus}
    assert set(submenus) == {"应用角色方案", "应用布局"}
    role_actions = {
        action.text(): action for action in submenus["应用角色方案"].actions()
    }
    assert "标题默认" in role_actions
    role_actions["标题配色"].trigger()
    assert role_changes == [([0, 1], "标题配色")]

    layout_actions = {
        action.text(): action for action in submenus["应用布局"].actions()
    }
    assert layout_actions["标题左上"].icon().isNull()
    assert not layout_actions["标题中央"].icon().isNull()
    layout_actions["标题左上"].trigger()
    assert layout_changes == [([0, 1], 1)]


def test_title_context_actions_persist_role_scheme_and_layout(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    win._timing_track = _mixed_track()
    style = replace(
        _role_style(),
        layouts=[
            subtitle_models.LyricsLayout(name="标题左上"),
            subtitle_models.LyricsLayout(name="标题中央"),
        ],
        title_overlays=[TitleOverlay(
            enabled=True,
            text_template="标题甲\n标题乙",
            layout_index=1,
        )],
    )
    win._style = style
    win._property_panel.set_style(style)
    win._active_title_index = 0
    win._refresh_lyrics_panel_source()

    win._on_lyrics_roles_changed([0, 1], "A")
    title = win._style.title_overlays[0]
    assert title.char_role_labels == [["A", "A", "A"], ["A", "A", "A"]]

    win._on_layout_change_requested([0, 1], 2)
    title = win._style.title_overlays[0]
    assert title.layout_index == 2
    assert win._lyrics_panel._track is not None
    assert {line.layout_index for line in win._lyrics_panel._track.lines} == {2}


def test_role_cell_click_uses_fluent_menu_without_inline_editor(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    panel.set_role_options(["京吹"])
    panel.set_track(
        TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("甲", 1000, role_label="京吹")],
                    end_ms=2000,
                )
            ]
        )
    )
    item = panel.table_widget.item(0, lyrics_list.COL_ROLE)
    assert not item.flags() & Qt.ItemFlag.ItemIsEditable

    captured: dict[str, object] = {}
    monkeypatch.setattr(
        lyrics_list._StableRoundMenu,
        "exec",
        lambda menu, *_args: captured.setdefault("menu", menu),
    )
    emitted: list[tuple[list[int], str]] = []
    panel.roleChangeRequested.connect(
        lambda rows, name: emitted.append((list(rows), name))
    )

    panel._on_cell_clicked(0, lyrics_list.COL_ROLE)

    menu = captured["menu"]
    target = next(action for action in menu.actions() if action.text() == "京吹")
    assert target.isChecked()
    target.trigger()
    assert emitted == [([0], "京吹")]


def test_title_source_is_last_and_title_text_syncs_from_tab(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    track = _mixed_track()
    win._timing_track = track
    win._extra_sources = [
        mw.ExtraSubtitleSource(name="副字幕", path=tmp_path / "extra.lrc", track=_mixed_track())
    ]
    title = TitleOverlay(
        enabled=True,
        text_template="AB",
        char_role_labels=[["A", "B"]],
    )
    win._style = Style(title_overlays=[title])
    win._property_panel.set_style(win._style)
    win._refresh_source_ui()

    combo = win._lyrics_panel._source_combo
    # 副字幕源之后为每个标题条目列一行（名称 = 条目 name）
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "主字幕", "副字幕", "标题 1"
    ]

    win._on_source_selected(2)
    win._clear_undo_history()
    board = win._property_panel._title_board
    board.content.text.setPlainText("AXB")
    board.commit_text()
    assert win._style.title_overlays[0].char_role_labels == [["A", None, "B"]]
    assert win._lyrics_panel.table_widget.item(0, lyrics_list.COL_CONTENT).text() == "AXB"
    win._undo_edit()
    assert win._style.title_overlays[0].text_template == "AB"
    assert win._lyrics_panel.table_widget.item(0, lyrics_list.COL_CONTENT).text() == "AB"

    win._active_source_index = 1
    win._on_source_selected(2)
    board.track.toggled.emit(0)
    assert not win._style.title_overlays[0].enabled
    # 禁用条目不再从下拉移除：仍停在标题条目行，可继续编辑逐字角色
    assert win._lyrics_panel.current_source_index() == 2


def test_title_roles_join_current_options_and_template_freezes_on_edit(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(
        meta=TimingTrackMeta(title="曲名", artist="歌手"),
        lines=_mixed_track().lines,
    )
    win._property_panel.set_roles(["A"])
    win._style = Style(
        title_overlays=[TitleOverlay(
            enabled=True,
            text_template="{title} / {artist}",
            char_role_labels=[],
        )])
    win._property_panel.set_style(win._style)
    win._active_title_index = 0
    win._refresh_source_ui()
    win._refresh_lyrics_panel_source()

    assert win._lyrics_panel.table_widget.item(0, lyrics_list.COL_CONTENT).text() == "曲名 / 歌手"

    title = replace(
        win._style.title_overlays[0],
        text_template="固定",
        char_role_labels=[["标题角色", None]],
    )
    win._style = replace(win._style, title_overlays=[title])
    assert win._merged_role_options() == ["A", "标题角色"]

    win._style = replace(
        win._style,
        title_overlays=[replace(title, text_template="{title} / {artist}", char_role_labels=[])],
    )
    win._freeze_title_template_for_character_edit()
    assert win._style.title_overlays[0].text_template == "曲名 / 歌手"


def test_title_role_keeps_metadata_template_dynamic(qapp, monkeypatch, tmp_path):
    """给标题整行套角色不再把 {title} / {artist} 固定成纯文字。"""
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(
        meta=TimingTrackMeta(title="曲名", artist="歌手"),
        lines=_mixed_track().lines,
    )
    win._property_panel.set_roles(["A"])
    win._style = Style(
        title_overlays=[TitleOverlay(
            enabled=True,
            text_template="{title} / {artist}",
            char_role_labels=[],
        )])
    win._property_panel.set_style(win._style)
    win._active_title_index = 0
    win._refresh_source_ui()
    win._refresh_lyrics_panel_source()

    win._on_lyrics_roles_changed([0], "A")

    title = win._style.title_overlays[0]
    assert title.text_template == "{title} / {artist}"
    assert subtitle_models.normalize_title_char_role_labels(
        "曲名 / 歌手", title.char_role_labels
    ) == [["A"] * len("曲名 / 歌手")]
    assert win._lyrics_panel.table_widget.item(0, lyrics_list.COL_ROLE).text() == "A"

    # 元数据换歌后角色仍覆盖整行新文字
    win._timing_track = replace(
        win._timing_track,
        meta=TimingTrackMeta(title="另一首", artist="另一个歌手"),
    )
    win._refresh_lyrics_panel_source()
    assert subtitle_models.normalize_title_char_role_labels(
        "另一首 / 另一个歌手", title.char_role_labels
    ) == [["A"] * len("另一首 / 另一个歌手")]


def test_title_list_edits_reach_the_shown_row_when_an_empty_tag_row_is_hidden(
    qapp, monkeypatch, tmp_path
):
    """歌手为空、第一行不显示时，列表里的曲名对应模板第二行。"""
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(
        meta=TimingTrackMeta(title="曲名"), lines=_mixed_track().lines
    )
    win._property_panel.set_roles(["A", "B"])
    symbol = GuideSymbol(kind="bitmap", bitmap_before_path="a.png")
    win._style = Style(
        title_overlays=[TitleOverlay(
            enabled=True,
            text_template="{artist}\n曲：{title}",
            char_role_labels=[["A"] * 8, ["B"] * 9],
            guide_symbols={0: symbol, 1: symbol},
        )])
    win._property_panel.set_style(win._style)
    win._active_title_index = 0
    win._refresh_source_ui()
    win._refresh_lyrics_panel_source()

    def shown_rows():
        return [
            ("".join(char.text for char in line.chars), line.guide_symbol,
             {char.role_label for char in line.chars})
            for line in win._lyrics_panel._track.lines
        ]

    assert shown_rows() == [("曲：曲名", symbol, {"B"})]

    # 整行角色与移除导唱符都写到显示出来的那一行，隐藏的歌手行不变。
    for assign, role in (
        (lambda: win._on_lyrics_roles_changed([0], "A"), "A"),
        (lambda: win._on_lyrics_role_changed(0, "B"), "B"),
    ):
        assign()
        title = win._style.title_overlays[0]
        assert title.text_template == "{artist}\n曲：{title}"
        assert title.char_role_labels == [["A"] * 8, [role] * 9]
        assert shown_rows() == [("曲：曲名", symbol, {role})]
    before_removal = win._style
    win._on_guide_symbol_remove_requested([0])
    assert win._style.title_overlays[0].guide_symbols == {0: symbol}
    assert shown_rows() == [("曲：曲名", None, {"B"})]

    # 逐字编辑前固定文字：角色和行前导唱符跟着曲名行走。
    win._style = before_removal
    win._freeze_title_template_for_character_edit()
    title = win._style.title_overlays[0]
    assert title.text_template == "曲：曲名"
    assert title.char_role_labels == [["B"] * 4]
    assert title.guide_symbols == {0: symbol}


def test_title_row_role_change_does_not_request_template_freeze(qapp):
    """整行角色不触发模板固定，逐字符编辑仍然触发。"""
    panel = lyrics_list.LyricsPanel()
    panel.set_role_options(["A"])
    panel.set_title(
        TitleOverlay(enabled=True, text_template="曲名 / 歌手", char_role_labels=[])
    )
    freezes: list[int] = []
    requests: list[tuple[list[int], str]] = []
    panel.titleEditRequested.connect(lambda: freezes.append(1))
    panel.roleChangeRequested.connect(
        lambda rows, name: requests.append((list(rows), name))
    )

    panel._request_role_change([0], "A")

    assert requests == [([0], "A")]
    assert freezes == []

    panel._edit_char_roles(-1)  # 逐字符编辑器仍要求先固定模板
    assert freezes == [1]


def test_new_project_clears_loaded_media(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "demo.lrc"
    lrc.write_bytes(
        b"\xef\xbb\xbf" + "[00:01:00]a[00:01:50]b[00:02:00]\r\n\r\n@Title=Foo\r\n".encode("utf-8")
    )
    assert win.load_from_lrc(lrc) is not None
    assert win._lyrics_panel.is_populated()
    assert win._preview_panel.is_populated()

    win._project_dirty = False  # 避开放弃确认弹窗
    win._new_project()
    assert win._timing_track is None
    assert win._subtitle_path is None and win._video_path is None
    assert win._source_watch_states == {}
    assert not win._lyrics_panel.is_populated()
    assert not win._preview_panel.is_populated()


def test_project_role_payload_applies_before_missing_schemes_are_materialized(
    qapp, monkeypatch, tmp_path
):
    """N3 FontIndex=0 clears LRC markers before auto-role colors are created."""
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "roles.lrc"
    lrc.write_text(
        "【Aqua】[00:01:00]a[00:01:50]b[00:02:00]\n",
        encoding="utf-8-sig",
    )

    win._apply_project_data(
        {
            "subtitle_path": str(lrc),
            "style": style_to_dict(Style()),
            "char_role_labels": [[None, None]],
        }
    )

    chars = win._timing_track.lines[0].chars
    # 存量工程按旧「标签剔除」口径保存逐字角色：回放跳过保留的标签文本位，
    # 歌词字符拿到保存的 None；标签字符保留解析角色（角色始终识别，其
    # 配色方案照常物化）。
    assert "".join(ch.text for ch in chars) == "【Aqua】ab"
    assert [ch.role_label for ch in chars] == ["Aqua"] * 6 + [None, None]
    assert "Aqua" in win._style.custom_style_schemes


def test_schema_v1_project_is_migrated_to_movable_page_plan_in_memory(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "legacy.lrc"
    lrc.write_text(
        "[00:01:00]1[00:01:50]\n"
        "[00:02:00]2[00:02:50]\n"
        "\n"
        "[00:03:00]3[00:03:50]\n"
        "[00:04:00]4[00:04:50]\n",
        encoding="utf-8-sig",
    )
    legacy = {
        "schema_version": 1,
        "subtitle_path": str(lrc),
        "style": style_to_dict(Style()),
        # Early schema-v1 snapshots had no line_breaks_before and relied on
        # the parser's historical two-line SeqLinesBreaker.  A larger layout
        # must not collapse those two old pages into one four-line page.
        "line_layout_indices": [4, 4, 0, 4, 4],
    }

    win._apply_project_data(legacy)

    assert "page_plan" not in legacy
    assert win._timing_track.page_plan is not None
    assert [
        page.line_count
        for section in win._timing_track.page_plan.sections
        for page in section.pages
    ] == [2, 2]
    assert [
        page.layout_id
        for section in win._timing_track.page_plan.sections
        for page in section.pages
    ] == ["builtin-4", "builtin-4"]
    assert any(
        row.kind == "section_marker"
        for row in win._lyrics_panel._presentation_rows
    )
    assert not any(
        row.kind == "source_blank"
        for row in win._lyrics_panel._presentation_rows
    )

    win._on_page_move_requested(0, 0, 1)

    assert [
        page.line_count
        for section in win._timing_track.page_plan.sections
        for page in section.pages
    ] == [3, 1]
    assert win._undo_stack[-1][0] == "track_snapshot"
    assert win._project_dirty is True

    win._undo_edit()
    assert [
        page.line_count
        for section in win._timing_track.page_plan.sections
        for page in section.pages
    ] == [2, 2]

    win._redo_edit()
    assert [
        page.line_count
        for section in win._timing_track.page_plan.sections
        for page in section.pages
    ] == [3, 1]


def test_loading_lyrics_applies_each_selected_ambiguous_role_preset(
    qapp, monkeypatch
):
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("初", 1000, role_label="初音"),
                    TimingChar("镜", 1500, role_label="镜音"),
                ],
                end_ms=2000,
            )
        ]
    )
    requested: list[list[str]] = []

    def choose(role_names):
        requested.append(list(role_names))
        return {
            "初音": SubtitleStyleScheme(fill_color="#112233"),
            "镜音": SubtitleStyleScheme(fill_color="#445566"),
        }

    monkeypatch.setattr(win._property_panel, "choose_role_presets_for_import", choose)

    win._apply_timing_track(track, None)

    assert requested == [["初音", "镜音"]]
    assert win._style.custom_style_schemes["初音"].fill_color == "#112233"
    assert win._style.custom_style_schemes["镜音"].fill_color == "#445566"


def test_preview_canvas_does_not_swallow_drops(qapp, monkeypatch):
    # 预览画布（QGraphicsView）默认会吞拖拽；必须关掉它，让拖拽冒泡到 DropPanel，
    # 这样预览被填充后仍能往播放区拖入新视频。
    win = _make_window(qapp, monkeypatch)
    canvas = win._preview_panel.canvas
    assert canvas.acceptDrops() is False
    if hasattr(canvas, "viewport"):
        assert canvas.viewport().acceptDrops() is False
    # 外层 DropPanel 仍接受拖拽
    assert win._preview_panel.acceptDrops() is True


def _write_demo_lrc(path, text="[00:01:00]あ[00:01:50]い[00:02:00]\r\n"):
    path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    return path


def test_dropped_subtitle_replaces_the_selected_source(qapp, monkeypatch, tmp_path):
    """拖入 / 「替换」按钮换掉的是当前选中那一轨，不再一律砸到主字幕。"""
    win = _make_window(qapp, monkeypatch)
    main_lrc = _write_demo_lrc(tmp_path / "main.lrc")
    chorus_lrc = _write_demo_lrc(
        tmp_path / "chorus.lrc", "[00:10:00]ラ[00:11:00]ラ[00:12:00]\r\n"
    )
    other_lrc = _write_demo_lrc(
        tmp_path / "other.lrc", "[00:20:00]ヨ[00:21:00]ソ[00:22:00]\r\n"
    )
    assert win.load_from_lrc(main_lrc) is not None

    from krok_helper.subtitle_render.frontend.main_window import ExtraSubtitleSource
    from krok_helper.subtitle_render.sources.subtitles import load_nicokara_lrc

    win._extra_sources.append(
        ExtraSubtitleSource(
            name="chorus", path=chorus_lrc, track=load_nicokara_lrc(chorus_lrc)
        )
    )
    win._refresh_source_ui()

    # 选中副源 → 拖入只换副源
    win._on_source_selected(1)
    win._load_dropped_subtitle(other_lrc)
    assert win._extra_sources[0].path == other_lrc
    assert [c.text for c in win._extra_sources[0].track.lines[0].chars] == ["ヨ", "ソ"]
    # 名字还是旧文件名时跟着新文件走
    assert win._extra_sources[0].name == "other"
    assert win._subtitle_path == main_lrc
    assert [c.text for c in win._timing_track.lines[0].chars] == ["あ", "い"]

    # 选中主字幕 → 拖入换主字幕，副源不动
    win._on_source_selected(0)
    win._load_dropped_subtitle(chorus_lrc)
    assert win._subtitle_path == chorus_lrc
    assert [c.text for c in win._timing_track.lines[0].chars] == ["ラ", "ラ"]
    assert win._extra_sources[0].path == other_lrc


def test_replace_source_keeps_a_renamed_extra_source_name(qapp, monkeypatch, tmp_path):
    """用户改过的副源名字不该被新文件名覆盖。"""
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_lrc(_write_demo_lrc(tmp_path / "main.lrc")) is not None
    chorus_lrc = _write_demo_lrc(
        tmp_path / "chorus.lrc", "[00:10:00]ラ[00:11:00]ラ[00:12:00]\r\n"
    )
    other_lrc = _write_demo_lrc(
        tmp_path / "other.lrc", "[00:20:00]ヨ[00:21:00]ソ[00:22:00]\r\n"
    )

    from krok_helper.subtitle_render.frontend.main_window import ExtraSubtitleSource
    from krok_helper.subtitle_render.sources.subtitles import load_nicokara_lrc

    win._extra_sources.append(
        ExtraSubtitleSource(
            name="コーラス1", path=chorus_lrc, track=load_nicokara_lrc(chorus_lrc)
        )
    )
    win._replace_source_file(1, other_lrc)
    assert win._extra_sources[0].path == other_lrc
    assert win._extra_sources[0].name == "コーラス1"


def test_extra_subtitle_sources_round_trip(qapp, monkeypatch, tmp_path):
    """副字幕源（N3 多歌词文件）随 .yurika 保存/恢复：路径、每行布局、逐字角色。"""
    win = _make_window(qapp, monkeypatch)
    main_lrc = _write_demo_lrc(tmp_path / "main.lrc")
    chorus_lrc = _write_demo_lrc(tmp_path / "chorus.lrc", "[00:10:00]ラ[00:11:00]ラ[00:12:00]\r\n")
    assert win.load_from_lrc(main_lrc) is not None

    from krok_helper.subtitle_render.frontend.main_window import ExtraSubtitleSource
    from krok_helper.subtitle_render.sources.subtitles import load_nicokara_lrc

    chorus_track = load_nicokara_lrc(chorus_lrc)
    chorus_track.lines[0].layout_index = 1
    chorus_track.lines[0].break_before = "paragraph"
    for ch in chorus_track.lines[0].chars:
        ch.role_label = "コーラス配色"
    win._extra_sources.append(
        ExtraSubtitleSource(name="コーラス1", path=chorus_lrc, track=chorus_track)
    )

    data = win._current_project_data()
    extras = data.get("extra_subtitle_sources")
    assert extras and extras[0]["name"] == "コーラス1"
    assert extras[0]["line_layout_indices"] == [1]
    assert extras[0]["line_breaks_before"] == ["paragraph"]
    assert extras[0]["char_role_labels"] == [["コーラス配色", "コーラス配色"]]

    # 恢复到新窗口（布局数量需覆盖 layout_index=1）
    from dataclasses import replace as dc_replace
    from krok_helper.subtitle_render.domain.models import LyricsLayout, style_to_dict

    data["style"] = style_to_dict(
        dc_replace(win._style, layouts=[LyricsLayout(name="コーラス")])
    )
    win2 = _make_window(qapp, monkeypatch)
    win2._apply_project_data(data)
    assert len(win2._extra_sources) == 1
    restored = win2._extra_sources[0]
    assert restored.name == "コーラス1"
    assert restored.track.lines[0].layout_index == 1
    # A boundary before the first renderable line is normalized away; it has
    # no visible section/page effect and the v2 page plan remains authoritative.
    assert restored.track.lines[0].break_before == "none"
    assert [c.role_label for c in restored.track.lines[0].chars] == ["コーラス配色", "コーラス配色"]
    combo = win2._lyrics_panel._source_combo
    # 每个标题条目各占一行（名称 = 条目 name；禁用条目不再隐藏）
    expected_sources = ["主字幕", "コーラス1"] + [
        overlay.name or "标题" for overlay in win2._style.title_overlays
    ]
    assert [combo.itemText(i) for i in range(combo.count())] == expected_sources
    assert win2._subtitle_source_key(main_lrc) in win2._source_watch_states
    assert win2._subtitle_source_key(chorus_lrc) in win2._source_watch_states


@pytest.mark.parametrize("live_preview", [True, False])
def test_open_project_defers_saved_media_and_extra_sources(qapp, monkeypatch, tmp_path, live_preview):
    win = _make_window(qapp, monkeypatch)
    win._preview_window.set_live_preview(live_preview)
    main_lrc = _write_demo_lrc(tmp_path / "main.lrc")
    chorus_lrc = _write_demo_lrc(
        tmp_path / "chorus.lrc",
        "[00:10:00]B[00:11:00]B[00:12:00]\r\n",
    )
    video = tmp_path / "video.mp4"
    video.write_bytes(b"fake")
    project = tmp_path / "demo.yurika"
    save_render_project(
        project,
        {
            "subtitle_path": str(main_lrc),
            "background": {
                "kind": "video",
                "path": str(video),
                "color": "#000000",
                "source_fps": None,
                "sequence_start_number": 0,
                "video_offset_ms": 0,
            },
            "extra_subtitle_sources": [
                {"name": "chorus", "path": str(chorus_lrc)}
            ],
            "screen": {"width": 1920, "height": 1080, "fps": 60, "par": "1:1"},
            "style": style_to_dict(Style()),
        },
    )
    monkeypatch.setattr(
        win,
        "_probe",
        lambda path, label: mw.MediaInfo(
            path=path,
            duration=12.0,
            video_streams=1,
            audio_streams=1,
            subtitle_streams=0,
            video_width=1280,
            video_height=720,
            video_fps=60.0,
        ),
    )

    assert win._open_project_path(project, confirm_discard=False)
    assert win._timing_track is not None
    assert win._extra_sources == []
    assert win._video_path is None
    assert len(win._project_deferred_loads) == 2
    assert not win._project_dirty

    win._project_deferred_load_timer.stop()
    win._tracks_window_refresh_timer.stop()
    win._process_project_deferred_load()
    win._process_project_deferred_load()

    assert len(win._extra_sources) == 1
    assert win._video_path == video
    assert win._preview_window.live_preview() is live_preview
    assert not win._preview_panel.canvas.preview_pending
    assert not win._project_dirty
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_line_animation_overrides_round_trip(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    lrc = _write_demo_lrc(
        tmp_path / "effects.lrc",
        "[00:01:00]あ[00:01:50]い[00:02:00]\r\n"
        "[00:03:00]う[00:03:50]え[00:04:00]\r\n",
    )
    assert win.load_from_lrc(lrc) is not None
    override = LineAnimationOverride(
        entry_anim="slide_in",
        entry_duration_ms=450,
        exit_anim="char_fade",
        exit_duration_ms=350,
        karaoke_stroke_flash=False,
    )
    win._timing_track.lines[1].animation_override = override

    data = win._current_project_data()
    assert data["line_animation_overrides"] == [
        None,
        {
            "entry_anim": "slide_in",
            "entry_duration_ms": 450,
            "exit_anim": "char_fade",
            "exit_duration_ms": 350,
            "karaoke_stroke_flash": False,
        },
    ]

    restored = _make_window(qapp, monkeypatch)
    restored._apply_project_data(data)
    assert restored._timing_track is not None
    assert restored._timing_track.lines[0].animation_override is None
    assert restored._timing_track.lines[1].animation_override == override


def test_lyrics_combo_menu_disables_racy_popup_animation(qapp, monkeypatch):
    """菜单提前关闭时不得留下访问已删除 view 的动画回调。"""
    seen = {}

    def fake_exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        seen["animation"] = aniType

    monkeypatch.setattr(ComboBoxMenu, "exec", fake_exec)
    combo = lyrics_list._StableFluentComboBox()
    menu = combo._createComboMenu()
    menu.exec(QPoint(0, 0), aniType=MenuAnimationType.DROP_DOWN)

    assert seen["animation"] == MenuAnimationType.NONE


def test_lyrics_table_shows_global_and_overridden_line_effects(qapp):
    panel = lyrics_list.LyricsPanel()
    panel.set_style(Style(entry_anim="fade", exit_anim="fade"))
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("全", 1000)], end_ms=2000),
            TimingLine(
                chars=[TimingChar("別", 3000)],
                end_ms=4000,
                animation_override=LineAnimationOverride(
                    entry_anim="slide_in",
                    entry_duration_ms=450,
                    exit_anim="none",
                    exit_duration_ms=0,
                ),
            ),
        ]
    )

    panel.set_track(track)

    assert panel.table_widget.columnCount() == 5
    assert panel.table_widget.horizontalHeaderItem(lyrics_list.COL_EFFECT).text() == "特效"
    assert panel.table_widget.item(0, lyrics_list.COL_EFFECT).text() == "全局：淡入 / 淡出"
    assert panel.table_widget.item(1, lyrics_list.COL_EFFECT).text() == "整行移动 · 横向滑动 / 无"


def _role_style() -> Style:
    schemes = dict(Style().custom_style_schemes)
    schemes["A"] = SubtitleStyleScheme(fill_color="#FF0000")
    schemes["B"] = SubtitleStyleScheme(fill_color="#0000FF")
    return Style(custom_style_schemes=schemes)


def _mixed_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("あ", 1000),
                    TimingChar("い", 1500, role_label="A"),
                    TimingChar("う", 2000, role_label="A"),
                ],
                end_ms=3000,
            ),
            TimingLine(
                chars=[
                    TimingChar("え", 4000, role_label="A"),
                    TimingChar("お", 4500, role_label="A"),
                ],
                end_ms=5000,
            ),
        ]
    )


def test_char_role_chips_selection_and_apply(qapp):
    chips = lyrics_list._CharChipsView(["あ", "い", "う"], [None, "A", None], _role_style())
    chips.resize(400, 120)
    chips._selected = {0, 2}
    chips.apply_role("B")
    assert chips.labels() == ["B", "A", "B"]
    chips.select_all()
    chips.apply_role(None)
    assert chips.labels() == [None, None, None]


def test_char_role_dialog_returns_edited_labels(qapp):
    dialog = lyrics_list._CharRoleDialog(
        0, ["あ", "い"], [None, None], ["A", "B"], _role_style()
    )
    dialog._chips._selected = {1}
    dialog._chips.apply_role("A")
    assert dialog.char_labels() == [None, "A"]


def test_char_role_dialog_creates_role_with_fluent_input(qapp, monkeypatch):
    dialog = lyrics_list._CharRoleDialog(
        0, ["あ", "い"], [None, None], ["A"], _role_style()
    )
    dialog._chips._selected = {0}
    captured: dict[str, object] = {}

    def get_text(parent, title, label, **kwargs):
        captured.update(parent=parent, title=title, label=label, kwargs=kwargs)
        return "合唱", True

    monkeypatch.setattr(lyrics_list, "fluent_get_text", get_text)
    dialog._create_role()

    assert captured == {
        "parent": dialog,
        "title": "新建角色",
        "label": "角色名称",
        "kwargs": {},
    }
    assert "合唱" in {button.text() for button in dialog._role_buttons}
    assert dialog.char_labels() == ["合唱", None]


def test_char_role_dialog_identifies_same_color_schemes_by_name(qapp):
    schemes = dict(Style().custom_style_schemes)
    schemes["同色A"] = SubtitleStyleScheme(fill_color="#336699")
    schemes["同色B"] = SubtitleStyleScheme(fill_color="#336699")
    dialog = lyrics_list._CharRoleDialog(
        0,
        ["甲", "乙"],
        ["同色A", "同色B"],
        ["同色A", "同色B"],
        Style(custom_style_schemes=schemes),
    )
    buttons = {button.text(): button for button in dialog._role_buttons}

    dialog._chips._selected = {0}
    dialog._chips.selectionChanged.emit()
    assert dialog._roles_label.text() == "当前分配：同色A"
    assert buttons["同色A"].isChecked()
    assert not buttons["同色B"].isChecked()
    assert dialog._chips.role_tooltip_text(0) == "角色方案：同色A"

    dialog._chips._selected = {0, 1}
    dialog._chips.selectionChanged.emit()
    assert dialog._roles_label.text() == "当前分配：混合（2 种方案）"
    assert not buttons["同色A"].isChecked()
    assert not buttons["同色B"].isChecked()

    buttons["同色B"].click()
    assert dialog.char_labels() == ["同色B", "同色B"]
    assert dialog._roles_label.text() == "当前分配：同色B"
    assert not buttons["同色A"].isChecked()
    assert buttons["同色B"].isChecked()


def test_char_role_options_match_current_property_panel_roles(qapp, monkeypatch, tmp_path):
    """逐字符编辑器的可选角色与角色导航同源：两边都以方案表为准。

    方案表是角色全集的唯一事实源。首次 ``set_roles`` 已把旧歌词标签物化成
    项目方案，之后内容被导入覆盖，这些方案仍在项目里，就仍是可分配角色
    （要清掉得由用户删除，删除时可迁移）；新出现的标签则被物化并登记。
    真实 N3 导入不会物化过渡标签——``_apply_project_role_options`` 在
    payload 覆盖完标签之后才跑。
    """
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("甲", 1000, role_label="1"),
                    TimingChar("乙", 1500, role_label="裏声"),
                    TimingChar("丙", 2000, role_label="标准配色2"),
                ],
                end_ms=3000,
            )
        ]
    )
    win._timing_track = track
    win._property_panel.set_roles(track.role_options)
    assert set(win._style.custom_style_schemes) >= {"1", "裏声", "标准配色2"}

    # 模拟 N3 的 char_role_labels 覆盖：内容里只剩两个标签，其中一个是新名字。
    track.lines[0].chars[0].role_label = "1"
    track.lines[0].chars[1].role_label = "【裏声】"
    track.lines[0].chars[2].role_label = None
    win._property_panel.set_roles(track.role_options)

    panel_roles = win._property_panel.role_names
    assert panel_roles == ["1", "【裏声】", "裏声", "标准配色2"]
    assert win._merged_role_options() == panel_roles
    assert set(panel_roles) == {
        name for name in win._style.custom_style_schemes if name != TITLE_SCHEME_NAME
    }


def test_imported_project_role_is_immediately_available_in_lyrics_panel(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("甲", 1000, role_label="原角色")], end_ms=2000)]
    )
    win._timing_track = track
    win._lyrics_panel.set_track(track)
    win._property_panel.set_roles(track.role_options)

    win._property_panel._import_preset_schemes(
        {
            "新导入配色": StylePreset(
                name="新导入配色",
                scheme=SubtitleStyleScheme(fill_color="#123456"),
            )
        }
    )

    assert win._merged_role_options() == ["原角色", "新导入配色"]
    assert win._lyrics_panel._role_options == ["原角色", "新导入配色"]
    assert "新导入配色" in win._style.custom_style_schemes


def test_unassigned_imported_project_role_round_trips_in_project_data(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._property_panel._import_preset_schemes(
        {
            "尚未分配": StylePreset(
                name="尚未分配",
                scheme=SubtitleStyleScheme(fill_color="#654321"),
            )
        }
    )

    assert win._project_document.role_names == ["尚未分配"]
    data = win._current_project_data()
    assert data["project_role_names"] == ["尚未分配"]

    restored = _make_window(qapp, monkeypatch)
    restored._apply_project_data(data)

    assert restored._property_panel.role_names == ["尚未分配"]
    assert restored._project_document.role_names == ["尚未分配"]
    assert restored._lyrics_panel._role_options == ["尚未分配"]
    assert restored._style.custom_style_schemes["尚未分配"].fill_color == "#654321"


def test_manual_role_order_survives_project_save_and_reopen(qapp, monkeypatch, tmp_path):
    """角色排序写回 .yurika，歌词先后顺序与已有角色绑定分别保留。"""
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    lrc = _write_demo_lrc(
        tmp_path / "roles.lrc",
        "【主唱】[00:01:00]甲[00:02:00]\n【和声】[00:03:00]乙[00:04:00]\n",
    )
    assert win.load_from_lrc(lrc) is not None
    panel = win._property_panel
    panel._add_custom_scheme("备用")
    panel.set_current_scheme_key("custom:和声")
    assert panel.role_names == ["主唱", "和声", "备用"]
    bindings = [[ch.role_label for ch in line.chars] for line in win._timing_track.lines]
    assert win._timing_track.role_options == ["主唱", "和声"]
    win._set_project_dirty(False)

    order = ["备用", "和声", "主唱"]
    panel.apply_role_order(order)
    assert panel.current_scheme_key() == "custom:和声"
    assert win._lyrics_panel._role_options == order
    assert win.has_unsaved_changes()
    path = tmp_path / "roles.yurika"
    assert win._write_project(path)
    assert load_render_project(path)["project_role_names"] == order
    panel.apply_role_order(order)
    assert not win.has_unsaved_changes()
    win.close()

    restored = _make_window(qapp, monkeypatch)
    assert restored._open_project_path(path, confirm_discard=False)
    assert restored._property_panel.role_names == restored._lyrics_panel._role_options == order
    assert restored._property_panel.current_scheme_key() == "custom:和声"
    assert [[ch.role_label for ch in line.chars] for line in restored._timing_track.lines] == bindings
    assert not restored.has_unsaved_changes()
    restored.close()


def test_legacy_role_order_appends_deferred_subtitle_roles(qapp, monkeypatch, tmp_path):
    """旧工程按内容初始化；副字幕加载前确认的人工顺序仍有效。"""
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    main = _write_demo_lrc(
        tmp_path / "main.lrc",
        "【A】[00:01:00]甲[00:02:00]\n【B】[00:03:00]乙[00:04:00]\n",
    )
    extra = _write_demo_lrc(tmp_path / "extra.lrc", "【C】[00:05:00]丙[00:06:00]\n")
    path = tmp_path / "legacy.yurika"
    save_render_project(path, {
        "subtitle_path": str(main),
        "extra_subtitle_sources": [{"name": "副字幕", "path": str(extra)}],
        "style": style_to_dict(Style()),
    })
    win = _make_window(qapp, monkeypatch)
    assert win._open_project_path(path, confirm_discard=False)
    win._project_deferred_load_timer.stop()
    assert win._property_panel.role_names == ["A", "B"]
    win._property_panel.apply_role_order(["B", "A"])
    win._process_project_deferred_load()
    assert win._extra_sources[0].track.role_options == ["C"]
    assert win._property_panel.role_names == win._lyrics_panel._role_options == ["B", "A", "C"]
    assert win._current_project_data()["project_role_names"] == ["B", "A", "C"]
    win.discard_unsaved()
    win.close()


def test_replacing_lrc_preserves_all_existing_project_roles(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    win._property_panel._add_custom_scheme("手动角色")

    tagged_lrc = tmp_path / "tagged.lrc"
    tagged_lrc.write_text(
        "【旧 LRC 角色】[00:01:00]甲[00:02:00]\n",
        encoding="utf-8-sig",
    )
    assert win.load_from_lrc(tagged_lrc) is not None
    assert win._property_panel.role_names == ["手动角色", "旧 LRC 角色"]

    plain_lrc = tmp_path / "plain.lrc"
    plain_lrc.write_text(
        "[00:01:00]乙[00:02:00]\n",
        encoding="utf-8-sig",
    )
    assert win.load_from_lrc(plain_lrc) is not None

    assert win._property_panel.role_names == ["手动角色", "旧 LRC 角色"]
    assert win._merged_role_options() == ["手动角色", "旧 LRC 角色"]
    assert {"手动角色", "旧 LRC 角色"} <= set(
        win._style.custom_style_schemes
    )

    data = win._current_project_data()
    assert data["project_role_names"] == ["手动角色", "旧 LRC 角色"]

    restored = _make_window(qapp, monkeypatch)
    restored._apply_project_data(data)

    assert restored._property_panel.role_names == ["手动角色", "旧 LRC 角色"]
    assert restored._lyrics_panel._role_options == ["手动角色", "旧 LRC 角色"]


def test_lyrics_panel_requests_one_role_for_multiple_selected_rows(qapp):
    panel = lyrics_list.LyricsPanel()
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=1500),
            TimingLine(chars=[TimingChar("乙", 2000)], end_ms=2500),
        ]
    )
    panel.set_track(track)
    emitted: list[tuple[list[int], str]] = []
    panel.roleChangeRequested.connect(
        lambda rows, name: emitted.append((list(rows), name))
    )

    panel._request_role_change([0, 1], "新导入配色")

    assert emitted == [([0, 1], "新导入配色")]


def test_selected_rows_context_menu_exposes_role_schemes(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=1500),
            TimingLine(chars=[TimingChar("乙", 2000)], end_ms=2500),
        ]
    )
    panel.set_track(track)
    panel.set_role_options(["新导入配色"])
    for row in (0, 1):
        for column in range(panel.table_widget.columnCount()):
            panel.table_widget.item(row, column).setSelected(True)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        lyrics_list._StableRoundMenu,
        "exec",
        lambda menu, *_args: captured.setdefault("menu", menu),
    )
    emitted: list[tuple[list[int], str]] = []
    panel.roleChangeRequested.connect(
        lambda rows, name: emitted.append((list(rows), name))
    )

    panel._show_context_menu(QPoint(4, 4))

    menu = captured["menu"]
    role_menu = next(
        submenu for submenu in menu._subMenus
        if submenu.title() == "应用角色方案"
    )
    target = next(
        action for action in role_menu.actions() if action.text() == "新导入配色"
    )
    target.trigger()
    assert emitted == [([0, 1], "新导入配色")]


def test_selected_rows_context_menu_toggles_wipe_reverse(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("甲", 1000)], end_ms=1500, wipe_reverse=True
            ),
            TimingLine(chars=[TimingChar("乙", 2000)], end_ms=2500),
        ]
    )
    panel.set_track(track)
    for row in (0, 1):
        for column in range(panel.table_widget.columnCount()):
            panel.table_widget.item(row, column).setSelected(True)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        lyrics_list._StableRoundMenu,
        "exec",
        lambda menu, *_args: captured.setdefault("menu", menu),
    )
    emitted: list[tuple[list[int], bool]] = []
    panel.wipeReverseRequested.connect(
        lambda rows, value: emitted.append((list(rows), value))
    )

    panel._show_context_menu(QPoint(4, 4))

    # 特效列摘要标注反向行
    assert "反向走字" in panel.table_widget.item(0, lyrics_list.COL_EFFECT).text()
    assert "反向走字" not in panel.table_widget.item(1, lyrics_list.COL_EFFECT).text()

    menu = captured["menu"]
    action = next(
        item for item in menu.actions() if item.text() == "反向走字"
    )
    assert action.isCheckable()
    assert not action.isChecked()  # 混合状态显示未勾选
    action.trigger()
    assert emitted == [([0, 1], True)]


def test_selected_rows_context_menu_marks_applied_layouts(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("甲", 1000)],
                end_ms=1500,
                layout_index=1,
            ),
            TimingLine(
                chars=[TimingChar("乙", 2000)],
                end_ms=2500,
                layout_index=2,
            ),
        ]
    )
    panel.set_style(
        Style(
            layouts=[
                subtitle_models.LyricsLayout(name="下寄せ3行"),
                subtitle_models.LyricsLayout(name="上寄せ2行"),
            ]
        )
    )
    panel.set_track(track)
    for row in (0, 1):
        for column in range(panel.table_widget.columnCount()):
            panel.table_widget.item(row, column).setSelected(True)
    captured: list[object] = []
    monkeypatch.setattr(
        lyrics_list._StableRoundMenu,
        "exec",
        lambda menu, *_args: captured.append(menu),
    )
    emitted: list[tuple[list[int], int]] = []
    panel.layoutChangeRequested.connect(
        lambda rows, index: emitted.append((list(rows), index))
    )

    panel._show_context_menu(QPoint(4, 4))

    menu = captured[-1]
    layout_menu = next(
        submenu for submenu in menu._subMenus if submenu.title() == "应用布局"
    )
    actions = {action.text(): action for action in layout_menu.actions()}
    assert actions["2 行布局（默认）"].icon().isNull()
    assert not actions["下寄せ3行"].icon().isNull()
    assert not actions["上寄せ2行"].icon().isNull()

    actions["上寄せ2行"].trigger()
    assert emitted == [([0, 1], 2)]

    panel.table_widget.clearSelection()
    for column in range(panel.table_widget.columnCount()):
        panel.table_widget.item(1, column).setSelected(True)
    panel._show_context_menu(
        QPoint(4, panel.table_widget.rowViewportPosition(1) + 4)
    )
    layout_menu = next(
        submenu
        for submenu in captured[-1]._subMenus
        if submenu.title() == "应用布局"
    )
    actions = {action.text(): action for action in layout_menu.actions()}
    assert actions["2 行布局（默认）"].icon().isNull()
    assert actions["下寄せ3行"].icon().isNull()
    assert not actions["上寄せ2行"].icon().isNull()


def test_batch_line_roles_apply_and_undo_as_one_command(
    qapp, monkeypatch, tmp_path
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("甲", 1000, role_label="A")], end_ms=1500
            ),
            TimingLine(
                chars=[TimingChar("乙", 2000, role_label="B")], end_ms=2500
            ),
        ]
    )
    win._timing_track = track
    win._lyrics_panel.set_track(track)
    win._property_panel.set_roles(["A", "B", "新导入配色"])
    win._clear_undo_history()

    win._on_lyrics_roles_changed([0, 1], "新导入配色")

    assert [[ch.role_label for ch in line.chars] for line in track.lines] == [
        ["新导入配色"],
        ["新导入配色"],
    ]
    assert [
        win._lyrics_panel.table_widget.item(row, lyrics_list.COL_ROLE).text()
        for row in (0, 1)
    ] == ["新导入配色", "新导入配色"]
    assert [
        win._lyrics_panel.table_widget.item(
            row, lyrics_list.COL_ROLE
        ).data(Qt.ItemDataRole.UserRole)
        for row in (0, 1)
    ] == ["新导入配色", "新导入配色"]
    assert len(win._undo_stack) == 1
    assert win._undo_stack[-1][0] == "char_roles_batch"

    win._undo_edit()
    assert [[ch.role_label for ch in line.chars] for line in track.lines] == [
        ["A"],
        ["B"],
    ]
    assert [
        win._lyrics_panel.table_widget.item(row, lyrics_list.COL_ROLE).text()
        for row in (0, 1)
    ] == ["A", "B"]
    win._redo_edit()
    assert [[ch.role_label for ch in line.chars] for line in track.lines] == [
        ["新导入配色"],
        ["新导入配色"],
    ]
    assert [
        win._lyrics_panel.table_widget.item(row, lyrics_list.COL_ROLE).text()
        for row in (0, 1)
    ] == ["新导入配色", "新导入配色"]


def test_lyrics_table_marks_mixed_role_rows(qapp):
    panel = lyrics_list.LyricsPanel()
    panel.set_style(_role_style())
    panel.set_track(_mixed_track())

    assert panel.table_widget.item(0, lyrics_list.COL_ROLE).text() == "混合"
    assert panel.table_widget.item(1, lyrics_list.COL_ROLE).text() == "A"


def test_line_role_overwrite_on_mixed_row_asks_confirmation(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    panel.set_style(_role_style())
    panel.set_track(_mixed_track())
    emitted: list[tuple[int, str]] = []
    panel.roleChanged.connect(lambda row, name: emitted.append((row, name)))

    monkeypatch.setattr(lyrics_list, "fluent_question", lambda *a, **k: False)
    panel.table_widget.item(0, lyrics_list.COL_ROLE).setData(
        Qt.ItemDataRole.UserRole, "B"
    )
    assert emitted == []
    # 取消后角色列还原混合显示
    assert panel.table_widget.item(0, lyrics_list.COL_ROLE).text() == "混合"

    monkeypatch.setattr(lyrics_list, "fluent_question", lambda *a, **k: True)
    panel.table_widget.item(0, lyrics_list.COL_ROLE).setData(
        Qt.ItemDataRole.UserRole, "A"
    )
    assert emitted == [(0, "A")]
    # 非混合行（单一角色）不弹确认
    panel.table_widget.item(1, lyrics_list.COL_ROLE).setData(
        Qt.ItemDataRole.UserRole, "B"
    )
    assert emitted[-1] == (1, "B")


@pytest.mark.parametrize("signal_name,args,label_index", [
    ("charRolesChanged", (0, ["合唱", None, "A"]), 1),
    ("guideCharRolesChanged", (0, [None], ["合唱", None, "A"]), 2),
    ("inlineCharEditChanged", (0, None, ["合唱", None, "A"], [None] * 3), 2),
])
@pytest.mark.parametrize("connection", [
    Qt.ConnectionType.AutoConnection, Qt.ConnectionType.QueuedConnection,
])
def test_character_role_signals_preserve_python_payloads(
    qapp, signal_name, args, label_index, connection,
):
    panel = lyrics_list.LyricsPanel()
    received = []
    signal = getattr(panel, signal_name)
    signal.connect(lambda *values: received.append(values), connection)
    signal.emit(*args)
    qapp.processEvents()

    assert len(received) == 1
    assert received[0] == args
    # The labels must cross neither a QVariantList conversion nor per-item
    # QVariant copies, including when Qt queues delivery until a later event.
    assert received[0][label_index] is args[label_index]


@pytest.mark.parametrize("labels", [["B", None, "A"], ["B"] * 3, [None] * 3])
def test_char_role_dialog_confirm_writes_back_with_undo_redo(
    qapp, monkeypatch, tmp_path, labels,
):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    track = _mixed_track()
    win._timing_track = track
    win._lyrics_panel.set_track(track)
    win._property_panel.set_style(_role_style())
    win._style = win._property_panel.subtitle_style
    win._lyrics_panel.set_role_options(["A", "B"])
    win._clear_undo_history()
    original_exec = lyrics_list._CharRoleDialog.exec
    captured = []

    def edit_and_confirm(dialog):
        captured.append(dialog)

        def confirm():
            for index, label in enumerate(labels):
                dialog._chips._selected = {index}
                dialog._chips.apply_role(label)
            dialog.accept()

        QTimer.singleShot(0, confirm)
        return original_exec(dialog)

    monkeypatch.setattr(lyrics_list._CharRoleDialog, "exec", edit_and_confirm)
    win._lyrics_panel._edit_char_roles(0)

    assert captured
    assert [ch.role_label for ch in track.lines[0].chars] == labels
    assert win._undo_stack[-1][0] == "char_roles"
    win._undo_edit()
    assert [ch.role_label for ch in track.lines[0].chars] == [None, "A", "A"]
    win._redo_edit()
    assert [ch.role_label for ch in track.lines[0].chars] == labels


def test_char_role_dialog_is_released_after_each_use(qapp, monkeypatch):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QDialog

    panel = lyrics_list.LyricsPanel()
    panel.set_track(_mixed_track())
    panel.set_role_options(["A", "B"])
    results = iter([QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected])
    monkeypatch.setattr(lyrics_list._CharRoleDialog, "exec", lambda _dialog: next(results))
    for _ in range(2):
        panel._edit_char_roles(0)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    # 确定和取消都不留下挂在面板上的隐藏弹窗。
    assert panel.findChildren(lyrics_list._CharRoleDialog) == []


def test_char_roles_write_back_with_undo_redo(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    track = _mixed_track()
    win._timing_track = track
    win._lyrics_panel.set_track(track)
    win._property_panel.set_style(_role_style())
    win._style = win._property_panel.subtitle_style
    win._clear_undo_history()

    win._on_lyrics_char_roles_changed(0, ["B", None, "A"])
    assert [ch.role_label for ch in track.lines[0].chars] == ["B", None, "A"]
    assert win._undo_stack and win._undo_stack[-1][0] == "char_roles"

    win._undo_edit()
    assert [ch.role_label for ch in track.lines[0].chars] == [None, "A", "A"]
    win._redo_edit()
    assert [ch.role_label for ch in track.lines[0].chars] == ["B", None, "A"]

    # 行级下拉整行覆盖同样可撤销
    win._on_lyrics_role_changed(1, "B")
    assert [ch.role_label for ch in track.lines[1].chars] == ["B", "B"]
    win._undo_edit()
    assert [ch.role_label for ch in track.lines[1].chars] == ["A", "A"]


def test_lyrics_table_uses_measured_fixed_columns_and_elastic_content(qapp):
    panel = lyrics_list.LyricsPanel()
    panel.resize(900, 480)
    panel.show()
    panel.set_style(Style(entry_anim="fade", exit_anim="fade"))
    panel.set_track(
        TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("一段用于测量的歌词内容", 1000)],
                    end_ms=2000,
                )
            ]
        )
    )
    qapp.processEvents()

    header = panel.table_widget.horizontalHeader()
    assert header.sectionResizeMode(lyrics_list.COL_LANE) == (
        lyrics_list.QHeaderView.ResizeMode.ResizeToContents
    )
    assert header.sectionResizeMode(lyrics_list.COL_ROLE) == (
        lyrics_list.QHeaderView.ResizeMode.Interactive
    )
    assert header.sectionResizeMode(lyrics_list.COL_EFFECT) == (
        lyrics_list.QHeaderView.ResizeMode.Interactive
    )
    assert header.sectionResizeMode(lyrics_list.COL_CONTENT) == (
        lyrics_list.QHeaderView.ResizeMode.Stretch
    )

    content_before = header.sectionSize(lyrics_list.COL_CONTENT)
    role_before = header.sectionSize(lyrics_list.COL_ROLE)
    delta = max(panel.fontMetrics().horizontalAdvance("宽"), 1)
    header.resizeSection(lyrics_list.COL_ROLE, role_before + delta)
    qapp.processEvents()

    assert header.sectionSize(lyrics_list.COL_ROLE) == role_before + delta
    assert header.sectionSize(lyrics_list.COL_CONTENT) == content_before - delta
    assert header.length() == panel.table_widget.viewport().width()

    role_after_drag = header.sectionSize(lyrics_list.COL_ROLE)
    effect_after_drag = header.sectionSize(lyrics_list.COL_EFFECT)
    content_after_drag = header.sectionSize(lyrics_list.COL_CONTENT)
    viewport_before_resize = panel.table_widget.viewport().width()
    panel.resize(panel.width() + delta * 3, panel.height())
    qapp.processEvents()
    viewport_growth = panel.table_widget.viewport().width() - viewport_before_resize

    assert header.sectionSize(lyrics_list.COL_ROLE) == role_after_drag
    assert header.sectionSize(lyrics_list.COL_EFFECT) == effect_after_drag
    assert header.sectionSize(lyrics_list.COL_CONTENT) == (
        content_after_drag + viewport_growth
    )
    panel.close()
    panel.deleteLater()
    qapp.processEvents()


def test_display_window_edit_defers_track_window_refresh(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("A", 1000)], end_ms=2000)]
    )
    win._timing_track = track

    preview_updates: list[TimingTrack] = []
    scheduled: list[bool] = []
    immediate_refreshes: list[bool] = []
    monkeypatch.setattr(win._preview_panel, "set_track", preview_updates.append)
    monkeypatch.setattr(
        win,
        "_schedule_tracks_view_window_refresh",
        lambda: scheduled.append(True),
    )
    monkeypatch.setattr(
        win,
        "_refresh_tracks_view_windows",
        lambda: immediate_refreshes.append(True),
    )

    win._refresh_after_display_edit(0)

    assert preview_updates == [track]
    assert scheduled == [True]
    assert immediate_refreshes == []
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_lyrics_table_effect_column_uses_measured_semantic_minimum(qapp):
    panel = lyrics_list.LyricsPanel()
    panel.resize(900, 480)
    panel.show()
    panel.set_style(Style(entry_anim="fade", exit_anim="fade"))
    panel.set_track(
        TimingTrack(
            lines=[TimingLine(chars=[TimingChar("歌词", 1000)], end_ms=2000)]
        )
    )
    qapp.processEvents()

    header = panel.table_widget.horizontalHeader()
    measured_minimum = panel._effect_minimum_width()
    header.resizeSection(lyrics_list.COL_EFFECT, 1)
    qapp.processEvents()

    assert measured_minimum > header.sectionSizeHint(lyrics_list.COL_EFFECT)
    assert header.sectionSize(lyrics_list.COL_EFFECT) == measured_minimum
    panel.close()
    panel.deleteLater()
    qapp.processEvents()


def test_lyrics_table_elides_long_effects_within_auto_and_manual_widths(qapp):
    panel = lyrics_list.LyricsPanel()
    panel.resize(900, 480)
    panel.show()
    line = TimingLine(chars=[TimingChar("一段需要完整显示的歌词", 1000)], end_ms=2000)
    track = TimingTrack(lines=[line])
    panel.set_track(track)
    qapp.processEvents()
    table = panel.table_widget
    header = table.horizontalHeader()
    effect = lyrics_list.COL_EFFECT
    minimum = table.minimumWidth()

    line.animation_override = LineAnimationOverride(
        entry_anim="slide_in", exit_anim="fade", karaoke_anim="none",
        scanline_enabled=False, karaoke_stroke_flash=False,
    )
    line.volume_head_override = line.lit_head_override = False
    panel.set_track(track)
    qapp.processEvents()
    summary = table.item(0, effect).text()
    assert table.fontMetrics().horizontalAdvance(summary) > lyrics_row_delegate.EFFECT_HINT_W
    assert header.sectionSize(effect) <= lyrics_row_delegate.EFFECT_HINT_W
    assert table.minimumWidth() == minimum
    assert table.textElideMode() == Qt.TextElideMode.ElideRight
    assert not table.wordWrap()
    assert summary in table.item(0, effect).toolTip()

    for width in (112, 240):
        header.resizeSection(effect, width)
        panel.set_track(track)
        qapp.processEvents()
        assert header.sectionSize(effect) == width
        assert table.item(0, effect).text() == summary
        lyric = table.item(0, lyrics_list.COL_CONTENT).text()
        assert header.sectionSize(lyrics_list.COL_CONTENT) > table.fontMetrics().horizontalAdvance(lyric)
    panel.close()
    panel.deleteLater()
    qapp.processEvents()


def test_lyrics_table_clamps_columns_to_viewport_and_exposes_minimum_width(qapp):
    """列宽双向钳制：拖不出 viewport、面板缩窄自动回收、最小宽传给 splitter。"""
    panel = lyrics_list.LyricsPanel()
    panel.resize(900, 480)
    panel.show()
    panel.set_style(Style(entry_anim="fade", exit_anim="fade"))
    panel.set_track(
        TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("一段用于测量的歌词内容", 1000)],
                    end_ms=2000,
                )
            ]
        )
    )
    qapp.processEvents()

    table = panel.table_widget
    header = table.horizontalHeader()
    # 横向滚动被禁用：列宽预算保证总宽 == viewport，不存在"滚出去"的内容
    assert table.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    # 各列语义下限之和成为表格最小宽，并经布局上传为面板的最小尺寸
    assert table.minimumWidth() > 0
    assert panel.minimumSizeHint().width() >= table.minimumWidth()

    # 特效列拖到再宽，内容列也最多缩到语义下限，总宽不超 viewport
    content_min = panel._content_minimum_width()
    header.resizeSection(lyrics_list.COL_EFFECT, 10_000)
    qapp.processEvents()
    assert header.length() == table.viewport().width()
    assert header.sectionSize(lyrics_list.COL_CONTENT) >= content_min

    # 面板缩窄后回收特效 / 角色列宽度，内容列仍保住下限
    panel.resize(table.minimumWidth() + 40, panel.height())
    qapp.processEvents()
    assert header.length() == table.viewport().width()
    assert header.sectionSize(lyrics_list.COL_CONTENT) >= content_min
    panel.close()
    panel.deleteLater()
    qapp.processEvents()


def test_project_payload_writes_head_override_rows() -> None:
    from krok_helper.subtitle_render.project.store import project_payload

    common = dict(
        subtitle_path=None,
        video_path=None,
        audio_path=None,
        style=Style(),
        screen={"width": 1920, "height": 1080, "fps": 60},
        selected_scheme_key=None,
        output={},
    )
    payload = project_payload(
        **common,
        line_volume_host_overrides=[True, None],
        line_volume_duration_overrides=[1800, None],
        line_lit_host_overrides=[None, False],
    )
    assert payload["line_volume_host_overrides"] == [True, None]
    assert payload["line_volume_duration_overrides"] == [1800, None]
    assert payload["line_lit_host_overrides"] == [None, False]
    # 全默认（None）时不落键，工程文件不膨胀。
    empty = project_payload(**common)
    assert "line_volume_host_overrides" not in empty
    assert "line_volume_duration_overrides" not in empty
    assert "line_lit_host_overrides" not in empty

    # 端到端通过 SubtitleProjectDocument.to_project_data 序列化与回放，防止自动保存/恢复崩溃。
    from krok_helper.subtitle_render.project.load import apply_track_project_data
    from krok_helper.subtitle_render.project.session import SubtitleProjectDocument

    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=1500, volume_duration_override_ms=2400),
            TimingLine(chars=[TimingChar("乙", 2000)], end_ms=2500),
        ]
    )
    doc = SubtitleProjectDocument()
    doc.timing_track = track
    saved = doc.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60},
        selected_scheme_key="",
        output={},
    )
    assert saved["line_volume_duration_overrides"] == [2400, None]

    reloaded = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=1500),
            TimingLine(chars=[TimingChar("乙", 2000)], end_ms=2500),
        ]
    )
    apply_track_project_data(reloaded, Style(), saved)
    assert reloaded.lines[0].volume_duration_override_ms == 2400
    assert reloaded.lines[1].volume_duration_override_ms is None

    # 清空覆盖后再序列化，不从 preserved_project_data 残留旧值。
    doc.remember_project_data(saved)
    track.lines[0].volume_duration_override_ms = None
    cleared = doc.to_project_data(
        screen={"width": 1920, "height": 1080, "fps": 60},
        selected_scheme_key="",
        output={},
    )
    assert "line_volume_duration_overrides" not in cleared


def test_selected_rows_context_menu_sets_head_overrides(qapp, monkeypatch):
    panel = lyrics_list.LyricsPanel()
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000)], end_ms=1500),
            TimingLine(chars=[TimingChar("乙", 2000)], end_ms=2500),
        ]
    )
    panel.set_track(track)
    for row in (0, 1):
        for column in range(panel.table_widget.columnCount()):
            panel.table_widget.item(row, column).setSelected(True)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        lyrics_list._StableRoundMenu,
        "exec",
        lambda menu, *_args: captured.setdefault("menu", menu),
    )
    emitted: list[tuple[list[int], object]] = []
    panel.volumeHostRequested.connect(
        lambda rows, value: emitted.append((list(rows), value))
    )

    panel._show_context_menu(QPoint(4, 4))

    # 三态子菜单：跟随默认（段首）/强制开启/强制关闭；默认无勾选。
    menu = captured["menu"]
    volume_menu = next(
        submenu for submenu in menu._subMenus if submenu.title() == "音量柱特效"
    )
    labels = {
        action.text(): action for action in volume_menu.actions()
    }
    assert set(labels) == {"跟随默认（段首）", "强制开启", "强制关闭"}
    assert labels["跟随默认（段首）"].isChecked()
    assert not labels["强制开启"].isChecked()

    labels["强制关闭"].trigger()
    assert emitted == [([0, 1], False)]

    # 摘要列标注覆盖状态。
    track.lines[0].volume_head_override = False
    panel.set_track(track)
    assert "音量柱特效强制关" in panel.table_widget.item(
        0, lyrics_list.COL_EFFECT
    ).text()
    assert "音量柱特效" not in panel.table_widget.item(
        1, lyrics_list.COL_EFFECT
    ).text()


def test_double_click_effect_column_edits_that_line_on_the_effects_page(qapp, monkeypatch, tmp_path):
    """真实窗口走一遍：双击特效列翻到特效页，修改立即写进工程，并能撤销。"""
    from krok_helper.subtitle_render.domain.line_effects import LineEffects

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    win = _make_window(qapp, monkeypatch)
    try:
        track = _mixed_track()
        win._timing_track = track
        win._lyrics_panel.set_track(track)
        panel = win._property_panel
        win._style = panel.subtitle_style
        win._clear_undo_history()
        win._lyrics_panel._edit_animation_rows([1])
        qapp.processEvents()
        board = panel._effect_board
        assert board.scope() == "lines" and board.lines.rows == (1,)
        assert board.scope_bar.title.toolTip() == "第 2 行：えお"
        board.lines.set_mode("volume", "off")
        board.lines._choose("entry.anim", entry_anim="glow_in", exit_anim="glow_out")
        line = track.lines[1]
        assert line.volume_head_override is False
        assert (line.animation_override.entry_anim, line.animation_override.exit_anim) == ("glow_in", "glow_out")
        assert LineEffects.of(track.lines[0]) == LineEffects()
        assert win._undo_stack[-1][0] == "line_effects"
        win._undo_edit()
        win._undo_edit()
        assert LineEffects.of(line) == LineEffects() and board.lines.effects == (LineEffects(),)
        win._redo_edit()
        assert line.volume_head_override is False and board.lines.mode("volume") == "off"
    finally:
        win.close()


def test_slow_watch_digest_keeps_heartbeat_and_settles_digest(
    qapp, monkeypatch, tmp_path
):
    """慢速 watch 摘要不占 GUI 线程：摘要阻塞期间事件心跳不停，落地后热重载照常。"""
    import threading
    import time
    from PyQt6.QtCore import QTimer
    from krok_helper.subtitle_render.frontend.project import source_watch

    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "slow-watch.lrc"
    lrc.write_text("[00:01:00]a[00:02:00]\n", encoding="utf-8-sig")
    gui_thread = threading.get_ident()
    digest = source_watch.subtitle_source_digest
    reads: list[int] = []
    digest_started = threading.Event()
    release_digest = threading.Event()

    def slow_digest(path):
        reads.append(threading.get_ident())
        if not digest_started.is_set():
            digest_started.set()
            # 明确握手：摘要一直阻塞到测试放行，杜绝时长赌博。
            assert release_digest.wait(10.0)
        return digest(path)

    tick_times: list[float] = []
    tick_timer = QTimer()
    tick_timer.setInterval(20)
    tick_timer.timeout.connect(lambda: tick_times.append(time.monotonic()))
    monkeypatch.setattr(source_watch, "subtitle_source_digest", slow_digest)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    try:
        assert win.load_from_lrc(lrc) is not None
        deadline = time.monotonic() + 10
        while not digest_started.is_set() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert digest_started.is_set(), "watch 摘要未在 worker 上启动"
        assert all(thread != gui_thread for thread in reads)

        # 摘要仍被阻塞时泵事件：若 GUI 线程在等摘要，这里不会积累心跳。
        tick_timer.start()
        pump_deadline = time.monotonic() + 0.5
        while time.monotonic() < pump_deadline:
            qapp.processEvents()
            time.sleep(0.005)
        tick_timer.stop()
        assert len(tick_times) >= 10, f"GUI 心跳只有 {len(tick_times)} 次"
        assert max(b - a for a, b in zip(tick_times, tick_times[1:])) < 0.5

        release_digest.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and win._watch_sync_inflight:
            qapp.processEvents()
            time.sleep(0.01)
        assert not win._watch_sync_inflight
        key = win._subtitle_source_key(lrc)
        state = win._source_watch_runtime.state(key)
        assert state is not None and state.seen_digest and not state.digest_pending
        assert win._timing_track.lines[0].chars[0].start_ms == 1000

        # 摘要落地后再改文件：热重载照常生效。
        lrc.write_text("[00:03:00]a[00:04:00]\n", encoding="utf-8-sig")
        win._on_subtitle_source_file_changed(str(lrc))
        deadline = time.monotonic() + 10
        while (
            time.monotonic() < deadline
            and win._timing_track.lines[0].chars[0].start_ms != 3000
        ):
            qapp.processEvents()
            time.sleep(0.01)
        assert win._timing_track.lines[0].chars[0].start_ms == 3000
    finally:
        release_digest.set()
        tick_timer.stop()
        win.close()


def test_project_open_progress_reaches_completion(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    project = tmp_path / "progress.yurika"
    save_render_project(project, {})
    seen: list[int] = []
    callback = win._on_project_load_progress

    def record(token, percent, message):
        seen.append(percent)
        callback(token, percent, message)

    monkeypatch.setattr(win, "_on_project_load_progress", record)
    try:
        assert win._open_project_path(project, confirm_discard=False)
        assert seen == sorted(seen)
        assert seen[-1] == 100
        assert win._project_load_tooltip is None
        assert win._project_load_progress_token is None
    finally:
        win.close()


def test_superseded_project_load_progress_tooltip_is_cleared(
    qapp, monkeypatch, tmp_path
):
    """上一轮加载残留的进度提示绝不能被新工程的装配串写、也不能永久留在屏幕上。"""
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "bg.mp4"
    video.write_bytes(b"stub")
    project = tmp_path / "deferred.yurika"
    save_render_project(
        project,
        {"background": {"kind": "video", "path": str(video)}},
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    monkeypatch.setattr(
        mw.SubtitleRenderWindow, "_probe", lambda self, path, label: None
    )
    try:
        assert win._open_project_path(project, confirm_discard=False)
        # 打开结束但延迟素材还在排队：进度提示归它所有。
        assert win._project_deferred_loads
        assert win._project_load_tooltip is not None
        stale = win._project_load_tooltip

        # 用户新建工程：队列被丢弃，工具提示必须一并收掉（不能停 90%）。
        win._new_project()
        assert win._project_load_tooltip is None
        assert win._project_deferred_loads == []
        assert not win._project_deferred_load_timer.isActive()
        try:
            assert stale.isHidden() is True
        except RuntimeError:
            pass  # 已被 deleteLater 回收也算收干净
    finally:
        win.close()


def test_deferred_load_failure_clears_queue_and_releases_suspension(
    qapp, monkeypatch, tmp_path
):
    """延迟素材装到一半炸掉：队列/进度提示必须收干净，否则外部源永远不再重载。"""
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "bg.mp4"
    video.write_bytes(b"stub")
    project = tmp_path / "deferred-fail.yurika"
    save_render_project(
        project, {"background": {"kind": "video", "path": str(video)}}
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    try:
        assert win._open_project_path(project, confirm_discard=False)
        assert win._project_deferred_loads
        win._project_deferred_load_timer.stop()

        def explode(_payload, **_kwargs):
            raise RuntimeError("素材加载炸了")

        monkeypatch.setattr(win, "_load_background_payload", explode)
        with pytest.raises(RuntimeError):
            win._process_project_deferred_load()
        assert win._project_deferred_loads == []
        assert not win._source_reload_suspended()
        assert win._project_load_tooltip is None
    finally:
        win.close()


def test_cancelled_project_open_leaves_a_clean_empty_project(
    qapp, monkeypatch, tmp_path
):
    """取消打开：作用域取消即中止装配，不留进度提示/延迟队列/半截身份。"""
    win = _make_window(qapp, monkeypatch)
    project = tmp_path / "cancel.yurika"
    save_render_project(project, {"subtitle_path": str(tmp_path / "missing.lrc")})
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    real_run = win._run_project_io
    triggered: list[bool] = []

    def cancel_then_run(work, *, label=""):
        if not triggered:
            triggered.append(True)
            # 模拟用户在守卫对话框点「取消」：作用域作废，后续阻塞读取立刻中止。
            assert win._io_scope is not None
            win._io_scope.cancel()
        return real_run(work, label=label)

    monkeypatch.setattr(win, "_run_project_io", cancel_then_run)
    try:
        assert win._open_project_path(project, confirm_discard=False) is False
        assert win._project_load_tooltip is None
        assert win._project_load_progress_token is None
        assert win._project_deferred_loads == []
        assert win._project_path is None
        assert win._project_dirty is False
        assert win._io_scope is None
    finally:
        win.close()


def test_superseded_assembly_aborts_without_overwriting_the_new_session(
    qapp, monkeypatch, tmp_path
):
    """装配中途被新代际接管：停止推进、不采纳旧工程身份、不留进度提示。"""
    win = _make_window(qapp, monkeypatch)
    project = tmp_path / "superseded.yurika"
    save_render_project(project, {"style": {"font_size_px": 42}})
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    real_run = win._run_project_io
    bumped: list[bool] = []

    def bumping(work, *, label=""):
        result = real_run(work, label=label)
        if label == "解析工程数据" and not bumped:
            bumped.append(True)
            # 模拟装配第一个 stage 之后另一个工程动作推进代际（例如 N3 导入完成）。
            win._begin_project_generation()
        return result

    monkeypatch.setattr(win, "_run_project_io", bumping)
    try:
        assert win._open_project_path(project, confirm_discard=False) is False
        assert bumped == [True]
        assert win._project_path is None
        assert win._project_dirty is False
        assert win._project_load_tooltip is None
        assert win._project_load_progress_token is None
        assert win._project_deferred_loads == []
    finally:
        win.close()


def test_failed_project_read_keeps_the_open_project_identity_intact(
    qapp, monkeypatch, tmp_path
):
    """打开损坏工程失败：不能顺手清掉当前工程的磁盘版本/缺失素材/延迟队列。"""
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    good = tmp_path / "good.yurika"
    save_render_project(good, {"subtitle_path": str(tmp_path / "missing.lrc")})
    bad = tmp_path / "broken.yurika"
    bad.write_text("not a project", encoding="utf-8")
    try:
        assert win._open_project_path(good, confirm_discard=False)
        revision = win._project_disk_revision
        missing = tuple(win._missing_resources)
        generation = win._project_generation
        assert revision is not None

        assert win._open_project_path(bad, confirm_discard=False) is False
        assert win._project_path == good
        assert win._project_disk_revision == revision
        assert tuple(win._missing_resources) == missing
        assert win._project_generation == generation
        assert win._project_load_tooltip is None
    finally:
        win.close()


def test_supersede_inside_subtitle_parse_keeps_old_track_out(
    qapp, monkeypatch, tmp_path
):
    """字幕解析的嵌套 I/O 期间被接管：旧解析结果不得写进新会话。"""
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "parsed.lrc"
    lrc.write_text("[00:01:00]a[00:02:00]\n", encoding="utf-8-sig")
    project = tmp_path / "supersede-parse.yurika"
    save_render_project(project, {"subtitle_path": str(lrc)})
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    real_run = win._run_project_io
    bumped: list[str] = []

    def bumping(work, *, label=""):
        result = real_run(work, label=label)
        if label == "解析字幕文件" and not bumped:
            bumped.append(label)
            win._begin_project_generation()
        return result

    monkeypatch.setattr(win, "_run_project_io", bumping)
    try:
        assert win._open_project_path(project, confirm_discard=False) is False
        assert bumped == ["解析字幕文件"]
        assert win._timing_track is None
        assert win._subtitle_path is None
        assert win._project_load_tooltip is None
    finally:
        win.close()


def test_deferred_asset_takeover_is_not_applied_to_the_new_session(
    qapp, monkeypatch, tmp_path
):
    """延迟素材逐项 I/O 期间被接管：该项不得写进新会话，也不再抛到定时器槽。"""
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "deferred-takeover.mp4"
    video.write_bytes(b"stub")
    project = tmp_path / "deferred-takeover.yurika"
    save_render_project(
        project, {"background": {"kind": "video", "path": str(video)}}
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    real_run = win._run_project_io
    bumped: list[str] = []

    def bumping(work, *, label=""):
        result = real_run(work, label=label)
        if label == "检查背景视频" and not bumped:
            bumped.append(label)
            win._begin_project_generation()
        return result

    monkeypatch.setattr(win, "_run_project_io", bumping)
    try:
        assert win._open_project_path(project, confirm_discard=False)
        assert win._project_deferred_loads
        win._project_deferred_load_timer.stop()
        win._process_project_deferred_load()  # 不得抛异常
        assert bumped == ["检查背景视频"]
        assert win._background_source is None or win._background_source.kind != "video"
    finally:
        win.close()


def test_superseded_assembly_leaves_media_and_deferred_queue_untouched(
    qapp, monkeypatch, tmp_path
):
    """接管发生在「检查字幕/素材」之后：旧字幕与旧延迟队列不得写进新会话。"""
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "old-subtitle.lrc"
    lrc.write_text("[00:01:00]a[00:02:00]\n", encoding="utf-8-sig")
    video = tmp_path / "old-bg.mp4"
    video.write_bytes(b"stub")
    project = tmp_path / "superseded-assets.yurika"
    save_render_project(
        project,
        {
            "subtitle_path": str(lrc),
            "background": {"kind": "video", "path": str(video)},
        },
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    real_run = win._run_project_io
    bumped: list[str] = []

    def bumping(work, *, label=""):
        result = real_run(work, label=label)
        # 只接管一次：在字幕检查返回后模拟另一工程动作完成装配。
        if label == "检查字幕文件" and not bumped:
            bumped.append(label)
            win._begin_project_generation()
        return result

    monkeypatch.setattr(win, "_run_project_io", bumping)
    try:
        assert win._open_project_path(project, confirm_discard=False) is False
        assert bumped == ["检查字幕文件"]
        assert win._timing_track is None
        assert win._subtitle_path is None
        assert win._project_deferred_loads == []
        assert win._background_source is None or win._background_source.kind != "video"
        assert win._project_load_tooltip is None
    finally:
        win.close()


def test_n3_import_result_from_an_older_generation_is_discarded(
    qapp, monkeypatch, tmp_path
):
    """N3 后台导入完成时代际已变：不能覆盖用户后来打开/编辑的工程。"""
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    try:
        win._begin_project_generation()
        stale_generation = win._project_generation
        win._begin_project_generation()
        result = SimpleNamespace(
            project_data={"style": style_to_dict(Style(font_size_px=123))},
            warnings=[],
        )
        win._finish_n3_import(
            result, tmp_path / "stale.n3proj", generation=stale_generation
        )
        assert win._style.font_size_px != 123
        assert win._project_dirty is False
    finally:
        win.close()


def test_n3_assembly_takeover_does_not_write_old_background(
    qapp, monkeypatch, tmp_path
):
    """非延迟装配（N3 导入）的媒体探测 I/O 期间被接管：旧背景不得写入新会话。"""
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "n3-bg.mp4"
    video.write_bytes(b"stub")
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    monkeypatch.setattr(
        win,
        "_probe",
        lambda path, label: mw.MediaInfo(
            path=Path(path),
            duration=10.0,
            video_streams=1,
            audio_streams=1,
            subtitle_streams=0,
            video_width=1280,
            video_height=720,
            video_fps=30.0,
        ),
    )
    real_run = win._run_project_io
    bumped: list[str] = []

    def bumping(work, *, label=""):
        result = real_run(work, label=label)
        if label == "检查背景视频" and not bumped:
            bumped.append(label)
            win._begin_project_generation()
        return result

    monkeypatch.setattr(win, "_run_project_io", bumping)
    result = SimpleNamespace(
        project_data={"background": {"kind": "video", "path": str(video)}},
        warnings=[],
    )
    try:
        win._finish_n3_import(result, tmp_path / "takeover.n3proj")
        assert bumped == ["检查背景视频"]
        assert win._video_path is None
        assert win._background_source is None or win._background_source.kind != "video"
        assert win._project_load_tooltip is None
    finally:
        win.close()


def test_io_timeout_is_reported_as_timeout_not_user_cancel(qapp, monkeypatch):
    """执行器超时必须给出常驻错误反馈，不能伪装成「已取消」。"""
    from krok_helper.subtitle_render.frontend.project.tasks import ProjectTaskTimeout

    win = _make_window(qapp, monkeypatch)
    notices: list[dict] = []
    monkeypatch.setattr(
        mw.InfoBar,
        "error",
        lambda **kwargs: notices.append(kwargs),
    )
    monkeypatch.setattr(
        mw.InfoBar,
        "info",
        lambda **kwargs: notices.append({"title": "cancel:" + str(kwargs.get("title", ""))}),
    )

    def timed_out(work, *, label=""):
        raise ProjectTaskTimeout("超时")

    monkeypatch.setattr(win, "_run_project_io", timed_out)
    try:
        assert win._run_cancelable_io(lambda: 1, label="x", owner="probe") is mw._IO_CANCELED
        assert notices and "加载超时" in str(notices[0].get("title", ""))
        assert notices[0].get("duration") == -1
        assert notices[0].get("isClosable") is True
        assert not any(str(item.get("title", "")).startswith("cancel:") for item in notices)
    finally:
        win.close()


def test_deferred_asset_timeout_is_reported_and_clears_queue(
    qapp, monkeypatch, tmp_path
):
    """延迟素材超时：常驻错误提示超时（不是「已取消」成功态），并清掉本队列。"""
    from krok_helper.subtitle_render.frontend.project.tasks import ProjectTaskTimeout

    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "timeout-bg.mp4"
    video.write_bytes(b"stub")
    project = tmp_path / "timeout-deferred.yurika"
    save_render_project(
        project, {"background": {"kind": "video", "path": str(video)}}
    )
    notices: list[str] = []
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(
        mw.InfoBar,
        "error",
        lambda **kwargs: notices.append(str(kwargs.get("title", ""))),
    )
    try:
        assert win._open_project_path(project, confirm_discard=False)
        assert win._project_deferred_loads
        win._project_deferred_load_timer.stop()

        def timed_out(work, *, label=""):
            raise ProjectTaskTimeout("超时")

        monkeypatch.setattr(win, "_run_project_io", timed_out)
        win._process_project_deferred_load()  # 不得把超时抛到定时器槽
        assert win._project_deferred_loads == []
        assert not win._source_reload_suspended()
        assert win._project_load_tooltip is None
        assert "加载超时" in notices
        assert not any("已取消" in item for item in notices)
    finally:
        win.close()


def test_read_failure_with_previous_deferred_queue_still_clears_progress(
    qapp, monkeypatch, tmp_path
):
    """上一工程延迟队列还在排队时，新工程读失败也要收掉本轮进度提示。"""
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "prev-bg.mp4"
    video.write_bytes(b"stub")
    good = tmp_path / "with-deferred.yurika"
    save_render_project(good, {"background": {"kind": "video", "path": str(video)}})
    bad = tmp_path / "broken2.yurika"
    bad.write_text("not a project", encoding="utf-8")
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    try:
        assert win._open_project_path(good, confirm_discard=False)
        assert win._project_deferred_loads
        assert win._project_load_tooltip is not None
        assert win._open_project_path(bad, confirm_discard=False) is False
        assert win._project_load_tooltip is None
        assert win._project_load_progress_token is None
    finally:
        win.close()


def test_stale_progress_token_cannot_finish_a_newer_load(qapp, monkeypatch, tmp_path):
    """旧一轮加载的 token 不能收掉/串写新一轮的工具提示。"""
    win = _make_window(qapp, monkeypatch)
    try:
        old_token = win._start_project_load_progress("旧工程", "旧")
        old_tooltip = win._project_load_tooltip
        new_token = win._start_project_load_progress("新工程", "新")
        new_tooltip = win._project_load_tooltip
        assert new_tooltip is not old_tooltip
        try:
            assert old_tooltip.isHidden() is True
        except RuntimeError:
            pass

        win._finish_project_load_progress("旧完成", old_token)
        assert win._project_load_tooltip is new_tooltip
        assert win._project_load_progress_token is new_token
        win._clear_project_load_progress(old_token)
        assert win._project_load_tooltip is new_tooltip

        win._on_project_load_progress(old_token, 99, "旧进度")
        assert win._project_load_tooltip is new_tooltip
        win._clear_project_load_progress(new_token)
        assert win._project_load_tooltip is None
    finally:
        win.close()


def test_external_reload_during_project_transaction_is_deferred_then_applied(
    qapp, monkeypatch, tmp_path
):
    """工程事务/渲染期间的异步重载结果必须延后，恢复后自动应用（不能吞掉）。"""
    import time

    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    lrc = tmp_path / "deferred-reload.lrc"
    lrc.write_text("[00:01:00]a[00:02:00]\n", encoding="utf-8-sig")
    try:
        assert win.load_from_lrc(lrc) is not None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and win._watch_sync_inflight:
            qapp.processEvents()
            time.sleep(0.01)
        key = win._subtitle_source_key(lrc)
        assert win._source_watch_runtime.state(key) is not None

        win._loading_project = True
        try:
            lrc.write_text("[00:03:00]a[00:04:00]\n", encoding="utf-8-sig")
            win._reload_external_subtitle_source(key)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and win._source_reload_inflight:
                qapp.processEvents()
                time.sleep(0.01)
            assert not win._source_reload_inflight
            # 延后期间不改轨道，但 key 必须留在 pending 等恢复后补跑。
            assert win._timing_track.lines[0].chars[0].start_ms == 1000
            assert key in win._source_watch_runtime.pending_keys
        finally:
            win._loading_project = False
        win._resume_source_reloads()
        deadline = time.monotonic() + 8
        while (
            time.monotonic() < deadline
            and win._timing_track.lines[0].chars[0].start_ms != 3000
        ):
            qapp.processEvents()
            time.sleep(0.01)
        assert win._timing_track.lines[0].chars[0].start_ms == 3000
    finally:
        win.close()


def test_deferred_asset_timer_chain_loads_background_video(qapp, monkeypatch, tmp_path):
    """延迟素材必须由定时器链路真正装完（不能只靠直接调用 _process_…）。"""
    import time

    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "timer-bg.mp4"
    video.write_bytes(b"stub")
    project = tmp_path / "timer.yurika"
    save_render_project(
        project, {"background": {"kind": "video", "path": str(video)}}
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    monkeypatch.setattr(
        win,
        "_probe",
        lambda path, label: mw.MediaInfo(
            path=Path(path),
            duration=10.0,
            video_streams=1,
            audio_streams=1,
            subtitle_streams=0,
            video_width=1280,
            video_height=720,
            video_fps=30.0,
        ),
    )
    try:
        assert win._open_project_path(project, confirm_discard=False)
        assert win._project_deferred_loads
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and win._project_deferred_loads:
            qapp.processEvents()
            time.sleep(0.02)
        assert win._project_deferred_loads == []
        assert win._background_source is not None
        assert win._background_source.kind == "video"
        assert win._project_load_tooltip is None
        assert not win._source_reload_suspended()
    finally:
        win.close()


def test_window_shutdown_releases_a_blocked_project_read(qapp, monkeypatch, tmp_path):
    """加载中被关窗/宿主强退：读取立即中止，不能把进程挂在嵌套事件循环里。"""
    import time

    win = _make_window(qapp, monkeypatch)
    project = tmp_path / "closing.yurika"
    save_render_project(project, {})
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    remote_open = win._project_controller.open

    def slow_open(path):
        time.sleep(1.0)
        return remote_open(path)

    monkeypatch.setattr(win._project_controller, "open", slow_open)
    QTimer.singleShot(120, win.shutdown_for_host_exit)
    started = time.monotonic()
    try:
        assert win._open_project_path(project, confirm_discard=False) is False
        elapsed = time.monotonic() - started
        assert elapsed < 2.5, f"关窗后仍等待了 {elapsed:.2f}s"
        assert win._project_load_tooltip is None
    finally:
        win.close()


def test_load_pump_animates_and_throttles_the_progress_tooltip(qapp, monkeypatch):
    """加载期间的进度动画不能停：分步驱动 tooltip 的旋转并在其节拍内节流。"""
    from PyQt6.QtCore import QEvent, QObject

    class _PaintCounter(QObject):
        def __init__(self) -> None:
            super().__init__()
            self.count = 0

        def eventFilter(self, obj, event):  # noqa: N802 — Qt API
            if event.type() == QEvent.Type.Paint:
                self.count += 1
            return False

    win = _make_window(qapp, monkeypatch)
    try:
        win.show()
        qapp.processEvents()
        win._start_project_load_progress()
        tooltip = win._project_load_tooltip
        assert tooltip is not None
        counter = _PaintCounter()
        tooltip.installEventFilter(counter)

        win._load_animation_pumped_at = 0.0
        angle_before = tooltip.rotateAngle
        win._pump_load_events()
        angle_after_first = tooltip.rotateAngle
        assert angle_after_first != angle_before, "进度动画未被推进"
        pumped = counter.count
        if tooltip.isVisible():
            assert pumped >= 1, "进度提示没有重绘"

        # 同一 45ms 节拍内的重复调用必须 no-op，避免把加载拖慢。
        win._pump_load_events()
        assert counter.count == pumped
        assert tooltip.rotateAngle == angle_after_first
    finally:
        win.close()


def test_large_lyrics_table_fill_yields_between_batches(qapp, monkeypatch):
    """超大列表逐行填充时按批让出；普通歌曲不分批（保持既有同步时序）。"""
    from krok_helper.subtitle_render.domain.timing import (
        TimingChar,
        TimingLine,
        TimingTrack,
    )

    win = _make_window(qapp, monkeypatch)
    try:
        yields: list[int] = []
        large = TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("a", index * 1000)],
                    end_ms=index * 1000 + 900,
                )
                for index in range(800)
            ]
        )
        win._lyrics_panel.set_track(large, yield_cb=lambda: yields.append(1))
        assert yields, "大列表填充必须在批间让出"
        assert win._lyrics_panel._table.rowCount() >= 800
        header = win._lyrics_panel._table.horizontalHeader()
        assert (
            header.sectionResizeMode(lyrics_list.COL_LANE)
            == lyrics_list.QHeaderView.ResizeMode.ResizeToContents
        ), "填充期间的轨列临时 Fixed 必须还原"

        yields.clear()
        medium = TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("c", index * 1000)],
                    end_ms=index * 1000 + 900,
                )
                for index in range(399)
            ]
        )
        win._lyrics_panel.set_track(medium, yield_cb=lambda: yields.append(1))
        assert yields == [], "低于阈值的中等列表不应走分批让出"

        yields.clear()
        small = TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("b", index * 1000)],
                    end_ms=index * 1000 + 900,
                )
                for index in range(4)
            ]
        )
        win._lyrics_panel.set_track(small, yield_cb=lambda: yields.append(1))
        assert yields == []
    finally:
        win.close()


def test_project_open_builds_the_lyrics_table_only_once(
    qapp, monkeypatch, tmp_path
):
    """装配只应整表重建一次：_apply_timing_track 的首建被跳过，副源不再重建。"""
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "once.lrc"
    lrc.write_text("[00:01:00]あ[00:01:50]い[00:02:00]\r\n", encoding="utf-8-sig")
    project = tmp_path / "once.yurika"
    save_render_project(project, {"subtitle_path": str(lrc)})
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)

    builds: list[object] = []
    original = win._lyrics_panel.set_track

    def spy(track, **kwargs):
        if track is not None:
            builds.append(track)
        return original(track, **kwargs)

    monkeypatch.setattr(win._lyrics_panel, "set_track", spy)
    try:
        assert win._open_project_path(project, confirm_discard=False)
        assert len(builds) == 1, f"主表应只构建一次，实际 {len(builds)} 次"
    finally:
        win.close()


def test_loading_window_result_is_applied_during_assembly(qapp, monkeypatch):
    """deferred 的嵌套 ffprobe 期间到达的轨道窗口结果不能被丢弃。"""
    win = _make_window(qapp, monkeypatch)
    applied: list[object] = []
    monkeypatch.setattr(
        win._tracks_view,
        "set_display_windows",
        lambda windows: applied.append(windows),
    )
    try:
        win._timing_track = SimpleNamespace(lines=[])
        win._tracks_window_generation = 7
        windows = {"main": object()}
        win._loading_project = True
        win._tracks_window_rerun_pending = False
        win._on_tracks_view_windows_ready(7, windows)
        assert applied == [windows]
        assert win._tracks_window_rerun_pending is False
    finally:
        win.close()


def test_shutdown_stops_layout_check_tooltip_and_timers(qapp, monkeypatch):
    """关窗后余白检查不得再创建/显示进度提示。"""
    win = _make_window(qapp, monkeypatch)
    try:
        win._margin_check_timer.start()
        win._layout_check_tooltip_timer.start()
        win.shutdown_for_host_exit()
        assert not win._margin_check_timer.isActive()
        assert not win._layout_check_tooltip_timer.isActive()
        assert win._layout_check_tooltip is None
        # 关窗后的迟到调用同样不得创建提示。
        win._show_layout_check_tooltip()
        assert win._layout_check_tooltip is None
    finally:
        win.close()


def test_missing_resources_reuse_the_worker_snapshot(qapp, monkeypatch, tmp_path):
    """缺素材工程不能在 GUI 线程再 deepcopy 一份完整工程。"""
    win = _make_window(qapp, monkeypatch)
    missing = tmp_path / "missing-subtitle.lrc"
    project = tmp_path / "missing.yurika"
    save_render_project(project, {"subtitle_path": str(missing)})
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    try:
        assert win._open_project_path(project, confirm_discard=False)
        session = win._project_session
        document = win._project_document
        assert session.missing_resources
        assert (
            session.missing_resource_source_data
            is document.preserved_project_data
        )
    finally:
        win.close()


def test_yurika_sug_ipa_roundtrip_keeps_graphemes_and_checkpoints(qapp, monkeypatch, tmp_path):
    from test_subtitle_render_sug_project import _sample_sug_project
    from strange_uta_game.backend.domain import Ruby, RubyPart
    from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser
    from krok_helper.subtitle_render.native.protocol import track_to_ir

    project = _sample_sug_project()
    char = project.sentences[0].characters[0]
    char.char = "t͡ʃ"
    char.ruby = Ruby(parts=[RubyPart("ɛ̃"), RubyPart("t͡ʃ")])
    source = tmp_path / "ipa.sug"
    SugProjectParser.save(project, str(source))
    win = _make_window(qapp, monkeypatch)
    win._apply_project_data({"subtitle_path": str(source), "style": style_to_dict(Style())})
    before = track_to_ir(win._timing_track)
    path = tmp_path / "ipa.yurika"
    assert win._write_project(path)
    win._new_project()
    win._apply_project_data(load_render_project(path))
    assert track_to_ir(win._timing_track) == before
    assert win._timing_track.lines[0].chars[0].text == "t͡ʃ"
    assert win._timing_track.rubies[0].reading_parts == ["ɛ̃", "t͡ʃ"]


def test_error_info_bar_persists_until_closed_and_deduplicates(qapp, monkeypatch):
    """Skia/GPU 等错误提示必须常驻（duration=-1）、支持点 × 关闭、可复制且同类去重。"""
    from PyQt6.QtCore import Qt

    win = _make_window(qapp, monkeypatch)
    try:
        win.resize(960, 640)
        win.show()
        qapp.processEvents()

        win._show_gpu_preview_fallback("Skia 渲染失败详情 #1")
        qapp.processEvents()

        skia_key = "gpu-preview-fallback:Skia 字幕渲染"
        assert skia_key in win._active_error_info_bars
        first_bar = win._active_error_info_bars[skia_key]
        assert first_bar.duration == -1
        assert first_bar.isClosable is True
        assert first_bar.orient == Qt.Orientation.Vertical
        assert first_bar.position == mw.InfoBarPosition.BOTTOM_RIGHT
        assert bool(
            first_bar.contentLabel.textInteractionFlags()
            & Qt.TextInteractionFlag.TextSelectableByMouse
        )

        # 同类错误再次触发应替换旧条而不是堆叠两条。
        win._show_gpu_preview_fallback("Skia 渲染失败详情 #2")
        qapp.processEvents()
        second_bar = win._active_error_info_bars[skia_key]
        assert second_bar is not first_bar
        assert len(win._active_error_info_bars) == 1
        assert "详情 #2" in second_bar.content

        # 不同类别的错误（如自动保存失败）应与渲染错误共存。
        win._on_recovery_auto_save_failure(
            Path("recovery.json"),
            win._project_generation,
            1,
            1,
            "磁盘空间不足",
        )
        qapp.processEvents()
        assert len(win._active_error_info_bars) == 2
        assert "auto-save-failed" in win._active_error_info_bars
        assert win._active_error_info_bars["auto-save-failed"].duration == -1

        # 用户点击右上角 × 后仅关闭对应错误条。
        second_bar.closeButton.click()
        qapp.processEvents()
        assert skia_key not in win._active_error_info_bars
        assert "auto-save-failed" in win._active_error_info_bars

        # 关窗收尾会统一清理尚未关闭的常驻错误条。
        win.shutdown_for_host_exit()
        assert win._active_error_info_bars == {}
    finally:
        win.close()


def test_warning_and_success_info_bars_remain_auto_dismiss(qapp, monkeypatch):
    """warning（如字幕溢出画面）和 success（如跨模块转交）提示维持有限时长自动消失。"""
    from PyQt6.QtWidgets import QWidget

    import krok_helper.gui_qt as gui_qt

    win = _make_window(qapp, monkeypatch)
    warnings: list[dict] = []
    errors: list[dict] = []
    successes: list[dict] = []
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: warnings.append(kwargs))
    monkeypatch.setattr(mw.InfoBar, "error", lambda **kwargs: errors.append(kwargs))
    monkeypatch.setattr(
        gui_qt.InfoBar, "success", lambda **kwargs: successes.append(kwargs)
    )
    host_widget = QWidget()
    try:
        win._on_layout_issues_ready(
            win._margin_check_generation,
            [
                mw._LayoutIssue(
                    track_index=0,
                    source_name="",
                    warning=mw.LayoutMarginWarning(
                        line_index=0,
                        text="溢出测试行",
                        level="overflow",
                        left=-12.0,
                        right=1932.0,
                    ),
                )
            ],
        )
        assert warnings and warnings[0]["title"] == "字幕溢出画面"
        assert warnings[0]["duration"] > 0
        assert errors == []

        gui_qt.KrokHelperQtApp._show_handoff_toast(
            SimpleNamespace(page_stack=host_widget),
            "成片已交给下一步",
            "已将成片放入第 6 步。",
        )
        assert successes and successes[0]["title"] == "成片已交给下一步"
        assert successes[0]["duration"] > 0
    finally:
        host_widget.close()
        win.close()
