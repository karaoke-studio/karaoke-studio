"""Step 7 page: form to plan, edit mode, archive list and language switching."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from krok_helper.bilibili_publish import page as page_module
from krok_helper.bilibili_publish.api import Account, Partition, SeasonSection
from krok_helper.bilibili_publish.models import (
    COPYRIGHT_REPRINT,
    ArchiveDraft,
    ArchiveSummary,
    DraftError,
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

    assert len(widget._part_rows) == 2
    assert widget._part_rows[1].title_edit.text() == "歌_off"
    assert widget.title_edit.text() == "歌_on"
    assert widget.lossless_switch.isChecked()

    widget._part_rows[1].title_edit.textEdited.emit("伴奏")
    widget._part_rows[1].moveUpRequested.emit()

    assert [part.title for part in widget._parts] == ["伴奏", "歌_on"]
    assert widget._part_rows[0].title_edit.text() == "伴奏"


def test_metadata_fills_choices_and_enables_submit(page) -> None:
    widget, calls = page
    assert not widget.submit_button.isEnabled()
    assert widget.login_button.isVisibleTo(widget)

    widget._on_metadata_loaded(_metadata())

    assert widget.submit_button.isEnabled()
    assert not widget.login_button.isVisibleTo(widget)
    parents = widget.partition_parent_combo
    assert [parents.itemData(i) for i in range(parents.count())] == ["", "音乐", "动画"]
    assert not widget.partition_combo.isEnabled()
    widget._select_partition(24)
    assert parents.currentText() == "动画"
    assert [widget.partition_combo.itemData(i) for i in range(widget.partition_combo.count())] == [0, 24]
    assert widget.season_combo.itemText(1) == "卡拉OK合集"
    assert any(call[0] == "run" for call in calls)  # archive list requested


def test_form_becomes_a_plan(page, tmp_path) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\0")
    widget.add_videos([video])
    widget.title_edit.setText("  【KTV】歌  ")
    widget._select_partition(31)
    widget.tag_editor.set_tags(["卡拉OK", "字幕"])
    widget.tag_editor.input.setText("Lin-K")  # typed but not yet confirmed still counts
    widget.desc_edit.setPlainText("简介")
    widget._set_copyright(COPYRIGHT_REPRINT)
    widget.source_edit.setText("BV1source")
    widget._select_data(widget.season_combo, 2)
    widget.close_danmu_switch.setChecked(True)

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
    widget._select_partition(31)
    widget.tag_editor.set_tags(["a"])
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
        videos=[VideoPart("n1", "P1", cid=1001)], extra={"human_type2": 1003},
    )

    widget._enter_edit_mode("BV1xx", draft, b"")
    widget.title_edit.setText("新")
    plan = widget._build_plan()

    assert widget.submit_button.text() == "保存修改"
    assert widget.edit_banner.isVisibleTo(widget)
    assert not widget.close_danmu_row.isVisibleTo(widget)
    assert widget.partition_parent_combo.currentText() == "动画"
    assert widget.tag_editor.tags() == ["a", "b"]
    assert plan.draft.aid == 123 and plan.draft.title == "新" and plan.draft.tid == 24
    assert plan.draft.extra == {"human_type2": 1003}
    assert plan.draft.cover == "https://old/c.jpg" and plan.cover_image == b""
    assert plan.draft.up_close_danmu is None
    assert [part.existing.cid for part in plan.parts] == [1001]

    widget._leave_edit_mode()

    assert widget.submit_button.text() == "投稿"
    assert widget._editing is None and widget._part_rows == []
    assert widget.close_danmu_row.isVisibleTo(widget)


def test_joint_archives_of_others_cannot_be_edited(page) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    widget._archives = [
        ArchiveSummary(1, "BV1own", "自己的", "", 0, "已通过", 5, mid=7),
        ArchiveSummary(2, "BV1coop", "合作的", "", 0, "已通过", 5, mid=99, is_joint=True),
    ]
    widget._archive_total = 2
    widget._render_archive_rows()

    own, joint = widget._archive_rows
    assert own.edit_button.isEnabled()
    assert not joint.edit_button.isEnabled()
    assert joint.joint_badge.isVisibleTo(joint) and not own.joint_badge.isVisibleTo(own)
    assert not widget.archive_empty.isVisibleTo(widget)


def test_language_switch_retranslates_live_state(page) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    widget._enter_edit_mode("BV1xx", ArchiveDraft(title="旧", tid=24, tags=["a"], aid=1, cover="u"), b"")
    try:
        apply_language("en_US")
        widget.retranslate_ui()
        assert widget.submit_button.text() == "Save changes"
        assert widget.account_status.text() == "Signed in"
        assert widget.account_name.text() == "me"
        assert widget.partition_parent_combo.itemText(0) == "Choose a category"
        assert widget.partition_parent_combo.currentText() == "动画"  # Bilibili's own names stay as they are
        assert widget.mode_switch._items["manage"].text() == "My uploads"
        assert widget.title_edit.text() == "旧"
    finally:
        apply_language("zh_CN")
        widget.retranslate_ui()
    assert widget.submit_button.text() == "保存修改"


def _collections():
    from krok_helper.bilibili_publish.api import Collection, CollectionSection

    return [
        Collection(10, "卡拉OK合集", "", "", False, 0, "", (CollectionSection(20, "正片", 1, 10, 3),), 5, 1),
        Collection(11, "其他", "", "", True, 0, "", (CollectionSection(30, "正片", 1, 11, 0),)),
    ]


def _episodes():
    from krok_helper.bilibili_publish.api import CollectionEpisode

    return [CollectionEpisode(i, f"t{i}", f"稿件{i}", 100 + i, f"BV{i}", 0, i) for i in (1, 2, 3)]


def test_collections_tab_lists_and_reorders(page) -> None:
    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    panel = widget.collections_panel
    widget._switch_mode("collections")
    assert widget.stack.currentWidget() is panel
    load = next(c for c in calls if c[0] == "run" and c[2].__qualname__.endswith("reload.<locals>.done"))
    load[2](_collections())

    assert [card.collection.id for card in panel._cards] == [10, 11]
    assert panel._cards[0]._selected and not panel._cards[1]._selected
    assert [s.section_id for s in widget._metadata.sections] == [20, 30]  # 「加入合集」 follows the tab
    episodes_done = calls[-1][2]
    episodes_done(_episodes())
    episodes = panel.episode_list
    assert not episodes.action_enabled(0, "up") and episodes.action_enabled(1, "up")
    assert not episodes.action_enabled(2, "down") and episodes.action_enabled(2, "open")
    assert not panel.order_bar.isVisibleTo(panel)

    episodes.trigger(2, "up")
    assert [e.id for e in panel._episodes] == [1, 3, 2]
    assert panel.order_bar.isVisibleTo(panel)
    panel._undo_order()
    assert [e.id for e in panel._episodes] == [1, 2, 3] and not panel.order_bar.isVisibleTo(panel)

    episodes.trigger(0, "down")
    episodes.trigger(0, "up")  # disabled at the top: ignored
    panel._save_order()
    save = calls[-1]
    save[2](None)
    assert panel._saved_order == [2, 1, 3] and not panel.order_bar.isVisibleTo(panel)


def test_collections_tab_waits_for_sign_in(page) -> None:
    widget, calls = page
    widget._switch_mode("collections")
    panel = widget.collections_panel
    assert not [c for c in calls if c[0] == "run"]
    assert panel.list_empty.isVisibleTo(panel) and not panel.create_button.isEnabled()
    assert panel.no_selection.isVisibleTo(panel) and not panel.detail.isVisibleTo(panel)


def test_archive_delete_hands_off_to_the_website(page, monkeypatch) -> None:
    widget, _calls = page
    opened: list = []
    monkeypatch.setattr(page_module, "ask_fluent_confirm", lambda *a, **k: True)
    monkeypatch.setattr(page_module.webbrowser, "open", opened.append)
    widget._on_metadata_loaded(_metadata())
    widget._archives = [ArchiveSummary(1, "BV1own", "自己的", "", 0, "已通过", 5, mid=7)]
    widget._archive_total = 1
    widget._render_archive_rows()

    widget._archive_rows[0].delete_button.click()

    assert opened == [page_module.ARCHIVE_MANAGER_URL]
    assert QApplication.clipboard().text() == "BV1own"


def _send_mouse(widget, kind, pos, buttons) -> None:
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QMouseEvent

    button = Qt.MouseButton.NoButton if kind.name == "MouseMove" else Qt.MouseButton.LeftButton
    point = QPointF(pos)
    event = QMouseEvent(kind, point, QPointF(widget.mapToGlobal(pos)), button, buttons,
                        Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def test_archive_row_opens_on_click_and_keeps_text_selectable(page) -> None:
    from PyQt6.QtCore import QEvent, QPoint, Qt
    from PyQt6.QtTest import QTest

    from krok_helper.bilibili_publish.widgets import ArchiveRow

    widget, _calls = page
    row = ArchiveRow(ArchiveSummary(1, "BV1own", "可以复制的标题", "", 0, "已通过", 5, mid=7), False, widget)
    row.resize(900, 140)
    row.show()
    opened: list = []
    row.openRequested.connect(lambda: opened.append(row.archive.bvid))
    assert not hasattr(row, "open_button")
    assert row.title_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    assert row.time_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    wait = QApplication.doubleClickInterval() + 100

    QTest.mouseClick(row.thumbnail, Qt.MouseButton.LeftButton)
    assert opened == ["BV1own"]  # anywhere outside the text opens at once

    QTest.mouseClick(row.edit_button, Qt.MouseButton.LeftButton)  # disabled: someone else's joint upload
    assert opened == ["BV1own"]

    title = row.title_label
    QTest.mouseClick(title, Qt.MouseButton.LeftButton, pos=QPoint(10, 8))
    assert opened == ["BV1own"]  # held back in case it is a double click
    QTest.qWait(wait)
    assert opened == ["BV1own", "BV1own"]

    QTest.mouseDClick(title, Qt.MouseButton.LeftButton, pos=QPoint(10, 8))
    QTest.qWait(wait)
    assert title.hasSelectedText() and opened == ["BV1own", "BV1own"]  # selecting a word does not open

    title.setSelection(0, 0)  # pressing inside a selection and moving would start a text drag
    left, right = QPoint(2, 8), QPoint(title.width() - 4, 8)
    held = Qt.MouseButton.LeftButton
    _send_mouse(title, QEvent.Type.MouseButtonPress, left, held)
    _send_mouse(title, QEvent.Type.MouseMove, right, held)
    _send_mouse(title, QEvent.Type.MouseButtonRelease, right, Qt.MouseButton.NoButton)
    QTest.qWait(wait)
    assert title.hasSelectedText() and opened == ["BV1own", "BV1own"]  # dragging selects text

    QTest.mouseClick(title, Qt.MouseButton.LeftButton, pos=QPoint(10, 8))
    QTest.qWait(wait)
    assert opened == ["BV1own", "BV1own"]  # that click only cleared the selection

    row.set_archive(ArchiveSummary(2, "", "没有 BV 号", "", 0, "审核中", 0, mid=7), True)
    QTest.mouseClick(row.thumbnail, Qt.MouseButton.LeftButton)
    assert opened == ["BV1own", "BV1own"]
    row.deleteLater()


def test_new_collection_needs_a_cover(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish import collection_panel

    widget, _calls = page
    told: list = []
    monkeypatch.setattr(collection_panel, "show_fluent_info", lambda _p, text, **_k: told.append(text))
    dialog = collection_panel.CollectionEditDialog(widget.collections_panel)
    dialog.title_edit.setText("新合集")
    dialog._accept()
    assert told == ["请选择合集封面。"] and dialog.result() == 0
    dialog.cover_image = b"jpeg"
    dialog._accept()
    assert dialog.result() == 1
    dialog.deleteLater()


def _jpeg(width: int, height: int) -> bytes:
    from PyQt6.QtGui import QColor, QImage

    from krok_helper.bilibili_publish.widgets import image_to_jpeg

    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#336699"))
    return image_to_jpeg(image)


def _size(data: bytes) -> tuple[int, int]:
    from PyQt6.QtGui import QImage

    image = QImage()
    image.loadFromData(data)
    return image.width(), image.height()


def test_a_cover_image_is_cropped_to_both_ratios(page, tmp_path) -> None:
    widget, _calls = page
    widget._set_cover(_jpeg(1600, 1000))
    assert _size(widget._cover_image) == (1600, 900)
    assert _size(widget._cover43_image) == (1333, 1000)
    plan = widget._build_plan()
    assert plan.cover_image == widget._cover_image and plan.cover43_image == widget._cover43_image

    widget._set_cover(b"")
    assert widget._cover_image == widget._cover43_image == b"" and widget._cover_layout is None


def test_cover_editor_result_replaces_both_covers(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish import page as page_module
    from krok_helper.bilibili_publish.cover_editor import RATIO_HOME, RATIO_WIDE, CoverLayout

    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    draft = ArchiveDraft(title="旧", tid=24, tags=["a"], aid=1, cover="https://c/16.jpg", cover43="https://c/43.jpg")
    widget._enter_edit_mode("BV1xx", draft, _jpeg(1600, 900), _jpeg(400, 300))
    plan = widget._build_plan()
    assert plan.draft.cover43 == "https://c/43.jpg" and plan.cover43_image == b""

    seen = {}

    class FakeDialog:
        def __init__(self, _parent, *, layout, video, ffmpeg_dir, run):
            seen["layout"] = layout
            self.layout_state = CoverLayout(source=_jpeg(1920, 1080), zooms={RATIO_WIDE: 2.0, RATIO_HOME: 1.0},
                                            synced=False)
            self.changed = True

        def exec(self):
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_module, "CoverEditorDialog", FakeDialog)
    widget._open_cover_editor()
    assert _size(seen["layout"].source) == (1600, 900)  # starts from the existing cover
    plan = widget._build_plan()
    assert plan.draft.cover43 == ""  # the 16:9 URL is replaced once the new cover is uploaded
    assert _size(plan.cover_image) == (960, 540) and _size(plan.cover43_image) == (1440, 1080)


def test_new_partition_mode_uses_one_flat_list(page) -> None:
    from krok_helper.bilibili_publish.api import HumanType

    widget, _calls = page
    metadata = _metadata()
    metadata.human_types = [HumanType(1003, "音乐"), HumanType(1005, "动画")]
    widget._on_metadata_loaded(metadata)
    combo = widget.partition_parent_combo
    assert [combo.itemData(i) for i in range(combo.count())] == [0, 1003, 1005]
    assert not widget.partition_combo.isVisibleTo(widget)

    widget.title_edit.setText("歌")
    widget.tag_editor.set_tags(["a"])
    plan = widget._build_plan()
    plan.draft.videos = [VideoPart("n1", "P1")]
    assert plan.draft.extra["human_type2"] == 0
    with pytest.raises(DraftError, match="分区"):
        plan.draft.validate()

    combo.setCurrentIndex(1)
    plan = widget._build_plan()
    plan.draft.videos = [VideoPart("n1", "P1")]
    assert plan.draft.extra["human_type2"] == 1003 and plan.draft.tid == 21
    plan.draft.validate()

    draft = ArchiveDraft(title="旧", tid=31, tags=["a"], aid=1, extra={"human_type2": 1005})
    widget._enter_edit_mode("BV1xx", draft, b"")
    assert combo.currentData() == 1005
    assert widget._build_plan().draft.tid == 31  # an edited archive keeps its old partition


def test_videos_upload_in_the_background_as_soon_as_added(page, tmp_path) -> None:
    widget, calls = page
    videos = [tmp_path / "a.mp4", tmp_path / "b.mp4", tmp_path / "c.mp4"]
    for path in videos:
        path.write_bytes(b"\0" * 10)
    widget.add_videos(videos)
    first, second, third = widget._part_rows
    assert not calls and second.progress_label.text() == "登录后开始上传"

    widget._on_metadata_loaded(_metadata())
    runs = [call for call in calls if call[0] == "run" and "_start_upload" in call[1].__qualname__]
    assert len(runs) == 1  # one at a time, in 分P order
    uploads = {upload.part.path.name: upload for upload in widget._uploads}
    assert uploads["a.mp4"].status == "uploading" and uploads["b.mp4"].status == "queued"

    widget._on_upload_progress(uploads["a.mp4"], 5)
    assert first.progress.value() == 500 and first.progress_label.text().startswith("50%")
    assert first.title_edit.isEnabled()  # still editable while uploading

    widget._on_upload_done(uploads["a.mp4"], VideoPart("n_a", "a"))
    assert widget._parts[0].uploaded.filename == "n_a" and first.progress_label.text() == "已上传"
    assert uploads["b.mp4"].status == "uploading"

    widget._on_upload_failed(uploads["b.mp4"], "网络错误")
    assert second.retry_button.isVisibleTo(widget) and second.progress_label.text() == "上传失败"
    assert uploads["c.mp4"].status == "uploading"  # a failure does not hold up the rest

    widget._remove_part(2)  # removing a part stops its upload
    assert uploads["c.mp4"].cancel.is_set() and uploads["c.mp4"] not in widget._uploads
    widget._on_upload_failed(uploads["c.mp4"], "cancelled")

    second.retryRequested.emit()
    assert uploads["b.mp4"].status == "uploading"


def test_upload_progress_reaches_the_ui_at_a_bounded_rate(page, tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish import page as page_module

    widget, calls = page
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0" * 1000)
    widget.add_videos([video])
    widget._on_metadata_loaded(_metadata())
    runner = next(call[1] for call in calls if call[0] == "run" and "_start_upload" in call[1].__qualname__)

    class Uploader:
        def __init__(self, _session, *, cancel_event, progress) -> None:
            self.progress = progress

        def upload(self, _path):
            for sent in range(1, 1001):  # a report per read, far faster than the UI repaints
                self.progress(sent, 1000)
            return VideoPart("n_a", "a")

    reported: list[int] = []
    widget._upload_relay.progress.connect(lambda _upload, sent: reported.append(sent))
    monkeypatch.setattr(page_module, "UposUploader", Uploader)
    monkeypatch.setattr(widget, "_session", lambda: None)
    runner(None)
    assert 1 <= len(reported) <= 5 and reported[-1] == 1000  # the finish always gets through


def test_submit_waits_for_uploads_and_reuses_them(page, tmp_path, monkeypatch) -> None:
    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0" * 10)
    widget.add_videos([video])
    widget.title_edit.setText("歌")
    widget.tag_editor.set_tags(["a"])
    widget._select_partition(31)
    widget._set_cover(_jpeg(1280, 720))
    launched = []
    monkeypatch.setattr(widget, "_launch_publish", launched.append)

    widget._start_publish()
    assert widget.is_busy() and not launched
    assert widget.cancel_button.isVisibleTo(widget)
    upload = widget._uploads[0]
    widget._on_upload_progress(upload, 4)
    assert widget.progress.value() == 400

    widget._on_upload_done(upload, VideoPart("n_a", "a"))
    assert not widget._submit_waiting and len(launched) == 1
    assert launched[0].parts[0].uploaded.filename == "n_a"


def test_run_publish_skips_parts_uploaded_in_the_background(monkeypatch) -> None:
    from krok_helper.bilibili_publish import publish

    class Api:
        session = None

        def submit(self, draft, schedule):
            self.draft = draft
            return SimpleNamespace(aid=1, bvid="BV1")

    def no_upload(*_args, **_kwargs):
        raise AssertionError("uploaded again")

    monkeypatch.setattr(publish, "UposUploader", no_upload)
    api = Api()
    part = publish.PartSource(title="P1", path=None, uploaded=VideoPart("n_a", "old"))
    draft = ArchiveDraft(title="歌", tid=31, tags=["a"], cover="https://c/1.jpg")
    publish.run_publish(api, publish.PublishPlan(draft=draft, parts=[part]))
    assert [(video.filename, video.title) for video in api.draft.videos] == [("n_a", "P1")]


def test_cover_layout_moves_boxes_together_until_unsynced() -> None:
    from krok_helper.bilibili_publish.cover_editor import RATIO_HOME, RATIO_WIDE, CoverLayout

    layout = CoverLayout(source=b"")
    layout.move(RATIO_HOME, 200, 0, 1920, 1080)
    assert layout.rect(RATIO_HOME, 1920, 1080).left() == 440
    assert layout.rect(RATIO_WIDE, 1920, 1080).left() == 0  # full width: nowhere to go
    layout.set_zoom(RATIO_HOME, 2.0)
    assert layout.rect(RATIO_WIDE, 1920, 1080).width() == 960

    layout.move(RATIO_HOME, 5000, 5000, 1920, 1080)  # pinned to the corner, not beyond
    home = layout.rect(RATIO_HOME, 1920, 1080)
    assert (home.right(), home.bottom()) == (1920, 1080)
    layout.move(RATIO_HOME, -10, 0, 1920, 1080)
    assert layout.rect(RATIO_HOME, 1920, 1080).right() == 1910

    layout.synced = False
    before = layout.rect(RATIO_WIDE, 1920, 1080)
    layout.move(RATIO_HOME, -100, 0, 1920, 1080)
    layout.set_zoom(RATIO_HOME, 1.0)
    assert layout.rect(RATIO_WIDE, 1920, 1080) == before


def test_archive_filters_reuse_rows_and_show_cached_pages_at_once(page) -> None:
    from krok_helper.bilibili_publish.models import ArchivePage

    widget, calls = page
    widget._on_metadata_loaded(_metadata())

    def answer(items):
        done = [c for c in calls if c[0] == "run" and c[2].__qualname__.endswith("_load_archives.<locals>.done")][-1]
        done[2](ArchivePage(tuple(items), 1, 20, len(items), {"pubed": 2}))

    own = [ArchiveSummary(i, f"BV{i}", f"稿件{i}", "", 0, "已通过", 5, mid=7) for i in (1, 2)]
    answer(own)
    rows = list(widget._archive_rows)
    assert [row.title_label.text() for row in rows] == ["稿件1", "稿件2"]

    widget._select_status("not_pubed")
    assert widget._archive_rows == rows  # the old page stays up until the new one arrives
    stale = [c for c in calls if c[0] == "run"][-1][2]
    widget._select_status("pubed")
    stale(ArchivePage((own[0],), 1, 20, 1, {}))  # a late answer for a filter already left
    assert len(widget._archive_rows) == 2
    answer([own[1]])
    assert widget._archive_rows == rows[:1] and rows[0].title_label.text() == "稿件2"

    widget._select_status("is_pubing,pubed,not_pubed")
    assert [row.title_label.text() for row in widget._archive_rows] == ["稿件1", "稿件2"]  # from the cache
    assert widget._archive_rows == rows  # the hidden spare row came back


def test_collection_episodes_are_painted_with_a_skeleton_while_loading(page) -> None:
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent

    from krok_helper.bilibili_publish.api import CollectionEpisode

    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    widget._switch_mode("collections")
    panel = widget.collections_panel
    load = next(c for c in calls if c[0] == "run" and c[2].__qualname__.endswith("reload.<locals>.done"))
    load[2](_collections())  # selects the first collection and starts loading its episodes
    episodes = panel.episode_list
    assert panel._episodes_loading and episodes._skeletons == 3  # the section's episode count
    assert not panel.episodes_empty.isVisibleTo(panel)
    widget.resize(1200, 800)
    widget.show()
    QApplication.processEvents()
    assert episodes._pulse.isActive()
    assert not episodes.grab().isNull()  # paints the skeleton

    many = [CollectionEpisode(i, f"t{i}", f"稿件{i}", 100 + i, f"BV{i}", 0, i) for i in range(1, 301)]
    calls[-1][2](many)
    assert not episodes._pulse.isActive()
    # No row widgets: only the empty state and the one title editor, shown while editing.
    assert [c for c in episodes.children() if isinstance(c, QWidget)] == [episodes.editor, panel.episodes_empty]
    assert episodes.minimumHeight() == 300 * 55 - 6  # the scroll range covers every episode at once
    assert not episodes.grab().isNull()

    clicked: list = []
    episodes.actionTriggered.connect(lambda index, action: clicked.append((index, action)))
    row = episodes.slot_rect(4)
    button = episodes._button_rect(row, 2)  # 「下移」
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        event = QMouseEvent(kind, QPointF(button.center()), QPointF(episodes.mapToGlobal(button.center())),
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(episodes, event)
    assert clicked == [(4, "down")]
    assert [e.id for e in panel._episodes[3:7]] == [4, 6, 5, 7] and panel.order_bar.isVisibleTo(panel)


def test_creator_sessions_share_one_connection_pool_but_not_cookies(monkeypatch) -> None:
    import http.cookiejar

    import requests

    from krok_helper import network
    from krok_helper.bilibili_publish.session import CreatorSession

    monkeypatch.setattr(network, "requests_session_for_app_settings", lambda _settings: (requests.Session(), None))

    def jar(value):
        cookies = http.cookiejar.CookieJar()
        cookies.set_cookie(http.cookiejar.Cookie(0, "SESSDATA", value, None, False, ".bilibili.com", True, True,
                                                 "/", True, False, None, False, None, None, {}))
        return cookies

    first = CreatorSession.from_cookie_manager(SimpleNamespace(load_cookie_jar=lambda: jar("a")), object())
    second = CreatorSession.from_cookie_manager(SimpleNamespace(load_cookie_jar=lambda: jar("b")), object())
    assert first.http.get_adapter("https://member.bilibili.com") is second.http.get_adapter("https://i0.hdslb.com")
    assert first.http.cookies.get("SESSDATA") == "a" and second.http.cookies.get("SESSDATA") == "b"


def test_middle_button_scrolls_lists_like_a_browser(page, monkeypatch) -> None:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QGuiApplication, QMouseEvent

    from krok_helper.bilibili_publish import autoscroll
    from krok_helper.bilibili_publish.api import CollectionEpisode

    widget, _calls = page
    panel = widget.collections_panel
    widget._switch_mode("collections")
    widget.resize(1200, 800)
    widget.show()
    panel._set_episodes([CollectionEpisode(i, f"t{i}", f"稿件{i}", i, f"BV{i}", 0, i) for i in range(1, 200)])
    panel.detail.show()
    QApplication.processEvents()
    scroller = autoscroll._scroller()
    bar = panel.episode_scroll.verticalScrollBar()
    assert bar.maximum() > 0
    cursor = {"y": 0}
    monkeypatch.setattr(scroller, "_cursor", lambda: QPoint(0, cursor["y"]))
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: widget.window()))
    monkeypatch.setattr(QGuiApplication, "mouseButtons", staticmethod(lambda: Qt.MouseButton.MiddleButton))

    def mouse(kind, button=Qt.MouseButton.MiddleButton):
        point = QPointF(20, 20)
        event = QMouseEvent(kind, point, QPointF(panel.episode_list.mapToGlobal(point.toPoint())), button,
                            button if kind != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(panel.episode_list, event)

    mouse(QEvent.Type.MouseButtonPress)
    assert scroller.active
    cursor["y"] = scroller._anchor.y() + 5  # inside the dead zone: still
    scroller._last_tick -= 0.1
    scroller._tick()
    assert bar.value() == 0
    cursor["y"] = scroller._anchor.y() + 110  # 100 px past the dead zone: 800 px/s downwards
    scroller._last_tick -= 0.1
    scroller._tick()
    assert 70 <= bar.value() <= 90
    cursor["y"] = scroller._anchor.y() - 110
    scroller._last_tick -= 0.05
    scroller._tick()
    assert 30 <= bar.value() <= 50
    mouse(QEvent.Type.MouseButtonRelease)  # moved, so releasing the button stops
    assert not scroller.active

    mouse(QEvent.Type.MouseButtonPress)
    mouse(QEvent.Type.MouseButtonRelease)  # a plain middle click keeps scrolling
    assert scroller.active
    mouse(QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton)  # until the next click
    assert not scroller.active


def test_collection_episodes_reorder_by_dragging(page) -> None:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QKeyEvent, QMouseEvent

    from krok_helper.bilibili_publish.api import CollectionEpisode

    widget, _calls = page
    panel = widget.collections_panel
    widget._switch_mode("collections")
    widget.resize(1200, 800)
    widget.show()
    panel._set_episodes([CollectionEpisode(i, f"t{i}", f"稿件{i}", i, f"BV{i}", 0, i) for i in range(1, 9)])
    panel.detail.show()
    QApplication.processEvents()
    episodes = panel.episode_list

    def mouse(kind, point: QPoint):
        buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.LeftButton
        button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
        event = QMouseEvent(kind, QPointF(point), QPointF(episodes.mapToGlobal(point)), button, buttons,
                            Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(episodes, event)

    grab = episodes.slot_rect(1).center() - QPoint(200, 0)  # on the row's text, not a button
    list_top = panel.episode_scroll.mapTo(panel, QPoint()).y()
    mouse(QEvent.Type.MouseButtonPress, grab)
    mouse(QEvent.Type.MouseMove, grab + QPoint(0, 2))  # within the drag distance: still a click
    assert not episodes.dragging
    mouse(QEvent.Type.MouseMove, grab + QPoint(0, 3 * 55))
    assert episodes.dragging and episodes._drag_target == 4
    assert [episodes._shift_for(i) for i in range(6)] == [0, 0, -1, -1, -1, 0]
    assert not episodes.grab().isNull()  # paints the lifted row and the gap
    mouse(QEvent.Type.MouseButtonRelease, grab + QPoint(0, 3 * 55))
    assert not episodes.dragging
    assert [e.id for e in panel._episodes] == [1, 3, 4, 5, 2, 6, 7, 8]
    assert panel.order_bar.isVisibleTo(panel)
    QApplication.processEvents()
    assert panel.episode_scroll.mapTo(panel, QPoint()).y() == list_top  # undo/save never push the list down

    mouse(QEvent.Type.MouseButtonPress, grab)
    mouse(QEvent.Type.MouseMove, grab - QPoint(0, 60))
    assert episodes._drag_target == 0
    QApplication.sendEvent(episodes, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert not episodes.dragging
    mouse(QEvent.Type.MouseButtonRelease, grab - QPoint(0, 60))
    assert [e.id for e in panel._episodes] == [1, 3, 4, 5, 2, 6, 7, 8]  # Esc put it back

    panel._undo_order()
    assert [e.id for e in panel._episodes] == list(range(1, 9)) and not panel.order_bar.isVisibleTo(panel)


def test_collection_episode_title_is_edited_in_place(page, monkeypatch) -> None:
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    from krok_helper.bilibili_publish import collection_panel
    from krok_helper.bilibili_publish.api import CollectionEpisode, CollectionSection

    widget, calls = page
    panel = widget.collections_panel
    widget._switch_mode("collections")
    widget.resize(1200, 800)
    widget.show()
    panel._section = CollectionSection(20, "正片", 1, 10, 3)
    panel._set_episodes([CollectionEpisode(1, "单集1", "稿件1", 11, "BV1", 101, 1),
                         CollectionEpisode(2, "", "稿件2", 22, "BV2", 202, 2),
                         CollectionEpisode(3, "单集3", "稿件3", 33, "BV3", 303, 3)])
    panel.detail.show()
    QApplication.processEvents()
    episodes = panel.episode_list
    assert episodes.episode_title(panel._episodes[1]) == "稿件2"  # no title of its own yet
    assert episodes._detail_text(panel._episodes[0]) == "BV1 · 稿件1"  # the archive's own title below

    title_at = episodes._rename_rect(episodes.slot_rect(1), 1).center()
    count = len(calls)
    QTest.mouseClick(episodes, Qt.MouseButton.LeftButton, pos=title_at)
    assert episodes.editing is panel._episodes[1] and episodes.editor.isVisible()
    assert episodes.editor.text() == "稿件2"
    QApplication.sendEvent(episodes.editor, _escape())
    assert episodes.editing is None and not episodes.editor.isVisible()
    assert len(calls) == count  # Esc saves nothing

    panel._move(2, -1)  # an unsaved reorder must not ride along with the rename
    index = next(i for i, e in enumerate(panel._episodes) if e.id == 2)
    episodes.start_editing(index)
    episodes.editor.setText("  新标题  ")
    QTest.keyClick(episodes.editor, Qt.Key.Key_Return)
    assert episodes.editing is None
    assert panel._episodes[index].title == "新标题"  # shown at once
    _run, runner, done = calls[-1]
    sent: list = []
    monkeypatch.setattr(panel, "api", lambda: SimpleNamespace(
        rename_episode=lambda section, episode, title, order: sent.append((section.id, episode.id, title, order))))
    done(runner(None))
    assert sent == [(20, 2, "新标题", [1, 2, 3])]

    count = len(calls)
    episodes.start_editing(index)
    episodes.editor.setText("新标题")  # unchanged: nothing to save
    episodes.finish_editing()
    assert len(calls) == count

    errors: list = []
    monkeypatch.setattr(collection_panel, "show_fluent_error", lambda _p, message, **_k: errors.append(message))
    monkeypatch.setattr(panel, "run", lambda _runner, _ok, failed=None: failed("网络错误"))
    panel._next_edit_at = 0.0
    episodes.start_editing(0)
    episodes.editor.setText("会失败")
    episodes.finish_editing()
    assert panel._episodes[0].title == "单集1" and errors == ["网络错误"]  # put back after the error

    episodes.start_editing(0)
    grab = episodes._rename_rect(episodes.slot_rect(0), 0).center()
    episodes._begin_drag(0, grab, episodes.mapToGlobal(grab + QPoint(0, 120)))
    assert episodes.dragging and episodes.editing is None  # a title can still be dragged; editing ends
    episodes._end_drag()


def test_collection_renames_are_paced_and_retried_when_bilibili_says_too_often(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish import collection_panel
    from krok_helper.bilibili_publish.api import CollectionEpisode, CollectionSection, EditTooFrequentError

    widget, _calls = page
    panel = widget.collections_panel
    panel._section = CollectionSection(20, "正片", 1, 10, 2)
    panel._set_episodes([CollectionEpisode(1, "单集1", "稿件1", 11, "BV1", 101, 1),
                         CollectionEpisode(2, "单集2", "稿件2", 22, "BV2", 202, 2)])
    clock = [100.0]
    monkeypatch.setattr(collection_panel.time, "monotonic", lambda: clock[0])
    jobs: list = []  # (runner, ok, failed) waiting to be run, as the background tasks would
    monkeypatch.setattr(panel, "run", lambda runner, ok, failed=None: jobs.append((runner, ok, failed)))
    replies: list = []  # what Bilibili answers to each rename, in order
    sent: list = []

    def rename_episode(_section, episode, title, _order):
        sent.append((episode.id, title))
        reply = replies.pop(0)
        if reply:
            raise reply

    monkeypatch.setattr(panel, "api", lambda: SimpleNamespace(rename_episode=rename_episode))
    errors: list = []
    monkeypatch.setattr(collection_panel, "show_fluent_error", lambda _p, message, **_k: errors.append(message))

    def finish_job() -> None:
        runner, ok, _failed = jobs.pop(0)
        ok(runner(None))

    panel._rename(0, "新1")
    panel._rename(1, "新2")
    panel._rename(1, "新2b")  # edited again before it went out: only the latest title is sent
    assert [e.title for e in panel._episodes] == ["新1", "新2b"]  # both shown at once
    assert len(jobs) == 1  # one at a time

    replies.append(None)
    finish_job()
    assert sent == [(1, "新1")] and not jobs  # the next waits its turn
    assert panel._rename_timer.isActive()
    clock[0] += collection_panel.RENAME_INTERVAL
    panel._pump_renames()

    replies.append(EditTooFrequentError())  # refused anyway: tried again later, still shown
    finish_job()
    assert not jobs and panel._episodes[1].title == "新2b" and not errors
    clock[0] += collection_panel.RENAME_RETRY_WAITS[0]
    panel._pump_renames()
    replies.append(None)
    finish_job()
    assert sent == [(1, "新1"), (2, "新2b"), (2, "新2b")] and not errors

    clock[0] += collection_panel.RENAME_INTERVAL
    panel._rename(0, "总被拒")
    for wait in collection_panel.RENAME_RETRY_WAITS:
        replies.append(EditTooFrequentError())
        finish_job()
        clock[0] += wait
        panel._pump_renames()
    replies.append(EditTooFrequentError())
    finish_job()
    assert panel._episodes[0].title == "新1"  # given up: back to what it was
    assert errors == ["B 站提示合集编辑过于频繁，请过一会儿再试。"]
    assert not panel._renames and panel._renaming is None


def _escape():
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent

    return QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)


def test_dragging_near_the_list_edge_scrolls_it(page) -> None:
    from PyQt6.QtCore import QPoint

    from krok_helper.bilibili_publish.api import CollectionEpisode

    widget, _calls = page
    panel = widget.collections_panel
    widget._switch_mode("collections")
    widget.resize(1200, 800)
    widget.show()
    panel._set_episodes([CollectionEpisode(i, f"t{i}", f"稿件{i}", i, f"BV{i}", 0, i) for i in range(1, 100)])
    panel.detail.show()
    QApplication.processEvents()
    episodes = panel.episode_list
    bar = panel.episode_scroll.verticalScrollBar()
    viewport = panel.episode_scroll.viewport()
    episodes._begin_drag(0, episodes.slot_rect(0).center(), viewport.mapToGlobal(QPoint(100, viewport.height() - 5)))
    for _ in range(5):
        episodes._drag_tick()
    assert bar.value() > 0 and episodes._drag_target > 0
    episodes._end_drag()
    assert not episodes.dragging and episodes._drag_timer.isActive() is False
