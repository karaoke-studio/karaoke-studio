"""Step 7 page: form to plan, edit mode, archive list and language switching."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication

from krok_helper.bilibili_publish import page as page_module
from krok_helper.bilibili_publish.api import Account, Partition, SeasonSection
from krok_helper.bilibili_publish.models import (
    COPYRIGHT_REPRINT,
    ArchiveDraft,
    ArchiveSummary,
    ScheduleWindow,
    VideoPart,
)
from krok_helper.bilibili_publish.page import BilibiliPublishPage, PublishHost, _Metadata
from krok_helper.localization import apply_language


@pytest.fixture
def page(monkeypatch):
    QApplication.instance() or QApplication([])
    calls: list = []
    host = SimpleNamespace(
        track_background_task=lambda task: task,
        resolve_ffmpeg_dir=lambda: None,
        bilibili_cookie_manager=lambda: None,
        open_bilibili_login=lambda: calls.append("login"),
    )
    assert isinstance(host, PublishHost)
    widget = BilibiliPublishPage(host)
    # No network in these tests: background work is recorded, not run.
    monkeypatch.setattr(widget, "_run", lambda runner, ok, fail=None, **_kw: calls.append(("run", runner, ok)))
    yield widget, calls
    widget.deleteLater()


def _metadata() -> _Metadata:
    return _Metadata(
        account=Account(mid=7, name="me", face=""),
        partitions=[Partition(31, "翻唱", "音乐"), Partition(24, "MAD·AMV", "动画")],
        sections=[SeasonSection(1, "卡拉OK合集", 2, "正片")],
        schedule=ScheduleWindow(1_000, 2_000_000_000),
    )


def test_handoff_from_hires_adds_parts_once_and_marks_lossless(page, tmp_path) -> None:
    widget, _calls = page
    on = tmp_path / "歌_on.mp4"
    off = tmp_path / "歌_off.mp4"
    for path in (on, off):
        path.write_bytes(b"\0")

    assert widget.add_videos([on, off], hires=True) == 2
    assert widget.add_videos([on]) == 0

    assert widget.parts_table.rowCount() == 2
    assert widget.parts_table.item(1, 0).text() == "歌_off"
    assert widget.title_edit.text() == "歌_on"
    assert widget.lossless_check.isChecked()


def test_metadata_fills_choices_and_enables_submit(page) -> None:
    widget, calls = page
    assert not widget.submit_button.isEnabled()
    assert widget.login_button.isVisibleTo(widget)

    widget._on_metadata_loaded(_metadata())

    assert widget.submit_button.isEnabled()
    assert not widget.login_button.isVisibleTo(widget)
    assert [widget.partition_combo.itemData(i) for i in range(widget.partition_combo.count())] == [0, 31, 24]
    assert widget.partition_combo.itemText(1) == "音乐 › 翻唱"
    assert widget.season_combo.itemText(1) == "卡拉OK合集"
    assert any(call[0] == "run" for call in calls)  # archive list requested


def test_form_becomes_a_plan(page, tmp_path) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\0")
    widget.add_videos([video])
    widget.title_edit.setText("  【KTV】歌  ")
    widget._select_data(widget.partition_combo, 31)
    widget.tags_edit.setText("卡拉OK，字幕、Lin-K")
    widget.desc_edit.setPlainText("简介")
    widget._select_data(widget.copyright_combo, COPYRIGHT_REPRINT)
    widget.source_edit.setText("BV1source")
    widget._select_data(widget.season_combo, 2)
    widget.close_danmu_check.setChecked(True)

    plan = widget._build_plan()

    draft = plan.draft
    assert (draft.title, draft.tid, draft.tags) == ("【KTV】歌", 31, ["卡拉OK", "字幕", "Lin-K"])
    assert draft.copyright == COPYRIGHT_REPRINT and draft.source == "BV1source" and draft.no_reprint == 0
    assert draft.up_close_danmu is True and draft.up_close_reply is False
    assert plan.season_section_id == 2 and plan.schedule == _metadata().schedule
    assert [part.path for part in plan.parts] == [video]


def test_submit_without_cover_explains_instead_of_uploading(page, tmp_path, monkeypatch) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\0")
    widget.add_videos([video])
    widget._select_data(widget.partition_combo, 31)
    widget.tags_edit.setText("a")
    messages: list[str] = []
    monkeypatch.setattr(page_module, "show_fluent_info", lambda _parent, message, **_kw: messages.append(message))

    widget._start_publish()

    assert messages == ["请设置封面。"]
    assert widget._publish_task is None


def test_edit_mode_keeps_archive_fields_and_hides_unknown_switches(page) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    draft = ArchiveDraft(
        title="旧", tid=24, tags=["a", "b"], aid=123, cover="https://old/c.jpg",
        videos=[VideoPart("n1", "P1", cid=1001)], extra={"human_type2": {"id": 1003}},
    )

    widget._enter_edit_mode("BV1xx", draft, b"")
    widget.title_edit.setText("新")
    plan = widget._build_plan()

    assert widget.submit_button.text() == "保存修改"
    assert widget.edit_banner.isVisibleTo(widget)
    assert not widget.close_danmu_check.isVisibleTo(widget)
    assert plan.draft.aid == 123 and plan.draft.title == "新" and plan.draft.tid == 24
    assert plan.draft.extra == {"human_type2": {"id": 1003}}
    assert plan.draft.cover == "https://old/c.jpg" and plan.cover_image == b""
    assert plan.draft.up_close_danmu is None
    assert [part.existing.cid for part in plan.parts] == [1001]

    widget._leave_edit_mode()

    assert widget.submit_button.text() == "投稿"
    assert widget._editing is None and widget.parts_table.rowCount() == 0


def test_joint_archives_of_others_cannot_be_edited(page) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    widget._archives = [
        ArchiveSummary(1, "BV1own", "自己的", "", 0, "已通过", 5, mid=7),
        ArchiveSummary(2, "BV1coop", "合作的", "", 0, "已通过", 5, mid=99, is_joint=True),
    ]
    widget._archive_total = 2
    widget._render_archive_rows()

    widget.archive_table.selectRow(0)
    assert widget.edit_archive_button.isEnabled()
    widget.archive_table.selectRow(1)
    assert not widget.edit_archive_button.isEnabled()
    assert widget.archive_table.item(1, 0).text() == "合作的（合作）"
    assert widget.archive_hint.text()


def test_language_switch_retranslates_live_state(page) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    widget._enter_edit_mode("BV1xx", ArchiveDraft(title="旧", tid=24, tags=["a"], aid=1, cover="u"), b"")
    try:
        apply_language("en_US")
        widget.retranslate_ui()
        assert widget.submit_button.text() == "Save changes"
        assert widget.account_label.text() == "Signed in: me"
        assert widget.partition_combo.itemText(0) == "Choose a category"
        assert widget.partition_combo.itemText(1) == "音乐 › 翻唱"  # Bilibili's own names stay as they are
        assert widget.title_edit.text() == "旧"
    finally:
        apply_language("zh_CN")
        widget.retranslate_ui()
    assert widget.submit_button.text() == "保存修改"
