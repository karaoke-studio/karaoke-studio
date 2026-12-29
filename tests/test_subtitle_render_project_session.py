"""Focused lifecycle contracts for subtitle project session state."""

from __future__ import annotations

from pathlib import Path

from krok_helper.subtitle_render.project.session import SubtitleProjectSession


def test_guide_role_prompt_suppression_lasts_only_for_the_open_project(tmp_path):
    session = SubtitleProjectSession()
    assert not session.suppress_guide_role_prompt
    session.suppress_guide_role_prompt = True
    session.mark_dirty()
    revision = session.begin_save()
    session.complete_save(path=tmp_path / "project.yurika", disk_revision=None, saved_revision=revision)
    assert session.suppress_guide_role_prompt
    assert not SubtitleProjectSession().suppress_guide_role_prompt
    session.begin_generation()
    assert not session.suppress_guide_role_prompt


def test_hidden_lines_are_sparse_per_track_and_cleared_after_show_all():
    from krok_helper.subtitle_render.domain.models import TimingTrack, TimingLine, TimingChar
    from krok_helper.subtitle_render.project.load import apply_track_project_data
    from krok_helper.subtitle_render.project.session import ExtraSubtitleSource, SubtitleProjectDocument

    def lyrics(*times):
        return TimingTrack(lines=[TimingLine(chars=[TimingChar("同", ms)]) for ms in times])

    main, extra = lyrics(1000, 2000), lyrics(1000, 2000)
    doc = SubtitleProjectDocument(timing_track=main, subtitle_path=Path("main.lrc"),
                                  extra_sources=[ExtraSubtitleSource("chorus", Path("chorus.lrc"), extra)])

    def save():
        return doc.to_project_data(screen={}, selected_scheme_key="", output={})

    assert "hidden_lines" not in save()
    main.lines[1].hidden = extra.lines[0].hidden = True
    data = save()
    side = data["extra_subtitle_sources"][0]
    assert data["hidden_lines"] == {"lyrics": [["同", 2000]]}
    assert side["hidden_lines"] == {"lyrics": [["同", 1000]]}
    for item, expected in ((data, [False, False, True]), (side, [False, True, False])):
        reopened = lyrics(500, 1000, 2000)
        assert not apply_track_project_data(reopened, doc.style, item).unmatched_hidden_lines
        assert [line.hidden for line in reopened.lines] == expected
    ambiguous = lyrics(2000, 2000)
    assert apply_track_project_data(ambiguous, doc.style, data).unmatched_hidden_lines == 1
    assert not any(line.hidden for line in ambiguous.lines)
    doc.remember_project_data(data)
    main.lines[1].hidden = extra.lines[0].hidden = False
    updated = save()
    assert "hidden_lines" not in updated
    assert "hidden_lines" not in updated["extra_subtitle_sources"][0]


def test_save_does_not_resurrect_removed_inline_guide_indices() -> None:
    from krok_helper.subtitle_render.project.session import _merge_preserved_project_data

    for stale in ("g11", {"name": "N3 Emoji 【58】", "future": True}):
        source = {"line_inline_guide_symbols": [{"0": "g1", "11": stale}],
                  "extra_subtitle_sources": [{"path": "chorus.sug",
                      "line_inline_guide_symbols": [{"0": "g1", "7": stale}]}]}
        current = {"line_inline_guide_symbols": [{"0": "g1"}],
                   "extra_subtitle_sources": [{"path": "chorus.sug",
                       "line_inline_guide_symbols": [{"0": "g1"}]}]}
        saved = _merge_preserved_project_data(source, current)
        assert saved["line_inline_guide_symbols"] == [{"0": "g1"}]
        assert saved["extra_subtitle_sources"][0]["line_inline_guide_symbols"] == [{"0": "g1"}]


def test_inline_guide_merge_preserves_unknown_fields_on_retained_symbols() -> None:
    from krok_helper.subtitle_render.project.session import _merge_preserved_project_data

    saved = _merge_preserved_project_data(
        {"line_inline_guide_symbols": [{"0": {"name": "old", "future": 42}}]},
        {"line_inline_guide_symbols": [{"0": {"name": "new"}}]},
    )
    assert saved["line_inline_guide_symbols"] == [{"0": {"name": "new", "future": 42}}]


def test_project_session_remembers_and_resolves_missing_resources(
    tmp_path: Path,
) -> None:
    subtitle = tmp_path / "missing.sug"
    audio = tmp_path / "missing.flac"
    source = {"subtitle_path": str(subtitle), "audio_path": str(audio)}
    session = SubtitleProjectSession()

    session.remember_missing_resources(
        [("主字幕", subtitle), ("独立音频", audio)],
        source,
    )
    source["subtitle_path"] = "changed"

    assert session.missing_resources == (("主字幕", subtitle), ("独立音频", audio))
    assert session.unresolved_resource_labels == {"主字幕", "独立音频"}
    assert session.missing_resource_source_data == {
        "subtitle_path": str(subtitle),
        "audio_path": str(audio),
    }

    assert session.resolve_missing_resource_labels({"主字幕"}) is True
    assert session.missing_resources == (("独立音频", audio),)
    assert session.missing_resource_source_data is not None
    assert session.resolve_missing_resource_labels({"独立音频"}) is True
    assert session.missing_resources == ()
    assert session.missing_resource_source_data is None


def test_project_session_merges_only_still_unresolved_references(
    tmp_path: Path,
) -> None:
    subtitle = tmp_path / "main.sug"
    background = tmp_path / "background.png"
    audio = tmp_path / "audio.flac"
    chorus = tmp_path / "chorus.lrc"
    existing = tmp_path / "existing.lrc"
    source = {
        "subtitle_path": str(subtitle),
        "audio_path": str(audio),
        "background": {"kind": "image", "path": str(background)},
        "extra_subtitle_sources": [
            {"name": "和声", "path": str(chorus), "future": {"value": 1}},
        ],
    }
    session = SubtitleProjectSession()
    session.remember_missing_resources(
        [
            ("主字幕", subtitle),
            ("背景图片", background),
            ("独立音频", audio),
            ("副字幕「和声」", chorus),
        ],
        source,
    )

    merged = session.merge_unresolved_resource_references(
        {"extra_subtitle_sources": [{"name": "现有", "path": str(existing)}]}
    )

    assert merged["subtitle_path"] == str(subtitle)
    assert merged["audio_path"] == str(audio)
    assert merged["background"] == source["background"]
    assert merged["extra_subtitle_sources"] == [
        {"name": "现有", "path": str(existing)},
        {"name": "和声", "path": str(chorus), "future": {"value": 1}},
    ]


def test_project_session_merge_returns_original_when_nothing_is_unresolved() -> None:
    payload = {"style": {}}

    assert SubtitleProjectSession().merge_unresolved_resource_references(payload) is payload


def test_project_session_owns_save_state_transitions(tmp_path: Path) -> None:
    original = tmp_path / "original.yurika"
    saved = tmp_path / "saved.yurika"
    disk_revision = object()
    session = SubtitleProjectSession(
        path=original,
        dirty=True,
        revision=7,
        save_error="old error",
    )

    revision_at_save = session.begin_save()

    assert revision_at_save == 7
    assert session.saving is True
    assert session.save_error is None
    assert session.dirty is True

    session.fail_save("disk full")
    assert session.saving is False
    assert session.save_error == "disk full"
    assert session.path == original
    assert session.revision == 7
    assert session.dirty is True

    assert session.begin_save() == 7
    session.complete_save(
        path=saved,
        disk_revision=disk_revision,
        saved_revision=7,
    )
    assert session.path == saved
    assert session.disk_revision is disk_revision
    assert session.saved_revision == 7
    assert session.saving is False
    assert session.save_error is None
    assert session.dirty is True


def test_project_session_records_pre_save_inspection_failure() -> None:
    session = SubtitleProjectSession(dirty=True, revision=3, saving=True)

    session.record_save_inspection_failure("cannot inspect")

    assert session.saving is False
    assert session.save_error == "cannot inspect"
    assert session.dirty is True
    assert session.revision == 3


def test_project_session_adopts_named_and_unnamed_project_identity(
    tmp_path: Path,
) -> None:
    project = tmp_path / "song.yurika"
    missing = tmp_path / "missing.sug"
    disk_revision = object()
    session = SubtitleProjectSession(path=tmp_path / "old.yurika")

    session.adopt_project_identity(
        path=project,
        disk_revision=disk_revision,
        missing_resources=[("主字幕", missing)],
        source_data={"subtitle_path": str(missing)},
    )

    assert session.path == project
    assert session.disk_revision is disk_revision
    assert session.missing_resources == (("主字幕", missing),)
    assert session.unresolved_resource_labels == {"主字幕"}

    session.adopt_project_identity(path=None, disk_revision=None)

    assert session.path is None
    assert session.disk_revision is None
    assert session.missing_resources == ()
    assert session.unresolved_resource_labels == set()
    assert session.missing_resource_source_data is None
